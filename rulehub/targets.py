"""各工具的生成物渲染 校验与写入"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from . import files
from .reviewer import render_agents

PREFIX = "rs-"
BANNER = "<!-- rulehub:generated 请改规则源 勿手改 -->"
BEGIN, END = "<!-- rulehub:begin -->", "<!-- rulehub:end -->"
MANIFEST = ".rulehub-manifest.json"
BLOCK_KEY = "AGENTS.md#rulehub"
BLOCK = BEGIN + "\n{}\n" + END
PIPELINE = "rs-java-12-pipeline"
CHAPTER = r"rs-java-(?:0[1-9]|1[01])-[a-z0-9-]+"
REFERENCE = rf"skills/{PIPELINE}/references/({CHAPTER})\.md"
OWNED = re.compile(REFERENCE + "|" + r"rules/rs-[a-z0-9-]+\.mdc?|skills/rs-[a-z0-9-]+/SKILL\.md|"
                   r"agents/rule-reviewer\.(?:md|toml)|rulehub/user-rules-paste\.txt")
AGENTS_LIMIT = 32768
SKILL_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
LEGACY_MARK = "自动生成自"


class GuardError(Exception):
    pass


def q(text):
    return json.dumps(text, ensure_ascii=False)


def one_line(text, limit=1000):
    return re.sub(r"\s+", " ", text).strip()[:limit]


def sid(rule):
    return (PREFIX + re.sub(r"[^a-z0-9]+", "-", rule.id.lower()).strip("-"))[:64]


def desc(rule, with_scope=False, limit=1000):
    text = rule.description + (" " + rule.when if rule.when else "")
    if with_scope and rule.globs:
        text += "（适用文件 " + " ".join(rule.globs) + "）"
    return one_line(text, limit)


def doc(front, body):
    return f"---\n{front}\n---\n\n{BANNER}\n\n{body}"


def skill(rule, scoped_hint, limit=1000):
    return doc(f"name: {sid(rule)}\ndescription: {q(desc(rule, scoped_hint, limit))}", rule.body)


def render_claude(rules):
    files = {}
    for r in rules:
        if r.kind == "always":
            files[f"rules/{sid(r)}.md"] = doc(f"description: {q(desc(r))}", r.body)
        elif r.kind == "scoped":
            paths = "\n".join(f"  - {q(g)}" for g in r.globs)
            files[f"rules/{sid(r)}.md"] = doc(f"paths:\n{paths}", r.body)
        else:
            files[f"skills/{sid(r)}/SKILL.md"] = skill(r, False)
    return files


def codex_path(name, grouped=True):
    if grouped and re.fullmatch(CHAPTER, name):
        return f"skills/{PIPELINE}/references/{name}.md"
    return f"skills/{name}/SKILL.md"


def codex_inventory(root):
    """保留每册的独立校验。禁止同一逻辑分册同时存在于两个位置。"""
    base = Path(root)
    result = {}
    for pattern in ("skills/rs-*/SKILL.md", f"skills/{PIPELINE}/references/rs-*.md"):
        for path in base.glob(pattern):
            rel = path.relative_to(base).as_posix()
            name = path.parent.name if path.name == "SKILL.md" else path.stem
            if name in result or rel != codex_path(name):
                raise ValueError("分册重复或位置不符，请先核对迁移 " + name)
            result[name] = files.child(base, rel)
    return result


def render_codex(rules):
    """按流程聚合专项索引，正文仍独立，只有读取对应章节时才加载。"""
    selected = {sid(r): r for r in rules if r.kind != "always"}
    out, refs = {}, []
    for name, rule in selected.items():
        key = codex_path(name, PIPELINE in selected)
        out[key] = skill(rule, True, 500)
        if re.fullmatch(REFERENCE, key):
            refs.append("references/" + Path(key).name)
    if refs:
        out[codex_path(PIPELINE)] += ("\n\n## 按需参考\n\n按本次影响选读下列相对路径。"
            "已核实的内容无需重读。\n\n" + "".join("- " + ref + "\n" for ref in sorted(refs)))
    return out


def profile_size(base, rendered):
    """完整 Mac 发行版用同版编译器检查候选。独立插件和其他平台不假定已安装 V4。"""
    driver = Path(__file__).resolve().parents[1]/"codex-profile/profile.py"
    if sys.platform != "darwin" or not driver.is_file() or "### 00-core-digest\n" not in base:
        return None
    skills = {(Path(k).stem if re.fullmatch(REFERENCE, k) else Path(k).parent.name): text
              for k, text in rendered.items() if k.endswith("/SKILL.md") or re.fullmatch(REFERENCE, k)}
    try:
        result = subprocess.run([sys.executable, "-B", driver, "candidate"], capture_output=True,
                                input=json.dumps({"base": base, "skills": skills}).encode(), timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise GuardError("V4 候选入口未完成编译，未批准写入") from None
    if result.returncode or not result.stdout.strip().isdigit():
        raise GuardError("V4 候选入口未通过，请核对分册、模板、必需路由和入口大小")
    return int(result.stdout)


def agents_block(rules):
    parts = ["## 规则体系（rule-hub 生成 请改规则源 勿手改）", ""]
    for r in rules:
        if r.kind == "always":
            parts += [f"### {r.id}", r.body.strip(), ""]
    parts.append("### 按需技能")
    grouped = any(sid(r) == PIPELINE and not r.always for r in rules)
    for r in rules:
        if not r.always:
            path = codex_path(sid(r), grouped)
            label = path if re.fullmatch(REFERENCE, path) else desc(r, True)
            parts.append(f"- {sid(r)}：{label}")
    return "\n".join(parts)


def render_cursor(rules, *, user_rules=False):
    files = {}
    for r in rules:
        if user_rules and r.always:
            continue
        front = f"globs: {','.join(r.globs)}" if r.kind == "scoped" else f"description: {desc(r, limit=300)}"
        front += f"\nalwaysApply: {'true' if r.always else 'false'}"
        files[f"rules/{sid(r)}.mdc"] = doc(front, r.body)
    return files


def render_paste(rules):
    body = "\n\n".join(f"【{r.id}】\n{r.body.strip()}" for r in rules if r.kind == "always")
    return {"rulehub/user-rules-paste.txt": "# 粘贴到 Cursor Settings → Rules → User Rules\n\n" + body + "\n"}


def user_files(target, rules, models):
    """同步和离线包共用用户文件。项目规则与需合并的入口由目标端单独放置。"""
    if target == "claude":
        return render_claude(rules)
    render = {"codex": render_codex, "cursor": render_paste}[target]
    return {**render(rules), **render_agents(target, models)}


def validate(rel, content):
    """生成物结构校验 返回问题列表"""
    out = []
    if content.startswith("﻿") or "\r" in content:
        out.append("含 BOM 或 CRLF")
    if rel.endswith((".txt", ".toml")):
        return out
    m = re.match(r"\A---\n(.*?)\n---\n", content, re.S)
    if not m:
        return out + ["frontmatter 缺失或未闭合"]
    meta = {}
    for line in m.group(1).split("\n"):
        key, sep, val = line.partition(":")
        if sep:
            meta[key.strip()] = val.strip()
    if rel.endswith("SKILL.md"):
        name = meta.get("name", "")
        if name != os.path.basename(os.path.dirname(rel)) or not SKILL_NAME.match(name):
            out.append(f"技能名 {name!r} 与目录不符或不合法")
        if not meta.get("description") or len(json.loads(meta["description"])) > 1024:
            out.append("技能描述为空或超过 1024 字符")
    elif re.fullmatch(REFERENCE, rel):
        if meta.get("name") != Path(rel).stem or not meta.get("description"):
            out.append("参考分册名或说明与路径不匹配")
    elif rel.endswith(".mdc"):
        if not (meta.get("description") or meta.get("globs")):
            out.append("缺少 description 或 globs")
        if meta.get("alwaysApply") not in ("true", "false"):
            out.append("alwaysApply 缺失或非法")
    elif "description" not in meta and "paths:" not in m.group(1):
        out.append("规则缺少 description 或 paths")
    return out


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


def legacy_owned(root):
    """旧脚本生成的 rs- 文件 带有生成标记才算自己的"""
    found = set()
    for sub in ("rules", "skills"):
        base = os.path.join(root, sub)
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            if not name.startswith(PREFIX):
                continue
            rel = f"{sub}/{name}" if os.path.isfile(os.path.join(base, name)) else f"{sub}/{name}/SKILL.md"
            if not OWNED.fullmatch(rel):
                continue
            head = (files.read(files.child(root, rel)) or b"")[:800].decode("utf-8", "ignore")
            if LEGACY_MARK in head or "rulehub:generated" in head:
                found.add(rel)
    return found


def manifest_items(raw):
    records = json.loads(raw) if raw is not None else {}
    if not isinstance(records, dict) or not all(
            (key == BLOCK_KEY or OWNED.fullmatch(key)) and isinstance(digest, str)
            and re.fullmatch("[0-9a-f]{64}", digest) for key, digest in records.items()):
        raise GuardError("受管清单格式或路径异常，已保留现场")
    return records


def prepare(root, rendered, force=False, block=None):
    """预检同一客户端的受管文件和入口，保留用户的手动修改。"""
    if os.path.islink(root) and not os.path.exists(root):
        raise GuardError("目标目录链接不可用")
    problems = [f"{rel}: {p}" for rel, c in rendered.items() for p in validate(rel, c)]
    if problems:
        raise GuardError("生成物结构校验失败\n  " + "\n  ".join(problems))
    mpath = files.child(root, MANIFEST)
    before = {mpath: files.read(mpath)}
    old = manifest_items(before[mpath])
    previous_block = old.pop(BLOCK_KEY, None)
    if old and len(rendered) < len(old) * 0.5 and not force:
        raise GuardError(f"生成文件数 {len(rendered)} 不到上次 {len(old)} 的一半 疑似规则源异常 加 --force 才继续")
    report = {"written": [], "removed": [], "unchanged": 0, "agents": False}
    updates = {}
    for rel in sorted(rendered.keys() | old.keys() | legacy_owned(root)):
        path = files.child(root, rel)
        before[path] = raw = files.read(path)
        new = rendered[rel].encode() if rel in rendered else None
        if new == raw:
            report["unchanged"] += int(new is not None)
            continue
        if raw is not None:
            if rel in old:
                if hashlib.sha256(raw).hexdigest() != old[rel] and not force:
                    raise GuardError(f"{rel} 已手动修改，先合并到规则源")
            elif not (new is None and re.fullmatch(
                    r"---\ndescription: [^\n]+\n---\n<!-- 自动生成自 [^\n]+ -->\s*", raw.decode())):
                raise GuardError(f"{rel} 无已核验的历史记录，保留原文件")
        updates[path] = new
        report["removed" if new is None else "written"].append(rel)
    if block:
        path = files.child(root, "AGENTS.md")
        before[path] = files.read(path)
        current = (before[path] or b"").decode()
        updates[path] = agents_text(current, block, force, previous_block).encode()
        if (Path(root)/"AGENTS.override.md").is_file():
            profile_size(updates[path].decode(), rendered)
        report["agents"] = updates[path] != before[path]
    units = {rel: sha(c) for rel, c in rendered.items()}
    if block:
        units[BLOCK_KEY] = sha(BLOCK.format(block))
    updates[mpath] = (json.dumps(units, ensure_ascii=False, indent=1) + "\n").encode()
    return report, before, updates


def publish(plan, dry=False):
    report, before, updates = plan
    if not dry:
        files.commit(before, updates)
        for path, raw in updates.items():
            if raw is None and path.parent.name.startswith(PREFIX):
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
    return report


def apply(root, files, dry=False, force=False):
    return publish(prepare(root, files, force), dry)


def drift(root, rendered):
    """同时检查派生内容和清单，防止遗漏已删除的分册。"""
    out = []
    try:
        raw = files.read(files.child(root, MANIFEST))
        records = manifest_items(raw)
        if raw is None:
            out.append("缺失受管清单，请核对后同步")
        records.pop(BLOCK_KEY, None)
        for rel in sorted((records.keys() | legacy_owned(root)) - rendered.keys()):
            out.append(f"{rel}: 过期或未登记的生成物")
        for rel, content in rendered.items():
            cur = files.read(files.child(root, rel))
            if cur is None:
                out.append(f"{rel}: 缺失")
            elif cur != content.encode():
                out.append(f"{rel}: 与规则源不一致")
            elif raw is not None and records.get(rel) != sha(content):
                out.append(f"{rel}: 受管清单与实际文件不一致")
    except (GuardError, files.Conflict, ValueError, OSError) as error:
        out.append(f"无法核对目标文件或受管清单 {error}")
    return out


def agents_text(cur, block, force=False, previous=None):
    path = "AGENTS.md"
    if cur.count(BEGIN) != cur.count(END) or cur.count(BEGIN) > 1 or (BEGIN in cur and cur.index(BEGIN) >= cur.index(END)):
        raise GuardError(f"{path} 的 rulehub 区块标记不成对或重复")
    new_block = BLOCK.format(block)
    if BEGIN in block or END in block:
        raise GuardError("规则正文不能嵌入入口边界标记")
    if BEGIN in cur:
        left, right = cur.index(BEGIN), cur.index(END) + len(END)
        actual = cur[left:right]
        if actual != new_block and sha(actual) != previous and not force:
            raise GuardError("AGENTS.md 受管区已手改或缺少历史摘要，保留原文，请先合并")
        new = cur[:left] + new_block + cur[right:]
    else:
        new = (cur.rstrip("\n") + "\n\n" if cur.strip() else "") + new_block + "\n"
    size = len(new.encode("utf-8"))
    if size > AGENTS_LIMIT and not force:
        raise GuardError(f"{path} 将达 {size} 字节 超过 Codex 默认上限 {AGENTS_LIMIT} 会被静默截断")
    return new


def agents_drift(path, block):
    root = os.path.dirname(path)
    expected = BLOCK.format(block)
    try:
        cur = files.read(files.child(root, "AGENTS.md")) or b""
        records = manifest_items(files.read(files.child(root, MANIFEST)))
        if cur.count(BEGIN.encode()) != 1 or cur.count(END.encode()) != 1 or expected.encode() not in cur:
            return ["AGENTS.md 受管区块缺失或与规则源不一致"]
        if records.get(BLOCK_KEY) != sha(expected):
            return ["AGENTS.md 受管区摘要缺失或过期，请核对后同步"]
        return []
    except (GuardError, files.Conflict, ValueError, OSError) as error:
        return [f"无法核对入口 {error}"]
