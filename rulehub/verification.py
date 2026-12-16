"""提取独立测试命令的工程与范围，无法确认时不把它当作全套成功。"""
import os
import re
import shlex

MARKERS = ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
SKIP = re.compile(r"(?i)^(-D(?:skipTests|maven\.test\.skip|skipITs)(?:=true)?|-Dtest=.+|-Dit\.test=.+|--tests(?:=.+)?|-x|--exclude-task(?:=.+)?|-pl|--projects(?:=.+)?|--dry-run|--collect-only|-k|-m|--filter|--fail-never|-fn|-h|--help|--version)$")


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
    filters = ("-Dgroups=", "-DexcludedGroups=", "-Dtest=", "-Dit.test=", "-DtestFailureIgnore=",
               "-Dmaven.test.failure.ignore=", "-DskipITs=", "-Dsurefire.includes=", "-pl=", "-x", "--tests=")
    full = run and not any(a in ("-N","--non-recursive","--resume-from","-rf","-Dskip") or
                           a.startswith(filters) for a in args) and not any(SKIP.match(a) or a.startswith(("-DskipTests=", "-Dmaven.test.skip="))
                           and not a.endswith("=false") for a in args)
    return full, cwd


def suite(command, cwd):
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
        if index < len(args):
            return suite(args[index], cwd)
    if exe in ("mvn", "mvnw", "gradle", "gradlew"):
        full, cwd = java_suite(exe, args, cwd)
    elif exe in ("pytest","py.test"):
        full = all(a in (".","tests","tests/","test","test/","-s","-x","--disable-warnings","--strict-markers","--doctest-modules")
                   or re.fullmatch(r"-[qvs]+|--(?:tb|color|capture|durations)=.+",a) for a in args)
    elif exe == "unittest":
        rest = iter(args[1:])
        full = (not args or args[0] == "discover") and all(
            a in ("-v","-q","-b","--verbose","--quiet","--buffer","--failfast","-f") or
            (a in ("-s","--start-directory","-t","--top-level-directory") and next(rest,"") in (".","tests","test","tests/","test/")) for a in rest)
    elif exe in ("npm","yarn","pnpm","go","swift","cargo","xcodebuild"):
        full = "test" in args and not any(
            a.startswith(("-run=", "-test.run=", "--filter=")) or a.endswith((".js",".ts",".go",".swift")) or a in ("-run","-t","--test","--") for a in args)
    else:
        return False, None
    return full and not any(SKIP.match(a) for a in args), os.path.realpath(cwd) if cwd else None


def totals(output):
    matches = re.findall(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)", output)
    if not matches:
        return {}
    count, failed, errors, skipped = map(int, matches[-1])
    return dict(total=count, failed=failed+errors, skipped=skipped, passed=count-failed-errors-skipped)
