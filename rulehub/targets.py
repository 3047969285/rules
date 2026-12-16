"""各工具的生成物渲染 校验与写入"""
import hashlib
import json
import os
import re

from . import files

PREFIX = "rs-"
BANNER = "<!-- rulehub:generated 请改规则源 勿手改 -->"
BEGIN, END = "<!-- rulehub:begin -->", "<!-- rulehub:end -->"
MANIFEST = ".rulehub-manifest.json"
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


def render_codex(rules):
    return {f"skills/{sid(r)}/SKILL.md": skill(r, True, 500) for r in rules if r.kind != "always"}


def agents_block(rules):
    parts = ["## 规则体系（rule-hub 生成 请改规则源 勿手改）", ""]
    for r in rules:
        if r.kind == "always":
            parts += [f"### {r.id}", r.body.strip(), ""]
    parts.append("### 按需技能")
    parts += [f"- {sid(r)}：{desc(r, True)}" for r in rules if r.kind != "always"]
    return "\n".join(parts)


def render_cursor(rules):
    files = {}
    for r in rules:
        front = f"globs: {','.join(r.globs)}" if r.kind == "scoped" else f"description: {desc(r, limit=300)}"
        front += f"\nalwaysApply: {'true' if r.always else 'false'}"
        files[f"rules/{sid(r)}.mdc"] = doc(front, r.body)
    return files


def render_paste(rules):
    body = "\n\n".join(f"【{r.id}】\n{r.body.strip()}" for r in rules if r.kind == "always")
    return {"rulehub/user-rules-paste.txt": "# 粘贴到 Cursor Settings → Rules → User Rules\n\n" + body + "\n"}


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
            head = (read(os.path.join(root, rel)) or "")[:800]
            if LEGACY_MARK in head or "rulehub:generated" in head:
                found.add(rel)
    return found


def prepare(root, rendered, force=False, block=None):
    """预检同一客户端的受管文件和入口，保留用户的手动修改。"""
    if os.path.islink(root) and not os.path.exists(root):
        raise GuardError("目标目录链接不可用")
    problems = [f"{rel}: {p}" for rel, c in rendered.items() for p in validate(rel, c)]
    if problems:
        raise GuardError("生成物结构校验失败\n  " + "\n  ".join(problems))
    mpath = files.child(root, MANIFEST)
    before = {mpath: files.read(mpath)}
    old = json.loads(before[mpath] or b"{}")
    if not isinstance(old, dict) or not all(isinstance(k, str) and isinstance(v, str) and
            re.fullmatch("[0-9a-f]{64}", v) for k, v in old.items()):
        raise GuardError("受管清单格式异常，已保留现场")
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
            elif not (new is None and LEGACY_MARK.encode() in raw[:800]):
                raise GuardError(f"{rel} 无已核验的历史记录，保留原文件")
        updates[path] = new
        report["removed" if new is None else "written"].append(rel)
    if block:
        path = files.child(root, "AGENTS.md")
        before[path] = files.read(path)
        current = (before[path] or b"").decode()
        updates[path] = agents_text(current, block, force).encode()
        report["agents"] = updates[path] != before[path]
    units = {rel: sha(c) for rel, c in rendered.items()}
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


def drift(root, files):
    """只比对 不写 返回问题列表"""
    out = []
    for rel, content in files.items():
        cur = read(os.path.join(root, rel))
        if cur is None:
            out.append(f"{rel}: 缺失")
        elif cur != content:
            out.append(f"{rel}: 与规则源不一致")
    return out


def agents_text(cur, block, force=False):
    path = "AGENTS.md"
    if cur.count(BEGIN) != cur.count(END) or cur.count(BEGIN) > 1 or (BEGIN in cur and cur.index(BEGIN) >= cur.index(END)):
        raise GuardError(f"{path} 的 rulehub 区块标记不成对或重复")
    new_block = f"{BEGIN}\n{block}\n{END}"
    if BEGIN in cur:
        new = re.sub(re.escape(BEGIN) + ".*?" + re.escape(END), lambda m: new_block, cur, flags=re.S)
    else:
        new = (cur.rstrip("\n") + "\n\n" if cur.strip() else "") + new_block + "\n"
    size = len(new.encode("utf-8"))
    if size > AGENTS_LIMIT and not force:
        raise GuardError(f"{path} 将达 {size} 字节 超过 Codex 默认上限 {AGENTS_LIMIT} 会被静默截断")
    return new


def agents_drift(path, block):
    cur = read(path) or ""
    expected = f"{BEGIN}\n{block}\n{END}"
    return [] if cur.count(BEGIN) == cur.count(END) == 1 and expected in cur else [f"{path}: 受管区块缺失或与规则源不一致"]
