#!/usr/bin/env python3
"""密钥守卫 PreToolUse 写入前扫描凭证 格式确定的令牌与私钥直接拒绝 疑似口令与带密码的连接串询问"""
import json
import sys

from _cfg import changes, emit_decisions, enabled, log_violation, new_text, trial
from _secrets import ALLOW, scan


def kinds(hits):
    return "; ".join(h.split(": ", 1)[1].split(" (")[0] for h in hits[:3])


def check(inputs):
    if not enabled("secret_guard"):
        return
    hard, soft = [], []
    for tool_input in inputs:
        found, possible = scan(new_text(tool_input))
        hard.extend(found)
        soft.extend(possible)
    tip = f"\n规则 security-confidentiality：凭证不得明文写入文件。改用环境变量或配置占位；确属示例可在该行加注释 {ALLOW}"
    if hard:
        log_violation("secret_guard", "security-confidentiality", "deny " + kinds(hard))
        if not trial("security-confidentiality"):
            return ("deny", "检测到凭证，已拒绝写入（行号相对本次写入的内容）:\n" + "\n".join(hard[:10]) + tip)
    elif soft:
        log_violation("secret_guard", "security-confidentiality", "ask " + kinds(soft))
        if not trial("security-confidentiality"):
            return ("ask", "疑似凭证，请确认（行号相对本次写入的内容）:\n" + "\n".join(soft[:10]) + tip)


if __name__ == "__main__":
    data = json.load(sys.stdin)
    if data.get("hook_event_name") == "PreToolUse" and (result := check(changes(data))):
        emit_decisions([result])
