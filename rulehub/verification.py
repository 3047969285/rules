"""提取独立测试命令的工程与范围，无法确认时不把它当作全套成功。"""
import os
import re
import shlex
from pathlib import Path
from .results import fresh_reports, incomplete, totals, passed_count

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


SUITES = {
    "pom.xml": {"mvn"}, "build.gradle": {"gradle"}, "build.gradle.kts": {"gradle"},
    "settings.gradle": {"gradle"}, "settings.gradle.kts": {"gradle"},
    "pyproject.toml": {"pytest", "unittest"}, "pytest.ini": {"pytest", "unittest"},
    "package.json": {"npm"}, "go.mod": {"go"}, "Cargo.toml": {"cargo"}, "Package.swift": {"swift"},
    "pubspec.yaml": {"dart", "flutter"},
}


RUNNERS = set().union(*SUITES.values())
JAVA_GOALS = {"mvn": {"test", "verify", "install", "package"}, "gradle": {"test", "check", "build"}}


def matches_project(root, exe):
    if not root:
        return True
    directory = Path(root)
    declared = {name for marker, runners in SUITES.items() if (directory/marker).is_file() for name in runners}
    if (directory/"tests").is_dir() and any((directory/"tests").glob("*.py")):
        declared.update(("pytest", "unittest"))
    return not declared or exe in declared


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
        if tests and not candidate and any((Path(directory)/marker).is_file() for marker in SUITES):
            candidate = directory
        if os.path.exists(os.path.join(directory, ".git")) or directory == os.path.realpath(os.path.expanduser("~")):
            break
        directory = os.path.dirname(directory)
    return candidate


def parse_command(command, cwd):
    """编译和测试共用单条命令边界。保留原工作目录，拒绝复合命令。"""
    if isinstance(command, list):
        if not all(isinstance(arg, str) for arg in command):
            return "", [], None
        command = command[-1] if len(command) == 3 and command[1] in ("-c", "-lc") else shlex.join(command)
    if not isinstance(command, str) or "\x00" in command or "\n" in command.strip():
        return "", [], None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        args = list(lexer)
    except ValueError:
        return "", [], None
    if len(args) > 3 and args[0] == "cd" and args[2] == "&&":
        cwd = os.path.join(cwd or ".", os.path.expanduser(args[1]))
        args = args[3:]
    while args and re.match(r"^[A-Za-z_]\w*=", args[0]):
        args.pop(0)
    if not args or any(re.fullmatch("[();&|<>]+", a) for a in args):
        return "", [], None
    exe = os.path.basename(args.pop(0)).removesuffix(".cmd").removesuffix(".bat")
    return exe, args, cwd


def java_target(exe, args, cwd, goals):
    """解析 Maven、Gradle 工程选项及实际目标，选项中的路径不能充当构建目标。"""
    maven = exe.startswith("mvn")
    options = ("-f", "--file") if maven else ("-p", "--project-dir")
    rest, run = iter(args), False
    for a in rest:
        key, eq, val = a.partition("=")
        if a.startswith(options[0]) and key not in options:
            if maven and a in ("-fae", "-ff", "-fn"):
                continue
            return False, None
        if key in options:
            target = val if eq else next(rest, "")
            if not target:
                return False, None
            cwd = os.path.join(cwd or ".", os.path.expanduser(target))
            if maven and cwd.endswith(".xml"):
                cwd = os.path.dirname(cwd)
        elif a in goals:
            run = True
    return run, cwd


def java_suite(exe, args, cwd):
    goals = JAVA_GOALS["mvn" if exe.startswith("mvn") else "gradle"]
    run, cwd = java_target(exe, args, cwd, goals)
    filters = ("-DexcludedGroups=", "-Dtest=", "-Dit.test=", "-DtestFailureIgnore=",
               "-Dmaven.test.failure.ignore=", "-DskipITs=", "-Dsurefire.includes=", "-Dsurefire.excludes=", "-Dfailsafe.includes=",
               "-Dfailsafe.excludes=", "-pl", "-rf", "--test-dry-run", "-x", "--tests=", "--resume-from=", "-rf=", "-Dgroups=")
    full = run and not any(a in ("-N","--non-recursive","--resume-from","-rf","-Dskip") or
                           a.startswith(filters) for a in args) and not any(SKIP.match(a) or a.startswith(("-DskipTests=", "-Dmaven.test.skip="))
                           and not a.endswith("=false") for a in args)
    return full, cwd if run else None


