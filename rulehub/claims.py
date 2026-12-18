"""解析交付声明，按工程和测试工具核对最后一次运行。文本本身永远不提供测试证据。"""
from collections import Counter
import os
import re
from typing import NamedTuple

from .results import passed_count
from .verification import matches_project, python_steps, test_attempts

AFFIRMED = re.compile(
    r"(?:测试|用例)(?:也|已|全部|全部已|均已|都|均|全数|全量)?(?:通过|全绿|都绿了|全部成功)|"
    r"(?:所有|全部)(?:用例|测试)(?:均|都)?(?:成功|通过)|全部通过|全过|"
    r"(?:all\s+)?tests?\s+(?:have\s+)?passed\b", re.I)
NUMBERED = re.compile(
    r"(?<![\d.])(\d+)(?:\s*/\s*(\d+))?\s*(?:项|个|条)?\s*(?:测试用例|测试|用例|tests?)?\s*"
    r"(?:(?:全部|均|均已|已|都|全部已)\s*)?(?:通过|passed\b)|"
    r"(?:通过了?|passed)\s*(\d+)\s*(?:项|个|条)?\s*(?:测试用例|测试|用例|tests?)", re.I)
NEGATIVE = re.compile(r"(?:未|没|不|无|没有|并未|未能|无法|不能|尚未|并非|尚无|未能确认|没有证据证明)\s*$")
TARGETED = re.compile(r"(?:定向|专项|局部|针对性|受影响的?|选定的?)(?:回归)?(?:测试|用例|验证)|"
                      r"\b(?:targeted|focused|selected) tests?\b", re.I)
FULL = re.compile(r"全套|全量|完整(?:测试|回归)|(?:全部|所有)(?:测试|用例)|\b(?:all tests|full suite)\b", re.I)
NOT_RUN = re.compile(r"(?:未|没(?:有)?|不)(?:再|另行)?(?:跑|做|执行|运行|进行)(?:过)?(?:全套|全量|完整)(?:回归|测试)?|"
                     r"(?:全套|全量)(?:测试|回归)?[：:\s]*(?:未|没(?:有)?)(?:跑|做|执行|运行)")


class TestReport(NamedTuple):
    counts: list
    targeted: bool
    text: str = ""


NON_RESULT = re.compile(
    r"^(?:假如|如果|若|一旦|假设|只要|待|等到|计划|要求|验收条件|举例|示例|例如|if\b|when\b)|"
    r"^(?:也|并)?(?:未|没有|没|不曾)(?:声明|声称|宣称|表示)(?:已|过)?(?:全量|全套|所有|全部|单元)?(?:测试|用例)(?:均|全部|已|都)?通过[了\s*]*$|"
    r"(?:不能|无法|未能|尚未|没有|不足以|不能据此)(?:据此|直接)?(?:说|确认|证明|表示|宣称|认定|声称|保证)|"
    r"(?:审批|评审|审核|面试|投票)(?!.*(?:测试|用例))", re.I)


def factual(text):
    """排除引用、条件和否认的分句，后面独立的成功声明仍需验证。"""
    text = re.sub(r"“[^”\n]*”|「[^」\n]*」|^[ \t]*>[^\n]*", " ", text, flags=re.M)
    parts = re.split(r"([。；;！!？?\n，,](?!\d))", text)
    return "".join(part if not NON_RESULT.search(part.lstrip(" -*#")) else " " for part in parts)


TOTAL = re.compile(r"(?:合计|累计|总计|共计|一共|共)\s*[：:]?\s*(\d+)\s*(?:项|个|条)?\s*"
                   r"(?=(?:测试|用例|通过|全部|均|都|[，。；;,\n]|$))")
CASE_LABEL = re.compile(r"(?m)(?:^|[，,。；;])[ \t]*([^\W\d][\w./-]*?)[ \t]*[：:]?[ \t]*(\d+)(?:/\2)?"
                        r"\s*(?:项|个|条)?\s*(?:测试|用例)?\s*(?:全部|均|都|已)?通过")


SEPARATE = re.compile(r"(?im)^[ \t|*]*(文档示例|doctest|随机)[^|\n，。]*?[|：: \t]+"
                      r"[* \t]*(\d+)/\2\s*(?:全部)?通过")
DOC_RESULT = re.compile(r"(?m)^(\d+) passed and 0 failed\.\s+Test passed\.$")
SAMPLE_RESULT = re.compile(r"(?m)^(\d+)\s*组[^。\n]{0,50}(?:核对|校验|验证|检查)通过[。.]?$")


def claim_text(text):
    clean = re.sub(r"[*\x60|✅]", " ", text)
    clean = re.sub(r"(?<=\d),(?=\d{3}\b)", "", clean)
    return re.sub(r"单元测试|测试用例|\b(?:unittest|pytest)\b", "测试", clean, flags=re.I)


