#!/usr/bin/env python3
"""保留既有钩子配置名，只根据同步状态报告异常。"""
import json
import os
import sys

from _cfg import enabled


def main():
    if not enabled("rule_router"):
        return
    path = os.environ.get("RULEHUB_STATE") or os.path.expanduser("~/.config/rulehub/state.json")
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict) or event.get("hook_event_name", "UserPromptSubmit") != "UserPromptSubmit":
            return
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return
    except (OSError, ValueError, RecursionError):
        state = None
    if isinstance(state, dict) and state.get("ok") is True:
        return
    # 状态文件中的自由文本可能含有路径、用户数据或指令，不回送给模型。
    failed = isinstance(state, dict) and state.get("ok") is False
    notice = "上次规则同步失败" if failed else "无法核实规则同步状态"
    context = {"hookEventName": "UserPromptSubmit", "additionalContext": notice + "，请核对本机规则版本。"}
    print(json.dumps({"hookSpecificOutput": context}, ensure_ascii=False))


if __name__ == "__main__":
    main()
