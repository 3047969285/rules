"""写后到本轮结束之间复用 Java 结构坐标。独立验收永远重新解析。"""
import hashlib
import os
from pathlib import Path
import re
import time

from . import files
from .config import cache_dir

TTL = 600
MAX_BYTES = 512 * 1024
NAME = re.compile(r"[0-9a-f]{64}\.[0-9a-f]{64}")
FAILURES = (OSError, ValueError, files.Conflict, IndexError, KeyError)


def transform(block, text, *, encode):
    """用位置代替方法和类名，磁盘不保存源码、标识符和工程路径。"""
    spans = {"": "0:0"}
    if encode:
        spans.update({m[0]: f"{m.start()}:{m.end()}" for m in re.finditer(r"[\w$]+", text)})
    lines = []
    for row in block.splitlines():
        if row.startswith("method\t"):
            fields = row.split("\t")
            for i in (6, 7):
                if encode:
                    fields[i] = spans[fields[i]]
                else:
                    a, b = map(int, fields[i].split(":"))
                    fields[i] = text[a:b]
            row = "\t".join(fields)
        lines.append(row)
    return "\n".join(lines)


class Receipt:
    def __init__(self, session, *, publish=False):
        self.folder = None
        self.publish = publish
        if isinstance(session, str) and session.strip():
            self.prefix = hashlib.sha256(session.encode()).hexdigest() + "."
            try:
                self.folder = files.child(cache_dir(), "parse-v1")
            except FAILURES:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if not self.folder:
            return
        try:
            for path in self.folder.iterdir():
                if path.is_symlink() or not NAME.fullmatch(path.name):
                    continue
                mine = not self.publish and path.name.startswith(self.prefix)
                if mine or time.time() - path.stat().st_mtime > TTL:
                    path.unlink(missing_ok=True)
        except FAILURES:
            pass

    def load(self, key, text):
        if self.folder:
            try:
                path = files.child(self.folder, self.prefix+key)
                info = path.stat()
                if info.st_size > MAX_BYTES or not 0 <= time.time()-info.st_mtime <= TTL:
                    return None
                raw = files.read(path)
                if raw is not None:
                    digest, _, data = raw.partition(b"\n")
                    if hashlib.sha256(key.encode()+data).hexdigest().encode() == digest:
                        return transform(data.decode(), text, encode=False)
            except FAILURES:
                pass
        return None

    def save(self, key, text, block):
        if not self.publish or not self.folder:
            return
        try:
            if len(block) > MAX_BYTES:
                return
            data = transform(block, text, encode=True).encode()
            digest = hashlib.sha256(key.encode()+data).hexdigest().encode()
            blob = digest + b"\n" + data
            if len(blob) <= MAX_BYTES:
                self.folder.mkdir(parents=True, mode=0o700, exist_ok=True)
                files.replace(files.child(self.folder, self.prefix+key), blob)
        except FAILURES:
            pass
