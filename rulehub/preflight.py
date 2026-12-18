"""交付前核对不可变版本。结束时仅复核本轮已成功写入且位于工作目录内的源码。"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from . import changes, privacy, quality
from .config import in_scope


def inspect(root, *versions):
    root = Path(root).resolve(strict=True)
    if not (root/".git").exists():
        raise ValueError("请指定 Git 工作区根目录")
    items = changes.diff(root, versions)
    if not items:
        raise ValueError("没有待检查的差异")
    if any(item.mode not in (b"100644", b"100755", b"000000") for item in items):
        raise ValueError("含链接或子模块，需独立核对")
    if privacy.review(privacy.added_lines(items), allow_empty=True):
        return 1
    code = [item for item in items if item.mode != b"000000" and item.path.suffix in quality.SUPPORTED]
    if not code:
        print("本次没有支持范围内的新增或修改源码，未运行函数检查。")
        return 0
    sources = changes.blobs(root, code)
    ranges = {item.path: item.ranges() for item in code}
    return quality.inspect_sources(sources, ranges)


def command(args):
    return inspect(args.staged, "--cached")


def notice(paths, cwd, *, violations=None):
    """本地提示不替代命令验收或覆盖已有拦截。缺少有效工作目录时不猜测范围。"""
    if not paths or not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return ""
    try:
        root = Path(cwd).resolve(strict=True)
        selected = {}
        for value in paths:
            if not isinstance(value, str) or "\0" in value:
                continue
            path = root/value
            if path.suffix not in quality.SUPPORTED or path.is_symlink() or not path.is_file():
                continue
            real = path.resolve()
            if root not in real.parents or not in_scope(str(real), "quality_scope"):
                continue
            if real.suffix != ".java" or in_scope(str(real)):
                selected[real] = None
        if not selected:
            return ""
        sources = quality.read_sources(selected)
        git_files = [p for p in selected if any((a/".git").exists() for a in p.parents)]
        ranges = changes.working_set(git_files)
        output = StringIO()
        with redirect_stdout(output):
            quality.inspect_sources(sources, ranges, violations=violations)
        messages = output.getvalue().splitlines()[:-1]
        if messages:
            return "本轮源码质量提示，请结合业务复核。\n" + "\n".join(messages[:5])[:800]
    except (OSError, ValueError, RuntimeError):
        return "本轮源码检查未完成，请在项目内单独核对支持范围、解析器和 Git 基线。"
    return ""
