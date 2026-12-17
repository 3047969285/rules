"""从 MyBatis XML 提取可见 SQL。整份文档与局部补丁共用 SQL 检查和源行号。"""
from bisect import bisect_right
from html import unescape
import re
from xml.parsers import expat

BLOCKS = {"select", "insert", "update", "delete", "sql"}
XML_TOKEN = re.compile(r"<!--.*?-->|<!\[CDATA\[(.*?)\]\]>|<[^<>]+>", re.S)
SQL_TOKEN = re.compile(
    r"""--[^\n]*|/\*.*?\*/|'(?:''|\\.|[^'\\])*'|"(?:""|\\.|[^"\\])*"|""" +
    r"\x60[^\x60]*\x60", re.S)
RULES = (
    (re.compile(r"\bselect\s+(?:(?:distinct|all)\s+)?(?:[\w$]+\s*\.\s*)?\*", re.I),
     "禁止 SELECT *，须显式列名"),
    (re.compile(r"\bwhere\s+1\s*=\s*1(?![\w.])", re.I), "禁止 WHERE 1=1，用 <where>"),
)
SUBSTITUTION = re.compile(r"\$\{")


def fragments(text):
    """局部编辑允许缺少父标签。忽略 XML 注释，保留 CDATA 和原始行号。"""
    start = 0
    for token in XML_TOKEN.finditer(text):
        yield unescape(text[start:token.start()])
        if token[1] is not None:
            yield token[1]
        elif token[0].startswith("<!--"):
            yield "\n" * token[0].count("\n")
        else:
            yield (" ${ " if SUBSTITUTION.search(token[0]) else " ") + "\n" * token[0].count("\n")
        start = token.end()
    yield unescape(text[start:])


COLUMN = re.compile(r"\s*(?:[\w$]+\s*\.\s*)*\*")


def resolve_includes(text, definitions, refs, namespace):
    """只展开同一份 XML 中的静态引用。限制递归和输出，不读取文件或外部实体。"""
    budget = max(65536, len(text) * 4)
    remaining = 2048

    def expand(match, seen):
        nonlocal budget, remaining
        ref = refs[int(match[1])]
        if namespace and ref.startswith(namespace + "."):
            ref = ref[len(namespace)+1:]
        value = definitions.get(ref)
        remaining -= 1
        if not value or ref in seen or len(seen) >= 16 or remaining < 0 or len(value) > budget:
            return " ; "
        budget -= len(value)
        # 展开处沿用调用行坐标。SQL 单行注释先移除，避免吞掉后面的列。
        value = SQL_TOKEN.sub(lambda m: " " if m[0].startswith("--") else m[0], value)
        return " " + marker.sub(lambda m: expand(m, seen | {ref}), value.replace("\n", " ")) + " "

    marker = re.compile(r"\x00(\d+)\x00")
    return marker.sub(lambda m: expand(m, set()), text)


def wildcard_columns(sql):
    """追踪 SELECT 列表的括号层级，排除 COUNT(*)、普通乘法与其他语句。"""
    active = set()
    depth = 0
    for m in re.finditer(r"\bselect\b|\bfrom\b|[();,]", sql, re.I):
        key = m[0].lower()
        if key == "(":
            depth += 1
        elif key == ")":
            active.discard(depth)
            depth = max(depth - 1, 0)
        elif key == ";":
            active.clear()
        elif key == "from":
            active.discard(depth)
        elif key == "select":
            active.add(depth)
        elif depth in active and COLUMN.match(sql, m.end()):
            yield m.start()


def sql_text(text):
    """只解析传入的字符串，不加载外部 DTD 或解析自定义实体。"""
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parts, refs, definitions = [], [], {}
    namespace, fragment, line = "", None, 1

    def append(value):
        nonlocal line
        extra = max(0, parser.CurrentLineNumber-line)
        parts.append("\n"*extra+value)
        line += extra+value.count("\n")

    def start(tag, attrs):
        nonlocal namespace, fragment
        if tag == "mapper":
            namespace = attrs.get("namespace", "")
        for value in attrs.values():
            if SUBSTITUTION.search(value):
                append(" ${ ")
        if tag in BLOCKS:
            append(" ; ")
            if tag == "sql" and "id" in attrs:
                fragment = attrs["id"], len(parts)
        elif tag == "include":
            append(f"\x00{len(refs)}\x00")
            refs.append(attrs.get("refid", ""))
        elif tag == "where":
            append(" WHERE ")
        else:
            append(" ")

    def end(tag):
        nonlocal fragment
        if tag == "sql" and fragment:
            name, index = fragment
            definitions[name] = "".join(parts[index:])
            fragment = None
        append(" ; " if tag in BLOCKS else " ")

    def forbid_entity(*args):
        raise ValueError("不展开 XML 自定义实体")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = append
    parser.EntityDeclHandler = forbid_entity
    try:
        doc = text if re.match(r"\s*<(?:\?xml|!DOCTYPE|mapper\b)", text) else "<fragment>"+text+"</fragment>"
        parser.Parse(doc, True)
        return resolve_includes("".join(parts), definitions, refs, namespace)
    except (expat.ExpatError, ValueError):
        return "".join(fragments(text))


def issues(text):
    raw = sql_text(text)
    # 字符串内的直接插值同样由 MyBatis 处理。保留这个检查，再排除普通 SQL 字符串和注释。
    def mask(token):
        raw = token[0]
        if raw[0] in "/-":
            return re.sub(r"[^\n]", " ", raw)
        name = "literal" if raw[0] == "'" else "alias"
        return name+"\n"*raw.count("\n")

    visible = SQL_TOKEN.sub(mask, raw)
    lines = [i for i, c in enumerate(visible) if c == "\n"]
    found = {(bisect_right(lines, pos)+1, RULES[0][1]) for pos in wildcard_columns(visible)}
    for source, checks in ((visible, RULES), (raw, ((SUBSTITUTION, "禁止 ${} 拼接，改用 #{}"),))):
        newlines = [i for i, c in enumerate(source) if c == "\n"]
        for pattern, label in checks:
            for match in pattern.finditer(source):
                found.add((bisect_right(newlines, match.start())+1, label))
    return [f"{line}: {label}" for line, label in sorted(found)]
