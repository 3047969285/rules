"""只读行数检查。函数职责、调用链和复用边界需要结合上下文复核。"""
import ast
from dataclasses import dataclass
import hashlib
import subprocess
import textwrap
from bisect import bisect_right
from pathlib import Path
import re

LIMIT = 60
# 只解析 Java 源码的结构边界，不编译、不加载工程。忽略注释、字符及字符串中的括号。
LITERALS = re.compile(r'''//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', re.S | re.X)
ANNOTATION = re.compile(r"@(?!interface\b)[\w$.]+(?:\s*\((?:[^()]|\([^()]*\))*\))?")
METHOD = re.compile(r"([\w$]+)\s*\([^(){};]*\)\s*(?:\[\s*\]\s*)*(?:throws\s+[\w$.,\s]+)?$")
TYPE = re.compile(r"\b(class|interface|record|enum)\s+([\w$]+)")


FORWARD = re.compile(r"\s*(?:return\s+)?(?:this\.)?([\w$]+)\s*\(([\w$,\s]*)\)\s*;\s*")


@dataclass
class Function:
    name: str
    start: int
    end: int
    scope: int = 0
    body: str = ""
    delegate: str = ""

    def length_issue(self):
        length = self.end - self.start + 1
        if length > LIMIT:
            return f"{self.start}: {self.name} 共 {length} 行，超过 {LIMIT} 行。先消除重复，再按职责整理，避免碎片化。"


def java_functions(text, review):
    """词法扫描直接成员和 record 紧凑构造器，跳过控制块、lambda 与匿名实例。"""
    clean = LITERALS.sub(lambda m: " " * len(m[0]), text)
    clean = ANNOTATION.sub(lambda m: " " * len(m[0]), clean)
    newlines = [i for i, ch in enumerate(text) if ch == "\n"]
    stack, start = [], 0
    for token in re.finditer(r"[{};]", clean):
        if token[0] == "{":
            header = clean[start:token.start()]
            kind, member = TYPE.search(header), None
            if not kind and stack and stack[-1][0] and "=" not in header and not re.search(r"\bnew\b", header):
                parent, _, scope = stack[-1]
                method = METHOD.search(header)
                if not method and parent[1] == "record":
                    method = re.fullmatch(r"\s*(?:(?:public|protected|private)\s+)?("+re.escape(parent[2])+r")\s*", header)
                if method:
                    first = start + len(header) - len(header.lstrip())
                    member = Function(method[1], bisect_right(newlines, first) + 1, 0, scope)
                    if review and re.search(r"\bprivate\b", header) and "@" not in text[start:token.start()]:
                        member.delegate = header
            stack.append((kind, member, token.end()))
        elif token[0] == "}" and stack:
            _, member, opening = stack.pop()
            if member:
                member.end = bisect_right(newlines, token.start()) + 1
                if review:
                    body = text[opening:token.start()]
                    if body.count(";") >= 3 and len(body.strip().splitlines()) >= 3:
                        member.body = textwrap.dedent(body).strip()
                    member.delegate = java_forward(member.delegate, body)
                yield member
        start = token.end()


def java_forward(header, body):
    """只提示原参原序转发，带语义的修饰符、类型转换、表达式和框架注解均跳过。"""
    call = FORWARD.fullmatch(body)
    if not header or not call or "synchronized" in header or "(" not in header:
        return ""
    params = header.partition("(")[2].partition(")")[0]
    names = [param.split()[-1] for param in params.split(",") if param.strip()]
    arguments = [x.strip() for x in call[2].split(",") if x.strip()]
    return call[1] if names == arguments else ""


def python_functions(text, review):
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        raise ValueError(f"Python 语法错误，第 {error.lineno} 行未验证") from None
    for scope in ast.walk(tree):
        for node in ast.iter_child_nodes(scope):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            fn = Function(node.name, node.lineno, node.end_lineno, id(scope))
            if review and len(node.body) >= 3:
                fn.body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
            if (review and node.name.startswith("_") and not node.name.startswith("__") and not node.decorator_list
                    and len(node.body) == 1 and isinstance(node.body[0], ast.Return)
                    and isinstance(node.body[0].value, ast.Call)):
                call, params = node.body[0].value, node.args
                names = [item.arg for item in params.args]
                if (not call.keywords and not params.defaults and not params.kw_defaults and not params.posonlyargs
                        and not params.vararg and not params.kwarg and all(isinstance(a, ast.Name) for a in call.args)):
                    args = [a.id for a in call.args]
                    if isinstance(call.func, ast.Name) and args == names:
                        fn.delegate = call.func.id
                    if (isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                            and call.func.value.id == "self" and names == ["self"] + args):
                        fn.delegate = call.func.attr
            yield fn


def functions(suffix, text, review=False):
    if suffix == ".java":
        return java_functions(text, review)
    if suffix == ".py":
        return python_functions(text, review)
    raise ValueError("暂支持 .py 和 .java 文件，其他语言需使用项目工具或人工核对")


def spans(suffix, text):
    for fn in functions(suffix, text):
        yield fn.name, fn.start, fn.end


def issues(suffix, text):
    for fn in functions(suffix, text):
        if problem := fn.length_issue():
            yield problem


def changed_lines(path):
    """比较 HEAD 与工作区，包含已暂存内容。新文件全检，纯删除只标记删除所在函数。"""
    git = ["git", "-C", str(path.parent), "--literal-pathspecs"]
    try:
        tracked = subprocess.check_output(git + ["ls-tree", "-z", "HEAD", "--", path.name],
                                          stderr=subprocess.PIPE, timeout=15)
        if not tracked:
            return None
        patch = subprocess.check_output(git + ["diff", "--no-ext-diff", "--no-textconv", "--text", "-U0",
                                               "HEAD", "--", path.name], stderr=subprocess.PIPE, timeout=15)
    except (subprocess.SubprocessError, OSError) as error:
        raise ValueError("无法读取 Git HEAD，未核对改动范围。可去掉 --changed 检查整份文件") from error
    return [(int(line), int(line) + int(count or b"1") - 1)
            for line, count in re.findall(rb"^@@ -[\d,]+ \+(\d+)(?:,(\d+))? @@", patch, re.M)]


def command(args):
    duplicates = {}
    checked = failures = reminders = 0
    paths = list(dict.fromkeys(map(Path, args.files)))
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError("只支持显式指定的常规源码文件")
        ranges = changed_lines(path) if args.changed else None
        members = list(functions(path.suffix, path.read_text(encoding="utf-8-sig"), review=True))
        forwarding = {(f.scope, f.name): f.delegate for f in members if f.delegate}
        for fn in members:
            # 纯删除时 hi == lo-1，删除位置必须严格位于新函数的上下边界之间。
            touched = ranges is None or any(fn.start <= lo < fn.end if hi < lo else
                                            fn.start <= hi and lo <= fn.end for lo, hi in ranges)
            if fn.body:
                digest = hashlib.sha256(fn.body.encode()).digest()
                duplicates.setdefault(digest, []).append((f"{path.name}:{fn.start}", touched))
            if not touched:
                continue
            checked += 1
            if problem := fn.length_issue():
                print(f"{path.name}:{problem}")
                failures += 1
            if fn.delegate and fn.delegate != fn.name and (fn.scope, fn.delegate) in forwarding:
                print(f"复核 {path.name}:{fn.start} 连续私有转发，确认是否能删去多余中间层。")
                reminders += 1
    for group in duplicates.values():
        if len(group) > 1 and any(active for _, active in group):
            print("复核相同实现", "、".join(name for name, _ in group), "核对语义和权限后再决定是否提取。")
            reminders += 1
    print(f"检查 {len(paths)} 个文件、{checked} 个函数，超长 {failures} 处，复核提示 {reminders} 处。"
          "Java 为静态估算，单一职责和复用需读代码确认。")
    return int(bool(failures))
