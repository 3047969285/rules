"""结构线索只辅助读代码。保留调用、常量和属性，按形参与局部变量的角色比较实现。"""
import ast
from collections import Counter
import re
from bisect import bisect_right

MAX_DEPTH = 4
MANY_BRANCHES = 10
PY_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
PY_SCOPES = PY_FUNCTIONS + (ast.Lambda, ast.ClassDef)
PY_LOOPS = (ast.For, ast.AsyncFor, ast.While)
PY_BRANCHES = PY_LOOPS + (ast.If, ast.IfExp, ast.ExceptHandler)
JAVA_CALL = re.compile(r"(?:(?:\bthis\s*\.\s*)|(\.)\s*|(?<![\w$]))([\w$]+)\s*\(")
JAVA_CONTROL = re.compile(r"\b(if|while|for|catch|switch|case)\b|[{};()]|"
                          r"\b([\w$]+)\s*(?:\.|::)\s*([\w$]+)(?=\s*(?:\(|[,)]))")
STORE = re.compile(r"(?:\w*(?:Mapper|Repository|Dao|DAO)|mapper|repository|dao|jdbcTemplate)")
READ = re.compile(r"(?:select|find|count|query|exists|get\w*By|listBy)\w*")
WRITE = re.compile(r"(?:insert|update|delete|save|remove|upsert|batchUpdate|batchInsert)"
                   r"(?:All|Batch\w*|By\w*|Selective|OrUpdate\w*|AndFlush|InBatch|Status\w*|State\w*)?")
ITERATOR = re.compile(r"\.\s*(forEach(?:Ordered)?|map(?:To\w+)?|flatMap|filter|peek|anyMatch|allMatch|noneMatch)\s*$")
STREAM = re.compile(r"(?:\.\s*(?:parallelStream|stream)\s*\(|\bStream\s*\.|\b\w*[sS]tream\s*\.)")
DECLARATION = re.compile(r"(?:^|[;{}(])\s*(?:final\s+)?[\w$.]+(?:<[^;{}=]+>)?"
                         r"(?:\s*\[\])?\s+([\w$]+)\s*=")


def complexity(branches, depth):
    facts = []
    if branches >= MANY_BRANCHES:
        facts.append(f"分支 {branches}")
    if depth >= MAX_DEPTH:
        facts.append(f"嵌套 {depth} 层")
    return "、".join(facts) + "，先核对职责和提前返回，避免按数字拆函数。" if facts else ""


def python_loop(parent, child):
    if isinstance(parent, PY_LOOPS):
        return child in parent.body or (isinstance(parent, ast.While) and child is parent.test)
    if isinstance(parent, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        return child is not parent.generators[0]
    return isinstance(parent, ast.comprehension) and child in parent.ifs


def python_layout(tree):
    """形参和实参只折算同组的独占续行。保留注释、空行、默认值表达式和回调内部的行。"""
    folded, references = set(), Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "__all__" for t in node.targets):
            references.update(n.value for n in ast.walk(node.value)
                              if isinstance(n, ast.Constant) and isinstance(n.value, str))
        if isinstance(node, ast.Name):
            references[node.id] += 1
        elif isinstance(node, ast.Attribute):
            references[node.attr] += 1
        if isinstance(node, ast.arguments):
            positional = node.posonlyargs + node.args
            defaults = [None] * (len(positional) - len(node.defaults)) + node.defaults
            pairs = list(zip(positional, defaults))
            if node.vararg:
                pairs.append((node.vararg, None))
            pairs.extend(zip(node.kwonlyargs, node.kw_defaults))
            if node.kwarg:
                pairs.append((node.kwarg, None))
        elif isinstance(node, ast.Call):
            items = sorted(node.args + node.keywords, key=lambda n: (n.lineno, n.col_offset))
            pairs = [(arg, None) for arg in items]
        else:
            continue
        previous_end = 0
        for arg, default in pairs:
            end = (default or arg).end_lineno
            if previous_end and previous_end < arg.lineno == end:
                folded.add(arg.lineno)
            previous_end = end
    return sorted(folded), references


