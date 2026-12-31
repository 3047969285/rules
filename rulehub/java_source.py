"""用独立 JDK 解析显式提供的 Java 源码。只传内存文本，不读取目标工程的依赖和构建脚本。"""
from base64 import b64encode
from bisect import bisect_left
from pathlib import Path
import hashlib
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


def run_batch(executable, driver, texts):
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP")}
    data = b"".join(b64encode(text.encode())+b"\n" for text in texts)
    try:
        cmd = [executable, "-XX:+IgnoreUnrecognizedVMOptions", "-XX:TieredStopAtLevel=1",
               "-Dfile.encoding=UTF-8", "--source", "17", str(driver)]
        proc = subprocess.run(cmd, input=data, cwd=driver.parent, env=env, capture_output=True, timeout=30)
        blocks = proc.stdout.decode().replace("\r\n", "\n").split("!END!\n")
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        blocks = []
    if len(blocks) != len(texts)+1 or blocks[-1] or proc.returncode:
        raise ValueError("Java 语法树解析失败，未完成检查。请核对 JDK 17+ 或 RULEHUB_JAVA")
    return blocks[:-1]


def parser_stamp(executable, driver):
    """解析器或工具链变动时失效。无法核对版本时不读取回执。"""
    try:
        binary = Path(executable).resolve(strict=True)
        info = binary.stat()
        if not os.access(binary, os.X_OK):
            return None
        stamp = (binary, info.st_size, info.st_mtime_ns, info.st_ino, info.st_ctime_ns)
        return hashlib.sha256(repr(stamp).encode()+driver.read_bytes()+Path(__file__).read_bytes()).digest()
    except OSError:
        return None


def parse(sources, *, errors=None, receipt=None):
    if not sources:
        return {}
    executable = os.environ.get("RULEHUB_JAVA") or shutil.which("java")
    if not executable or not Path(executable).is_absolute():
        raise ValueError("Java 未核验，请设置独立 JDK 17 或更新版的 RULEHUB_JAVA 绝对路径")
    driver = Path(__file__).with_name("JavaStructure.java").resolve()
    stamp = parser_stamp(executable, driver) if receipt and receipt.folder else None
    ready, pending = {}, {}
    for text in dict.fromkeys(sources.values()):
        key = hashlib.sha256(stamp+text.encode()).hexdigest() if stamp else None
        block = receipt.load(key, text) if key else None
        if block is not None:
            try:
                ready[text] = coordinates(block.splitlines(), text)
                continue
            except (ValueError, IndexError):
                pass
        pending[text] = key
    if pending:
        for text, block in zip(pending, run_batch(executable, driver, pending)):
            try:
                ready[text] = coordinates(block.splitlines(), text)
            except (ValueError, IndexError) as error:
                ready[text] = str(error)
            else:
                if pending[text]:
                    receipt.save(pending[text], text, block)
    parsed = {}
    for path, text in sources.items():
        value = ready[text]
        if isinstance(value, str):
            detail = f"{path.name} {value}"
            if errors is None:
                raise ValueError(detail)
            errors.append(detail)
        else:
            parsed[path] = value
    return parsed