LOCAL_ASSERTIONS = re.compile(r"(?m)(?:^|[，,。；;])([^，,。；;\n]*?)(?:(\d+)\s*(?:个|条|项)\s*)?"
                              r"断言(?:验证|核对|检查|校验)?\s*[，,：:]?\s*(全部通过|全过)")


def claims(text, *, assertions=0):
    text = re.sub(r"((?:测试|用例)\s*\d+/\d+\s*)全部成功", r"\1通过", text)
    text = re.sub(r"(\d+\s*(?:项|个|条)?)\s*(?:定向|局部|专项|针对性)(?:回归)?测试", r"\1 测试", text)
    text = re.sub(r"(?i)(\d+)\s+(?:targeted|focused|selected)\s+(tests?\s+passed)", r"\1 \2", text)
    clean = claim_text(text)
    if assertions:
        for match in reversed(list(LOCAL_ASSERTIONS.finditer(clean))):
            if re.search(r"测试|用例|单测|全套|全量|\btests?\b", match[1], re.I):
                continue
            if not match[2] or int(match[2]) == assertions:
                # 只删断言的结果动词，同句或后续的测试成功声明仍需单独核对。
                clean = clean[:match.start(3)] + clean[match.end():]
    clean = re.sub(r"(?:测试|用例)\s*(?:结果|已|共|总计|合计)?\s*[：:]?\s*通过\s*(\d+)\s*(?:项|个|条)(?!\s*(?:测试|用例))",
                   r"测试 \1 项通过", clean)
    clean = re.sub(r"(\d+)\s*(项|个|条)\s*[，,]\s*(?=(?:全部|均|都)通过)", r"\1 \2", clean)
    # “主仓 12 项，子工程 3 项，均通过”中前一项共享后面的结果动词。
    clean = re.sub(r"(\d+\s*(?:项|个|条)(?:测试|用例)?)\s*([，,])"
                   r"(?=[^，,。；;\n]{0,40}?\d+\s*(?:项|个|条)(?:测试|用例)?\s*(?:均|都|全部)?通过)",
                   r"\1通过\2", clean)
    counts = []
    for match in NUMBERED.finditer(clean):
        prefix = clean[max(0, match.start()-10):match.start()]
        if NEGATIVE.search(prefix):
            continue
        count = int(match[1] or match[3])
        if match[2] and int(match[2]) != count:
            if not re.search(r"全部|均|都", match[0]) and not re.search(r"(?:全部|所有|均|都)\s*$", prefix):
                continue
            count = -1
        counts.append(count)
    explicit = any(not NEGATIVE.search(clean[max(0, m.start()-10):m.start()]) for m in AFFIRMED.finditer(clean))
    if explicit and not counts:
        counts = [int(m[1]) for m in TOTAL.finditer(clean)]
    return bool(counts) or explicit, counts


def targeted_only(text):
    """只有明确限定范围的结果可以用子集作证，混合声明仍按全套核对。"""
    text = re.sub(r"[（(]仅(?:定向|局部|专项)[）)]", "定向测试", text)
    if not TARGETED.search(text):
        return False
    text = NOT_RUN.sub("", text)
    if FULL.search(text):
        return False
    for part in re.split(r"[。！？!?\n；;]|\.\s|(?<=通过)[，,]", text):
        scope = TARGETED.search(part)
        if scope and NEGATIVE.search(part[:scope.start()]):
            return False
        if claims(part)[0] and not scope:
            return False
    return True


def spans_projects(report, latest):
    """显式汇总和分工程声明必须核对所有涉及的运行，不能只看被编辑的父工程。"""
    if re.search(r"合计|共计|总计|(?:^|[，。\s])共\s*\d|各工程|两个工程|子工程|子模块", report.text):
        return True
    return len(AFFIRMED.findall(report.text)) > 1 or any(
        len(os.path.basename(root)) > 1 and os.path.basename(root) in report.text for root, _ in latest)


def parts_match(plain, counts, partitions):
    """分项必须来自同一次成功运行的同一层完整明细，不能仅用声明数字相加。"""
    labels = CASE_LABEL.findall(plain)
    stated = Counter(counts)
    rest = [int(n) for name, n in labels if re.search(r"原有|既有|存量|其余|剩余", name)]
    seen = set()
    for label, number in labels:
        if int(number) not in counts or label in ("测试", "用例", "共", "总计", "合计"):
            continue
        if label in seen:
            return False
        seen.add(label)
    for parts in partitions:
        expected = Counter(parts.values())
        if expected != stated:
            # “原有”可以覆盖多个完整测试类。新增各项必须有独立明细，余数只允许一项。
            if len(rest) != 1 or len(counts) < 2 or sum(counts) != sum(parts.values()):
                continue
            if stated - expected != Counter(rest):
                continue
        named = dict(parts)
        for name, size in parts.items():
            short = re.split(r"::|/|\.", name.removesuffix(".py"))[-1]
            if short not in parts:
                named[short] = size if short not in named else None
        if all(named.get(name) in (None, int(n)) for name, n in labels):
            return True
    return False


