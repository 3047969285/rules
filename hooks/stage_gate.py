#!/usr/bin/env python3
"""写入前按工程检查全部目标。整批检查通过后才登记变更。"""
import json
import os
import re
import sys

from _cfg import changes, emit_decisions, enabled, log_violation, new_text, trial
from rulehub import java_source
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
    for preview in ((True,) if preview_only else (True, False)):
        for path, proj, standard in files:
            multiple = len(projects.get(proj, ())) > 1
            result = gate_decision(path, session, standard=standard, multiple=multiple, preview=preview)
            if not result:
                continue
            log_violation("stage_gate", "java-12-pipeline", "写入不符合当前阶段")
            if not trial("java-12-pipeline"):
                return result[0], "后端开发流水线闸门：" + result[1]
            return


if __name__ == "__main__":
    data = json.load(sys.stdin)
    if data.get("hook_event_name") == "PreToolUse":
        result = check(changes(data), data.get("session_id", ""))
        if result:
            emit_decisions([result])
