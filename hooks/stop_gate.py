#!/usr/bin/env python3
"""仅核验本轮改过的 Maven/Gradle 工程，构建调用与成功结果必须对应。"""
import json
import os
import re
import sys

from _cfg import changes, enabled, in_scope, log_violation, trial

from rulehub.verification import build_project, is_source, project_root

SYNTHETIC = ("Stop hook feedback", "<system-reminder>", "[Request interrupted")


def text_of(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")


def is_real_user(entry):
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSynthetic"):
        return False
    content = obj(entry.get("message")).get("content")
    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return False
    text = text_of(content)
    return bool(text.strip()) and not text.startswith(SYNTHETIC)


def obj(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def running_session(output):
    """只识别工具头中的异步会话，忽略程序打印的同名标记。"""
    header = str(output)[:512].split("Output:", 1)[0]
    match = re.search(r"^Process running with session ID (\d+)", header, re.M)
    return match[1] if match else None


def outcome(block):
    """优先用工具返回状态。Codex 纯文本只读执行器头部，避免把程序输出当作退出码。"""
    if block.get("is_error") is True or block.get("success") is False or block.get("status") in ("failed", "aborted"):
        return False
    output = block.get("output", block.get("content", ""))
    parsed = obj(output)
    code = block.get("exit_code", parsed.get("exit_code", obj(parsed.get("metadata")).get("exit_code")))
    if code is not None:
        return type(code) is int and code == 0
    if isinstance(output, str):
        if output.startswith("Success. Updated the following files:"):
            return True
        header = output[:512].split("Output:", 1)[0]
        match = re.search(r"^(?:Process exited with code |Exit code:\s*)(-?\d+)\s*$", header, re.M | re.I)
        if match:
            return match[1] == "0"
    if block.get("is_error") is False or block.get("success") is True:
        return True
    return None


class BuildEvidence:
    """隔离不同轮次的构建、写入和异步命令结果。"""

    def __init__(self):
        self.events = {}
        self.results = {}
        self.sessions = {}
        self.polls = {}

    def record(self, block, entry, cwd, uid):
        """将两种客户端的工具调用归一到编译、改动和异步轮询事件。"""
        kind, name = block.get("type"), block.get("name")
        if kind in ("exec_command_end", "patch_apply_end"):
            inp = block
            name = "apply_patch" if kind == "patch_apply_end" else "exec_command"
        elif kind in ("tool_use", "function_call", "custom_tool_call"):
            inp = obj(block.get("arguments", block.get("input")))
        else:
            return
        base = inp.get("workdir") or inp.get("cwd") or entry.get("cwd") or cwd
        if not isinstance(base, str) or "\x00" in base:
            return
        base = os.path.join(cwd, base)
        key = uid or object()
        if kind in ("exec_command_end", "patch_apply_end"):
            self.results[key] = outcome(block)
        if name == "write_stdin" and str(inp.get("session_id")) in self.sessions:
            self.polls[uid] = self.sessions[str(inp["session_id"])]
        elif name in ("Bash", "exec_command", "shell", "shell_command"):
            root = build_project(inp.get("command", inp.get("cmd")), base)
            if root:
                self.events[key] = ("build", {root})
        elif name in ("Edit", "Write", "MultiEdit", "apply_patch"):
            if kind == "patch_apply_end":
                paths = obj(inp.get("changes")).keys()
            elif name == "apply_patch":
                patch = {"tool_name": name, "tool_input": block.get("input") or inp, "cwd": base}
                paths = [entry["file_path"] for entry in changes(patch)]
            else:
                paths = [inp.get("file_path")]
            roots = set()
            for path in paths:
                if isinstance(path, str) and "\x00" not in path and is_source(path):
                    full = os.path.join(base, path)
                    if in_scope(full) and (root := project_root(full)):
                        roots.add(root)
            if roots:
                self.events[key] = ("patch" if name == "apply_patch" else "edit", roots)


def pending(lines, cwd):
    # 保留调用顺序而非结果到达顺序。晚返回的早期构建不能证明后续改动有效。
    turn = BuildEvidence()
    for line in lines:
        entry = obj(line)
        payload = obj(entry.get("payload"))
        event = payload.get("type")
        if entry.get("type") in ("session_meta", "turn_context") and isinstance(payload.get("cwd"), str):
            cwd = payload["cwd"]
        content = obj(entry.get("message")).get("content")
        blocks = content if isinstance(content, list) else []
        if (event in ("task_started", "user_message") or (event == "message" and payload.get("role") == "user")
                or is_real_user(entry)):
            turn = BuildEvidence()
        if entry.get("type") in ("event_msg", "response_item"):
            blocks = [payload]
        for block in blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            uid = block.get("call_id") or block.get("id") or block.get("tool_use_id")
            if uid is not None and not isinstance(uid, (str, int)):
                continue
            if kind in ("tool_result", "function_call_output", "custom_tool_call_output"):
                ref = turn.polls.get(uid, uid)
                if ref not in turn.events:
                    continue
                running = running_session(block.get("output", ""))
                if running:
                    turn.sessions[running] = ref
                elif ref not in turn.results or turn.results[ref] is None:
                    turn.results[ref] = outcome(block)
                continue
            turn.record(block, entry, cwd, uid)
    required = {}
    for uid, (operation, roots) in turn.events.items():
        for root in roots:
            if ((operation == "edit" and turn.results.get(uid) is not False)
                    or (operation == "patch" and turn.results.get(uid) is True)):
                required[root] = True
            elif operation == "build" and root in required:
                required[root] = turn.results.get(uid) is not True
    return any(required.values())


def main():
    if not enabled("stop_gate"):
        return
    data = obj(sys.stdin.read())
    if data.get("stop_hook_active") or not isinstance(data.get("transcript_path"), str):
        return
    try:
        with open(data["transcript_path"], encoding="utf-8", errors="replace") as transcript:
            cwd = data.get("cwd")
            if not pending(transcript, cwd if isinstance(cwd, str) and cwd else os.getcwd()):
                return
    except (OSError, ValueError):
        return
    log_violation("stop_gate", "java-09-checklist", "Java 或 Mapper XML 修改后缺少成功构建结果")
    if not trial("java-09-checklist"):
        reason = ("本轮修改了 Java 或 Mapper XML，缺少同一工程最后一次修改后的成功构建结果。"
                  "请在相应工程单独运行 mvn compile 或 gradle build 并检查退出码，失败时修复或如实说明阻塞。")
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))


if __name__ == "__main__":
    main()
