"""仅本机复核标准输入或暂存差异。输出位置和类型，不打印命中值、原文或路径。"""
from pathlib import Path
import re
import sys

from hooks._secrets import private_kinds
from . import changes


def added_lines(items):
    """只扫描补丁内的新增行，行号来自同一份 Git 版本。"""
    for number, item in enumerate(items, 1):
        line = None
        for row in item.patch.split("\n"):
            if row.startswith("@@"):
                match = re.match(r"@@ -[\d,]+ \+(\d+)(?:,\d+)? @@", row)
                if not match:
                    raise ValueError("无法定位暂存差异的行号")
                line = int(match[1])
            elif line is not None and row.startswith(("+", " ")):
                if row.startswith("+"):
                    yield number, line, row[1:]
                line += 1


def review(lines, allow_empty=False):
    checked = alerts = 0
    for number, line, text in lines:
        checked += 1
        for kind in private_kinds(text):
            alerts += 1
            if alerts <= 30:
                print(f"输入 {number} 第 {line} 行，{kind}")
    if not checked and not allow_empty:
        raise ValueError("没有可扫描的输入或暂存新增行，未完成保密检查")
    print(f"已检查 {checked} 行，发现 {alerts} 项，最多列出前 30 项。仍需人工核对。")
    return int(bool(alerts))


def command(args):
    if args.stdin:
        return review((1, i, row) for i, row in enumerate(sys.stdin, 1))
    root = Path(args.staged).resolve()
    return review(added_lines(changes.diff(root, ["--cached", "--diff-filter=AMT"])))
