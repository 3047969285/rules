"""钩子公共入口 把插件根目录加入路径后复用 rulehub 包里的配置与记录函数"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rulehub.config import enabled, in_scope, log_violation, new_text, read_violations, reviewers, trial, trial_rules  # noqa: E402,F401


def changes(data):
    """统一 Claude 文件操作和 Codex 的整段补丁。只把新增行交给内容守卫。"""
    inp = data.get("tool_input") or {}
    if data.get("tool_name") != "apply_patch":
        return [inp] if isinstance(inp, dict) else []
    patch = inp
    if isinstance(inp, dict):
        patch = inp.get("command") or inp.get("patch") or inp.get("input")
    cwd = data.get("cwd") or os.getcwd()
    if not isinstance(patch, str) or not isinstance(cwd, str):
        return []
    files, item = [], None
    for line in patch.splitlines():
        if line.startswith(("*** Add File: ", "*** Update File: ", "*** Delete File: ", "*** Move to: ")):
            path = line.split(": ", 1)[1]
            if not path or "\x00" in path:
                return []
            item = {"file_path": os.path.abspath(os.path.join(cwd, path)), "add": [], "remove": []}
            files.append(item)
        elif line == "*** End Patch":
            break
        elif item is not None and line.startswith(("+", "-")):
            item["add" if line[0] == "+" else "remove"].append(line[1:])
    return [{"file_path": f["file_path"], "new_string": "\n".join(f["add"]),
             "old_string": "\n".join(f["remove"])} for f in files]
