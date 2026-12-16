"""提取独立测试命令的工程与范围，无法确认时不把它当作全套成功。"""
import os
import re
import shlex
from pathlib import Path
from xml.etree import ElementTree

MARKERS = ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
SKIP = re.compile(r"(?i)^(-D(?:skipTests|maven\.test\.skip|skipITs)(?:=true)?|-Dtest=.+|-Dit\.test=.+|--tests(?:=.+)?|-x|--exclude-task(?:=.+)?|-pl|--projects(?:=.+)?|--dry-run|--collect-only|-k|-m|--filter|--fail-never|-fn|-h|--help|--version)$")


def is_source(path):
    name = "/" + path.replace("\\", "/").lower()
    return name.endswith((".java", "mapper.xml")) or (
        name.endswith(".xml") and any(folder in name for folder in ("/mapper/", "/mappers/")))


def is_test_file(path):
    name = "/" + path.replace("\\", "/")
    if name.endswith(".java"):
        return "/src/test/" in name or bool(re.search(r"(Test|Tests|IT)\.java$", name))
    return "/src/test/resources/" in name and project_root(path) is not None


def project_root(path, *, tests=False):
    """源码、任务与构建共用工程边界。Java 工程标记优先于 src/test。"""
    directory = os.path.realpath(path)
    if not os.path.isdir(directory):
        directory = os.path.dirname(directory)
    candidate = None
    while directory != os.path.dirname(directory):
        if any(os.path.isfile(os.path.join(directory, name)) for name in MARKERS):
            return directory
        if tests and not candidate and any(os.path.isdir(os.path.join(directory, name))
                                           for name in ("tests", "test", "__tests__")):
            candidate = directory
        if os.path.exists(os.path.join(directory, ".git")) or directory == os.path.realpath(os.path.expanduser("~")):
            break
        directory = os.path.dirname(directory)
    return candidate


def java_suite(exe, args, cwd):
    maven = exe.startswith("mvn")
    options = ("-f", "--file") if maven else ("-p", "--project-dir")
    goals = {"test","verify","install","package"} if maven else {"test","check","build"}
    rest, run = iter(args), False
    for a in rest:
        key, eq, val = a.partition("=")
        if key in options:
            target = val if eq else next(rest, "")
            if not target:
                return False, None
            cwd = os.path.join(cwd or ".", os.path.expanduser(target))
            if maven and cwd.endswith(".xml"):
                cwd = os.path.dirname(cwd)
        elif a in goals:
            run = True
    filters = ("-DexcludedGroups=", "-Dtest=", "-Dit.test=", "-DtestFailureIgnore=",
               "-Dmaven.test.failure.ignore=", "-DskipITs=", "-Dsurefire.includes=", "-pl=", "-x", "--tests=", "--resume-from=", "-rf=", "-Dgroups=")
    full = run and not any(a in ("-N","--non-recursive","--resume-from","-rf","-Dskip") or
                           a.startswith(filters) for a in args) and not any(SKIP.match(a) or a.startswith(("-DskipTests=", "-Dmaven.test.skip="))
                           and not a.endswith("=false") for a in args)
    return full, cwd


