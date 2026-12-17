"""统一解析测试报告和终端结果。失败、跳过及证据不完整优先于通过数量。"""
import os
from pathlib import Path
import re
from xml.etree import ElementTree

ANSI = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
SUMMARY = re.compile(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)")
GRADLE_SUMMARY = re.compile(r"(?im)^\s*(\d+) tests? completed(?:,\s*(\d+) failed)?(?:,\s*(\d+) skipped)?")
INCOMPLETE = re.compile(
    r"(?im)^\s*(?:\[(?:INFO|WARN|ERROR)\]\s*)?(?:Ran 0 tests?\b|no tests (?:ran|found|were run)\b|"
    r"tests are skipped\b|FAILED\b|OK\s*\(.*\b(?:skipped|expected failures|unexpected successes)=[1-9]\d*|"
    r"Tests?:\s*0 total\b|[#ℹ]\s+(?:skipped|todo|fail|cancelled)\s+[1-9]\d*\b|"
    r".*\b[1-9]\d* (?:tests? )?(?:failed|xfailed|xpassed|skipped|deselected|ignored|pending|filtered out|errors?)\b|"
    r"> Task [^\n]*:test SKIPPED\b|0 tests? completed\b)")


def summary_rows(text, runner=None):
    """Surefire 每个模块有逐类行与汇总行，只保留模块总计，缺汇总时才用逐类行。"""
    rows, classes = [], []
    for line in text.splitlines():
        match = SUMMARY.search(line)
        if match and runner in (None, "mvn"):
            row = tuple(map(int, match.groups()))
            if re.search(r"\s+-+\s+in\s+\S", line[match.end():]):
                classes.append(row)
            else:
                rows.append(row)
        elif runner in (None, "gradle") and (match := GRADLE_SUMMARY.match(line)):
            n, fail, skip = match.groups()
            rows.append((int(n), int(fail or 0), 0, int(skip or 0)))
    return rows or classes, classes


def totals(output, runner=None):
    rows, details = summary_rows(ANSI.sub("", output), runner)
    if not rows:
        return {}
    count, failed, errors, skipped = map(sum, zip(*rows))
    defects = failed + errors
    if details:
        defects = max(defects, sum(f+e for _, f, e, _ in details))
        skipped = max(skipped, sum(s for _, _, _, s in details))
    return dict(total=count, failed=defects, skipped=skipped, passed=count-defects-skipped)


def incomplete(output):
    text = ANSI.sub("", output)
    if INCOMPLETE.search(text):
        return True
    rows, details = summary_rows(text)
    return any(n <= 0 or f or e or s for n, f, e, s in rows+details)


PATTERNS = {
    "rulehub-selected": r"^已记录定向绿（退出码 0），通过 ([1-9]\d*) 项",
    "rulehub": r"^已记录绿（退出码 0），通过 ([1-9]\d*) 项",
    "unittest": r"^\s*Ran ([1-9]\d*) tests?\b[^\n]*\s+OK\s*$",
    "pytest": r"^[=\s]*([1-9]\d*) passed\b",
    "cargo": r"^test result: ok\. ([1-9]\d*) passed\b",
    "swift": r"\bExecuted ([1-9]\d*) tests?,? with 0 failures?\b",
}


def passed_count(exe, output, *, selected=False):
    """返回可核实的用例数。Go 的成功包不等于用例数，用 True 标记仅能证明成功。"""
    text = ANSI.sub("", output)
    if selected and exe in ("pytest", "cargo"):
        # 未选中的用例没有执行，不与选中后跳过、失败的用例混淆。
        text = re.sub(r"\b\d+ (?:deselected|filtered out)\b,?\s*", "", text)
    if incomplete(text):
        return 0
    if exe in ("dart", "flutter"):
        summary = re.search(r"(?:^|[\r\n])\s*\d+:\d+(?::\d+)? \+([1-9]\d*): All tests passed!\s*$", text)
        return int(summary[1]) if summary else 0
    if exe in ("mvn", "gradle"):
        return totals(text, exe).get("passed", 0)
    if exe in PATTERNS:
        values = [int(n) for n in re.findall(PATTERNS[exe], text, re.I | re.M)]
        if exe == "cargo":
            return sum(values)
        return values[-1] if values else 0
    if exe == "npm":
        rows = re.findall(r"(?im)^\s*Tests?:?\s+(\d+) passed(?:,\s*(\d+) total|\s*\((\d+)\))?", text)
        if rows:
            if any(not int(n) or int(total or count or n) != int(n) for n, total, count in rows):
                return 0
            return sum(int(n) for n, _, _ in rows)
        match = re.search(r"(?im)^\s*(?:(\d+) passing\b|[#ℹ]\s+pass (\d+)\b)", text)
        return int(match[1] or match[2]) if match else 0
    if exe == "go":
        return any("no tests to run" not in line for line in re.findall(r"(?m)^ok\s+\S+[^\n]*", text))
    return 0


def junit_counts(report):
    """只读本轮用例数，不保存用例名、堆栈、环境或程序输出。"""
    cases = 0
    with report.open("rb") as stream:
        for _, element in ElementTree.iterparse(stream):
            if element.tag in {"failure", "error", "skipped"}:
                raise ValueError("用例包含失败、错误或跳过")
            if element.tag == "testcase":
                cases += 1
            if element.tag != "testsuite":
                element.clear()
    if element.tag != "testsuite" or cases <= 0 or cases != int(element.get("tests", "-1")):
        raise ValueError("JUnit 用例与汇总不符")
    failures, errors, omitted = (int(element.get(key, "0")) for key in ("failures", "errors", "skipped"))
    if min(failures, errors, omitted) < 0 or failures+errors+omitted > cases:
        raise ValueError("JUnit 汇总无效")
    return cases, failures+errors, omitted


def fresh_reports(project, started_ns, runner=None):
    """仅统计本轮生成的对应工具报告。静默构建无汇总时用报告确认数量。"""
    total = failed = skipped = 0
    folders = {"mvn": ("target/surefire-reports", "target/failsafe-reports"), "gradle": ("build/test-results/test",)}
    patterns = folders.get(runner, folders["mvn"]+folders["gradle"])
    for base, dirs, _ in os.walk(os.path.realpath(project)):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".gradle", ".idea", "src", "build", "target")]
        for pattern in patterns:
            folder = Path(base) / pattern
            if not folder.is_dir() or folder.resolve() != folder.absolute():
                continue
            for report in folder.glob("TEST-*.xml"):
                if report.is_symlink() or not report.is_file() or report.stat().st_mtime_ns < started_ns:
                    continue
                try:
                    count, defects, omitted = junit_counts(report)
                except (ValueError, LookupError, ElementTree.ParseError):
                    if runner:
                        raise ValueError("本轮 JUnit 报告不完整或含失败、跳过") from None
                    return {}
                total += count
                failed += defects
                skipped += omitted
    return dict(total=total, failed=failed, skipped=skipped, passed=total-failed-skipped) if total else {}
