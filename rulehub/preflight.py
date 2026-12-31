"""交付前核对不可变版本。结束时只核对本轮明确写入的项目源码，目录别名按实际目标限定范围。"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import re

from . import changes, privacy, quality
from .config import in_scope


MARKER = re.compile(r"^(?:<{7,}|>{7,})(?:[ \t]|$)")


def check_lines(lines):
    """一次遍历所有语言的新增行。只显示文件序号和行号，不输出正文。"""
    for number, line, text in lines:
        if MARKER.match(text):
            raise ValueError(f"输入 {number} 第 {line} 行包含未解决的合并标记")
        yield number, line, text


def inspect(root, *versions, max_function_lines=None):
    root = Path(root).resolve(strict=True)
    if not (root/".git").exists():
        raise ValueError("请指定 Git 工作区根目录")
    items = changes.diff(root, versions)
    if not items:
        raise ValueError("没有待检查的差异")
    if any(item.mode not in (b"100644", b"100755", b"000000") for item in items):
        raise ValueError("含链接或子模块，需独立核对")
    if privacy.review(check_lines(privacy.added_lines(items)), allow_empty=True):
        return 1
    code = [item for item in items if item.mode != b"000000" and item.path.suffix in quality.SUPPORTED]
    extra = sum(item.mode != b"000000" for item in items) - len(code)
    if extra:
        print(f"{extra} 个文件仅完成通用检查，源码仍须按所属项目工具链验证。")
    if not code:
        return 0
    sources = changes.blobs(root, code)
    ranges = {item.path: item.ranges() for item in code}
    return quality.inspect_sources(sources, ranges, max_function_lines=max_function_lines)


def command(args):
    return inspect(args.staged, "--cached", max_function_lines=args.max_function_lines)


def edited_source(workspace, root, value):
    """只跟随已成功编辑的项目目录，不扫描外盘，不跟随文件链接或跨越第二个项目。"""
    if not isinstance(value, str) or "\0" in value:
        return None
    path = workspace/value
    if ".." in path.parts or path.suffix not in quality.SUPPORTED:
        return None
    if workspace in path.parents:
        path = root/path.relative_to(workspace)
    elif root not in path.parents:
        return None
    if path.is_symlink() or not path.is_file():
        return None
    real = path.resolve(strict=True)
    if root not in real.parents:
        # 只能指向本次路径中第一个目录链接的子树，禁止回到上级目录或旁路到其他树。
        anchor = root
        for component in path.relative_to(root).parts[:-1]:
            anchor = anchor/component
            if anchor.is_symlink():
                break
        else:
            return None
        target = anchor.resolve(strict=True)
        if target in root.parents or target not in real.parents or not target.is_dir():
            return None
    if not in_scope(str(real), "quality_scope") or (real.suffix == ".java" and not in_scope(str(real))):
        return None
    return real


def notice(paths, cwd, *, violations=None, receipt=None):
    """本地提示不替代命令验收或覆盖已有拦截。缺少有效工作目录时不猜测范围。"""
    if not paths or not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return ""
    try:
        workspace = Path(cwd)
        root = workspace.resolve(strict=True)
        selected = {}
        for value in paths:
            real = edited_source(workspace, root, value)
            if real is not None:
                selected[real] = None
        if not selected:
            return ""
        sources = quality.read_sources(selected)
        git_files = [p for p in selected if any((a/".git").exists() for a in p.parents)]
        ranges = changes.working_set(git_files)
        output = StringIO()
        with redirect_stdout(output):
            quality.inspect_sources(sources, ranges, violations=violations, receipt=receipt)
        messages = output.getvalue().splitlines()[:-1]
        if messages:
            return "本轮源码质量提示，请结合业务复核。\n" + "\n".join(messages[:5])[:800]
    except (OSError, ValueError, RuntimeError):
        return "本轮源码检查未完成，请在项目内单独核对支持范围、解析器和 Git 基线。"
    return ""
