"""解析交付声明，按工程和测试工具核对最后一次运行。文本本身永远不提供测试证据。"""
import re
from typing import NamedTuple

from .results import passed_count
from .verification import matches_project, test_attempts

AFFIRMED = re.compile(
    r"测试(?:已|全部|全部已|均已|都|均|全数|全量)?通过|全部通过|全过|"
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


def claims(text):
    text = re.sub(r"(\d+\s*(?:项|个|条)?)\s*(?:定向|局部|专项|针对性)(?:回归)?测试", r"\1 测试", text)
    text = re.sub(r"(?i)(\d+)\s+(?:targeted|focused|selected)\s+(tests?\s+passed)", r"\1 \2", text)
    clean = re.sub(r"[*\x60|✅]", " ", text)
    clean = re.sub(r"(?<=\d),(?=\d{3}\b)", "", clean)
    clean = re.sub(r"(?:测试|用例)\s*(?:结果|已|共|总计|合计)?\s*[：:]?\s*通过\s*(\d+)\s*(?:项|个|条)(?!\s*(?:测试|用例))",
                   r"测试 \1 项通过", clean)
    clean = re.sub(r"(\d+)\s*(项|个|条)\s*[，,]\s*(?=(?:全部|均|都)通过)", r"\1 \2", clean)
    counts = []
    for match in NUMBERED.finditer(clean):
        if NEGATIVE.search(clean[max(0, match.start()-10):match.start()]):
            continue
        count = int(match[1] or match[3])
        if match[2] and int(match[2]) != count:
            continue
        if count > 0:
            counts.append(count)
    explicit = any(not NEGATIVE.search(clean[max(0, m.start()-10):m.start()]) for m in AFFIRMED.finditer(clean))
    return bool(counts) or explicit, counts


def targeted_only(text):
    """只有明确限定范围的结果可以用子集作证，混合声明仍按全套核对。"""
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


def verify_suites(uses, succeeded, results, relevant, report):
    """按工程和工具核对最后一轮。定向证据不改变全套命令的判定。"""
    latest = {}
    default = next(iter(relevant)) if len(relevant) == 1 else ""
    for i, call in enumerate(uses):
        if call.get("name") != "Bash":
            continue
        params = call.get("input") or {}
        for run in test_attempts(params.get("command", ""), params.get("workdir")):
            project = run.project or default
            if relevant and (project not in relevant or i <= relevant[project]):
                continue
            uid = call.get("id")
            passed = 0
            selected = run.scope == "targeted"
            if run.scope != "blocked" and uid in succeeded and matches_project(project, run.name):
                passed = passed_count(run.output_format, results.get(uid, ""), selected=selected)
            key = project, run.name
            if passed and selected and not report.targeted:
                # 同版补测成功只保留已验证全套记录，不累加数量，不恢复失败或过期记录。
                latest.setdefault(key, 0)
            else:
                latest[key] = passed
    missing = relevant.keys() - {root for root, _ in latest}
    if not latest or missing or not all(latest.values()):
        if report.targeted:
            return "缺少改动后同工程的定向测试成功记录。请核对执行范围、退出状态和实际通过数。"
        return ("改动工程有测试或回答声明了测试结果，缺少对应的全套测试成功记录。"
                "请核对命令、退出状态与数量。失败、跳过、过滤或其他工程的成功不能证明全部通过。")
    if report.counts:
        actual = list(latest.values())
        if any(type(n) is not int for n in actual):
            return "现有记录不能证明用例数量，请补充测试报告或省略数量。"
        if report.counts != [sum(actual)] and sorted(report.counts) != sorted(actual):
            return "声明的通过数量与本轮测试记录不一致，请核对分项和总数，避免重复累计。"
    return ""
