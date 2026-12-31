"""只读检查函数范围与复用线索。函数职责、调用链和复用边界需要结合上下文复核。"""
import ast
from collections import Counter
from dataclasses import dataclass
import hashlib
import textwrap
from bisect import bisect_right
from pathlib import Path
import re

from . import changes, checkstyle, frontend, java_source, structure

LIMIT = 60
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
    indent: int = None
    parameters: int = 0
    private: bool = False
    lambda_body: bool = False
    calls: tuple = ()
    single_reference: bool = False
    simple: bool = False
    folded: int = 0

    @property
    def length(self):
        return self.end - self.start + 1 - self.folded

    def length_issue(self, limit=LIMIT):
        length = self.length
        if length > limit:
            return f"{self.start}: {self.name} 共 {length} 行，超过 {limit} 行。按职责与测试覆盖复核，避免按行数拆分。"


def java_functions(text, review, classes=None, parsed=None):
    """声明与循环来自同一份语法树。词法掩码仅用于签名、转发、调用和相似度提示。"""
    path = Path("Input.java")
    members, loops = parsed if parsed is not None else java_source.parse({path: text})[path]
    clean = java_source.mask(text)
    newlines = [i for i, ch in enumerate(text) if ch == "\n"]
    folded = sorted({bisect_right(newlines, start)+1 for kind, start, _, _ in members if kind == "argument"})
    names = Counter(re.findall(r"[\w$]+", clean)) if review else {}
    for kind, start, end, data in members:
        first = bisect_right(newlines, start)+1
        last = bisect_right(newlines, end-1)+1
        if kind in ("declaration", "argument"):
            continue
        if kind == "type":
            if classes is not None:
                classes.append((first, last))
            continue
        if kind == "lambda":
            yield Function("Lambda", first, last, parameters=int(data[0]), lambda_body=True,
                           folded=bisect_right(folded, last) - bisect_right(folded, first))
            continue
        opening, scope, params, name, owner, annotations = data
        header = clean[start:opening]
        for a, b in annotations:
            header = header[:a-start]+" "*(b-a)+header[b-start:]
        first = bisect_right(newlines, start+len(header)-len(header.lstrip()))+1
        fn = Function(name, first, last, scope, parameters=params,
                      folded=bisect_right(folded, last) - bisect_right(folded, first))
        if review:
            fn.private = bool(re.search(r"\bprivate\b", header) and not annotations
                              and "synchronized" not in header)
            body = text[opening+1:end-1]
            source = clean[opening+1:end-1]
            fn.single_reference = (fn.private and name != owner and names[name] == 2
                                   and not re.search(r"\bthrows\b", header))
            fn.simple = (fn.single_reference and 1 <= source.count(";") <= 2
                         and not re.search(r"[{}?]|->|::|\b(if|for|while|try|switch|throw|assert|synchronized)\b", source)
                         and source.count("(") <= 2)
            fn.notes = structure.java_structure(owner, source, opening+1, newlines, loops)
            if fn.private and names[name] == 1:
                fn.notes.append((fn.start, "本文件未见引用的私有方法，核对反射、框架调用和保留原因。"))
            if not TYPE.search(source):
                fn.calls = tuple((scope, m[2]) for m in structure.JAVA_CALL.finditer(source) if not m[1])
            if source.count(";") >= 3 and len(body.strip().splitlines()) >= 3:
                fn.body = textwrap.dedent(body).strip()
                fn.signature = structure.java_signature(header, source, body, java_source.LITERALS)
            fn.delegate = java_forward(header if fn.private else "", body)
        yield fn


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
    folded, references = structure.python_layout(tree)
    for scope in ast.walk(tree):
        if isinstance(scope, ast.Lambda):
            args = scope.args
            count = len(args.posonlyargs + args.args + args.kwonlyargs) + bool(args.vararg) + bool(args.kwarg)
            yield Function("Lambda", scope.lineno, scope.end_lineno, parameters=count,
                           indent=scope.col_offset, lambda_body=True,
                           folded=bisect_right(folded, scope.end_lineno) - bisect_right(folded, scope.lineno))
        if classes is not None and isinstance(scope, ast.ClassDef):
            classes.append((scope.lineno, scope.end_lineno))
        for node in ast.iter_child_nodes(scope):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            fn = Function(node.name, node.lineno, node.end_lineno, id(scope))
            fn.indent = node.col_offset
            fn.folded = bisect_right(folded, fn.end) - bisect_right(folded, fn.start)
            if review:
                params = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                receiver = None
                if isinstance(scope, ast.ClassDef):
                    receiver = params[0].arg if params and params[0].arg in ("self", "cls") else ""
                fn.notes, fn.calls = structure.python_structure(node, receiver, id(scope), id(tree))
                fn.parameters = len(params) - int(bool(receiver)) + bool(node.args.vararg) + bool(node.args.kwarg)
                hidden = node.name.startswith("_") and not node.name.startswith("__")
                fn.private = not node.decorator_list and (hidden or isinstance(scope, structure.PY_FUNCTIONS))
                statements = node.body
                if ast.get_docstring(node) is not None:
                    statements = statements[1:]
                fn.single_reference = fn.private and references[fn.name] == 1 and isinstance(node, ast.FunctionDef)
                if fn.single_reference and 1 <= len(statements) <= 2:
                    fn.simple = structure.simple_python(node, statements)
                if len(node.body) >= 3:
                    fn.signature = structure.python_signature(node)
                    fn.body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
                fn.delegate = python_forward(node)
            yield fn


