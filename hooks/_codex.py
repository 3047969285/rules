"""只解开可静态核对的 Codex 工具调用，不执行会话中的脚本。"""
import json
import re

STRING = r'''"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\x60(?:[^\x60\\]|\\.)*\x60'''
ARGUMENT = re.compile(r"\s*(\{(?:[^{}'\x60\"\\]|" + STRING + r")*\}|" + STRING + r")\s*\)", re.S)
TOKEN = re.compile(STRING + r"|([A-Za-z_]\w*)(?=\s*:)|,(?=\s*\})", re.S)
START = re.compile(
    r"\s*(?://[ \t]*@exec:[^\n]*\n\s*)?"
    r"(?:(?P<text>text\s*\(\s*)(?:(?P<inner>JSON\.stringify\s*\(|\()\s*)?|"
    r"(?:const|let)\s+(?P<var>[A-Za-z_$][\w$]*)\s*=\s*)?"
    r"await\s+tools\.(?P<tool>exec_command|write_stdin|apply_patch)\s*\(")
HEADER = re.compile(r"Script (?:completed|running with cell ID ([\w:.-]+))\r?\n"
                    r"Wall time \d+(?:\.\d+)? seconds?\r?\nOutput:\s*")


def json_token(match):
    """参数只允许平面字面量。处理未加引号的键、单引号和不含插值的模板。"""
    token = match[0]
    if match[1]:
        return json.dumps(token)
    if token == ",":
        return ""
    if token.startswith('"'):
        return token
    if token.startswith("\x60") and "${" in token:
        raise ValueError("动态参数")
    body = re.sub(r'\\.|"', lambda m: '\\"' if m[0] == '"' else m[0], token[1:-1])
    return '"' + body.replace("\\'", "'").replace("\\\x60", "\x60") + '"'


def unwrap_call(script):
    """返回工具、原始参数、是否原样返回整个结果。只输出 stdout 也要记作一次尝试。"""
    start = START.match(script) if isinstance(script, str) else None
    arg = ARGUMENT.match(script, start.end()) if start else None
    if not arg:
        return None
    try:
        value = json.loads(TOKEN.sub(json_token, arg[1]), strict=False)
    except (ValueError, RecursionError):
        return None
    name = start["tool"]
    if name == "apply_patch" and isinstance(value, str):
        value = {"patch": value}
    if not isinstance(value, dict) or "__proto__" in value:
        return None
    if name == "exec_command" and (not isinstance(value.get("cmd"), str) or {"command", "cwd"} & value.keys()):
        return None
    if name == "write_stdin" and type(value.get("session_id")) is not int:
        return None
    tail = script[arg.end():].strip().removesuffix(";").strip()
    if start["var"]:
        intact = re.fullmatch(r";?\s*text\s*\(\s*" + re.escape(start["var"]) + r"\s*\)", tail)
    else:
        intact = start["text"] and "".join(tail.split()) == ("))" if start["inner"] else ")")
    return name, value, bool(intact)


def unwrap_output(output, tool):
    """外层脚本可能还在等待。只有对应内层执行器的完整返回值能证明命令已退出。"""
    if isinstance(output, list):
        if not all(isinstance(b, dict) and b.get("type") == "input_text"
                   and isinstance(b.get("text"), str) for b in output):
            return None, {}
        output = "".join(b["text"] for b in output)
    header = HEADER.match(output) if isinstance(output, str) else None
    if not header:
        return None, {}
    body = output[header.end():].strip()
    if header[1]:
        return (header[1], {}) if not body else (None, {})
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None, {}
    if tool == "apply_patch":
        return None, {"exit_code": 0} if data == {} else {}
    if not isinstance(data, dict) or not isinstance(data.get("output"), str):
        return None, {}
    if (data.get("session_id") is None) == (data.get("exit_code") is None):
        return None, {}
    return None, data


# 复杂脚本只识别可见的尝试，不拿片段或自定义输出证明成功。
SCRIPT_TOKEN = re.compile(STRING + r"|//[^\n]*|/\*.*?\*/|"
                          r"\b(?:let|const|var)\s+(\w+)\s*=\s*(" + STRING + r")|"
                          r"\btools\.exec_command\s*\(", re.S)
PROPERTY = re.compile(r"""(?:^|,)\s*["']?(cmd|workdir)["']?\s*(?::\s*(""" + STRING + r"""|\w+))?(?=\s*(?:,|$))""", re.S)


def attempts(script):
    """有限读取字面量和简单变量，避免把正文、注释中的调用当成实际执行。"""
    if not isinstance(script, str) or "tools.exec_command" not in script:
        return
    variables = {}
    for item in SCRIPT_TOKEN.finditer(script):
        if item[1]:
            variables[item[1]] = item[2]
            continue
        if not item[0].startswith("tools."):
            continue
        arg = ARGUMENT.match(script, item.end())
        if not arg or not arg[1].startswith("{"):
            continue
        values = {}
        for prop in PROPERTY.finditer(arg[1][1:-1]):
            raw = prop[2] or prop[1]
            literal = variables.get(raw, raw)
            try:
                value = json.loads(TOKEN.sub(json_token, literal), strict=False)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, str):
                values[prop[1]] = value
        if values.get("cmd"):
            yield values
