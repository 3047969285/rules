#!/usr/bin/env python3
"""写入前按工程检查全部目标。仅登记同一次调用成功落盘的差异。"""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

from _cfg import changes, emit_decisions, enabled, log_violation, new_text, trial
from rulehub import files as managed, java_source, task
from stop_gate import failed, obj, tool_result
from rulehub.task import gate_decision, is_source, is_test_file, project_root

DELIMITER = re.compile(r"[();{]")
API = re.compile(r"@(?:[\w$]+\.)*(RequestMapping|GetMapping|PutMapping|PostMapping|DeleteMapping|PatchMapping|Transactional)\b", re.M)
SQL = re.compile(r"\b(select|update|insert|delete|where|join|having|limit|from|order by|group by|and|or)\b|<(if|foreach|choose|set|trim)\b", re.I)


def revisions(path, inp):
    """完整写入和删除以磁盘原文为准，能定位的局部编辑还原上下文。"""
    removed = [inp.get("old_string", ""), *(e.get("old_string", "") for e in inp.get("edits", []))]
    delta = ("\n".join(removed).strip("\n"), new_text(inp))
    if not os.path.isfile(path):
        return delta
    original = Path(path).read_text(encoding="utf-8", errors="replace")
    if inp.get("deleted"):
        return original, ""
    if "content" in inp:
        return original, delta[1]
    updated = original
    for change in inp.get("edits", [inp]):
        old = change.get("old_string", "")
        if not old or old not in updated or (not change.get("replace_all") and updated.count(old) != 1):
            return delta
        updated = updated.replace(old, change.get("new_string", ""))
    return original, updated


def contracts(text):
    """比较带映射或事务注解的声明，字符串值参与比较，注释和字符串内的伪注解不参与。"""
    masked = java_source.mask(text)
    for match in API.finditer(masked):
        depth, end = 0, len(text)
        for token in DELIMITER.finditer(masked, match.end()):
            if token[0] in ";{" and not depth:
                end = token.start()
                break
            depth += 1 if token[0] == "(" else -1 if token[0] == ")" else 0
        declaration = text[match.start():end]
        tokens, start = [], 0
        for literal in java_source.LITERALS.finditer(declaration):
            tokens.extend(re.findall(r"\w+|\S", declaration[start:literal.start()]))
            if not literal[0].startswith("/"):
                tokens.append(literal[0])
            start = literal.end()
        tokens.extend(re.findall(r"\w+|\S", declaration[start:]))
        yield tuple(tokens)


def high_risk(path, inp):
    if not path.endswith((".java", ".xml")) or is_test_file(path):
        return False
    before, after = revisions(path, inp)
    if before == after:
        return False
    if path.endswith(".java"):
        return sorted(contracts(before)) != sorted(contracts(after))
    if not (is_source(path, before) or is_source(path, after)):
        return False
    old, new = [re.sub(r"<!--.*?-->", "", text, flags=re.S).strip() for text in (before, after)]
    return old != new and bool(SQL.search(old + "\n" + new) or re.search(r"[a-zA-Z0-9_$#]", old + new))


def check(inputs, session):
    files, projects = [], {}
    for inp in inputs:
        path = inp.get("file_path")
        if not path:
            continue
        proj = project_root(path) if is_source(path) or is_source(path, new_text(inp)) else None
        if proj:
            projects.setdefault(proj, set()).add(os.path.realpath(path))
        files.append((path, proj, high_risk(path, inp)))
    for path, proj, standard in files:
        multiple = len(projects.get(proj, ())) > 1
        result = gate_decision(path, session, standard=standard, multiple=multiple)
        if result:
            log_violation("stage_gate", "java-12-pipeline", "写入不符合当前阶段")
            if not trial("java-12-pipeline"):
                return result[0], "后端开发流水线闸门：" + result[1]
            return


def receipt(data, inputs, call):
    identity = [data.get("session_id"), call, data.get("tool_name"), inputs]
    key = task.sha(json.dumps(identity, sort_keys=True))
    return managed.child(task.cache_dir(), "pending/" + key + ".json")


