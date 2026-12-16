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


def sql_text(text):
    """只解析传入的字符串，不加载外部 DTD 或解析自定义实体。"""
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parts = []
    line = 1

    def append(value):
        nonlocal line
        extra = max(0, parser.CurrentLineNumber-line)
        parts.append("\n"*extra+value)
        line += extra+value.count("\n")

    def start(tag, attrs):
        for value in attrs.values():
            if SUBSTITUTION.search(value):
                append(" ${ ")
        if tag in BLOCKS or tag == "include":
            append(" ; ")
        elif tag == "where":
            append(" WHERE ")
        else:
            append(" ")

    def forbid_entity(*args):
        raise ValueError("不展开 XML 自定义实体")

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda tag: append(" ; " if tag in BLOCKS else " ")
    parser.CharacterDataHandler = append
    parser.EntityDeclHandler = forbid_entity
    try:
        doc = text if re.match(r"\s*<(?:\?xml|!DOCTYPE|mapper\b)", text) else "<fragment>"+text+"</fragment>"
        parser.Parse(doc, True)
        return "".join(parts)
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
    found = set()
    for source, checks in ((visible, RULES), (raw, ((SUBSTITUTION, "禁止 ${} 拼接，改用 #{}"),))):
        newlines = [i for i, c in enumerate(source) if c == "\n"]
        for pattern, label in checks:
            for match in pattern.finditer(source):
                found.add((bisect_right(newlines, match.start())+1, label))
    return [f"{line}: {label}" for line, label in sorted(found)]