def functions(suffix, text, review=False, classes=None):
    if suffix == ".java":
        return java_functions(text, review, classes)
    if suffix in PYTHON:
        return python_functions(text, review, classes)
    raise ValueError("暂支持 .py 和 .java 文件，其他语言需使用项目工具或人工核对")


def spans(suffix, text):
    for fn in functions(suffix, text):
        yield fn.name, fn.start, fn.end


def issues(suffix, text):
    for fn in functions(suffix, text):
        if problem := fn.length_issue():
            yield problem


PYTHON = (".py", ".pyi", ".pyw")
SUPPORTED = (".java", *PYTHON, *frontend.EXTENSIONS)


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
        fn = Function(item["name"], item["start"], item["end"], scope=item["scope"],
                      parameters=item["parameters"], calls=tuple(map(tuple, item["calls"])),
                      private=item["private"],
                      single_reference=item["singleReference"], simple=item["simple"], folded=item["folded"])
        if note:
            fn.notes = ((fn.start, note),)
        yield fn


def analyze(path, text, parsed):
    classes = []
    if path.suffix == ".java":
        members = list(java_functions(text, True, classes, parsed))
    elif path.suffix in frontend.EXTENSIONS:
        members = list(frontend_functions(parsed, classes))
    else:
        members = list(python_functions(text, True, classes))
    return members, classes


def review(source, ranges, duplicates, report, analysis, *, max_function_lines=None):
    path, text, label = source
    members, classes = analysis
    forwarding = {(f.scope, f.name): f.delegate for f in members if f.delegate}
    checked = failures = 0
    violations = []
    notes = [(line, msg) for line, msg in report if changes.intersects(ranges, line, line)]
    for start, end in classes:
        if end - start + 1 > 300 and changes.intersects(ranges, start, end):
            notes.append((start, f"类职责复核，共 {end - start + 1} 行，先看是否有多个独立的变化原因。"))
    fragments, single = structure.fragments(members)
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
        if problem := fn.length_issue(max_function_lines or LIMIT):
            if max_function_lines is None:
                notes.append((fn.start, problem.split(": ", 1)[1]))
            else:
                violations.append(f"{label}:{problem}")
                failures += 1
        caller = single.get((fn.scope, fn.name))
        if caller and fn.simple:
            violations.append(f"{label}:{fn.start} 单次短函数 {fn.name} 仅由 {caller.name}（第 {caller.start} 行）调用，"
                              "请把简单逻辑合回调用处，勿用换行或改名绕过。")
        elif caller and caller.scope == fn.scope and caller.length + fn.length - 2 <= LIMIT:
            # 扣掉一行声明和一行调用只作估算。返回路径、事务与独立算法仍需读代码判断。
            notes.append((fn.start, f"{fn.name} 仅由 {caller.name} 调用。若同一业务能在 {LIMIT} 行内写清楚，"
                                    "就合回调用处。保留独立算法和必要边界。"))
        if fn.delegate and fn.delegate != fn.name and (fn.scope, fn.delegate) in forwarding:
            notes.append((fn.start, "连续私有转发，确认是否能删去多余中间层。"))
        if fn.parameters > 5:
            notes.append((fn.start, f"参数过多候选，共 {fn.parameters} 个，核对是否属于同一业务对象。"))
        if (fn.scope, fn.name, fn.start) in fragments:
            notes.append((fn.start, "疑似零碎拆分，核对主流程中的单次调用短方法，保留独立语义和框架边界。"))
        notes.extend(fn.notes)
    for line, message in sorted(set(notes)):
        print(f"复核 {label}:{line} {message}")
    return checked, failures, len(set(notes)), violations


