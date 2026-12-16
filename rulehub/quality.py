"""只读行数检查。函数职责、调用链和复用边界需要结合上下文复核。"""
import ast
from bisect import bisect_right
from pathlib import Path
import re

LIMIT = 60
# 只解析 Java 源码的结构边界，不编译、不加载工程。忽略注释、字符及字符串中的括号。
LITERALS = re.compile(r'''//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', re.S | re.X)
ANNOTATION = re.compile(r"@(?!interface\b)[\w$.]+(?:\s*\((?:[^()]|\([^()]*\))*\))?")
METHOD = re.compile(r"([\w$]+)\s*\([^(){};]*\)\s*(?:\[\s*\]\s*)*(?:throws\s+[\w$.,\s]+)?$")
TYPE = re.compile(r"\b(?:class|interface|record|enum)\s+[\w$]+")


def java_spans(text):
    """优先识别类型直接声明的方法、构造器，跳过控制块、lambda 和匿名实例。"""
    clean = LITERALS.sub(lambda m: " " * len(m[0]), text)
    clean = ANNOTATION.sub(lambda m: " " * len(m[0]), clean)
    newlines = [i for i, ch in enumerate(text) if ch == "\n"]
    stack, start = [], 0
    for token in re.finditer(r"[{};]", clean):
        if token[0] == "{":
            header = clean[start:token.start()]
            kind, member = bool(TYPE.search(header)), None
            if not kind and stack and stack[-1][0] and "=" not in header and not re.search(r"\bnew\b", header):
                match = METHOD.search(header)
                if match:
                    first = start + len(header) - len(header.lstrip())
                    member = (match[1], bisect_right(newlines, first) + 1)
            stack.append((kind, member))
        elif token[0] == "}" and stack:
            _, member = stack.pop()
            if member:
                yield (*member, bisect_right(newlines, token.start()) + 1)
        start = token.end()


def spans(suffix, text):
    if suffix == ".java":
        yield from java_spans(text)
    elif suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError as error:
            raise ValueError(f"Python 语法错误，第 {error.lineno} 行未验证") from None
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield node.name, node.lineno, node.end_lineno
    else:
        raise ValueError("暂支持 .py 和 .java 文件，其他语言需使用项目工具或人工核对")


def issues(suffix, text):
    for name, start, end in spans(suffix, text):
        length = end-start+1
        if length > LIMIT:
            yield f"{start}: {name} 共 {length} 行，超过 {LIMIT} 行。先消除重复，再按职责整理，避免碎片化。"


def command(args):
    count = 0
    for path in map(Path, args.files):
        for issue in issues(path.suffix, path.read_text(encoding="utf-8-sig")):
            print(f"{path.name}:{issue}")
            count += 1
    print(f"检查 {len(args.files)} 个文件，发现 {count} 处超长。Java 为静态估算，单一职责和复用需读代码确认。")
    return int(bool(count))
