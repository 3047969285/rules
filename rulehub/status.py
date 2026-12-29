"""最近一次同步的结果 供路由钩子和 doctor 读取"""
import hashlib
import json
import os
from pathlib import Path
import time

from . import files, history, targets, __version__


def path(home):
    return os.environ.get("RULEHUB_STATE") or os.path.join(os.path.expanduser(home), ".config", "rulehub", "state.json")


def signature(home, src, original, models):
    """仅自动同步可复用同一生成器与同一组输入、目标。手工检查始终完整执行。"""
    root = Path(home).expanduser()
    stamp = hashlib.sha256()
    for value in (__version__, history.source_key(src), history.checksum(original),
                  json.dumps(models, sort_keys=True), str(root.resolve())):
        stamp.update(value.encode()+b"\0")
    for module in ("targets.py", "model.py", "reviewer.py", "cli.py", "status.py", "../codex-profile/profile.py",
                   "../codex-profile/core.md", "../codex-profile/rules-baseline.json"):
        code = Path(__file__).parent/module
        stamp.update(code.read_bytes() if code.is_file() else b"-")
    for client in (".claude", ".codex", ".cursor"):
        base = root/client
        raw = files.read(files.child(base, targets.MANIFEST))
        if not raw:
            return ""
        stamp.update(raw)
        names = set(targets.manifest_items(raw)) - {targets.BLOCK_KEY}
        for folder in ("rules", "skills"):
            names.update(str(item.relative_to(base)) if not item.is_dir() else
                         str(item.relative_to(base)/"SKILL.md") for item in (base/folder).glob("rs-*")
                         if not item.is_dir() or (item/"SKILL.md").exists())
        if client == ".codex":
            names.update(("AGENTS.md", "AGENTS.override.md"))
        for name in sorted(names):
            target = files.child(base, name)
            if target.is_file():
                stat = target.stat()
                stamp.update(repr((name, stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns,
                                   stat.st_size)).encode())
            elif name != "AGENTS.override.md" or target.exists():
                return ""
    return stamp.hexdigest()


def record(home, ok, message="", signature=""):
    p = path(home)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"time": time.time(), "ok": ok, "message": message, "signature": signature}, f, ensure_ascii=False)
    except OSError:
        pass


def last(home):
    try:
        with open(path(home), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