def command(args):
    sources = read_sources(dict.fromkeys(map(Path, args.files)))
    ranges = changes.working_set(sources) if args.changed else {}
    report = checkstyle.findings(args.checkstyle_report, sources)
    if args.reuse_root:
        related = read_sources(changes.comparison_files(args.reuse_root, sources))
        sources.update(related)
        ranges.update({p: [] for p in related})
        print(f"额外对照 {len(related)} 个已跟踪文件，仅提示重复实现。")
    return inspect_sources(sources, ranges, report, max_function_lines=args.max_function_lines)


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


def analyze_batch(sources, ranges, receipt=None):
    """同语法、同内容只分析一次。未改文件只参与有目标的同语言复用对照。"""
    active = {p.suffix for p in sources if ranges.get(p) != []}
    unique, targets = {}, {}
    for path, text in sources.items():
        if path.suffix not in active or (ranges.get(path) == [] and path.suffix in frontend.EXTENSIONS):
            continue
        targets[path] = unique.setdefault((path.suffix, text), path)
    web, java = {}, {}
    for (suffix, text), path in unique.items():
        if suffix in frontend.EXTENSIONS:
            web[path] = text
        elif suffix == ".java":
            java[path] = text
    parsed = frontend.parse(web) if web else {}
    if java:
        parsed.update(java_source.parse(java, receipt=receipt))
    results = {p: analyze(p, sources[p], parsed.get(p)) for p in unique.values()}
    return {p: results[origin] for p, origin in targets.items()}


def inspect_sources(sources, ranges, report=None, *, violations=None, max_function_lines=None, receipt=None):
    if max_function_lines is not None and (type(max_function_lines) is not int or max_function_lines < 1):
        raise ValueError("项目函数行数上限必须为正整数")
    report = report or {}
    violations = [] if violations is None else violations
    results = analyze_batch(sources, ranges, receipt)
    duplicates = {}
    checked = failures = reminders = 0
    labels = source_labels(sources)
    for path, text in sources.items():
        if path not in results:
            continue
        source = (path, text, labels[path])
        total, issues_found, count, issues = review(source, ranges.get(path), duplicates,
                                                     report.get(path, []), results[path],
                                                     max_function_lines=max_function_lines)
        violations.extend(issues)
        checked += total
        failures += issues_found
        reminders += count
    for issue in violations:
        print(issue)
    for group in duplicates.values():
        if len(group) > 1 and any(active for _, active, _ in group):
            label = "相同实现" if len({raw for _, _, raw in group}) == 1 else "改名后相似实现"
            print("复核" + label, "、".join(name for name, _, _ in group), "核对语义和权限后再决定是否提取。")
            reminders += 1
    print(f"检查 {len(results)} 个文件、{checked} 个函数，超长拦截 {failures} 处，单次拆分 {len(violations) - failures} 处，复核提示 {reminders} 处。"
          "Java 使用语法树，单一职责和复用需读代码确认。")
    return int(bool(violations))