def simple_python(node, statements):
    """排除改变调用约定、控制流或资源生命周期的函数。"""
    args = node.args
    if (isinstance(node, ast.AsyncFunctionDef) or args.defaults or any(args.kw_defaults)
            or args.kwarg or args.vararg):
        return False
    if not all(isinstance(stmt, (ast.Return, ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign))
               for stmt in statements):
        return False
    nodes = [element for stmt in statements for element in ast.walk(stmt)]
    if any(isinstance(n, (ast.Lambda, ast.comprehension, ast.IfExp, ast.Yield, ast.YieldFrom, ast.Await))
           for n in nodes):
        return False
    return sum(isinstance(n, ast.Call) for n in nodes) <= 2


def python_structure(node, receiver, scope, module):
    """只归属当前函数。elif 与 if 同层，内层函数单独统计。"""
    count = deepest = 0
    advice, calls = [], []
    nested = {fn.name for fn in node.body if isinstance(fn, PY_FUNCTIONS)}
    stack = [(node, 0, False)]
    while stack:
        parent, depth, loop = stack.pop()
        children = node.body if parent is node else ast.iter_child_nodes(parent)
        for child in children:
            if isinstance(child, PY_SCOPES):
                continue
            branch = isinstance(child, PY_BRANCHES) or type(child).__name__ == "match_case"
            chained = (isinstance(parent, ast.If) and isinstance(child, ast.If)
                       and child in parent.orelse and parent.col_offset == child.col_offset)
            count += int(branch)
            level = depth + int(branch and not chained)
            deepest = max(deepest, level)
            inside = loop or python_loop(parent, child)
            stack.append((child, level, inside))
            if not isinstance(child, ast.Call):
                continue
            if isinstance(child.func, ast.Name):
                name = child.func.id
                calls.append((id(node) if name in nested else module, name))
            if not isinstance(child.func, ast.Attribute):
                continue
            owner = child.func.value
            if receiver and isinstance(owner, ast.Name) and owner.id == receiver:
                calls.append((scope, child.func.attr))
            if (inside and getattr(owner, "id", getattr(owner, "attr", "")) in {"cursor", "session", "db", "connection"}
                    and child.func.attr in {"execute", "query", "scalar"}):
                advice.append((child.lineno, "疑似循环查询，核对调用次数和批量读取条件。"))
    if note := complexity(count, deepest):
        advice.append((node.lineno, note))
    return advice, tuple(calls)


def python_signature(node):
    """构建不可执行的语法树摘要，不改写原节点或字符串，不跨局部作用域猜测名称。"""
    children = list(ast.walk(node))
    if any(isinstance(n, PY_SCOPES + (ast.Nonlocal, ast.Global, ast.comprehension)) for n in children[1:]):
        return ""
    args = node.args
    names = [a.arg for a in args.posonlyargs + args.args + args.kwonlyargs]
    local = sorted((n for n in children if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)),
                   key=lambda n: (n.lineno, n.col_offset))
    names = dict.fromkeys(names + [n.id for n in local])
    aliases = {name: i for i, name in enumerate(names) if name not in ("self", "cls")}

    def signature(n):
        if isinstance(n, ast.Name) and n.id in aliases:
            return ("local", aliases[n.id], type(n.ctx).__name__)
        if isinstance(n, ast.AST):
            return (type(n).__name__, tuple((field, signature(value)) for field, value in ast.iter_fields(n)))
        if isinstance(n, list):
            return tuple(map(signature, n))
        return n

    return repr(signature(node.body))


def java_calls(owner, receiver, method, loop):
    store = STORE.fullmatch(receiver)
    query, write = store and READ.fullmatch(method), store and WRITE.fullmatch(method)
    if loop and query:
        yield "疑似循环查询，核对 SQL 次数及批量读取的权限和顺序。"
    if loop and write:
        yield "疑似循环写入，核对批量操作、失败回滚和受影响行数。"
    if owner.endswith("Controller") and (query or write):
        yield "疑似跨层访问数据，核对 Controller 到 Service 的业务边界。"
    if owner.endswith(("Service", "ServiceImpl")) and receiver.endswith("Controller"):
        yield "疑似跨层反向调用 Controller，核对服务层的依赖方向。"


