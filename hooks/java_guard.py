#!/usr/bin/env python3
"""Java 规则体系守卫 PreToolUse 写入前拦截违规内容与测试 yml 文件 PostToolUse 写入后做整文件扫描"""
import json
import os
import re
import sys

from _cfg import changes, emit_decisions, enabled, has_stage_files, in_scope, log_violation, new_text, trial
# 命令行补丁和普通命令在客户端可能都叫 Bash。无写入时不加载 Java 和任务模块。
if __name__ == "__main__":
    data = json.load(sys.stdin)
    inputs = changes(data)
    if not inputs or (data.get("hook_event_name") == "PostToolUse" and not has_stage_files(inputs)):
        sys.exit(0)

from rulehub import java_source, mapper
from rulehub.config import event_settings
from bisect import bisect_right
from pathlib import Path
from rulehub.task import tests_allowed
from rulehub.verification import is_source, is_test_file, project_root

JAVA_RULES = [
    (re.compile(r"^[ \t]{8,}.*Pattern\s*\.\s*compile\s*\(", re.M), "方法体内禁止 Pattern.compile，改类级 static final"),
    (re.compile(r"@(?:[\w$]+\.)*(?:Select|Insert|Update|Delete)\b"), "Mapper 禁止注解 SQL，写进 XML"),
    (re.compile(r"\bthrow\s+new\s+(?:java\.lang\.)?(?:RuntimeException|Exception|Throwable)\s*\("), "禁止直接抛 RuntimeException/Exception，用业务异常"),
    (re.compile(r"\bnew\s+(?:java\.lang\.)?Thread\s*\(|\bExecutors\s*\."), "禁止 new Thread / Executors，用 ThreadPoolExecutor"),
    (re.compile(r"log\.\w+\(\s*\"[^\"]*\"\s*\+"), "日志禁止字符串拼接，用 {} 占位符"),
    (re.compile(r"catch\s*\([^)]*\)\s*\{\s*\}"), "禁止空 catch"),
]
RULE_OF = [("Pattern.compile", "java-05-code-style"), ("Thread", "java-05-code-style"), ("空 catch", "java-05-code-style"),
           ("注解 SQL", "java-03-mapper-xml"), ("SELECT", "java-03-mapper-xml"), ("${}", "java-03-mapper-xml"),
           ("WHERE 1=1", "java-03-mapper-xml"), ("RuntimeException", "java-06-error-log-security"),
           ("日志禁止", "java-06-error-log-security"), ("内部类", "java-01-arch"), ("JavaDoc", "java-07-javadoc")]


def rule_of(msg):
    text = msg.split(": ", 1)[-1]
    return next((r for k, r in RULE_OF if k in text), "java-05-code-style")


def log_issues(hook, issues):
    for msg in issues[:10]:
        log_violation(hook, rule_of(msg), msg.split(": ", 1)[-1])


def is_mapper_xml(path, text):
    return path.endswith(".xml") and (is_source(path, text) or is_source(path))


def content_issues(text):
    clean = java_source.mask(text, preserve_quotes=True)
    newlines = [i for i, c in enumerate(text) if c == "\n"]
    found = {(bisect_right(newlines, match.start())+1, message)
             for pattern, message in JAVA_RULES for match in pattern.finditer(clean)}
    return [f"{line}: {msg}" for line, msg in sorted(found)]


def scan_java(text, parsed):
    """由同一语法树定位接口、构造器、方法和内部类型，缩进不参与判定。"""
    out = content_issues(text)
    if not parsed:
        return out
    newlines = [i for i, char in enumerate(text) if char == "\n"]
    docs = {m.end(): m[0] for m in java_source.LITERALS.finditer(text) if m[0].startswith("/**")}
    for kind, start, _, meta in parsed[0]:
        line = bisect_right(newlines, start) + 1
        if kind == "type" and meta == ["nested"]:
            out.append(f"{line}: 禁止内部类/枚举/接口/record，须独立顶层文件")
        if kind not in ("method", "declaration"):
            continue
        pos = start
        while pos and text[pos-1].isspace():
            pos -= 1
        doc = docs.get(pos, "")
        first = next((s.strip(" \t*") for s in doc[3:-2].splitlines() if s.strip(" \t*")), "")
        if not first or first.startswith("@"):
            out.append(f"{line}: 方法缺 JavaDoc")
        elif not re.fullmatch(r"[\u3400-\u9fff]+", first):
            out.append(f"{line}: JavaDoc 首行须纯中文无标点")
    return sorted(out, key=lambda x: int(x.split(":")[0]))