def snapshot(inputs, session):
    for item in inputs:
        if not item.get("file_path"):
            continue
        path = os.path.realpath(item["file_path"])
        target = task.write_context(path, session, new_text(item) or item.get("old_string", ""))
        if not target:
            continue
        raw = managed.read(Path(path))
        digest = hashlib.sha256(raw).hexdigest() if raw is not None else None
        yield item, path, target, task.sha(str(target) + "\0" + path), digest


def successful(data):
    if data.get("hook_event_name") != "PostToolUse" or failed(data) or data.get("exit_code", 0) != 0:
        return False
    response = data.get("tool_response", data.get("tool_result"))
    result = obj(response) or {"output": response}
    if response is False or result.get("error") or result.get("status") in ("error", "running"):
        return False
    ok, running, _ = tool_result(result)
    return not running and ok is not False


MAX_AGE = 3600
RESERVATION = 90


@contextmanager
def serialized(directory):
    """只锁定检查和登记，执行工具时不持锁。各插件副本共用缓存。"""
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import msvcrt
        with managed.child(directory, "gate.lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            yield
    else:
        import fcntl
        fd = os.open(directory, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def reserve(pending, rows, identified):
    """有调用标识时临时协调并发，预检不改已完成记录。"""
    claims = set()
    before = {}
    for _, path, target, key, digest in rows:
        before[key] = digest
        claims.add(task.sha("file:" + path))
        if target.name != "state.json":
            claims.add(task.sha("scope:" + str(target)))
    now = time.time()
    for other in pending.parent.glob("*.json"):
        if not re.fullmatch(r"[a-f0-9]{64}\.json", other.name) or other == pending:
            continue
        age = now - other.stat().st_mtime
        if age > MAX_AGE:
            other.unlink(missing_ok=True)
        elif claims and age < RESERVATION:
            record = json.loads(managed.read(other))
            if claims.intersection(record.get("claims", ())) and not trial("java-12-pipeline"):
                return "deny", "另有写入尚未返回，请等结果再核对改动范围。预检不算已写入。"
    if before:
        managed.replace(pending, json.dumps({"before": before, "claims": sorted(claims) if identified else []}).encode())


def confirm(pending, data, inputs, session):
    """回执一次性消费，失败、无差异或切换任务均不登记。"""
    if not pending.exists():
        return
    age = time.time() - pending.stat().st_mtime
    raw = managed.read(pending)
    pending.unlink()
    if not successful(data) or not 0 <= age <= MAX_AGE:
        return
    record = json.loads(raw)
    before = record.get("before", record)
    written = {}
    for item, path, target, key, digest in snapshot(inputs, session):
        if key not in before or before[key] == digest or (digest is None) != bool(item.get("deleted")):
            continue
        if data.get("tool_name") == "Write" and isinstance(item.get("content"), str):
            if digest != task.sha(item["content"]):
                continue
        written.setdefault(target, set()).add(path)
    for target, paths in written.items():
        task.record_writes(target, paths)


def handle(data, inputs, *, allowed=True):
    if not enabled("stage_gate") or not inputs:
        return
    if not any(str(item.get("file_path", "")).lower().endswith((".java", ".xml")) for item in inputs):
        return check(inputs, data.get("session_id", "")) if data.get("hook_event_name") == "PreToolUse" else None
    session = data.get("session_id", "")
    call = data.get("tool_use_id") or data.get("tool_call_id") or data.get("call_id")
    pending = receipt(data, inputs, call)
    with serialized(pending.parent):
        if data.get("hook_event_name") != "PreToolUse":
            return confirm(pending, data, inputs, session)
        result = check(inputs, session)
        if result or not allowed:
            pending.unlink(missing_ok=True)
            return result
        return reserve(pending, snapshot(inputs, session), bool(call))


if __name__ == "__main__":
    data = json.load(sys.stdin)
    if decision := handle(data, changes(data)):
        emit_decisions([decision])
