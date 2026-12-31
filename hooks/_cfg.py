"""钩子公共入口 把插件根目录加入路径后复用 rulehub 包里的配置与记录函数"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rulehub.config import enabled, in_scope, log_violation, new_text, reviewers, trial  # noqa: E402,F401


SHELLS = ("Bash", "exec_command", "shell", "shell_command")
PATCH_START = re.compile(r"""^[ \t]*(?:\S+/)?apply_patch[ \t]*<<-?[ \t]*(['"]?)(\w+)\1[ \t]*$""")


def shell_patch(command):
    """仅识别直接调用的 here-document，永不执行或求值命令。"""
    if not isinstance(command, str) or "apply_patch" not in command:
        return ""
    header, _, body = command.strip().partition("\n")
    match = PATCH_START.fullmatch(header)
    if not match or not body.startswith("*** Begin Patch"):
        return ""
    return body.partition("\n" + match[2])[0]


def emit_decisions(results):
    if not results:
        return
    level = "deny" if any(d == "deny" for d, _ in results) else "ask"
    out = dict(hookEventName="PreToolUse", permissionDecision=level,
               permissionDecisionReason="\n".join(reason for _, reason in results[:10]))
    print(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))


def has_stage_files(inputs):
    """写后阶段记录只可能由 Java 或 XML 写入产生。"""
    return any(str(item.get("file_path", "")).lower().endswith((".java", ".xml")) for item in inputs)


def changes(data):
    """统一 Claude 文件操作和 Codex 的整段补丁。只把新增行交给内容守卫。"""
    inp = data.get("tool_input") or {}
    name = data.get("tool_name")
    cwd = data.get("cwd") or os.getcwd()
    if name in SHELLS:
        if not isinstance(inp, dict):
            return []
        patch = shell_patch(inp.get("command") or inp.get("cmd"))
        if not patch:
            return []
        if isinstance(inp.get("workdir"), str) and isinstance(cwd, str):
            cwd = os.path.join(cwd, inp["workdir"])
    elif name == "apply_patch":
        patch = inp
        if isinstance(inp, dict):
            patch = inp.get("command") or inp.get("patch") or inp.get("input")
    else:
        if isinstance(inp, dict) and isinstance(inp.get("file_path"), str) and inp["file_path"]:
            inp = dict(inp, file_path=os.path.abspath(os.path.join(cwd, inp["file_path"])))
        return [inp] if isinstance(inp, dict) else []
    if not isinstance(patch, str) or not isinstance(cwd, str):
        return []
    files, item = [], None
    for line in patch.splitlines():
        if line.startswith(("*** Add File: ", "*** Update File: ", "*** Delete File: ", "*** Move to: ")):
            path = line.split(": ", 1)[1]
            if not path or "\x00" in path:
                return []
            item = {"file_path": os.path.abspath(os.path.join(cwd, path)), "add": [], "remove": []}
            if line.startswith("*** Move to: ") and files:
                files[-1]["deleted"] = True
            if line.startswith("*** Delete File: "):
                item["deleted"] = True
            if line.startswith("*** Update File: ") and path.endswith((".java", ".xml")):
                item["_hunks"] = [[]]
            files.append(item)
        elif line == "*** End Patch":
            break
        elif item is not None and "_hunks" in item:
            if line.startswith("@@"):
                item["_hunks"].append([])
            elif line.startswith((" ", "+", "-")):
                item["_hunks"][-1].append(line)
        if item is not None and line.startswith(("+", "-")):
            item["add" if line[0] == "+" else "remove"].append(line[1:])
    return [{"file_path": f["file_path"], "new_string": "\n".join(f["add"]),
             **({"_hunks": f["_hunks"]} if "_hunks" in f else {}),
             "old_string": "\n".join(f["remove"]), **({"deleted": True} if f.get("deleted") else {})} for f in files]
