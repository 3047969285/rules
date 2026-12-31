"""把普通文档导入为规则源 .mdc"""
from dataclasses import dataclass
import hashlib
import json
import tempfile
from pathlib import Path
import os
import re

from .config import backups_enabled
from .model import ALWAYS_BUDGET, GLOB_SPLIT, always_bytes, load_rules, normalize, parse
from .targets import one_line
from . import files, history, model, targets, export, enforcers

SUFFIXES = (".md", ".mdc", ".txt", ".markdown")
ID_OK = re.compile(r"^[A-Za-z0-9][\w.-]*$")


class ImportFailed(Exception):
    pass


@dataclass(frozen=True)
class RuleDraft:
    path: str
    rid: str = None
    kind: str = None
    globs: str = None
    description: str = None
    when: str = None
    manual: str = None


@dataclass(frozen=True)
class ImportPlan:
    src: str
    dest: Path
    original: dict
    changes: dict
    summary: str

    def apply(self, home):
        if home and backups_enabled() and any(k.endswith(".mdc") for k in self.original):
            history.snapshot(self.src, home, expected=self.original)
        if history.collect(self.src) != self.original:
            raise ImportFailed("预检期间规则源已改变，请重试")
        before = {files.child(self.src, k): self.original.get(k) for k in self.changes}
        after = {files.child(self.src, k): v for k, v in self.changes.items()}
        files.commit(before, after)


def first_title(body):
    for line in body.split("\n"):
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:80]
    return ""


def prepare_rule(draft, strict):
    """将文档转为单一、可渲染的规则定义。"""
    name = os.path.basename(draft.path)
    if not (name.endswith(SUFFIXES) or name == ".cursorrules"):
        raise ImportFailed("只支持 .md .mdc .txt .markdown 和 .cursorrules 二进制文档请先转成文本")
    with open(draft.path, encoding="utf-8") as f:
        meta, body = parse(f.read())
    meta = meta or {}
    body = normalize(body).strip("\n") + "\n"
    rid = draft.rid
    if not rid:
        base = re.sub(r"[^a-z0-9]+", "-", os.path.splitext(name)[0].lstrip(".").lower()).strip("-")
        rid = base or "imported-" + hashlib.sha1(body.encode("utf-8")).hexdigest()[:8]
    if not body.strip():
        raise ImportFailed("规则正文不能为空，已有文件保持不变")
    if strict and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", rid):
        raise ImportFailed("分册标识应使用小写字母、数字和短横线，最多 61 个字符")
    if not ID_OK.fullmatch(rid):
        raise ImportFailed(f"id {rid!r} 不合法 只能用字母数字和 - _ .")
    globs = draft.globs if draft.globs is not None else meta.get("globs", "")
    kind = draft.kind or ("always" if meta.get("alwaysApply") == "true" else "scoped" if globs else "ondemand")
    when = draft.when if draft.when is not None else meta.get("when", "")
    if strict and not when.strip():
        raise ImportFailed("请用 --when 给出规则的触发条件")
    if "\n" in globs or "\r" in globs or (strict and globs and kind != "scoped"):
        raise ImportFailed("文件匹配范围只适用于 scoped，必须为单行")
    if kind == "scoped" and not [g for g in GLOB_SPLIT.split(globs) if g.strip()]:
        raise ImportFailed("scoped 必须用 --globs 指定适用文件")
    desc = one_line(draft.description or meta.get("description") or first_title(body) or rid, 200)
    front = [f"description: {desc}"]
    if kind == "scoped":
        front.append(f"globs: {globs}")
    front.append(f"alwaysApply: {'true' if kind == 'always' else 'false'}")
    if when:
        front.append(f"when: {one_line(when, 200)}")
    text = "---\n" + "\n".join(front) + "\n---\n\n" + body
    return rid, kind, body, text


def validate_candidate(candidate, old, rid, kind, rel):
    # 在隔离副本验证分类、引用、技能名和渲染预算。真实目录只写最终差异。
    with tempfile.TemporaryDirectory() as folder:
        for key, value in candidate.items():
            target = files.child(folder, key)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(value)
        rules, issues = load_rules(folder)
        problems = [m for level, file, m in issues if level == "error" or file == rel]
        if problems or not any(r.id == rid and r.kind == kind for r in rules):
            raise ImportFailed("规则预检失败 " + "、".join(problems))
    return impact_summary(old, rules, rid, kind)


