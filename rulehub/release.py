"""核对已确认的个人项目交付目标。只读 Git，不发起提交、推送或修改设置。"""
from pathlib import Path
import re
import subprocess

from .config import config


def git(repo, *args):
    try:
        result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                                capture_output=True, timeout=60, text=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Git {args[0]} 失败，请核对本地状态、凭证或网络") from error
    return result.stdout.rstrip("\n")


def verify(repo, personal, branch, commit, published=False):
    root = Path(repo).expanduser().resolve(strict=True)
    settings = config(strict=True)
    blocked = settings.get("work_roots", [])
    if not isinstance(blocked, list) or not all(isinstance(r, str) and r for r in blocked):
        raise ValueError("请核对 work_roots 配置")
    for path in blocked:
        work = Path(path).expanduser()
        if not work.is_absolute():
            raise ValueError("工作项目保护目录必须是绝对路径")
        work = work.resolve()
        if root == work or work in root.parents or root in work.parents:
            raise ValueError("命中工作项目范围，停止个人交付")
    if not re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9._-]+", personal) or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("需提供已确认的个人 GitHub 仓库和完整提交号")
    if not branch or branch.startswith("-") or (
        Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root
        or git(root, "symbolic-ref", "--quiet", "--short", "HEAD") != branch
        or git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}") != "origin/"+branch
        or git(root, "rev-parse", "HEAD") != commit
        or git(root, "status", "--porcelain=v1", "--untracked-files=all")
    ):
        raise ValueError("仓库根、分支、上游、提交或工作区与交付条件不一致")
    pattern = r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"+re.escape(personal)+r"(?:\.git)?/?"
    for options in [(), ("--push",)]:
        url = git(root, "remote", "get-url", *options, "--all", "origin")
        if not re.fullmatch(pattern, url, re.I):
            raise ValueError("GitHub 拉取或推送目标不唯一或与声明不符")
    ref = "refs/heads/"+branch
    found = git(root, "ls-remote", "--exit-code", "--refs", "origin", ref)
    expected = commit if published else git(root, "show", "-s", "--format=%P", commit)
    if not re.fullmatch(r"[a-f0-9]{40}", expected) or found != expected+"\t"+ref:
        raise ValueError("远端分支与预期提交不一致，请检查分歧、额外提交和推送结果")
    if not published:
        git(root, "diff", "--check", expected, commit, "--")


def command(args):
    from . import preflight
    verify(args.repo, args.personal, args.branch, args.commit, args.published)
    if not args.published and preflight.inspect(
            Path(args.repo), args.commit+"^", args.commit, max_function_lines=args.max_function_lines):
        return 1
    print("已核对 GitHub 远端同名分支和本地提交" if args.published else
          "已核对单个待推提交及远端分支。仍需确认归属、测试、内容和权限，未执行推送。")
    return 0
