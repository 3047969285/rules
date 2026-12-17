"""从当前会话读取可核对的本地变化，补充工具未直接上报的源码写入。"""
from datetime import datetime
import json
import os
from pathlib import Path

from rulehub import changes

CODE_EXT = (".py", ".java", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
            ".json", ".toml", ".yml", ".yaml", ".xml", ".sh", ".mdc", ".html", ".css", ".swift",
            ".kt", ".kts", ".go", ".rs", ".c", ".cpp", ".h", ".sql", ".gradle", ".dart", ".cs",
            ".gd", ".lua", ".ini", ".cfg", ".csv", ".tres", ".properties", ".scala", ".groovy")


def timestamp(entry):
    raw = entry.get("timestamp")
    try:
        if isinstance(raw, str):
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    return 0


def turn_start(stream):
    """长 Codex 会话从最近的真实任务开始。未找到边界、管道及其他格式退回完整读取。"""
    if not stream.seekable() or stream.seek(0, os.SEEK_END) < 1024 * 1024:
        return 0
    end = stream.tell()
    tail = b""
    while end:
        start = max(0, end - 131072)
        stream.seek(start)
        lines = (stream.read(end - start) + tail).split(b"\n")
        tail = lines.pop(0) if start else b""
        pos = start + len(tail) + int(bool(start))
        for line in reversed(lines):
            if b"task_started" not in line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict) and row.get("type") == "event_msg":
                payload = row.get("payload")
                if isinstance(payload, dict) and payload.get("type") == "task_started":
                    return pos + sum(len(x) + 1 for x in lines[:lines.index(line)])
        end = start
    return 0


def changed_files(repo, since):
    """只看改动路径与时间。提交本身不把已测试的同一份内容变成新修改。"""
    raw = changes.git(repo, "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "--no-renames",
                      "-z", "--untracked-files=all")
    names = {row[3:] for row in raw.split(b"\0") if row}
    # 结束时改动可能已经提交。查本轮提交涉及的路径，按工作树实际写入时间定位。
    head = changes.head(repo)
    recent = changes.git(repo, "log", "--since=@" + str(int(since)), "--format=", "--name-only",
                         "-z", "--no-renames", head, "--") if head else b""
    names.update(recent.split(b"\0"))
    for name in names:
        path = repo/os.fsdecode(name)
        if path.suffix.lower() not in CODE_EXT or path.is_symlink():
            continue
        if not path.resolve().is_relative_to(repo):
            continue
        # 删除后取最接近的现存父目录时间。此时间只可使旧证据失效。
        existing = next((p for p in (path, *path.parents) if p.exists()), None)
        if existing and existing.is_relative_to(repo):
            when = existing.stat().st_mtime
            if when >= since:
                yield str(path), when


def reconcile(turn):
    """只向本轮已触达的 Git 工程补入修改，绝不由时间戳推断测试成功。"""
    if not turn.started or not turn.times:
        return
    dirs = {u["input"].get("workdir") for u in turn.uses if u["name"] == "Bash"
            and isinstance(u["input"].get("workdir"), str)}
    dirs.add(turn.cwd)
    repos = {changes.repository(Path(x).resolve()) for x in dirs if x and os.path.isabs(x) and "\0" not in x}
    for repo in repos - {None, Path.home(), Path("/")}:
        try:
            entries = list(changed_files(repo, turn.started))
        except (OSError, ValueError):
            turn.unverified = True
            continue
        for path, when in entries:
            uid = object()
            turn.uses.append(dict(name="Edit", id=uid, input={"file_path": path}, observed=True))
            turn.times[uid] = when
            turn.status[uid] = True
    turn.uses.sort(key=lambda u: turn.times.get(u["id"], 0))