def runner(command):
    exe, args, _ = parse_command(command, None)
    if re.fullmatch(r"python[0-9.]*", exe) and "-m" in args:
        pos = args.index("-m")+1
        exe = args[pos] if pos < len(args) else ""
    return {"mvnw": "mvn", "gradlew": "gradle", "py.test": "pytest", "pnpm": "npm",
            "yarn": "npm", "xcodebuild": "swift"}.get(exe, exe)


def test_invocation(command):
    """返回工具和定向执行资格。未执行、只列举或忽略失败的命令不能成为新证据。"""
    exe, args, _ = parse_command(command, None)
    if exe == "rulehub" and args[:2] in (["task", "green"], ["task", "red"]) and "--cmd" in args:
        pos = args.index("--cmd")+1
        return (runner(args[pos]) if pos < len(args) else ""), False
    name = runner(command)
    if name not in RUNNERS:
        return "", False
    if name in ("dart", "flutter", "go", "cargo", "swift", "npm") and "test" not in args:
        return "", False
    if name == "npm" and args[:1] != ["test"] and args[:2] not in (["run", "test"], ["run-script", "test"]):
        return name, False
    if name in ("dart", "flutter", "go", "cargo") and args[:1] != ["test"]:
        return name, False
    if name in ("mvn", "gradle") and not any(a in JAVA_GOALS[name] for a in args):
        return "", False
    blocked = {"--collect-only", "--co", "-h", "--help", "--version", "--dry-run", "--test-dry-run",
               "--list", "--list-tests", "--listTests", "--fail-never", "-fn", "--no-run"}
    suppress = ("-Dskip", "-Dmaven.test.skip", "-DtestFailureIgnore", "-Dmaven.test.failure.ignore")
    if name in ("mvn", "gradle"):
        blocked.update(("-x", "--exclude-task"))
    selected = not any(a.split("=")[0] in blocked or a.startswith(suppress) and not a.endswith("=false")
                       for a in args)
    return name, selected


def suite(command, cwd, *, java_only=False):
    """返回 (是否全套候选, 真实工作目录)。不执行命令。"""
    exe, args, cwd = parse_command(command, cwd)
    if re.fullmatch(r"python[0-9.]*", exe) and args[:1] == ["-B"]:
        args.pop(0)
    if re.fullmatch(r"python[0-9.]*", exe) and len(args) >= 2 and args[0] == "-m":
        exe, args = args[1], args[2:]
    if exe == "rulehub" and args[:2] == ["task", "green"] and "--cmd" in args:
        index = args.index("--cmd")+1
        if "--project" in args:
            pos = args.index("--project")+1
            if pos >= len(args):
                return False, None
            cwd = os.path.join(cwd or ".", os.path.expanduser(args[pos]))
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
    elif exe in ("dart", "flutter"):
        full = args[:1] == ["test"] and args[1:] in ([], ["-r", "expanded"], ["--reporter", "expanded"])
    elif exe == "go":
        full = args[:1] == ["test"] and "./..." in args and all(
            a in ("./...", "-v", "-race", "-cover", "-count=1", "-shuffle=on") or
            a.startswith(("-coverprofile=", "-timeout=", "-covermode=")) for a in args[1:])
    elif exe == "cargo":
        full = args[:1] == ["test"] and all(a in (
            "--all", "--workspace", "--all-targets", "--all-features", "--release", "--locked",
            "--offline", "--quiet", "-q", "--verbose", "-v", "--no-fail-fast") for a in args[1:])
    elif exe in ("swift", "xcodebuild"):
        full = (args[:1] == ["test"] or exe == "xcodebuild" and "test" in args) and not any(
            a.startswith(("-run=", "-test.run=", "--filter=", "--skip", "-only-testing", "-skip-testing")) or a.endswith((".js",".ts",".go",".swift")) or a in ("-run","-t","--test","--","--filter","--list-tests") for a in args)
    else:
        return False, None
    env = r"(?:^|\s)(?:PYTEST_ADDOPTS|MAVEN_ARGS|GRADLE_OPTS|GOFLAGS)="
    filtered = re.search(env, command if isinstance(command, str) else " ".join(command)) if exe else None
    full = full and not filtered and not any(SKIP.match(a) for a in args)
    return bool(full), os.path.realpath(cwd) if cwd else None


def confirmed_result(command, output):
    return bool(passed_count(runner(command), output))
