"""仅本机复核标准输入或暂存差异。输出位置和类型，不打印命中值、原文或路径。"""
import re
import subprocess
import sys

from hooks._secrets import private_kinds


def staged_lines(root):
    """根据 Git 补丁中的新行号定位，保留源码本身以 +++ 开头的行。"""
    cmd = ["git", "-C", root, "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv",
           "--no-renames", "--diff-filter=AMT", "--unified=0", "--src-prefix=a/", "--dst-prefix=b/", "--"]
    try:
        diff = subprocess.run(cmd, capture_output=True, check=True, timeout=30).stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ValueError("无法读取 UTF-8 暂存差异，未完成保密检查") from None
    number, line = 0, None
    for row in diff.split("\n"):
        if row.startswith("diff --git "):
            number += 1
            line = None
        elif row.startswith(("Binary files ", "GIT binary patch")) or "\x00" in row:
            raise ValueError("含二进制内容，需另行核对，未通过保密检查")
        elif row.startswith("@@"):
            match = re.match(r"@@ -[\d,]+ \+(\d+)(?:,\d+)? @@", row)
            if not match:
                raise ValueError("无法定位暂存差异的行号")
            line = int(match[1])
        elif line is not None and row.startswith(("+", " ")):
            if row.startswith("+"):
                yield number, line, row[1:]
            line += 1


def command(args):
    if args.stdin:
        lines = ((1, i, row) for i, row in enumerate(sys.stdin, 1))
    else:
        lines = staged_lines(args.staged)
    checked = alerts = 0
    for number, line, text in lines:
        checked += 1
        for kind in private_kinds(text):
            alerts += 1
            if alerts <= 30:
                print(f"输入 {number} 第 {line} 行，{kind}")
    if not checked:
        raise ValueError("没有可扫描的输入或暂存新增行，未完成保密检查")
    print(f"已检查 {checked} 行，发现 {alerts} 项，最多列出前 30 项。仍需人工核对。")
    return int(bool(alerts))
