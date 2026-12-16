"""把普通文档导入为规则源 .mdc"""
import hashlib
import json
import tempfile
from pathlib import Path
import os
import re

from .model import GLOB_SPLIT, load_rules, normalize, parse
from .targets import one_line
from . import files, history, model, targets, export, enforcers

SUFFIXES = (".md", ".mdc", ".txt", ".markdown")
ID_OK = re.compile(r"^[A-Za-z0-9][\w.-]*$")


class ImportFailed(Exception):
    pass


def make_id(name, text):
    base = re.sub(r"[^a-z0-9]+", "-", os.path.splitext(name)[0].lstrip(".").lower()).strip("-")
    return base or "imported-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def first_title(body):
    for line in body.split("\n"):
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:80]
    return ""


def prepare_rule(path, kind, globs, rid, description, when, strict):
    """将文档转为单一、可渲染的规则定义。"""
    name = os.path.basename(path)
    if not (name.endswith(SUFFIXES) or name == ".cursorrules"):
        raise ImportFailed("只支持 .md .mdc .txt .markdown 和 .cursorrules 二进制文档请先转成文本")
    with open(path, encoding="utf-8") as f:
        meta, body = parse(f.read())
    meta = meta or {}
    body = normalize(body).strip("\n") + "\n"
    rid = rid or make_id(name, body)
    if not body.strip():
        raise ImportFailed("规则正文不能为空，已有文件保持不变")
    if strict and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", rid):
        raise ImportFailed("分册标识应使用小写字母、数字和短横线，最多 61 个字符")
    if not ID_OK.fullmatch(rid):
        raise ImportFailed(f"id {rid!r} 不合法 只能用字母数字和 - _ .")
    globs = globs if globs is not None else meta.get("globs", "")
    kind = kind or ("always" if meta.get("alwaysApply") == "true" else "scoped" if globs else "ondemand")
    if strict and not (when or meta.get("when", "")).strip():
        raise ImportFailed("请用 --when 给出规则的触发条件")
    if "\n" in globs or "\r" in globs or (strict and globs and kind != "scoped"):
        raise ImportFailed("文件匹配范围只适用于 scoped，必须为单行")
    if kind == "scoped" and not [g for g in GLOB_SPLIT.split(globs) if g.strip()]:
        raise ImportFailed("scoped 必须用 --globs 指定适用文件")
    desc = one_line(description or meta.get("description") or first_title(body) or rid, 200)
    front = [f"description: {desc}"]
    if kind == "scoped":
        front.append(f"globs: {globs}")
    front.append(f"alwaysApply: {'true' if kind == 'always' else 'false'}")
    if when or meta.get("when"):
        front.append(f"when: {one_line(when or meta['when'], 200)}")
    text = "---\n" + "\n".join(front) + "\n---\n\n" + body
    return rid, kind, body, text


def validate_candidate(candidate, rid, kind, rel):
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
        from .cli import ALWAYS_BUDGET, always_bytes
        if always_bytes(rules) > ALWAYS_BUDGET or len(targets.agents_block(rules).encode()) > targets.AGENTS_LIMIT:
            raise ImportFailed("规则超过常驻或入口预算，请优先按需加载")
        for render in (targets.render_claude, targets.render_codex, targets.render_cursor):
            for key, value in render(rules).items():
                if targets.validate(key, value):
                    raise ImportFailed("无法生成有效的客户端文件 " + key)


def import_file(src, path, kind=None, globs=None, rid=None, description=None, when=None,
                subdir="06-导入", force=False, *, preview=False, manual=None, strict=False, home=None):
    """导入一个文档到规则源 返回目标路径"""
    rid, kind, body, text = prepare_rule(path, kind, globs, rid, description, when, strict)
    rel = str(Path(subdir)/(rid + ".mdc"))
    dest = files.child(src, rel)
    current = history.collect(src)
    if dest.exists() and not force:
        raise ImportFailed("同名规则已存在，请先合并到原分册")
    manifest = model.manifest_path(src)
    old, issues = load_rules(src)
    if any(lv == "error" for lv, _, _ in issues):
        raise ImportFailed("现有规则源有错误，请先运行 lint")
    for rule in old:
        if rule.id == rid and rule.rel != rel:
            raise ImportFailed("已在其他目录登记同名规则")
        if strict and normalize(rule.body).strip() == body.strip() and rule.id != rid:
            raise ImportFailed("相同正文已经存在，请合并到 " + rule.id)
    if strict and any(c in subdir for c in "\r\n"):
        raise ImportFailed("分类目录格式无效")
    reason = one_line(manual or "按触发条件阅读分册并人工验收，未接入自动检查")
    export.check_secrets({"rule": text, "manual": reason})
    changes = {rel: text.encode()}
    registry = enforcers.load(src)
    registry.setdefault(rid, {"manual": reason})
    if manual is not None and not reason.strip():
        raise ImportFailed("验收依据不能为空")
    if manual:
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
    validate_candidate({**current, **changes}, rid, kind, rel)
    if not preview:
        if home and old:
            history.snapshot(src, home)
        if history.collect(src) != current:
            raise ImportFailed("预检期间源文件已改变，请重试")
        after = {files.child(src, k): v for k, v in changes.items()}
        before = {files.child(src, k): current.get(k) for k in changes}
        files.commit(before, after)
    return str(dest)


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
