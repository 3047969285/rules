"""用独立 JDK 解析显式提供的 Java 源码。只传内存文本，不读取目标工程的依赖和构建脚本。"""
from base64 import b64encode
from bisect import bisect_left
from pathlib import Path
import os
import re
import shutil
import subprocess

LITERALS = re.compile(r'''//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', re.S | re.X)


def mask(text, *, preserve_quotes=False):
    """保留坐标和换行，日志拼接检查另保留普通双引号边界。"""
    def blank(match):
        raw = match[0]
        spaces = re.sub(r"[^\n]", " ", raw)
        if preserve_quotes and raw.startswith('"') and not raw.startswith('"""'):
            return '"' + spaces[1:-1] + '"'
        return spaces

    return LITERALS.sub(blank, text)


def coordinates(lines, text):
    """编译器偏移量采用 UTF-16，转换成 Python 字符坐标后才能准确切出方法体。"""
    pairs = [m.start()+index for index, m in enumerate(re.finditer(r"[\U00010000-\U0010ffff]", text))]

    def offset(value):
        n = int(value)
        if not 0 <= n <= len(text)+len(pairs):
            raise ValueError("Java 语法树坐标异常，未完成检查")
        return n-bisect_left(pairs, n)

    members, loops, annotations = [], [], []
    for line in lines:
        fields = line.split("\t")
        if fields[0] == "error":
            raise ValueError(f"Java 第 {int(fields[1])} 行语法异常，未完成检查")
        kind, first, last, *data = fields
        start, end = offset(first), offset(last)
        if kind == "repeat":
            loops.append((start, end))
        elif kind == "annotation":
            annotations.append((start, end))
        elif kind == "method":
            body, scope, params, name, owner = data
            members.append((kind, start, end, (offset(body), offset(scope), int(params), name, owner, annotations)))
            annotations = []
        elif kind in ("type", "lambda", "declaration", "argument"):
            members.append((kind, start, end, data))
        else:
            raise ValueError("无法识别 Java 语法树节点")
    # 重叠的循环合并后，调用点只需查一次区间。
    boundaries = []
    for start, end in sorted(loops):
        if boundaries and start <= boundaries[-1]:
            boundaries[-1] = max(boundaries[-1], end)
        else:
            boundaries.extend((start, end))
    return members, boundaries


def parse(sources, *, errors=None):
    if not sources:
        return {}
    executable = os.environ.get("RULEHUB_JAVA") or shutil.which("java")
    if not executable or not Path(executable).is_absolute():
        raise ValueError("Java 未核验，请设置独立 JDK 17 或更新版的 RULEHUB_JAVA 绝对路径")
    driver = Path(__file__).with_name("JavaStructure.java").resolve()
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP")}
    data = b"".join(b64encode(text.encode())+b"\n" for text in sources.values())
    try:
        cmd = [executable, "-XX:+IgnoreUnrecognizedVMOptions", "-XX:TieredStopAtLevel=1",
               "-Dfile.encoding=UTF-8", "--source", "17", str(driver)]
        proc = subprocess.run(cmd, input=data, cwd=driver.parent, env=env, capture_output=True, timeout=30)
        blocks = proc.stdout.decode().replace("\r\n", "\n").split("!END!\n")
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        blocks = []
    if len(blocks) != len(sources)+1 or blocks[-1] or proc.returncode:
        raise ValueError("Java 语法树解析失败，未完成检查。请核对 JDK 17+ 或 RULEHUB_JAVA")
    parsed = {}
    for path, block in zip(sources, blocks):
        try:
            parsed[path] = coordinates(block.splitlines(), sources[path])
        except (ValueError, IndexError) as error:
            detail = f"{path.name} {error}"
            if errors is None:
                raise ValueError(detail) from None
            errors.append(detail)
    return parsed
