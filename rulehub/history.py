"""快照只包含受管规则和清单，先核验再替换，最后才轮换。"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

from . import files
from .config import backups_enabled
from .model import load_rules

CONTROL = {"enforcers.json", "rule-manifest.json", "00-总纲与清单/rule-manifest.json",
           "00-先看这里.md", "05-兼容参考/USER-RULES-NO-FIGHT-PASTE.txt"}
STAMP = ".snapshot.json"
NAME = re.compile(r"\d{8}-\d{9,15}-[a-f0-9]{8}")


def base_dir(home):
    return os.path.join(os.path.expanduser(home), ".local", "share", "rulehub", "snapshots")


def mdc_files(src):
    return sorted(str(p.relative_to(src)) for p in Path(src).rglob("*.mdc") if p.is_file())


def collect(src):
    names = set(mdc_files(src)) | {rel for rel in CONTROL if (Path(src)/rel).exists()}
    data = {rel: files.read(files.child(src, rel)) for rel in sorted(names)}
    if None in data.values():
        raise files.Conflict("规则源在读取过程中发生变化")
    return data


def checksum(data):
    h = hashlib.sha256()
    for rel, raw in sorted(data.items()):
        h.update(rel.encode("utf-8"))
        h.update(raw)
    return h.hexdigest()


def digest(src):
    return checksum(collect(src))


def list_snapshots(home):
    base = Path(base_dir(home))
    return sorted((p.name for p in base.iterdir() if NAME.fullmatch(p.name)
                   and p.is_dir() and not p.is_symlink()), reverse=True) if base.is_dir() else []


def source_key(src):
    return hashlib.sha256(os.fsencode(os.path.realpath(src))).hexdigest()


def owned_snapshots(home, src):
    """按真实规则源隔离轮换。无法判断归属的旧快照不自动清理。"""
    expected = source_key(src)
    base = Path(base_dir(home))
    for name in list_snapshots(home):
        try:
            stamp = json.loads(files.read(base/name/STAMP) or b"{}")
            if isinstance(stamp, dict) and stamp.get("source") == expected:
                yield name
        except (OSError, ValueError, files.Conflict):
            continue


def inspect(path, src=None):
    data = collect(path)
    if not any(k.endswith(".mdc") for k in data):
        raise files.Conflict("快照为空，拒绝恢复")
    stamp = files.read(path/STAMP)
    if stamp is not None:
        recorded = json.loads(stamp)
        if isinstance(recorded, dict) and "source" in recorded:
            if src and recorded["source"] != source_key(src):
                raise files.Conflict("快照属于其他规则源，拒绝恢复")
            recorded = recorded.get("files")
        if recorded != {k: hashlib.sha256(v).hexdigest() for k, v in data.items()}:
            raise files.Conflict("快照完整性校验失败")
    elif any(k in CONTROL for k in data):
        raise files.Conflict("快照缺少完整性清单")
    if not path.name.endswith(checksum(data)[:8]):
        raise files.Conflict("快照摘要不一致")
    return data


def prune(home, src, keep, protect=()):
    for name in list(owned_snapshots(home, src))[max(keep, 1):]:
        if name in protect:
            continue
        path = Path(base_dir(home))/name
        try:
            data = inspect(path, src)
            if any(p.is_symlink() or (p.is_file() and str(p.relative_to(path)) not in {*data, STAMP})
                   for p in path.rglob("*")):
                continue
            shutil.rmtree(path)
        except (OSError, ValueError, files.Conflict):
            continue  # 保留无法核实归属或内容的目录


def snapshot(src, home, keep=30, *, expected=None):
    data = collect(src)
    if expected is not None and data != expected:
        raise files.Conflict("预检期间规则源已改变，请重新核对后再试")
    if not any(k.endswith(".mdc") for k in data):
        raise files.Conflict("规则源为空，未创建快照")
    d = checksum(data)
    base = Path(base_dir(home))
    latest = next(owned_snapshots(home, src), None)
    if latest and latest.endswith(d[:8]) and inspect(base/latest, src) == data:
        return None
    now = time.time_ns()
    name = time.strftime("%Y%m%d-%H%M%S", time.localtime(now / 1e9)) + f"{now % 10**9:09d}-" + d[:8]
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        folder = Path(tmp)/name
        for rel, raw in data.items():
            path = folder/rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        hashes = {k: hashlib.sha256(v).hexdigest() for k, v in data.items()}
        (folder/STAMP).write_text(json.dumps({"source": source_key(src), "files": hashes}))
        if inspect(folder, src) != data:
            raise files.Conflict("快照校验失败")
        os.replace(folder, base/name)
    if keep is not None:
        prune(home, src, keep)
    return name


def restore(src, home, name):
    if name not in list_snapshots(home):
        raise KeyError(name)
    snap = Path(base_dir(home))/name
    wanted = inspect(snap, src)
    old = collect(src)
    if not (snap/STAMP).is_file():
        wanted.update({k: v for k, v in old.items() if k in CONTROL})
    with tempfile.TemporaryDirectory() as tmp:
        for rel, data in wanted.items():
            path = Path(tmp)/rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if rel.endswith(".json"):
                json.loads(data)
        rules, issues = load_rules(tmp)
        if not rules or any(level == "error" for level, _, _ in issues):
            raise files.Conflict("目标快照规则或清单无效，已保留当前文件")
    save = backups_enabled()
    safety = snapshot(src, home, keep=None) if save and any(k.endswith(".mdc") for k in old) else None
    paths = {k: files.child(src, k) for k in old.keys() | wanted.keys()}
    files.commit({p: old.get(k) for k, p in paths.items()}, {p: wanted.get(k) for k, p in paths.items()})
    if save:
        prune(home, src, 30, (safety, name))
    return sum(k.endswith(".mdc") for k in wanted), safety
