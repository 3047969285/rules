#!/usr/bin/env python3
"""写入前按工程检查全部目标。仅登记同一次调用成功落盘的差异。"""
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

API = re.compile(r"@(?:[\w$]+\.)*(RequestMapping|GetMapping|PutMapping|PostMapping|DeleteMapping|PatchMapping|Transactional)\b", re.M)
SQL = re.compile(r"\b(select|update|insert|delete|where|join|having|limit|from|order by|group by|and|or)\b|<(if|foreach|choose|set|trim)\b", re.I)


def high_risk(path, inp):
    if is_test_file(path):
        return False
    old = [inp.get("old_string", "")] + [e.get("old_string", "") for e in inp.get("edits", [])]
    text = "\n".join([new_text(inp), *old])
    if path.endswith(".java"):
        return bool(API.search(java_source.mask(text)))
    if not path.endswith(".xml") or not (is_source(path, text) or is_source(path)):
        return False
    delta = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    # Mapper 局部补丁可能只改一列或一个谓词。空行和纯注释仍按原级别处理。
    return bool(delta and (SQL.search(delta) or re.search(r"[a-zA-Z0-9_$#]", delta)))


def check(inputs, session, *, preview_only=False):
    if not enabled("stage_gate"):
        return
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


def receipt(data, inputs):
    call = data.get("tool_use_id") or data.get("tool_call_id") or data.get("call_id")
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


def track(data, inputs, *, allowed=True):
    """只暂存摘要。回执一次性消费，失败、无差异或切换任务均不登记。"""
    if not enabled("stage_gate") or not inputs:
        return
    session = data.get("session_id", "")
    pending = receipt(data, inputs)
    now = time.time()
    if data.get("hook_event_name") == "PreToolUse":
        for path in pending.parent.glob("*.json"):
            if re.fullmatch(r"[a-f0-9]{64}\.json", path.name) and path.is_file() and now - path.stat().st_mtime > MAX_AGE:
                path.unlink(missing_ok=True)
        before = {key: digest for _, _, _, key, digest in snapshot(inputs, session)} if allowed else {}
        if before:
            managed.replace(pending, json.dumps(before).encode())
        else:
            pending.unlink(missing_ok=True)
        return
    try:
        stamp = pending.stat().st_mtime
        raw = managed.read(pending)
        pending.unlink()
    except FileNotFoundError:
        return
    if not successful(data) or not 0 <= now - stamp <= MAX_AGE:
        return
    before = json.loads(raw)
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


if __name__ == "__main__":
    data = json.load(sys.stdin)
    inputs = changes(data)
    if data.get("hook_event_name") == "PreToolUse":
        result = check(inputs, data.get("session_id", ""))
        if result:
            emit_decisions([result])
        track(data, inputs, allowed=not result)
    else:
        track(data, inputs)
