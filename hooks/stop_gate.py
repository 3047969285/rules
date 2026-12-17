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


class Turn:
    """同一轮按调用顺序保存操作。编译和测试共用工具结果与异步状态。"""

    def __init__(self, cwd):
        self.cwd = cwd
        self.prompt = self.final = ""
        self.uses, self.results, self.status = [], {}, {}
        self.returned = set()
        self.sessions, self.polls, self.seen = {}, {}, set()

    def finish(self, uid, block):
        uid = self.polls.get(uid, uid)
        claude = block.get("type") == "tool_result"
        output = text_of(block.get("content")) if claude else str(block.get("output", ""))
        running = running_session(output) if not claude else None
        if running:
            self.sessions[running] = uid
        else:
            success = outcome(block)
            if self.status.get(uid) is not False and (success is not None or uid not in self.status):
                self.status[uid] = success
        # Claude 未设置 is_error 的工具结果仍可作为测试输出，编译单独要求明确状态。
        if claude and self.status.get(uid) is None:
            self.returned.add(uid)
        chunk = str(obj(output).get("output", output))
        self.results[uid] = (self.results.get(uid, "") + "\n" + chunk).strip()

    def record(self, block, entry):
        kind, name = block.get("type"), block.get("name")
        uid = block.get("call_id") or block.get("id") or block.get("tool_use_id")
        if uid is not None and not isinstance(uid, (str, int)):
            return
        uid = uid or object()
        if kind in ("tool_result", "function_call_output", "custom_tool_call_output"):
            self.finish(uid, block)
            return
        if kind in ("patch_apply_end", "exec_command_end"):
            self.finish(uid, block)
            inp = block
            name = "apply_patch" if kind == "patch_apply_end" else "exec_command"
        elif kind in ("tool_use", "function_call", "custom_tool_call"):
            inp = obj(block.get("arguments", block.get("input")))
        else:
            return
        if uid in self.seen:
            return
        self.seen.add(uid)
        directory = inp.get("workdir") or inp.get("cwd") or entry.get("cwd") or self.cwd
        if directory is not None and (not isinstance(directory, str) or "\x00" in directory):
            return
        base = os.path.join(self.cwd or "", directory) if directory else self.cwd
        if name == "write_stdin" and str(inp.get("session_id")) in self.sessions:
            self.polls[uid] = self.sessions[str(inp["session_id"])]
            return
        if name == "apply_patch":
            patch = {"tool_name": name, "tool_input": block.get("input") or inp, "cwd": base}
            paths = obj(inp.get("changes")) if kind == "patch_apply_end" else [e["file_path"] for e in changes(patch)]
            for path in paths:
                self.uses.append(dict(name="Edit", id=uid, patch=True, input={"file_path":os.path.join(base or "", path)}))
            return
        if name in ("Bash", "exec_command", "shell", "shell_command"):
            name = "Bash"
            inp = {"command": inp.get("command", inp.get("cmd", "")), "workdir": base}
        elif name in ("Edit", "Write", "MultiEdit", "NotebookEdit") and isinstance(inp.get("file_path"), str):
            inp = {"file_path": os.path.join(base or "", inp["file_path"])}
        self.uses.append(dict(name=name, id=uid, input=inp))

    def pending(self):
        required = {}
        for use in self.uses:
            params = use["input"]
            ok = self.status.get(use["id"])
            if use["name"] == "Bash":
                root = build_project(params.get("command"), params.get("workdir") or os.getcwd(),
                                     self.results.get(use["id"], ""))
                if root in required:
                    required[root] = ok is not True
            elif use["name"] in ("Edit", "Write", "MultiEdit") and ok is not False:
                path = params.get("file_path")
                if use.get("patch") and ok is not True:
                    continue
                if isinstance(path, str) and "\x00" not in path and is_source(path) and in_scope(path):
                    root = project_root(path)
                    if root:
                        required[root] = True
        return any(required.values())


def read_turn(path, cwd):
    """读取一次记录。系统提示和工具结果均不能重置用户轮次。"""
    current = Turn(cwd)
    with open(path, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            entry = obj(line)
            kind, item = entry.get("type"), obj(entry.get("payload"))
            event = item.get("type")
            if kind in ("session_meta","turn_context") and isinstance(item.get("cwd"),str):
                current.cwd = item["cwd"]
            if event in ("task_started","user_message") or is_real_user(entry):
                current = Turn(current.cwd)
                current.prompt = text_of(obj(entry.get("message")).get("content")) or str(item.get("message", ""))
            if event == "message":
                text = "\n".join(str(b.get("text","")) for b in item.get("content") or [] if isinstance(b,dict))
                if item.get("role") == "user" and not text.startswith(SYNTHETIC):
                    current = Turn(current.cwd)
                    current.prompt = text
                elif item.get("role") == "assistant" and item.get("phase") != "commentary":
                    current.final = text
            content = obj(entry.get("message")).get("content")
            if kind == "assistant":
                current.final = text_of(content).strip() or current.final
            blocks = [item] if kind in ("event_msg","response_item") else content
            for block in blocks if isinstance(blocks,list) else []:
                if isinstance(block,dict):
                    current.record(block,entry)
    return current

def compile_problem(turn):
    if not enabled("stop_gate") or not turn.pending():
        return ""
    log_violation("stop_gate", "java-09-checklist", "Java 或 Mapper XML 修改后缺少成功构建结果")
    if trial("java-09-checklist"):
        return ""
    return ("本轮修改了 Java 或 Mapper XML，缺少同一工程最后一次修改后的成功构建结果。"
            "请核对相应模块的编译和退出码，失败时修复或如实说明阻塞。")


if __name__ == "__main__":
    data = obj(sys.stdin.read())
    if not data.get("stop_hook_active") and isinstance(data.get("transcript_path"), str):
        try:
            reason = compile_problem(read_turn(data["transcript_path"], data.get("cwd")))
        except (OSError, ValueError):
            reason = ""
        if reason:
            print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
