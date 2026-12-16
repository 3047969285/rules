"""只读检查函数范围与复用线索。函数职责、调用链和复用边界需要结合上下文复核。"""
import ast
from collections import Counter
from dataclasses import dataclass
import hashlib
import textwrap
from bisect import bisect_right
from pathlib import Path
import re

from . import changes, checkstyle, frontend, structure

LIMIT = 60
# 只解析 Java 源码的结构边界，不编译、不加载工程。忽略注释、字符及字符串中的括号。
LITERALS = re.compile(r'''//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', re.S | re.X)
ANNOTATION = re.compile(r"@(?!interface\b)[\w$.]+(?:\s*\((?:[^()]|\([^()]*\))*\))?")
METHOD = re.compile(r"([\w$]+)\s*\([^(){};]*\)\s*(?:\[\s*\]\s*)*(?:throws\s+[\w$.,\s]+)?$")
TYPE = re.compile(r"\b(class|interface|record|enum)\s+([\w$]+)")
ANONYMOUS = re.compile(r"\b(new)\s+([\w$.]+)\s*(?:<[^;{}()]*>)?\s*\((?:[^;{}()]|\([^;{}()]*\))*\)\s*$")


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
    indent: int = None
    parameters: int = 0
    private: bool = False
    lambda_body: bool = False
    calls: tuple = ()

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


LAMBDA = re.compile(r"(\([^(){};]*\)|[\w$]+)\s*->\s*$")
FIELD_EXPRESSION = re.compile(r"=\s*(?:<[^;{}=]+>\s*)?(\([^(){};]*\)|[\w$]+)\s*->")


def java_member(header, parent, offset, newlines, block):
    """识别声明。switch 的箭头不表示 Lambda，普通方法的声明以左花括号结束。"""
    arrow = LAMBDA.search(header) if block else FIELD_EXPRESSION.search(header)
    if arrow and not re.search(r"\b(?:case|default)\b", header[:arrow.end()]):
        first = bisect_right(newlines, offset + arrow.start(1)) + 1
        params = structure.java_parameters(arrow[1]) if "(" in arrow[1] else 1
        return Function("Lambda", first, 0, parameters=params, lambda_body=True)
    if not block or not parent:
        return None
    name = java_declaration(header, parent[0])
    if name:
        first = offset + len(header) - len(header.lstrip())
        return Function(name, bisect_right(newlines, first)+1, 0, parent[2],
                        parameters=structure.java_parameters(header))


def java_functions(text, review, classes=None):
    """按词法边界遍历常规声明，忽略注释和字符串。每层记录类型、方法、块起点及声明。"""
    clean = LITERALS.sub(lambda m: " " * len(m[0]), text)
    clean = ANNOTATION.sub(lambda m: " " * len(m[0]), clean)
    newlines = [i for i, ch in enumerate(text) if ch == "\n"]
    stack, start = [], 0
    for token in re.finditer(r"[{};]", clean):
        header = clean[start:token.start()]
        parent = stack[-1] if stack and stack[-1][0] else None
        if token[0] == "{":
            kind = TYPE.search(header) or ANONYMOUS.search(header)
            member = None if kind else java_member(header, parent, start, newlines, True)
            if member and not member.lambda_body:
                member.private = bool(re.search(r"\bprivate\b", header) and "@" not in text[start:token.start()]
                                      and "synchronized" not in header)
            stack.append((kind, member, token.end(), header))
        elif token[0] == ";" and parent and "->" in header:
            if member := java_member(header, parent, start, newlines, False):
                member.end = bisect_right(newlines, token.start()) + 1
                yield member
        elif token[0] == "}" and stack:
            kind, member, opening, header = stack.pop()
            end = bisect_right(newlines, token.start()) + 1
            if kind and classes is not None:
                first = opening - 1 - len(header) + kind.start()
                classes.append((bisect_right(newlines, first)+1, end))
            if member:
                member.end = end
                if review and not member.lambda_body:
                    body = text[opening:token.start()]
                    source = clean[opening:token.start()]
                    member.notes = structure.java_structure(stack[-1][0][2], source, opening, newlines)
                    if not TYPE.search(source):
                        member.calls = tuple(m[2] for m in structure.JAVA_CALL.finditer(source) if not m[1])
                    if source.count(";") >= 3 and len(body.strip().splitlines()) >= 3:
                        member.body = textwrap.dedent(body).strip()
                        member.signature = structure.java_signature(header, source, body, LITERALS)
                    member.delegate = java_forward(header if member.private else "", body)
                yield member
        elif token[0] == "}" and review:
            raise ValueError("Java 声明边界不完整，未完成检查")
        start = token.end()
    if stack and review:
        raise ValueError("Java 声明边界不完整，未完成检查")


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


def python_functions(text, review, classes=None):
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        raise ValueError(f"Python 语法错误，第 {error.lineno} 行未验证") from None
    for scope in ast.walk(tree):
        if isinstance(scope, ast.Lambda):
            args = scope.args
            count = len(args.posonlyargs + args.args + args.kwonlyargs) + bool(args.vararg) + bool(args.kwarg)
            yield Function("Lambda", scope.lineno, scope.end_lineno, parameters=count,
                           indent=scope.col_offset, lambda_body=True)
        if classes is not None and isinstance(scope, ast.ClassDef):
            classes.append((scope.lineno, scope.end_lineno))
        for node in ast.iter_child_nodes(scope):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            fn = Function(node.name, node.lineno, node.end_lineno, id(scope))
            fn.indent = node.col_offset
            if review:
                params = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                receiver = None
                if isinstance(scope, ast.ClassDef):
                    receiver = params[0].arg if params and params[0].arg in ("self", "cls") else ""
                fn.notes, fn.calls = structure.python_structure(node, receiver)
                fn.parameters = len(params) - int(bool(receiver)) + bool(node.args.vararg) + bool(node.args.kwarg)
                fn.private = node.name.startswith("_") and not node.name.startswith("__") and not node.decorator_list
            if review and len(node.body) >= 3:
                fn.signature = structure.python_signature(node)
                fn.body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
            if review:
                fn.delegate = python_forward(node)
            yield fn


def functions(suffix, text, review=False, classes=None):
    if suffix == ".java":
        return java_functions(text, review, classes)
    if suffix == ".py":
        return python_functions(text, review, classes)
    raise ValueError("暂支持 .py 和 .java 文件，其他语言需使用项目工具或人工核对")


def spans(suffix, text):
    for fn in functions(suffix, text):
        yield fn.name, fn.start, fn.end


def issues(suffix, text):
    for fn in functions(suffix, text):
        if problem := fn.length_issue():
            yield problem


SUPPORTED = (".java", ".py", *frontend.EXTENSIONS)


def read_sources(paths):
    texts = {}
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError("只支持显式指定的常规源码文件")
        if path.suffix not in SUPPORTED:
            raise ValueError("不支持的源码格式，请改用项目工具或人工检查")
        texts[path] = path.read_text(encoding="utf-8-sig")
    return texts


def frontend_functions(records, classes):
    for item in records:
        if "classStart" in item:
            classes.append((item["classStart"], item["end"]))
            continue
        note = structure.complexity(item["branches"], item["depth"])
        fn = Function(item["name"], item["start"], item["end"], parameters=item["parameters"])
        if note:
            fn.notes = ((fn.start, note),)
        yield fn


def review(source, ranges, duplicates, report, scripts):
    path, text, label = source
    classes = []
    members = list(frontend_functions(scripts[path], classes) if path in scripts
                   else functions(path.suffix, text, review=True, classes=classes))
    forwarding = {(f.scope, f.name): f.delegate for f in members if f.delegate}
    checked = failures = 0
    notes = [(line, msg) for line, msg in report if changes.intersects(ranges, line, line)]
    for start, end in classes:
        if end - start + 1 > 300 and changes.intersects(ranges, start, end):
            notes.append((start, f"类职责复核，共 {end - start + 1} 行，先看是否有多个独立的变化原因。"))
    fragments = structure.fragments(members)
    for fn in members:
        touched = changes.intersects(ranges, fn.start, fn.end, fn.indent)
        if fn.body:
            digest = hashlib.sha256((fn.signature or fn.body).encode()).digest()
            raw = hashlib.sha256(fn.body.encode()).digest()
            group = duplicates.setdefault((path.suffix, digest), [])
            group.append((f"{label}:{fn.start}", touched, raw))
        if not touched:
            continue
        checked += 1
        if problem := fn.length_issue():
            print(f"{label}:{problem}")
            failures += 1
        if fn.delegate and fn.delegate != fn.name and (fn.scope, fn.delegate) in forwarding:
            notes.append((fn.start, "连续私有转发，确认是否能删去多余中间层。"))
        if fn.parameters > 5:
            notes.append((fn.start, f"参数过多候选，共 {fn.parameters} 个，核对是否属于同一业务对象。"))
        if (fn.scope, fn.name, fn.start) in fragments:
            notes.append((fn.start, "疑似零碎拆分，核对主流程中的单次调用短方法，保留独立语义和框架边界。"))
        notes.extend(fn.notes)
    for line, message in sorted(set(notes)):
        print(f"复核 {label}:{line} {message}")
    return checked, failures, len(set(notes))


def command(args):
    sources = read_sources(dict.fromkeys(map(Path, args.files)))
    ranges = changes.working_set(sources) if args.changed else {}
    report = checkstyle.findings(args.checkstyle_report, sources)
    return inspect_sources(sources, ranges, report)


def source_labels(paths):
    """同名文件仅追加一级目录。仍有冲突时按输入顺序区分，不输出完整路径。"""
    names = Counter(p.name for p in paths)
    labels = {}
    for path in paths:
        parent = path.parent
        if names[path.name] > 1 and parent.name and parent != Path.home() and parent.name != "..":
            labels[path] = parent.name + "/" + path.name
        else:
            labels[path] = path.name
    counts = Counter(labels.values())
    return {p: name if counts[name] == 1 else f"文件{i}/{name}"
            for i, (p, name) in enumerate(labels.items(), 1)}


def inspect_sources(sources, ranges, report=None):
    report = report or {}
    scripts = frontend.parse({p: t for p, t in sources.items()
                              if p.suffix in frontend.EXTENSIONS and ranges.get(p) != []})
    duplicates = {}
    checked = failures = reminders = 0
    compare = any(ranges.get(p) != [] for p in sources)
    labels = source_labels(sources)
    for path, text in sources.items():
        if not compare or (path.suffix in frontend.EXTENSIONS and path not in scripts):
            continue
        source = (path, text, labels[path])
        total, issues_found, count = review(source, ranges.get(path), duplicates, report.get(path, []), scripts)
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