def iteration_argument(source, offset):
    """普通 Optional.map 不推定为循环。流操作只跟踪当前调用括号内的回调。"""
    prefix = source[max(0, offset-1000):offset].rsplit(";", 1)[-1]
    match = ITERATOR.search(prefix)
    if not match or not (match[1].startswith("forEach") or STREAM.search(prefix)):
        return False
    return bool(re.search(r"->|::", source[offset:offset+512].split(";", 1)[0]))


def java_structure(owner, clean, start, newlines, loops):
    """while 条件和传统 for 后两段会重复执行，初始化和增强 for 的取数只执行一次。"""
    notes, blocks, arguments = [], [], []
    branches = depth = deepest = 0
    pending = None
    for token in JAVA_CONTROL.finditer(clean):
        word, receiver, method = token.groups()
        if receiver:
            line = bisect_right(newlines, start + token.start()) + 1
            loop = bisect_right(loops, start + token.start()) % 2 or any(arguments)
            notes.extend((line, msg) for msg in java_calls(owner, receiver, method, loop))
        elif token[0] == "(":
            arguments.append(iteration_argument(clean, token.start()))
        elif token[0] == ")" and arguments:
            arguments.pop()
        elif word:
            branches += int(word != "switch")
            pending = None if word == "case" else word
        elif token[0] == "{":
            blocks.append(pending)
            depth += int(bool(pending))
            deepest = max(deepest, depth)
            pending = None
        elif token[0] == "}" and blocks:
            closed = blocks.pop()
            depth -= int(bool(closed))
            pending = None
        elif not arguments:
            pending = None
    if note := complexity(branches, deepest):
        notes.append((bisect_right(newlines, start) + 1, note))
    return sorted(set(notes))


def fragments(members):
    """只比较同一作用域内可识别的调用。重名或重载方法无法唯一定位，跳过。"""
    declarations = Counter((fn.scope, fn.name) for fn in members)
    helpers = {(fn.scope, fn.name): fn for fn in members if fn.private and declarations[fn.scope, fn.name] == 1
               and (fn.single_reference or fn.end - fn.start < 4)}
    if not helpers:
        return set(), {}
    counts = Counter(key for fn in members for key in fn.calls)
    flagged, inline = set(), {}
    for parent in members:
        unique = set()
        for key in parent.calls:
            name = key[1]
            if key == (parent.scope, parent.name) or key not in helpers or counts[key] != 1:
                continue
            helper = helpers[key]
            if helper.simple or helper.end - helper.start < 4:
                unique.add(name)
            if helper.single_reference:
                inline[key] = parent
        numbered = [n for n in unique if re.fullmatch(r"_*(?:step|part|processPart|stage)_?\d+", n, re.I)]
        if len(numbered) >= 3 or len(unique) >= 5:
            flagged.add((parent.scope, parent.name, parent.start))
    return flagged, inline


def java_signature(header, clean, body, literals):
    """归一化常见声明，不改变方法名、成员名、类型、字符串、数字和操作符。"""
    if "->" in clean or "@" in body or "(" not in header:
        return ""
    params = header.partition("(")[2].partition(")")[0]
    names = [item.split()[-1] for item in params.split(",") if item.strip()]
    names.extend(DECLARATION.findall(clean))
    aliases = {name: i for i, name in enumerate(dict.fromkeys(names))}
    if not aliases:
        return ""
    tokens, pos = [], 0
    for literal in literals.finditer(body):
        tokens.extend(re.findall(r"[\w$]+|[^\s]", body[pos:literal.start()]))
        if literal[0][0] in "'\"":
            tokens.append(literal[0])
        pos = literal.end()
    tokens.extend(re.findall(r"[\w$]+|[^\s]", body[pos:]))
    return repr([aliases[t] if t in aliases and (i == 0 or tokens[i-1] != ".")
                 and tokens[i+1:i+2] != ["("] else t for i, t in enumerate(tokens)])