def pre(path, tool_input, session_id=""):
    base = os.path.basename(path)
    text = new_text(tool_input)
    violations = []
    if path.endswith(".java"):
        violations = content_issues(text)
    elif is_mapper_xml(path, text):
        violations = mapper.issues(text)
    if violations:
        log_issues("java_guard", violations)
        enforced = [v for v in violations if not trial(rule_of(v))]
        if enforced:
            return ("deny", "写入前检查未通过（行号相对本次写入的内容）:\n" + "\n".join(enforced[:10]) + "\n请按规则改正后重新写入")
    reasons = []
    if is_test_file(path) and not tests_allowed(path, session_id):
        log_violation("java_guard", "java-11-artifact-boundary", "写测试文件前询问")
        if not trial("java-11-artifact-boundary"):
            reasons.append("测试文件：请核对 java-12 阶段与必要测试授权")
    if re.search(r"\.ya?ml$", base) and not os.path.exists(path) and project_root(path):
        log_violation("java_guard", "java-10-config-boundary", "新建 yml 前询问")
        if not trial("java-10-config-boundary"):
            reasons.append("新建 yml：规则 java-10 默认禁止新增 yml 文件")
    if reasons:
        return ("ask", "；".join(reasons))


def post(paths, receipt=None):
    texts = {Path(path): Path(path).read_text(encoding="utf-8", errors="replace") for path in paths}
    java = {p: t for p, t in texts.items() if p.suffix == ".java"}
    try:
        errors = []
        parsed = java_source.parse(java, errors=errors, receipt=receipt)
        yield from errors
    except ValueError as error:
        # 一个未写完的文件不能让其它文件的写后检查静默消失。
        parsed = {}
        yield "Java 方法边界未完整核验，请在交付前重新运行 quality。" + str(error)
    for path, text in texts.items():
        if path.suffix == ".java":
            issues = scan_java(text, parsed.get(path))
            if path in parsed:
                from rulehub.quality import java_functions
                methods = java_functions(text, False, parsed=parsed[path])
                issues[:0] = [msg for fn in methods if (msg := fn.length_issue())]
        else:
            issues = mapper.issues(text) if is_mapper_xml(str(path), text) else []
        if issues:
            log_issues("java_guard_post", issues)
            issues = [i for i in issues if not trial(rule_of(i))]
        if issues:
            yield f"Java 规则体系扫描 {path.name} 发现疑似违规（启发式 请核对后修复）:\n" + "\n".join(issues[:20])


def main(data, inputs, *, combined=False):
    before = data.get("hook_event_name") == "PreToolUse"
    session = data.get("session_id", "")
    results, paths = [], []
    if enabled("java_guard"):
        for inp in inputs:
            path = inp.get("file_path", "")
            if not path or not in_scope(path):
                continue
            if before:
                if result := pre(path, inp, session):
                    results.append(result)
            elif path.endswith((".java", ".xml")) and os.path.isfile(path):
                paths.append(path)
    if not before:
        import stage_gate
        stage_gate.handle(data, inputs)
        if not paths:
            return
        from rulehub.parse_receipt import Receipt
        with Receipt(session, publish=True) as receipt:
            notes = list(post(paths, receipt))
        if notes:
            out = {"hookEventName": "PostToolUse", "additionalContext": "\n".join(notes[:10])}
            print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))
        return
    if combined:
        import secret_guard
        import stage_gate
        if result := secret_guard.check(inputs):
            results.insert(0, result)
        # 已有拦截或询问时仍核对风险，不预占写入目标。
        if result := stage_gate.handle(data, inputs, allowed=not results):
            results.insert(0, result)
    emit_decisions(results)


if __name__ == "__main__":
    with event_settings():
        main(data, inputs, combined="--all" in sys.argv[1:])
