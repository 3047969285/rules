"""向当前 Codex 会话提供经校验的受管规则。仅核对本会话近期的入口，不存对话。"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

STATE = ".rulehub-session-context.json"
LIMIT = 256
UUID_PATTERN = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
WINDOW = 256 * 1024
FIRST_WINDOW = 1024 * 1024
MAX_CONTEXT = 8704
START, END = b"<!-- rulehub:begin -->", b"<!-- rulehub:end -->"


def verified_entry(home):
    """只传编译后的受管部分。私有前后文、项目规则与原始分册不进入回包。"""
    entry, base = home/"AGENTS.override.md", home/"AGENTS.md"
    if entry.is_symlink() or not entry.is_file():
        raise ValueError("Codex 分层入口缺失或为链接，请检查规则状态。")
    if base.is_symlink() or not base.is_file() or entry.stat().st_size > 32768:
        raise ValueError("无法验证 Codex 原始规则，请检查规则状态。")
    header, _, body = entry.read_bytes().partition(b"\n")
    match = re.fullmatch(rb'<!-- codex-profile-v4 ([0-9a-f]{64}) ([0-9a-f]{64}) -->', header)
    if not match or not body.strip():
        raise ValueError("Codex 分层入口已替换，请检查规则状态。")
    if hashlib.sha256(body).hexdigest().encode() != match[1]:
        raise ValueError("Codex 覆盖规则已被手动更改，请先检查差异。")
    data = base.read_bytes()
    if hashlib.sha256(data).hexdigest().encode() != match[2]:
        raise ValueError("Codex 原始规则已更新。先核对 AGENTS.md 的变更，避免遗漏新增约束。")
    if data.count(START) != 1 or data.count(END) != 1 or data.index(START) > data.index(END):
        raise ValueError("无法核验受管区，请检查入口。")
    prefix, suffix = data.partition(START)[0], data.partition(END)[2]
    if not body.startswith(prefix) or not body.endswith(suffix):
        raise ValueError("受管入口边界不一致，未发送内容。")
    managed = body[len(prefix):len(body)-len(suffix)]
    marker = re.fullmatch(rb'(.+)\n\n<!-- rulehub-skills [0-9a-f]{20} -->', managed, re.S)
    if not marker:
        raise ValueError("缺少受管规则版本，未发送内容。")
    try:
        return match[1].decode()[:20], marker[1].decode("utf-8")
    except UnicodeError:
        raise ValueError("受管规则编码异常，未发送内容。") from None


def verified_version(home):
    return verified_entry(home)[0]


def cache_identity(path):
    """只比较文件身份和写入，不让读取时间干扰版本切换。"""
    try:
        item = path.lstat()
    except FileNotFoundError:
        return None
    return item.st_dev, item.st_ino, item.st_ctime_ns, item.st_mtime_ns, item.st_size


def read_versions(path, history=None):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 32768):
        raise ValueError("会话版本记录不可用")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        if not os.path.samestat(info, os.fstat(f.fileno())):
            raise ValueError("会话版本记录已变化")
        doc = json.loads(f.read(32769))
    if not isinstance(doc, dict) or set(doc) not in ({"rulehub-v2"}, {"rulehub-v2", "sections"}):
        raise ValueError("不是本机版本记录")
    sent = doc["rulehub-v2"]
    if (not isinstance(sent, dict) or len(sent) > LIMIT or
            any(not re.fullmatch("[a-f0-9]{32}", key) or not isinstance(value, str)
                or not re.fullmatch("(?:(?:native|delta|pending:[a-f0-9]{16}):)?[a-f0-9]{20}", value) for key, value in sent.items())):
        raise ValueError("会话版本记录异常")
    entries = doc.get("sections")
    if history is not None and isinstance(entries, dict) and len(entries) <= 3:
        history.update((v, data) for v, data in entries.items() if valid_index(v, data))
    return sent


def emit(message, event="UserPromptSubmit"):
    payload = dict(hookEventName=event, additionalContext=message)
    print(json.dumps(dict(hookSpecificOutput=payload), ensure_ascii=False), flush=True)


def section_digest(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def section_index(home, version, text):
    """仅保留受管章节及边界的摘要，不能从旧缓存读取正文。"""
    body = (home/"AGENTS.override.md").read_bytes().partition(b"\n")[2]
    if not hashlib.sha256(body).hexdigest().startswith(version) or body.count(text.encode()) != 1:
        return None
    prefix, _, suffix = body.partition(text.encode())
    parts = re.split(r"(?m)(?=^#{1,2} )", text)
    titles = [part.partition("\n")[0] for part in parts]
    if len(parts) > 24 or len(set(titles)) != len(titles):
        return None
    boundary = section_digest([prefix.decode(), suffix.decode(), titles])
    values = [boundary, *(hashlib.sha256(part.encode()).hexdigest() for part in parts)]
    return values + [section_digest([version, *values])]


def valid_index(version, values):
    return (isinstance(version, str) and re.fullmatch("[a-f0-9]{20}", version)
            and isinstance(values, list) and 3 <= len(values) <= 26
            and all(isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in values)
            and values[-1] == section_digest([version, *values[:-1]]))


def changed_section(previous, text, index, history):
    if not previous or previous.startswith(("delta:", "pending:")) or not index:
        return None
    stamp = previous.removeprefix("native:")
    prior = history.get(stamp)
    if not valid_index(stamp, prior) or len(prior) != len(index) or prior[0] != index[0]:
        return None
    changed = [i for i, (a, b) in enumerate(zip(prior[1:-1], index[1:-1])) if a != b]
    if len(changed) == 1:
        part = re.split(r"(?m)(?=^#{1,2} )", text)[changed[0]]
        if part.startswith("#") and len(part.encode()) < len(text.encode()) // 2:
            return part.strip()
    return None


def publish(home, version, event, previous=None, history=None):
    """完整基线可核实且只有一节改变时按节更新。任何不确定性均回退到完整正文。"""
    current, text = verified_entry(home)
    if current != version:
        return None
    label = f"用户全局偏好 codex-profile-v4 {current}，来源 AGENTS.override.md。"
    try:
        index = section_index(home, version, text) if previous and history else None
        section = changed_section(previous, text, index, history)
    except (ValueError, OSError):
        section = None
    if section:
        start = previous.removeprefix("native:")
        message = (label+f"同版忽略。仅替换 {start} 的同名章节，其余不变。缺少该基线时先读完整入口。"
                   "服从上级指令和本轮要求，不增加授权。\n\n"+section)
    else:
        message = (label+"仅更新此前版本的通用偏好。遵守上级指令和用户当前要求，保留任务进度，不增加授权。"
                   "相关专项分册按需重读。\n\n"+text)
    if len(message.encode()) > MAX_CONTEXT:
        emit(label+"内容超出预算，执行前请按现有权限重读完整入口和相关分册。",event)
        return None
    if previous and verified_version(home) != current:
        return None
    emit(message,event)
    return "delta:"+current if section else current


def recent_records(home, session, name, *, first=False):
    """仅取当前会话末尾的完整记录。限定目录、文件身份和读取量。"""
    if not isinstance(name, str) or not re.fullmatch(UUID_PATTERN, session):
        return ()
    path = Path(name)
    root = home.resolve()/"sessions"
    if not path.is_absolute() or path.is_symlink() or root.is_symlink():
        return ()
    relative = path.resolve(strict=True).relative_to(root).as_posix()
    pattern = r"\d{4}/\d{2}/\d{2}/rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-"
    if not re.fullmatch(pattern + re.escape(session) + r"\.jsonl", relative):
        return ()
    initial = cache_identity(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        return ()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            return ()
        # 首次提交的附件可能占满常规尾窗。只在短日志且尚无收据时扩大本地核对范围。
        window = FIRST_WINDOW if first and info.st_size <= FIRST_WINDOW else WINDOW
        start = max(0, info.st_size - window)
        stream.seek(start)
        raw = stream.read(window)
        if not raw.endswith(b"\n") or cache_identity(path) != initial:
            return ()
    if start:
        raw = raw.partition(b"\n")[2]
    return reversed(raw.splitlines())


def native_instructions(content):
    """只接受完整的首块指令及可选的环境块。附件、冲突和普通用户文字不作加载凭据。"""
    if not isinstance(content, list) or len(content) not in (1, 2):
        return None
    for block in content:
        if (not isinstance(block, dict) or block.get("type") != "input_text"
                or not isinstance(block.get("text"), str)):
            return None
    if len(content) == 2:
        env = content[1]["text"].strip()
        if not (env.startswith("<environment_context>") and env.endswith("</environment_context>")
                and env.count("<environment_context>") == env.count("</environment_context>") == 1
                and "codex-profile-v4 " not in env and "<INSTRUCTIONS>" not in env):
            return None
    text = content[0]["text"]
    header, sep, instructions = text.partition("\n<INSTRUCTIONS>\n")
    if not sep or not re.fullmatch(r"# AGENTS\.md instructions(?: for [^\n]+)?\n?", header):
        return None
    if not instructions.endswith("\n</INSTRUCTIONS>") or instructions.count("<!-- codex-profile-v4 ") != 1:
        return None
    return instructions


def opening_turn(rows, expected, event):
    """仅识别同一轮的启动记录和上下文。已有用户输入、截断或状态不明时不推测。"""
    current = None
    for raw in rows:
        record = json.loads(raw)
        kind, payload = record["type"], record["payload"]
        if kind == "turn_context" and not current:
            current = payload.get("turn_id")
            if not isinstance(current, str) or not re.fullmatch(UUID_PATTERN, current):
                return None
            if event == "UserPromptSubmit" and current != expected:
                return None
        elif kind == "event_msg" and payload.get("type") == "task_started":
            if current and payload.get("turn_id") == current:
                return hashlib.sha256(current.encode()).hexdigest()[:16]
            return None
        elif kind == "event_msg" and payload.get("type") == "thread_settings_applied":
            continue
        elif kind == "response_item" and payload.get("role") == "developer":
            continue
        elif not (current and kind == "world_state"):
            return None
    return None


def context_state(home, session, path, version, previous, event, turn):
    """正在准备的首轮只能触发条件提示，不能证明正文已送达。"""
    try:
        unconfirmed = not previous or previous.startswith("pending:")
        rows = list(recent_records(home, session, path, first=unconfirmed))
        state = observed_context(home, rows, version, previous)
        if state in ("native", "reset", "invalid"):
            return state
        token = opening_turn(rows, turn, event)
        if token:
            return "pending:"+token+":"+version
        return state
    except (ValueError, OSError, RuntimeError, AttributeError, KeyError, TypeError, RecursionError):
        return "unknown"


def observed_context(home, rows, version, previous):
    """核对当前入口、旧版或失效边界。旧版缓存不能跨越压缩和回退。"""
    state = "unknown"
    for row in rows:
        if any(key in row for key in (b'"compacted"',b'"thread_rolled_back"',b'"context_compacted"')):
            return "reset"
        if b'"turn_context"' in row[:160]:
            state = "continuous"
        if (b'"response_item"' not in row[:160] or b"# AGENTS.md instructions" not in row
                or b"<!-- codex-profile-v4 " not in row):
            continue
        record = json.loads(row)
        payload = record.get("payload")
        if record.get("type") != "response_item" or not isinstance(payload,dict):
            continue
        if payload.get("type") != "message" or payload.get("role") != "user":
            continue
        instructions = native_instructions(payload.get("content"))
        if not instructions:
            return "invalid"
        entry = (home/"AGENTS.override.md").read_text().strip()
        if ("\n"+entry+"\n") in ("\n"+instructions) and verified_version(home) == version:
            return "native"
        if previous and "<!-- codex-profile-v4 "+previous.removeprefix("native:") in instructions:
            return "continuous"
        return "unknown"
    return state


def deliver(home, version, event, state, previous, history=None):
    if state == "native":
        return "native:"+version
    if state.startswith("pending:"):
        if previous == state:
            return previous
        if not (previous and previous.startswith("pending:") and previous.endswith(":"+version)):
            if verified_version(home) != version:
                return None
            emit(f"用户全局偏好 codex-profile-v4 {version}。仅在缺少该版完整原生指令时，"
                 "先按现有权限读取 Codex 主目录 AGENTS.override.md，无法核实时说明。", event)
            return state
        # 上次仅发出条件提示。经过一轮仍没有原生凭据时，必须恢复完整正文。
    baseline = previous if state == "continuous" and event == "UserPromptSubmit" else None
    return publish(home, version, event, baseline, history)


def refresh(home, session, version, event="UserPromptSubmit", transcript=None, turn=None):
    """先复用同版记录，再核实原生入口。只登记确有依据的来源。"""
    if session is None:
        publish(home, version, event)
        return
    if not isinstance(session, str) or not session.strip() or len(session) > 256:
        return
    key = hashlib.sha256(session.encode()).hexdigest()[:32]
    path = home/STATE
    with open(__file__, "rb") as driver:
        fcntl.flock(driver, fcntl.LOCK_EX)
        history = {}
        try:
            initial = cache_identity(path)
            sent = read_versions(path, history)
        except (ValueError, OSError, RecursionError):
            sent = None
        previous = sent.get(key) if sent is not None else None
        if event == "UserPromptSubmit" and previous in (version, "native:"+version, "delta:"+version):
            return
        state = context_state(home, session, transcript, version, previous, event, turn)
        if sent is None and state.startswith("pending:"):
            state = "unknown"
        receipt = deliver(home, version, event, state, previous, history)
        if not receipt or sent is None or previous == receipt:
            return
        sent.pop(key, None)
        if len(sent) >= LIMIT:
            del sent[next(iter(sent))]
        sent[key] = receipt
        try:
            if receipt in (version, "native:"+version) and version not in history:
                current, text = verified_entry(home)
                if current != version:
                    return
                index = section_index(home, version, text)
                if index:
                    history[version] = index
            save_versions(path, initial, sent, history)
        except (OSError, ValueError, RecursionError):
            return


def save_versions(path, initial, sent, history=None):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            record = {"rulehub-v2": sent}
            if history:
                record["sections"] = dict(list(history.items())[-3:])
            json.dump(record, tmp, separators=(",", ":"))
            tmp.flush()
            if cache_identity(path) == initial:
                pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def main():
    try:
        data = json.load(sys.stdin)
    except (ValueError, OSError, RecursionError):
        return
    event = data.get("hook_event_name") if isinstance(data, dict) else None
    if event == "SessionStart":
        if data.get("source") not in ("resume", "compact", "fork"):
            return
    elif event != "UserPromptSubmit":
        return
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser()
    try:
        version = verified_version(home)
        path = data.get("transcript_path") if event == "UserPromptSubmit" or data.get("source") == "resume" else None
        refresh(home, data.get("session_id"), version, event, path, data.get("turn_id"))
    except ValueError as error:
        emit(str(error), event)
    except OSError:
        emit("无法验证 Codex 本机入口，请检查规则状态。", event)


if __name__ == "__main__":
    main()
