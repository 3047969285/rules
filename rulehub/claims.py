"""解析交付声明，按工程和测试工具核对最后一次运行。文本本身永远不提供测试证据。"""
import os
import re

from .results import passed_count
from .verification import SUITES, matches_project, parse_command, runner, suite

RUNNERS = set().union(*SUITES.values())
AFFIRMED = re.compile(
    r"测试(?:已|全部|全部已|均已|都|均|全数|全量)?通过|全部通过|全过|"
    r"(?:all\s+)?tests?\s+(?:have\s+)?passed\b", re.I)
NUMBERED = re.compile(
    r"(?<![\d.])(\d+)(?:\s*/\s*(\d+))?\s*(?:项|个|条)?\s*(?:测试用例|测试|用例|tests?)?\s*"
    r"(?:(?:全部|均|均已|已|都|全部已)\s*)?(?:通过|passed\b)|"
    r"(?:通过了?|passed)\s*(\d+)\s*(?:项|个|条)?\s*(?:测试用例|测试|用例|tests?)", re.I)
NEGATIVE = re.compile(r"(?:未|没|不|无|没有|并未|未能|无法|不能|尚未|并非|尚无|未能确认|没有证据证明)\s*$")


def claims(text):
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


def test_invocation(command):
    exe, args, _ = parse_command(command, None)
    if exe == "rulehub" and args[:2] in (["task", "green"], ["task", "red"]) and "--cmd" in args:
        pos = args.index("--cmd")+1
        return runner(args[pos]) if pos < len(args) else ""
    name = runner(command)
    if name not in RUNNERS:
        return ""
    if name in ("go", "cargo", "npm", "swift") and "test" not in args:
        return ""
    if name in ("gradle", "mvn") and not any(
            a in ("test", "check", "build", "package", "verify", "install") for a in args):
        return ""
    return name


def verify_suites(uses, succeeded, results, relevant, counts):
    """按启动顺序关联结果。每个工程每种工具只保留最后一轮，失败、未知和筛选无法被早期成功掩盖。"""
    latest = {}
    default = next(iter(relevant)) if len(relevant) == 1 else ""
    for i, call in enumerate(uses):
        if call.get("name") != "Bash":
            continue
        params = call.get("input") or {}
        command, cwd = params.get("command", ""), params.get("workdir")
        name = test_invocation(command)
        if not name:
            continue
        whole, project = suite(command, cwd)
        if not project:
            project = os.path.realpath(cwd) if cwd else default
        if relevant and (project not in relevant or i <= relevant[project]):
            continue
        uid = call.get("id")
        passed = 0
        if whole and uid in succeeded and matches_project(project, name):
            passed = passed_count(runner(command), results.get(uid, ""))
        latest[project, name] = passed
    missing = relevant.keys() - {root for root, _ in latest}
    if not latest or missing or not all(latest.values()):
        return ("改动工程有测试或回答声明了测试结果，缺少对应的全套测试成功记录。"
                "请核对命令、退出状态与数量。失败、跳过、过滤或其他工程的成功不能证明全部通过。")
    if counts:
        actual = list(latest.values())
        if any(type(n) is not int for n in actual):
            return "现有记录不能证明用例数量，请补充测试报告或省略数量。"
        if counts != [sum(actual)] and sorted(counts) != sorted(actual):
            return "声明的通过数量与本轮测试记录不一致，请核对分项和总数，避免重复累计。"
    return ""
