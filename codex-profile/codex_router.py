"""Codex 的用户规则版本提示。保留本地完整性检查，不读取聊天记录。"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

STATE = ".rulehub-session-versions.json"
LIMIT = 256


def verified_version(home):
    """分别验证实际入口和编译来源，仅返回可用于比对的版本。"""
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
    if hashlib.sha256(base.read_bytes()).hexdigest().encode() != match[2]:
        raise ValueError("Codex 原始规则已更新。先核对 AGENTS.md 的变更，避免遗漏新增约束。")
    return match[1].decode()[:20]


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
    if not isinstance(doc, dict) or set(doc) != {"rulehub-v1"}:
        raise ValueError("不是本机版本记录")
    sent = doc["rulehub-v1"]
    if (not isinstance(sent, dict) or len(sent) > LIMIT or
            any(not re.fullmatch("[a-f0-9]{32}", key) or not isinstance(value, str)
                or not re.fullmatch("[a-f0-9]{20}", value) for key, value in sent.items())):
        raise ValueError("会话版本记录异常")
    return sent


def emit(message):
    payload = dict(hookEventName="UserPromptSubmit", additionalContext=message)
    print(json.dumps(dict(hookSpecificOutput=payload), ensure_ascii=False), flush=True)


def refresh(home, session, version):
    """按会话去重。缓存只说明发过核对提示，不代表客户端或模型已经加载。"""
    if not isinstance(session, str) or not session.strip() or len(session) > 256:
        return
    key = hashlib.sha256(session.encode()).hexdigest()[:32]
    path = home/STATE
    with open(__file__, "rb") as driver:
        fcntl.flock(driver, fcntl.LOCK_EX)
        initial = cache_identity(path)
        sent = read_versions(path)
        if sent.get(key) == version:
            return
        sent.pop(key, None)
        if len(sent) >= LIMIT:
            del sent[next(iter(sent))]
        sent[key] = version
        with tempfile.NamedTemporaryFile(mode="w", dir=home, delete=False) as tmp:
            pending = Path(tmp.name)
            try:
                json.dump({"rulehub-v1": sent}, tmp, separators=(",", ":"))
                tmp.flush()
                if cache_identity(path) != initial or verified_version(home) != version:
                    return
                emit(f"用户规则版本 codex-profile-v4 {version}。若本会话尚未读取此版本，在已有权限内重读 "
                     "Codex 主目录的 AGENTS.override.md 和任务相关分册。按用户偏好处理，保留当前明确要求与进度，不扩大授权。")
                pending.replace(path)
            finally:
                pending.unlink(missing_ok=True)


def main():
    try:
        event = json.load(sys.stdin)
    except (ValueError, OSError, RecursionError):
        return
    if not isinstance(event, dict) or event.get("hook_event_name") != "UserPromptSubmit":
        return
    home = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser()
    try:
        version = verified_version(home)
    except ValueError as error:
        emit(str(error))
        return
    except OSError:
        emit("无法验证 Codex 原始规则，请检查规则状态。")
        return
    try:
        refresh(home, event.get("session_id"), version)
    except (ValueError, OSError, RecursionError):
        # 只读或遇到未知文件时不覆盖，不让可选的版本核对中断用户任务。
        return


if __name__ == "__main__":
    main()
