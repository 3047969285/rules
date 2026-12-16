"""只读检查函数范围与复用线索。函数职责、调用链和复用边界需要结合上下文复核。"""
import ast
from dataclasses import dataclass
import hashlib
import subprocess
import textwrap
from bisect import bisect_right
from pathlib import Path
import re

from . import checkstyle, frontend, structure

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
    signature: str = ""
    notes: tuple = ()

    def length_issue(self):
        length = self.end - self.start + 1
        if length > LIMIT:
            return f"{self.start}: {self.name} 共 {length} 行，超过 {LIMIT} 行。先消除重复，再按职责整理，避免碎片化。"


def java_declaration(header, parent):
    if "=" in header or re.search(r"\bnew\b", header):
        return ""
    if method := METHOD.search(header):
        return method[1]
    if parent[1] == "record" and re.fullmatch(r"\s*(?:(?:public|protected|private)\s+)?" +
                                             re.escape(parent[2]) + r"\s*", header):
        return parent[2]
    return ""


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
            parent = stack[-1][0] if stack and not kind else None
            if parent and (method := java_declaration(header, parent)):
                first = start + len(header) - len(header.lstrip())
                member = Function(method, bisect_right(newlines, first) + 1, 0, stack[-1][2])
                is_private = re.search(r"\bprivate\b", header) and "@" not in text[start:token.start()]
                member.delegate = header if review and is_private else ""
            stack.append((kind, member, token.end(), header))
        elif token[0] == "}" and stack:
            _, member, opening, header = stack.pop()
            if not member:
                start = token.end()
                continue
            member.end = bisect_right(newlines, token.start()) + 1
            if review:
                body = text[opening:token.start()]
                source = clean[opening:token.start()]
                owner = stack[-1][0][2]
                member.notes = structure.java_structure(owner, source, opening, newlines)
                if source.count(";") >= 3 and len(body.strip().splitlines()) >= 3:
                    member.body = textwrap.dedent(body).strip()
                    member.signature = structure.java_signature(header, source, body, LITERALS)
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


def python_forward(node):
    """仅识别无修饰、无默认参数且原样转发的私有函数。"""
    if (not node.name.startswith("_") or node.name.startswith("__") or node.decorator_list
            or len(node.body) != 1 or not isinstance(node.body[0], ast.Return)):
        return ""
    call, params = node.body[0].value, node.args
    if (not isinstance(call, ast.Call) or call.keywords or params.defaults or params.kw_defaults
            or params.posonlyargs or params.vararg or params.kwarg or not all(isinstance(a, ast.Name) for a in call.args)):
        return ""
    args = [a.id for a in call.args]
    names = [item.arg for item in params.args]
    if isinstance(call.func, ast.Name) and args == names:
        return call.func.id
    if (isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
            and call.func.value.id == "self" and names == ["self"] + args):
        return call.func.attr
    return ""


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
            if review:
                fn.notes = structure.python_structure(node)
            if review and len(node.body) >= 3:
                fn.signature = structure.python_signature(node)
                fn.body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
            if review:
                fn.delegate = python_forward(node)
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


def read_sources(paths):
    texts = {}
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError("只支持显式指定的常规源码文件")
        if path.suffix not in (".java", ".py", *frontend.EXTENSIONS):
            raise ValueError("不支持的源码格式，请改用项目工具或人工检查")
        texts[path] = path.read_text(encoding="utf-8-sig")
    return texts


def changed(ranges, start, end):
    # 纯删除时 hi == lo-1，删除位置必须严格位于新函数的上下边界之间。
    return ranges is None or any(start <= lo < end if hi < lo else start <= hi and lo <= end
                                 for lo, hi in ranges)


def frontend_functions(records):
    for item in records:
        note = structure.complexity(item["branches"], item["depth"])
        fn = Function(item["name"], item["start"], item["end"])
        if note:
            fn.notes = ((fn.start, note),)
        yield fn


def review(path, members, ranges, duplicates, report):
    forwarding = {(f.scope, f.name): f.delegate for f in members if f.delegate}
    checked = failures = 0
    notes = [(line, msg) for line, msg in report if changed(ranges, line, line)]
    for fn in members:
        touched = changed(ranges, fn.start, fn.end)
        if fn.body:
            digest = hashlib.sha256((fn.signature or fn.body).encode()).digest()
            raw = hashlib.sha256(fn.body.encode()).digest()
            group = duplicates.setdefault((path.suffix, digest), [])
            group.append((f"{path.name}:{fn.start}", touched, raw))
        if not touched:
            continue
        checked += 1
        if problem := fn.length_issue():
            print(f"{path.name}:{problem}")
            failures += 1
        if fn.delegate and fn.delegate != fn.name and (fn.scope, fn.delegate) in forwarding:
            notes.append((fn.start, "连续私有转发，确认是否能删去多余中间层。"))
        notes.extend(fn.notes)
    for line, message in sorted(set(notes)):
        print(f"复核 {path.name}:{line} {message}")
    return checked, failures, len(set(notes))


def command(args):
    sources = read_sources(dict.fromkeys(map(Path, args.files)))
    scripts = frontend.parse({p: text for p, text in sources.items() if p.suffix in frontend.EXTENSIONS})
    report = checkstyle.findings(args.checkstyle_report, sources)
    duplicates = {}
    checked = failures = reminders = 0
    for path, text in sources.items():
        ranges = changed_lines(path) if args.changed else None
        members = (frontend_functions(scripts[path]) if path in scripts
                   else functions(path.suffix, text, review=True))
        total, issues_found, count = review(path, list(members), ranges, duplicates, report.get(path, []))
        checked += total
        failures += issues_found
        reminders += count
    for group in duplicates.values():
        if len(group) > 1 and any(active for _, active, _ in group):
            label = "相同实现" if len({raw for _, _, raw in group}) == 1 else "改名后相似实现"
            print("复核" + label, "、".join(name for name, _, _ in group), "核对语义和权限后再决定是否提取。")
            reminders += 1
    print(f"检查 {len(sources)} 个文件、{checked} 个函数，超长 {failures} 处，复核提示 {reminders} 处。"
          "Java 为静态估算，单一职责和复用需读代码确认。")
    return int(bool(failures))