def impact_summary(old, rules, rid, kind):
    """比较两版规则的生成结果，不读取客户端私有内容。"""
    previous = targets.agents_text("", targets.agents_block(old), force=True)
    current = targets.agents_text("", targets.agents_block(rules))
    before, after = len(previous.encode()), len(current.encode())
    usage = (f"常驻正文 {always_bytes(old)} → {always_bytes(rules)} / {ALWAYS_BUDGET} 字节，"
             f"Codex 受管区 {before} → {after} / {targets.AGENTS_LIMIT} 字节")
    if always_bytes(rules) > ALWAYS_BUDGET:
        raise ImportFailed("规则超过常驻或入口预算，请优先按需加载。" + usage)
    counts, size = [], None
    for name, render in (("Codex", targets.render_codex), ("Claude", targets.render_claude),
                         ("Cursor 项目", targets.render_cursor), ("Cursor 粘贴稿", targets.render_paste)):
        original, updated = render(old), render(rules)
        for key, value in updated.items():
            if targets.validate(key, value):
                raise ImportFailed("无法生成有效的客户端文件 " + key)
        count = sum(original.get(k) != updated.get(k) for k in original.keys() | updated.keys())
        if name == "Codex" and previous != current:
            count += 1
        if name == "Codex":
            size = targets.profile_size(current, updated)
        counts.append(f"{name} {count}")
    lines = [f"{rid} ({kind})  {usage}", "预计生成文件变动数  " + "，".join(counts)]
    if size is not None:
        lines.append(f"V4 候选入口编译通过，独立生成 {size} 字节。同步时还会核对入口外的本机内容。")
    else:
        lines.append("本次未核验 V4。启用 V4 的客户端须用匹配的编译器复核。")
    overlaps = [ids for ids in model.duplicate_lines(rules).values() if rid in ids]
    if overlaps:
        others = sorted({name for ids in overlaps for name in ids if name != rid})
        lines.append(f"复核重复条款 {len(overlaps)} 条，涉及 " + "、".join(others) + "。先核对适用范围。")
    return "\n".join(lines)


def plan_import(src, draft, subdir, *, strict, force):
    """预检和应用共用同一份候选，未调用 apply 时不改动规则源。"""
    rid, kind, body, text = prepare_rule(draft, strict)
    rel = str(Path(subdir)/(rid + ".mdc"))
    dest = files.child(src, rel)
    current = history.collect(src)
    if dest.exists() and not force:
        raise ImportFailed("同名规则已存在，请先合并到原分册")
    manifest = model.manifest_path(src)
    old, issues = load_rules(src)
    for level, path, reason in issues:
        if level == "error":
            raise ImportFailed(f"现有规则源有错误，{path} {reason}。可运行 lint 查看全部问题")
    for rule in old:
        if rule.id == rid and rule.rel != rel:
            raise ImportFailed("已在其他目录登记同名规则")
        if strict and normalize(rule.body).strip() == body.strip() and rule.id != rid:
            raise ImportFailed("相同正文已经存在，请合并到 " + rule.id)
    if strict and any(c in subdir for c in "\r\n"):
        raise ImportFailed("分类目录格式无效")
    manual = draft.manual
    reason = one_line(manual) if manual is not None else "按触发条件阅读分册并人工验收，未接入自动检查"
    if not reason:
        raise ImportFailed("验收依据不能为空")
    export.check_secrets({"rule": text, "manual": reason})
    changes = {rel: text.encode()}
    registry = enforcers.load(src)
    registry.setdefault(rid, {"manual": reason})
    if manual is not None:
        if not isinstance(registry[rid], dict):
            raise ImportFailed("执行方式格式无效")
        registry[rid]["manual"] = reason
    changes["enforcers.json"] = encode(registry)
    if manifest in current or strict:
        data = json.loads(current[manifest]) if manifest in current else {
            "alwaysApply": sorted(r.id + ".mdc" for r in old if r.always)}
        names = [n for n in data["alwaysApply"] if n != rid + ".mdc"]
        if kind == "always":
            names.append(rid + ".mdc")
        data["alwaysApply"] = names
        data["extensions"] = sorted(set(data.get("extensions", [])) | {rid})
        changes[manifest] = encode(data)
    summary = validate_candidate({**current, **changes}, old, rid, kind, rel)
    return ImportPlan(src, dest, current, changes, summary)


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
