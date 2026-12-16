"""受管文件的批量写入。先核对原值，失败时只回退本次成功写入的文件。"""
import os
from pathlib import Path
import tempfile


class Conflict(Exception):
    pass


def child(root, relative):
    base = Path(root)
    rel = Path(relative)
    if not rel.parts or rel.is_absolute() or ".." in rel.parts or "\\" in str(rel) or ":" in str(rel):
        raise Conflict("受管路径超出范围")
    path = base
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise Conflict("受管文件或子目录是链接，已保留")
    return path


def read(path):
    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise Conflict("拒绝改写链接或特殊文件 " + path.name)
    return path.read_bytes() if path.exists() else None


def replace(path, data):
    if data is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            tmp.unlink()
            raise
    try:
        if path.exists():
            tmp.chmod(path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def commit(before, after):
    """映射值是 bytes 或 None。对未变的输入也检查，防止提交过期预览。"""
    done = []
    try:
        if any(read(p) != data for p, data in before.items()):
            raise Conflict("检查后文件已变化，请重新预览")
        for path, data in after.items():
            if data == before[path]:
                continue
            if read(path) != before[path]:
                raise Conflict("检测到并发修改，请重新检查")
            replace(path, data)
            done.append(path)
        # 只读依赖也要复查，防止写入过程中依据变化却保留旧结论。
        if any(read(p) != value for p, value in {**before, **after}.items()):
            raise Conflict("写入后的内容与预期不一致")
    except BaseException as error:
        left = []
        for path in reversed(done):
            try:
                if read(path) != after[path]:
                    left.append(path.name)
                else:
                    replace(path, before[path])
            except (OSError, Conflict):
                left.append(path.name)
        if left:
            raise Conflict("有文件需人工核对 " + "、".join(left)) from error
        raise
