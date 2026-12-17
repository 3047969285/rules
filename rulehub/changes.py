"""同一仓库批量读取 Git 基线。路径使用 NUL 分隔，二进制和无法对应的差异不静默放行。"""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import os
import re
import subprocess


def git(root, *args, stdin=None):
    env = {k: v for k, v in os.environ.items() if k not in
           {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX"}}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")
    try:
        return subprocess.run(["git", "-C", root, "--literal-pathspecs", *args],
                              input=stdin, capture_output=True, env=env, check=True, timeout=30).stdout
    except (subprocess.SubprocessError, OSError):
        raise ValueError("无法读取 Git 基线或指定版本，未完成检查") from None


@dataclass
class Change:
    path: Path
    mode: bytes
    oid: bytes
    patch: str

    def ranges(self):
        result = []
        for hunk in re.split(r"(?m)^@@ ", self.patch)[1:]:
            match = re.match(r"-[\d,]+ \+(\d+)(?:,(\d+))? @@", hunk)
            if not match:
                raise ValueError("无法解析 Git 改动范围")
            start, count = int(match[1]), int(match[2] or 1)
            # 只删除时 Git 返回的是前一行。Python 函数末尾还需看被删语句的缩进。
            indent = None
            if not count:
                for line in hunk.split("\n")[1:]:
                    if line.startswith("-") and line[1:].strip():
                        indent = len(line[1:]) - len(line[1:].lstrip())
                        break
            result.append((start, start + count - 1, indent))
        return result


def diff(root, versions, paths=()):
    """同一条 Git 命令取对象号、路径及补丁，避免检查期间暂存区切换造成混用。"""
    raw = git(root, "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
              "--raw", "-z", "--no-abbrev", "--patch", "-U0", "--inter-hunk-context=0",
              "--src-prefix=a/", "--dst-prefix=b/", *versions, "--", *paths)
    if not raw:
        return []
    header, delimiter, body = raw.partition(b"\0\0")
    entries = header.split(b"\0")
    patches = re.split(br"(?m)^diff --git ", body)[1:]
    if not delimiter or len(entries) != len(patches)*2:
        raise ValueError("无法将 Git 差异与文件对应")
    result = []
    for meta, name, patch in zip(entries[::2], entries[1::2], patches):
        if re.search(br"(?m)^(?:Binary files |GIT binary patch)", patch) or b"\0" in patch:
            raise ValueError("包含二进制内容，需独立核对，未完成检查")
        _, mode, _, oid, status = meta.split()
        if status not in (b"A", b"M", b"D", b"T"):
            raise ValueError("无法验证存在冲突的文件")
        result.append(Change(root/os.fsdecode(name), mode, oid, patch.decode("utf-8")))
    return result


def repository(path):
    return next((p for p in (path, *path.parents) if (p/".git").exists()), None)


def comparison_files(directory, selected):
    """仅查同一仓库显式指定子树内的跟踪文件，不跟随工作树中的链接。"""
    folder = Path(directory).resolve(strict=True)
    root = repository(folder)
    paths = {path.resolve() for path in selected}
    if not folder.is_dir() or not root or any(repository(path.parent) != root for path in paths):
        raise ValueError("复用对照目录与本次文件必须位于同一 Git 工程")
    suffixes = {p.suffix for p in paths} & {".py", ".java"}
    if not suffixes:
        raise ValueError("跨文件复用对照仅适用于 Java 或 Python 源码")
    data = git(root, "ls-files", "-z", "--cached", "--", folder.relative_to(root))
    for name in data.split(b"\0"):
        candidate = root/os.fsdecode(name)
        if not name or candidate.suffix not in suffixes or candidate in paths:
            continue
        if not candidate.is_relative_to(folder) or candidate.resolve() != candidate:
            raise ValueError("复用范围内存在链接或越界路径，未完成检查")
        if candidate.is_file():
            yield candidate


def head(root):
    """新仓库尚无提交时返回空值，Git 命令失败仍由调用方处理。"""
    return git(root, "rev-parse", "--revs-only", "HEAD").strip()


def working_set(paths):
    """每仓库按路径批量查询，新文件全检。其他仓库的文件或同名路径互不影响。"""
    groups = defaultdict(dict)
    for path in paths:
        real = path.resolve()
        root = repository(real.parent)
        if not root:
            raise ValueError("未找到 Git 工程，去掉 --changed 可检查整份文件")
        groups[root][path] = real.relative_to(root)
    result = {}
    for root, names in groups.items():
        base = head(root)
        if not base:
            result.update(dict.fromkeys(names))
            continue
        pairs = list(names.items())
        for i in range(0, len(pairs), 256):
            batch = dict(pairs[i:i+256])
            tracked = git(root, "ls-tree", "-rz", "--name-only", base, "--", *batch.values())
            tracked = set(tracked.split(b"\0"))
            updates = {c.path: c.ranges() for c in diff(root, [base], batch.values())}
            for original, name in batch.items():
                result[original] = updates.get(root/name, []) if os.fsencode(name.as_posix()) in tracked else None
    return result


def intersects(ranges, start, end, indent=None):
    if ranges is None:
        return True
    for lo, hi, removed in ranges:
        if hi >= lo:
            if start <= hi and lo <= end:
                return True
        elif start <= lo < end or (lo == end and indent is not None and removed is not None and removed > indent):
            return True
    return False


def blobs(root, items):
    """只读取已经由暂存或提交差异确定的源码对象，不从工作区打开同名文件。"""
    ids = b"".join(item.oid+b"\n" for item in items)
    data = git(root, "cat-file", "--batch", stdin=ids) if ids else b""
    result, offset = {}, 0
    for item in items:
        end = data.find(b"\n", offset)
        meta = data[offset:end].split()
        if end < 0 or len(meta) != 3 or meta[:2] != [item.oid, b"blob"]:
            raise ValueError("无法核验源码对象")
        start = end + 1
        offset = start + int(meta[2])
        if data[offset:offset+1] != b"\n":
            raise ValueError("源码对象不完整")
        result[item.path] = data[start:offset].decode("utf-8-sig").replace("\r\n", "\n")
        offset += 1
    return result
