"""规则源解析与分类"""
import json
import os
import re
from dataclasses import dataclass

FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.S)
GLOB_SPLIT = re.compile(r",(?![^{]*\})")
BRACE = re.compile(r"\{([^}]*)\}")
ALWAYS_BUDGET = 10240


@dataclass
class Rule:
    id: str
    rel: str
    description: str
    when: str
    always: bool
    globs: list
    body: str

    @property
    def kind(self):
        return "always" if self.always else "scoped" if self.globs else "ondemand"


def normalize(text):
    lines = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).rstrip("\n") + "\n"


def expand_glob(glob):
    m = BRACE.search(glob)
    if not m:
        return [glob]
    return [g for alt in m.group(1).split(",") for g in expand_glob(glob[:m.start()] + alt + glob[m.end():])]


def parse(text):
    """返回 (meta, body) 无 frontmatter 时 meta 为 None"""
    m = FRONTMATTER.match(normalize(text))
    if not m:
        return None, text
    meta = {}
    for line in m.group(1).split("\n"):
        key, sep, val = line.partition(":")
        if sep:
            meta[key.strip()] = val.strip().strip("\"'")
    return meta, m.group(2).lstrip("\n")


def _raise(err):
    raise err


def manifest_path(src):
    nested = os.path.join("00-总纲与清单", "rule-manifest.json")
    flat = "rule-manifest.json"
    if os.path.isfile(os.path.join(src, flat)):
        if os.path.isfile(os.path.join(src, nested)):
            raise ValueError("规则源存在两份清单，请先核对")
        return flat
    return nested


def load_rules(src):
    """读取规则源 返回 (rules, issues) issues 为 (级别, 文件, 说明)"""
    rules, issues, seen = [], [], {}
    for root, _, files in sorted(os.walk(src, onerror=_raise)):
        for fn in sorted(files):
            if not fn.endswith(".mdc"):
                continue
            rel = os.path.relpath(os.path.join(root, fn), src)
            rid = fn[:-4]
            with open(os.path.join(root, fn), encoding="utf-8", newline="") as f:
                raw = f.read()
            if raw.startswith("﻿"):
                issues.append(("warn", rel, "含 BOM"))
            if "\r" in raw:
                issues.append(("warn", rel, "含 CRLF 换行"))
            meta, body = parse(raw)
            if meta is None:
                issues.append(("error", rel, "缺少 frontmatter"))
                continue
            if rid in seen:
                issues.append(("error", rel, f"id 与 {seen[rid]} 重复"))
                continue
            seen[rid] = rel
            flag = meta.get("alwaysApply", "false").lower()
            if flag not in ("true", "false"):
                issues.append(("error", rel, f"alwaysApply 非法值 {flag!r}"))
                continue
            globs = [p for g in GLOB_SPLIT.split(meta.get("globs", "")) if g.strip() for p in expand_glob(g.strip())]
            if flag == "true" and globs:
                issues.append(("warn", rel, "alwaysApply 为 true 时 globs 不生效"))
            if not meta.get("description"):
                issues.append(("error", rel, "缺少 description"))
                continue
            if not body.strip():
                issues.append(("error", rel, "正文为空"))
                continue
            rules.append(Rule(rid, rel, meta["description"], meta.get("when", ""), flag == "true", globs, body))
    issues += manifest_issues(src, rules, seen)
    from .targets import sid
    unique = set()
    for rule in rules:
        if sid(rule) in unique or sid(rule) == "rs-":
            issues.append(("error", rule.rel, "生成的技能名称重复或为空"))
        unique.add(sid(rule))
    issues += dangling_refs(rules)
    return rules, issues


def manifest_issues(src, rules, seen):
    issues = []
    manifest = manifest_path(src)
    if os.path.isfile(os.path.join(src, manifest)):
        try:
            with open(os.path.join(src, manifest), encoding="utf-8") as file:
                data = json.load(file)
                if not isinstance(data, dict):
                    raise ValueError("清单必须是对象")
                names = data["alwaysApply"]
            java = data.get("java", {})
            if not isinstance(java, dict):
                raise ValueError("Java 分册清单必须是对象")
            if "byIntent" in java or "delivery" in java:
                expected = sorted(k + ".mdc" for k in seen if re.match(r"^java-(?:0[1-9]|1[0-2])-", k))
                items = java["required"] + java["delivery"] + java["byIntent"]
                if (java["required"] != ["java-12-pipeline.mdc"] or java["delivery"] != ["java-09-checklist.mdc"]
                        or sorted(items) != expected):
                    difference = sorted(set(items) ^ set(expected))
                    detail = "，请核对 " + "、".join(difference) if difference else "，请核对重复项和分组"
                    issues.append(("error", manifest, "Java 分册与 V4 路由清单不一致" + detail))
            custom = data.get("extensions", [])
            if not isinstance(custom, list) or not all(isinstance(n, str) and n in seen for n in custom) or len(custom) != len(set(custom)):
                issues.append(("error", manifest, "扩展规则清单含缺失或重复分册"))
            actual = sorted(r.id + ".mdc" for r in rules if r.always)
            if not isinstance(names, list) or sorted(names) != actual:
                issues.append(("error", manifest, "alwaysApply 清单与规则源不一致，请核对常驻规则"))
        except (KeyError, ValueError, TypeError):
            issues.append(("error", manifest, "无法读取 alwaysApply 清单"))
    return issues


def dangling_refs(rules):
    ids = {r.id for r in rules}
    out = []
    for r in rules:
        refs = set(re.findall(r"([A-Za-z0-9][\w-]*)\.mdc", r.body)) | set(re.findall(r"`(java-\d\d[\w-]*)`", r.body))
        for ref in sorted(x for x in refs - ids if not any(i.startswith(x + "-") for i in ids)):
            out.append(("warn", r.rel, f"引用了不存在的规则 {ref}"))
    return out


def always_bytes(rules):
    return sum(len(r.body.encode("utf-8")) for r in rules if r.always)


def duplicate_lines(rules, min_len=24):
    """按完整条款查重。列表序号不参与比较，保留正文里的数字和否定词。"""
    seen = {}
    for r in rules:
        fence, found = "", set()
        for raw in r.body.splitlines():
            line = raw.strip()
            if fence:
                if line.startswith(fence) and not line.strip(fence[0]):
                    fence = ""
                continue
            if start := re.match(r"`{3,}|~{3,}", line):
                fence = start[0]
                continue
            line = re.sub(r"^(?:[-+*]|\d+[.)])\s+", "", line)
            if len(line) >= min_len and line not in found and not line.startswith(("#", "|", "`", "[")):
                found.add(line)
                seen.setdefault(line, []).append(r.id)
    return {l: ids for l, ids in seen.items() if len(ids) > 1}


def fix_source(src):
    """原地规范化格式 返回改动文件数"""
    changed = 0
    for root, _, files in os.walk(src):
        for fn in files:
            if fn.endswith(".mdc"):
                path = os.path.join(root, fn)
                with open(path, encoding="utf-8", newline="") as f:
                    raw = f.read()
                norm = normalize(raw)
                if norm != raw:
                    with open(path, "w", encoding="utf-8", newline="\n") as f:
                        f.write(norm)
                    changed += 1
    return changed