def counts_match(report, latest, groups=None, verified=None):
    """总数与分项分别比对。具名分项还要对应工程，不能只比较排序后的数字。"""
    values = list(latest.values())
    counts = report.counts.copy()
    for label, value in SEPARATE.findall(report.text):
        kind = "sample" if label == "随机" else "doc"
        if len(latest) != 1 or not verified or int(value) not in counts:
            return False
        root, _ = next(iter(latest))
        if verified.pop((root, kind), []) != [value]:
            return False
        counts.remove(int(value))
    total = sum(values)
    plain = claim_text(report.text)
    if any(int(label[1]) != total for label in TOTAL.finditer(plain)):
        return False
    if total in counts and len(counts) > 1:
        counts = [n for n in counts if n != total]
        if not counts:
            return False
    if counts != [total] and sorted(counts) != sorted(values):
        if len(latest) != 1 or not groups:
            return False
        return parts_match(plain, counts, groups.get(next(iter(latest)), ()))
    projects = {}
    for (root, _), n in latest.items():
        if root:
            projects[root] = projects.get(root, 0) + n
    if len(projects) < 2:
        return True
    for root, n in projects.items():
        name = os.path.basename(root)
        primary = all(other == root or other.startswith(root + os.sep) for other in projects)
        aliases = [re.escape(name)] if len(name) > 1 else []
        if primary:
            aliases.extend(["主仓库?", "主工程", "根工程", "父工程"])
        if not aliases:
            continue
        prefix = r"(?<![\w./-])(?:" + "|".join(aliases) + r")(?:的)?\s*(?:[：:]\s*)?"
        for part in re.finditer(prefix + r"(\d+)\s*(?:项|个|条|测试|用例|通过)", plain, re.I):
            if int(part[1]) != n:
                return False
    return True


def verify_suites(uses, succeeded, results, relevant, report):
    """按工程和工具核对最后一轮。定向证据不改变全套命令的判定。"""
    latest, groups, details = {}, {}, {}
    extra = SEPARATE.search(report.text)
    verified = {}
    default = next(iter(relevant)) if len(relevant) == 1 else ""
    for i, call in enumerate(uses):
        if call.get("name") != "Bash":
            continue
        params = call.get("input") or {}
        cmd, directory = params.get("command", ""), params.get("workdir")
        uid = call.get("id")
        output = results.get(uid, "") if uid in succeeded else ""
        if extra and (directory is None or isinstance(directory, str)):
            # 文档示例和随机验证独立核对，只取同项目本版最后一次结果，不补足测试数量。
            root = os.path.realpath(directory) if directory else default
            if i > relevant.get(root, -1):
                steps = python_steps(cmd, directory)
                for kind, pattern in (("doc", DOC_RESULT), ("sample", SAMPLE_RESULT)):
                    if kind in steps:
                        verified[root, kind] = pattern.findall(output)
        for run in test_attempts(cmd, directory):
            project = run.project or default
            if i <= relevant.get(project, -1):
                continue
            parts, cases = [], set()
            passed = 0
            selected = run.scope == "targeted"
            if run.scope != "blocked" and uid in succeeded and matches_project(project, run.name):
                passed = passed_count(run.output_format, output, selected=selected,
                                      groups=parts, identities=cases)
            key = project, run.name
            if run.output_format.endswith("-repeat") and (not cases or cases != details.get(key)):
                passed = 0
            if passed and selected and not report.targeted:
                # 同版补测成功只保留已验证全套记录，不累加数量，不恢复失败或过期记录。
                latest.setdefault(key, 0)
            else:
                latest[key] = passed
                groups[key] = parts
                details[key] = cases if passed else set()
    missing = relevant.keys() - {root for root, _ in latest}
    if relevant and len(report.counts) <= 1 and not spans_projects(report, latest):
        latest = {key: n for key, n in latest.items() if key[0] in relevant}
    if not latest or missing or not all(latest.values()):
        if report.targeted:
            return "缺少改动后同工程的定向测试成功记录。请核对执行范围、退出状态和实际通过数。"
        return ("改动工程有测试或回答声明了测试结果，缺少对应的全套测试成功记录。"
                "请核对命令、退出状态与数量。失败、跳过、过滤或其他工程的成功不能证明全部通过。")
    if report.counts:
        actual = list(latest.values())
        if any(type(n) is not int for n in actual):
            return "现有记录不能证明用例数量，请补充测试报告或省略数量。"
        if not counts_match(report, latest, groups, verified):
            return "声明的通过数量与本轮测试记录不一致，请核对分项和总数，避免重复累计。"
    return ""
