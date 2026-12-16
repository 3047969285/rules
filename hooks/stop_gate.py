#!/usr/bin/env python3
"""仅核验本轮改过的 Maven/Gradle 工程，构建调用与成功结果必须对应。"""
import json
import os
import re
import shlex
import sys

from _cfg import enabled, in_scope, log_violation, trial

MARKERS = ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
SOURCE = re.compile(r"\.java$|mapper\.xml$|/mappers?/.*\.xml$", re.I)
PATCH = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.M)
BUILD = re.compile(r"(?:mvnw?|gradlew?)(?:\.cmd|\.bat)?$")
GOALS = {"compile", "test", "package", "verify", "install", "build", "compileJava", "classes"}


def project(path):
    root = os.path.realpath(path)
    while root != os.path.dirname(root):
        if any(os.path.isfile(os.path.join(root, marker)) for marker in MARKERS):
            return root
        root = os.path.dirname(root)
    return None


def build_project(command, cwd):
    """识别一个独立构建命令。复合命令的退出码可能来自其它程序，不充当成功证据。"""
    if isinstance(command, list):
        if not all(isinstance(arg, str) for arg in command):
            return None
        command = command[-1] if len(command) == 3 and command[1] in ("-c", "-lc") else shlex.join(command)
    if not isinstance(command, str) or "\n" in command.strip() or "\x00" in command:
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        args = list(lexer)
    except ValueError:
        return None
    if len(args) > 3 and args[0] == "cd" and args[2] == "&&":
        cwd = os.path.join(cwd, os.path.expanduser(args[1]))
        args = args[3:]
    while args and re.match(r"^[a-zA-Z_]\w*=", args[0]):
        args.pop(0)
    if not args or not BUILD.fullmatch(os.path.basename(args[0])):
        return None
    if any(re.fullmatch(r"[();&|<>]+", a) or a in ("--version", "-v", "--help", "-h", "--dry-run",
                                                   "--fail-never", "-fn", "-m") for a in args):
        return None
    maven = os.path.basename(args[0]).startswith("mvn")
    options = ("-f", "--file") if maven else ("-p", "--project-dir")
    goal = False
    rest = iter(args[1:])
    for arg in rest:
        option, sep, value = arg.partition("=")
        if option in options:
            target = value if sep else next(rest, "")
            if not target:
                return None
            cwd = os.path.join(cwd, os.path.expanduser(target))
        elif arg in GOALS:
            goal = True
    return project(cwd) if goal else None


def obj(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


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


def pending(lines, cwd):
    # 保留调用顺序而非结果到达顺序。晚返回的早期构建不能证明后续改动有效。
    events, results, sessions, polls = {}, {}, {}, {}
    for line in lines:
        entry = obj(line)
        payload = obj(entry.get("payload"))
        event = payload.get("type")
        if entry.get("type") in ("session_meta", "turn_context") and isinstance(payload.get("cwd"), str):
            cwd = payload["cwd"]
        content = obj(entry.get("message")).get("content")
        blocks = content if isinstance(content, list) else []
        if (event in ("task_started", "user_message") or (event == "message" and payload.get("role") == "user")
                or (entry.get("type") == "user" and (blocks or isinstance(content, str) and content.strip())
                    and not entry.get("isMeta") and not entry.get("isSynthetic")
                    and not any(obj(b).get("type") == "tool_result" for b in blocks))):
            events, results, sessions, polls = {}, {}, {}, {}
        if entry.get("type") in ("event_msg", "response_item"):
            blocks = [payload]
        for block in blocks:
            if not isinstance(block, dict):
                continue
            kind, name = block.get("type"), block.get("name")
            uid = block.get("call_id") or block.get("id") or block.get("tool_use_id")
            if uid is not None and not isinstance(uid, (str, int)):
                continue
            if kind in ("tool_result", "function_call_output", "custom_tool_call_output"):
                ref = polls.get(uid, uid)
                if ref not in events:
                    continue
                output = block.get("output", "")
                running = re.search(r"^Process running with session ID (\d+)", str(output)[:512].split("Output:", 1)[0], re.M)
                if running:
                    sessions[running[1]] = ref
                elif ref not in results or results[ref] is None:
                    results[ref] = outcome(block)
                continue
            if kind in ("exec_command_end", "patch_apply_end"):
                inp = block
                name = "apply_patch" if kind == "patch_apply_end" else "exec_command"
            elif kind in ("tool_use", "function_call", "custom_tool_call"):
                inp = obj(block.get("arguments", block.get("input")))
            else:
                continue
            base = inp.get("workdir") or inp.get("cwd") or entry.get("cwd") or cwd
            if not isinstance(base, str) or "\x00" in base:
                continue
            base = os.path.join(cwd, base)
            key = uid or object()
            if kind in ("exec_command_end", "patch_apply_end"):
                results[key] = outcome(block)
            if name == "write_stdin" and str(inp.get("session_id")) in sessions:
                polls[uid] = sessions[str(inp["session_id"])]
            elif name in ("Bash", "exec_command", "shell", "shell_command"):
                root = build_project(inp.get("command", inp.get("cmd")), base)
                if root:
                    events[key] = ("build", {root})
            elif name in ("Edit", "Write", "MultiEdit", "apply_patch"):
                if kind == "patch_apply_end":
                    paths = obj(inp.get("changes")).keys()
                elif name == "apply_patch":
                    paths = PATCH.findall(str(block.get("input") or inp.get("patch", "")))
                else:
                    paths = [inp.get("file_path")]
                roots = set()
                for path in paths:
                    if isinstance(path, str) and "\x00" not in path and SOURCE.search("/" + path.replace("\\", "/")):
                        full = os.path.join(base, path)
                        if in_scope(full) and (root := project(os.path.dirname(full))):
                            roots.add(root)
                if roots:
                    events[key] = ("patch" if name == "apply_patch" else "edit", roots)
    required = {}
    for uid, (operation, roots) in events.items():
        for root in roots:
            if ((operation == "edit" and results.get(uid) is not False)
                    or (operation == "patch" and results.get(uid) is True)):
                required[root] = True
            elif operation == "build" and root in required:
                required[root] = results.get(uid) is not True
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
