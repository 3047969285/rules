"""向当前 Codex 会话提供经校验的受管规则。缓存只用于去重，不读取对话。"""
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


def read_versions(path):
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
    if not isinstance(doc, dict) or set(doc) != {"rulehub-v2"}:
        raise ValueError("不是本机版本记录")
    sent = doc["rulehub-v2"]
    if (not isinstance(sent, dict) or len(sent) > LIMIT or
            any(not re.fullmatch("[a-f0-9]{32}", key) or not isinstance(value, str)
                or not re.fullmatch("[a-f0-9]{20}", value) for key, value in sent.items())):
        raise ValueError("会话版本记录异常")
    return sent



def emit(message, event="UserPromptSubmit"):
    payload = dict(hookEventName=event, additionalContext=message)
    print(json.dumps(dict(hookSpecificOutput=payload), ensure_ascii=False), flush=True)


def publish(home, version, event):
    """回包前再次确认版本。超长时只请求补读，不截断规则或登记已发送正文。"""
    current, text = verified_entry(home)
    if current != version:
        return False
    label = f"用户全局偏好 codex-profile-v4 {current}，来源 AGENTS.override.md。"
    message = (label + "仅更新此前版本的通用偏好。遵守上级指令和用户当前要求，保留任务进度，不增加授权。"
               "相关专项分册按需重读。\n\n" + text)
    if len(message.encode()) > MAX_CONTEXT:
        emit(label + "内容超出预算，执行前请按现有权限重读完整入口和相关分册。", event)
        return False
    emit(message, event)
    return True


def refresh(home, session, version, event="UserPromptSubmit"):
    """缓存损坏或只读时仍发送正文。写入失败不重发，发送失败不登记。"""
    if session is None:
        publish(home, version, event)
        return
    if not isinstance(session, str) or not session.strip() or len(session) > 256:
        return
    key = hashlib.sha256(session.encode()).hexdigest()[:32]
    path = home/STATE
    with open(__file__, "rb") as driver:
        fcntl.flock(driver, fcntl.LOCK_EX)
        try:
            initial = cache_identity(path)
            sent = read_versions(path)
        except (ValueError, OSError, RecursionError):
            publish(home, version, event)
            return
        if event == "UserPromptSubmit" and sent.get(key) == version:
            return
        if not publish(home, version, event):
            return
        sent.pop(key, None)
        if len(sent) >= LIMIT:
            del sent[next(iter(sent))]
        sent[key] = version
        try:
            save_versions(path, initial, sent)
        except (OSError, ValueError, RecursionError):
            return


def save_versions(path, initial, sent):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            json.dump({"rulehub-v2": sent}, tmp, separators=(",", ":"))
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
        refresh(home, data.get("session_id"), version, event)
    except ValueError as error:
        emit(str(error), event)
    except OSError:
        emit("无法验证 Codex 本机入口，请检查规则状态。", event)


if __name__ == "__main__":
    main()
