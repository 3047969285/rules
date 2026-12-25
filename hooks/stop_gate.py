#!/usr/bin/env python3
"""仅核验本轮改过的 Maven/Gradle 工程，构建调用与成功结果必须对应。"""
import json
import os
import re
import sys

from _cfg import SHELLS, changes, enabled, in_scope, log_violation, shell_patch, trial
from _codex import attempts, unwrap_call, unwrap_output
from _turn import reconcile, timestamp, turn_start

from rulehub.verification import EDIT_TOOLS, build_project, is_source, project_root

SYNTHETIC = ("Stop hook feedback", "<system-reminder>", "[Request interrupted", "<hook_prompt ")


def text_of(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(str(b.get("text", "")) for b in content
                     if isinstance(b, dict) and b.get("type") in ("text", "input_text", "output_text"))


CLIENT_CONTEXT = re.compile(
    r"(?:# AGENTS\.md instructions(?: for [^\r\n]+)?\s*<INSTRUCTIONS>.*?</INSTRUCTIONS>\s*)?"
    r"(?:<environment_context>.*?</environment_context>)?", re.S)


def user_prompt(entry, item):
    """None 表示客户端上下文或非用户消息。显式任务边界即使没有正文也重置。"""
    event = item.get("type")
    if event == "task_started":
        return ""
    if entry.get("isMeta") or entry.get("isSynthetic"):
        return None
    if event == "user_message":
        text = str(item.get("message", ""))
    elif event == "message" and item.get("role") == "user":
        text = text_of(item.get("content"))
    elif entry.get("type") == "user":
        content = obj(entry.get("message")).get("content")
        if isinstance(content, list) and any(obj(b).get("type") == "tool_result" for b in content):
            return None
        text = text_of(content)
    else:
        return None
    plain = text.strip()
    if not plain:
        return "" if event == "user_message" else None
    if plain.startswith(SYNTHETIC) or CLIENT_CONTEXT.fullmatch(plain):
        return None
    return text


def obj(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def failed(block):
    return (block.get("is_error") is True or block.get("success") is False
            or block.get("status") in ("failed", "aborted", "cancelled", "canceled"))


def text_result(output, block):
    """旧版纯文本只读执行器头部。先判断退出码，再交出原始正文。"""
    header, sep, body = output.partition("Output:")
    running = re.search(r"^Process running with session ID (\d+)[ \t]*\r?$", header[:512], re.M)
    status = re.search(r"^(?:Process exited with code |Exit code:[ \t]*)(-?\d+)[ \t]*\r?$", header[:512], re.M | re.I)
    if running or status:
        chunk = body if sep else output[(status or running).end():]
        chunk = chunk.removeprefix("\r").removeprefix("\n")
        if status:
            return not running and status[1] == "0", None, chunk
        return None, running[1], chunk
    if output.startswith("Success. Updated the following files:"):
        return True, None, output
    ok = True if block.get("is_error") is False or block.get("success") is True else None
    return ok, None, output


def tool_result(block):
    """统一工具状态、进程编号和正文。取得退出码后不再解释命令自身的输出。"""
    output = block.get("content") if block.get("type") == "tool_result" else block.get("output")
    if block.get("type") == "exec_command_end":
        output = output or block.get("aggregated_output") or "\n".join(
            text_of(block.get(key)) for key in ("stdout", "stderr"))
    if isinstance(output, list):
        output = text_of(output)
    data = block
    if "exit_code" not in block and "session_id" not in block:
        parsed = obj(output)
        if parsed:
            data = parsed
            output = data.get("output", output)
    output = text_of(output)
    if failed(block) or failed(data):
        return False, None, output
    code = data.get("exit_code", obj(data.get("metadata")).get("exit_code"))
    session = data.get("session_id")
    if session is not None:
        if type(session) is int and session >= 0 and code is None:
            return None, str(session), output
        return False, None, output
    if "exit_code" in data or code is not None:
        return type(code) is int and code == 0, None, output
    return text_result(output, block)


class Turn:
    """同一轮按调用顺序保存操作。编译和测试共用工具结果与异步状态。"""

    def __init__(self, cwd, started=0):
        self.started, self.times, self.unverified = started, {}, False
        self.cwd = cwd
        self.prompt = self.final = ""
        self.uses, self.results, self.status = [], {}, {}
        self.returned = set()
        self.sessions, self.polls, self.seen = {}, {}, set()
        self.wrapped, self.cells = {}, {}
        self.invoked, self.completed = {}, {}
        self.prior, self.closed = set(), False

    def finish(self, uid, block):
        owner, session = self.polls.get(uid, (uid, None))
        if uid in self.wrapped:
            tool = self.wrapped[uid]
            if tool is None:
                return
            self.wrapped[uid] = None
            cell, data = unwrap_output(block.get("output"), tool)
            if not tool or failed(block):
                data = {}
            elif cell:
                self.cells[cell] = None if cell in self.cells else (tool, (owner, session))
                return
            block = data or {"success": False}
        success, running, chunk = tool_result(block)
        if running:
            if session and running != session:
                self.status[owner] = False
                return
            self.sessions[running] = None if running in self.sessions else owner
        elif self.status.get(owner) is not False and (success is not None or owner not in self.status):
            self.status[owner] = success
        # Claude 未设置 is_error 的工具结果仍可作为测试输出，编译单独要求明确状态。
        if block.get("type") == "tool_result" and self.status.get(owner) is None:
            self.returned.add(owner)
        if success is True or owner in self.returned:
            # 用事件顺序处理无时间戳和同一时刻的调用。重复回执不移动首次完成点。
            self.completed.setdefault(owner, len(self.seen))
        # 同一调用的结束事件与工具回包可能都带完整正文。只有进程轮询才追加分片。
        previous = self.results.get(owner, "")
        if session:
            self.results[owner] = previous + chunk
        elif previous.strip() in chunk:
            self.results[owner] = chunk
        elif chunk.strip() not in previous:
            self.status[owner] = False

    def record(self, block, entry):
        kind, name = block.get("type"), block.get("name")
        uid = block.get("call_id") or block.get("id") or block.get("tool_use_id")
        if uid is not None and not isinstance(uid, (str, int)):
            return
        uid = uid or object()
        if kind in ("tool_result", "function_call_output", "custom_tool_call_output"):
            if uid in self.seen:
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
        self.invoked[uid] = len(self.seen)
        if self.started:
            self.times[uid] = timestamp(entry) or self.started
        if name == "wait" and isinstance(inp.get("cell_id"), str):
            previous = self.cells.pop(inp["cell_id"], None)
            if previous is not None:
                self.wrapped[uid], self.polls[uid] = previous
            return
        if name == "exec":
            call = unwrap_call(block.get("input"))
            if call and call[2]:
                name, inp, _ = call
                self.wrapped[uid] = name
            else:
                self.wrapped[uid] = ""
                for attempt in attempts(block.get("input")):
                    self.register("exec_command", uid, attempt, entry, block)
                if call and call[0] != "exec_command":
                    self.register(call[0], uid, call[1], entry, block)
                self.uses.append(dict(name="exec", id=uid, input={}))
                return
        self.register(name, uid, inp, entry, block)

    def register(self, name, uid, inp, entry, block):
        directory = inp.get("workdir") or inp.get("cwd") or entry.get("cwd")
        if directory is not None and (not isinstance(directory, str) or "\x00" in directory):
            return
        base = os.path.join(self.cwd or "", directory) if directory else self.cwd
        if name == "write_stdin":
            session = str(inp.get("session_id"))
            original = self.sessions.pop(session, None)
            if original is not None:
                self.polls[uid] = original, session
                if inp.get("chars"):
                    self.status[original] = False
            return
        if name in SHELLS and (body := shell_patch(inp.get("command", inp.get("cmd")))):
            name, inp = "apply_patch", {"patch": body}
        if name == "apply_patch":
            patch = {"tool_name": name, "tool_input": inp or block.get("input"), "cwd": base}
            if block.get("type") == "patch_apply_end":
                paths = obj(inp.get("changes"))
            else:
                paths = [e["file_path"] for e in changes(patch)]
            for path in paths:
                self.uses.append(dict(name="Edit", id=uid, patch=True, input={"file_path":os.path.join(base or "", path)}))
            return
        if name in SHELLS:
            name = "Bash"
            inp = {"command": inp.get("command", inp.get("cmd", "")), "workdir": base}
        elif name in EDIT_TOOLS and isinstance(inp.get("file_path"), str):
            inp = {"file_path": os.path.join(base or "", inp["file_path"])}
        self.uses.append(dict(name=name, id=uid, input=inp))

    def confirmed(self):
        """编译单独要求明确成功。其他检查兼容未标 is_error 的 Claude 结果。"""
        succeeded = {uid for uid, ok in self.status.items() if ok or (ok is None and uid in self.returned)}
        uses = []
        for use in self.uses:
            uid = use["id"]
            if use["name"] in EDIT_TOOLS:
                # 补充要求不解除本地验收责任。磁盘补录的写入已按时间合并。
                if uid in succeeded:
                    uses.append(dict(use, completed=self.completed.get(uid, 0)))
            elif uid not in self.prior:
                uses.append(dict(use, invoked=self.invoked.get(uid, 0)))
        return uses, succeeded.intersection(u["id"] for u in uses)

    def pending(self):
        required, finished = {}, {}
        for use in self.uses:
            params = use["input"]
            ok = self.status.get(use["id"])
            if use["name"] == "Bash":
                root = build_project(params.get("command"), params.get("workdir") or os.getcwd(),
                                     self.results.get(use["id"], ""))
                if root in required:
                    required[root] = ok is not True or self.invoked[use["id"]] <= finished[root]
            elif use["name"] in ("Edit", "Write", "MultiEdit") and ok is not False:
                path = params.get("file_path")
                if use["id"] in self.prior and use["id"] not in self.completed:
                    continue
                if use.get("patch") and ok is not True:
                    continue
                if isinstance(path, str) and "\x00" not in path and is_source(path) and in_scope(path):
                    root = project_root(path)
                    if root:
                        required[root] = True
                        finished[root] = max(finished.get(root, 0), self.completed.get(use["id"], 0))
        return any(required.values())


def next_prompt(current, prompt, entry):
    """只有明确的任务边界清空待验工作。补充消息不继承先前的评审材料。"""
    if not prompt or current.closed:
        return Turn(current.cwd, timestamp(entry) or current.started)
    current.prior.update(current.seen)
    current.prompt = current.final = ""
    if not current.started:
        current.started = timestamp(entry)
    return current


def read_turn(path, cwd, *, review=False):
    """读取一次记录。系统提示和工具结果均不能重置用户轮次。"""
    current = Turn(cwd)
    with open(path, "rb") as stream:
        if stream.seekable():
            stream.seek(turn_start(stream))
        for line in stream:
            entry = obj(line.decode("utf-8", errors="replace"))
            kind, item = entry.get("type"), obj(entry.get("payload"))
            event = item.get("type")
            if kind in ("session_meta","turn_context") and isinstance(item.get("cwd"),str):
                current.cwd = item["cwd"]
            prompt = user_prompt(entry, item)
            if prompt is not None:
                current = next_prompt(current, prompt, entry)
                if review:
                    current.prompt = prompt
            elif review and event == "message" and item.get("role") == "assistant" and item.get("phase") != "commentary":
                current.final = text_of(item.get("content"))
            content = obj(entry.get("message")).get("content")
            if event in ("task_complete", "turn_aborted") or (event == "message" and item.get("phase") == "final_answer"):
                current.closed = True
            if kind == "assistant":
                if obj(entry.get("message")).get("stop_reason") == "end_turn":
                    current.closed = True
                if review:
                    current.final = text_of(content).strip() or current.final
            blocks = [item] if kind in ("event_msg","response_item") else content
            for block in blocks if isinstance(blocks,list) else []:
                if isinstance(block,dict):
                    current.record(block,entry)
    reconcile(current)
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