def suite(command, cwd, *, java_only=False):
    """返回 (是否全套候选, 真实工作目录)。不执行命令。"""
    if not isinstance(command, str) or "\n" in command.strip():
        return False, None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        args = list(lexer)
    except ValueError:
        return False, None
    if len(args) > 3 and args[0] == "cd" and args[2] == "&&":
        cwd = os.path.join(cwd or ".", os.path.expanduser(args[1]))
        args = args[3:]
    while args and re.match(r"^[A-Za-z_]\w*=", args[0]):
        args.pop(0)
    if not args or any(re.fullmatch("[();&|<>]+", a) for a in args):
        return False, None
    exe = os.path.basename(args.pop(0)).removesuffix(".cmd").removesuffix(".bat")
    if re.fullmatch(r"python[0-9.]*", exe) and args[:1] == ["-B"]:
        args.pop(0)
    if re.fullmatch(r"python[0-9.]*", exe) and len(args) >= 2 and args[0] == "-m":
        exe, args = args[1], args[2:]
    if exe == "rulehub" and args[:2] == ["task", "green"] and "--cmd" in args:
        index = args.index("--cmd")+1
        if index < len(args) and not java_only:
            return suite(args[index], cwd, java_only=True)
    if exe in ("mvn", "mvnw", "gradle", "gradlew"):
        full, cwd = java_suite(exe, args, cwd)
    elif java_only:
        return False, None
    elif exe in ("pytest","py.test"):
        full = all(a in (".","tests","tests/","test","test/","-s","-x","--disable-warnings","--strict-markers","--doctest-modules")
                   or re.fullmatch(r"-[qvs]+|--(?:tb|color|capture|durations)=.+",a) for a in args)
    elif exe == "unittest":
        rest = iter(args[1:])
        full = (not args or args[0] == "discover") and all(
            a in ("-v","-q","-b","--verbose","--quiet","--buffer","--failfast","-f") or
            (a in ("-s","--start-directory","-t","--top-level-directory") and next(rest,"") in (".","tests","test","tests/","test/")) for a in rest)
    elif exe in ("npm","yarn","pnpm"):
        full = args in (["test"], ["run", "test"], ["run-script", "test"])
    elif exe in ("go","swift","cargo","xcodebuild"):
        full = (args[:1] == ["test"] or exe == "xcodebuild" and "test" in args) and not any(
            a.startswith(("-run=", "-test.run=", "--filter=")) or a.endswith((".js",".ts",".go",".swift")) or a in ("-run","-t","--test","--") for a in args)
    else:
        return False, None
    return full and not any(SKIP.match(a) for a in args), os.path.realpath(cwd) if cwd else None


SUMMARY = re.compile(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)")
INCOMPLETE = re.compile(
    r"(?im)^\s*(?:\[(?:INFO|WARN|ERROR)\]\s*)?(?:Ran 0 tests?\b|no tests (?:ran|found|were run)\b|"
    r"tests are skipped\b|FAILED \(|.*\b[1-9]\d* (?:tests? )?(?:failed|skipped|deselected)\b|"
    r"> Task [^\n]*:test SKIPPED\b|0 tests? completed\b)")


def totals(output):
    """取汇总行，前面模块的失败或跳过也必须保留。"""
    rows = [tuple(map(int, row)) for row in SUMMARY.findall(output)]
    if not rows:
        return {}
    count, failed, errors, skipped = rows[-1]
    return dict(total=count, failed=max(f + e for _, f, e, _ in rows),
                skipped=max(s for _, _, _, s in rows), passed=count-failed-errors-skipped)


def incomplete(output):
    counts = totals(output)
    return bool(INCOMPLETE.search(output) or counts and (
        counts["failed"] or counts["skipped"] or counts["passed"] <= 0))


def fresh_reports(project, started_ns):
    """静默构建仅取本轮标准测试报告的根节点计数，校验完整性，不记录用例详情。"""
    total = failed = skipped = 0
    for base, dirs, _ in os.walk(os.path.realpath(project)):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".gradle", ".idea", "src", "build", "target")]
        for pattern in ("target/surefire-reports", "target/failsafe-reports", "build/test-results/test"):
            folder = Path(base) / pattern
            if not folder.is_dir() or folder.resolve() != folder.absolute():
                continue
            for report in folder.glob("TEST-*.xml"):
                if report.is_symlink() or not report.is_file() or report.stat().st_mtime_ns < started_ns:
                    continue
                try:
                    cases, defects = 0, False
                    with report.open("rb") as stream:
                        for _, element in ElementTree.iterparse(stream):
                            if element.tag == "testcase":
                                cases += 1
                            if element.tag in {"failure", "error", "skipped"}:
                                defects = True
                            if element.tag != "testsuite":
                                element.clear()
                    if element.tag != "testsuite" or cases != int(element.get("tests", "-1")):
                        return {}
                    count, failures, errors, omitted = (int(element.get(key, "0")) for key in
                                                       ("tests", "failures", "errors", "skipped"))
                    if defects or min(count, failures, errors, omitted) < 0:
                        return {}
                    total += count
                    failed += failures + errors
                    skipped += omitted
                except (ValueError, LookupError, ElementTree.ParseError):
                    return {}
    return dict(total=total, failed=failed, skipped=skipped, passed=total-failed-skipped) if total else {}
