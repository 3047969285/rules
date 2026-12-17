"""提取独立测试命令的工程与范围，无法确认时不把它当作全套成功。"""
import os
import re
import shlex
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from .results import fresh_reports, incomplete, totals, passed_count


def is_source(path):
    name = "/" + path.replace("\\", "/").lower()
    return name.endswith((".java", "mapper.xml")) or (
        name.endswith(".xml") and any(folder in name for folder in ("/mapper/", "/mappers/")))


def is_test_file(path):
    name = "/" + path.replace("\\", "/")
    if name.endswith(".java"):
        return "/src/test/" in name or bool(re.search(r"(Test|Tests|IT)\.java$", name))
    return "/src/test/resources/" in name and project_root(path) is not None


def matches_project(root, exe):
    if not root:
        return True
    directory = Path(root)
    declared = {name for marker, tools in PROJECT_FILES.items() if (directory/marker).is_file() for name in tools}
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
        if tests and not candidate and any((Path(directory)/marker).is_file() for marker in PROJECT_FILES):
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


JAVA_TESTS = {"mvn": {"test", "verify", "install", "package"}, "gradle": {"test", "check", "build"}}
JAVA_BUILDS = {"compile", "compileJava", "classes"}.union(*JAVA_TESTS.values())


def build_project(command, cwd):
    """构建和测试使用同一工具别名与工程解析，编译另有独立目标。"""
    exe, args, cwd = parse_command(command, cwd)
    if not cwd or ALIASES.get(exe, exe) not in JAVA_TESTS:
        return None
    if any(a in NO_RUN or a in ("-v", "--fail-never", "-fn", "-m") for a in args):
        return None
    goal, cwd = java_target(exe, args, cwd, JAVA_BUILDS)
    return project_root(cwd) if goal and cwd else None


def java_scope(exe, args, cwd):
    goals = JAVA_TESTS[exe]
    if not goals.intersection(args):
        return None
    run, target = java_target(exe, args, cwd, goals)
    if not run:
        return "blocked", cwd
    suppress = ("-Dskip", "-Dmaven.test.skip", "-DtestFailureIgnore", "-Dmaven.test.failure.ignore")
    for arg in args:
        if arg.startswith(suppress) and not arg.endswith("=false"):
            return "blocked", target
        if arg.startswith(("-x", "--exclude-task")) or arg in ("-m", "-fn", "--fail-never"):
            return "blocked", target
    filters = ("-DexcludedGroups=", "-Dtest=", "-Dit.test=", "-Dgroups=", "-Dsurefire.includes=",
               "-Dsurefire.excludes=", "-Dfailsafe.includes=", "-Dfailsafe.excludes=", "-pl", "-rf",
               "--tests", "--resume-from", "--projects", "-DskipITs=")
    limited = any(a in ("-N", "--non-recursive") or a.startswith(filters) for a in args)
    return ("targeted" if limited else "full"), target


def python_scope(exe, args, cwd):
    if exe == "unittest":
        rest = iter(args[1:])
        full = (not args or args[0] == "discover") and all(
            a in ("-v", "-q", "-b", "--verbose", "--quiet", "--buffer", "--failfast", "-f") or
            (a in ("-s", "--start-directory", "-t", "--top-level-directory") and
             next(rest, "") in (".", "tests", "test", "tests/", "test/")) for a in rest)
    else:
        full = all(a in (".", "tests", "tests/", "test", "test/", "-s", "-x",
                         "--disable-warnings", "--strict-markers", "--doctest-modules")
                   or re.fullmatch(r"-[qvs]+|--(?:tb|color|capture|durations)=.+", a) for a in args)
    return ("full" if full else "targeted"), cwd


def test_subcommand(exe, args, cwd):
    """区分测试脚本和安装、构建等同工具命令。"""
    if exe == "npm" and args[:1] in (["run"], ["run-script"]):
        args = args[1:]
    if args[:1] != ["test"]:
        return None
    options = args[1:]
    if exe == "npm":
        full = not options
    elif exe in ("dart", "flutter"):
        full = options in ([], ["-r", "expanded"], ["--reporter", "expanded"])
    elif exe == "go":
        if any(a.partition("=")[0] in ("-list", "-test.list", "-n", "-c") for a in options):
            return "blocked", cwd
        full = "./..." in options and all(
            a in ("./...", "-v", "-race", "-cover", "-count=1", "-shuffle=on") or
            a.startswith(("-coverprofile=", "-timeout=", "-covermode=")) for a in options)
    elif exe == "cargo":
        full = all(a in ("--all", "--workspace", "--all-targets", "--all-features", "--release", "--locked",
                         "--offline", "--quiet", "-q", "--verbose", "-v", "--no-fail-fast") for a in options)
    else:
        return None
    return ("full" if full else "targeted"), cwd


def swift_scope(exe, args, cwd):
    if "test" not in args or (exe == "swift" and args[0] != "test"):
        return None
    if args[:2] == ["test", "list"] or "-enumerate-tests" in args:
        return "blocked", cwd
    filters = ("-run=", "-test.run=", "--filter=", "--skip", "-only-testing", "-skip-testing")
    limited = any(a.startswith(filters) or a.endswith((".js", ".ts", ".go", ".swift")) or
                  a in ("-run", "-t", "--test", "--", "--filter") for a in args)
    return ("targeted" if limited else "full"), cwd


# 按工具声明工程标记、命令别名和范围判断。运行、摘要和工程匹配共用这张表。
class Runner(NamedTuple):
    markers: tuple
    aliases: tuple
    scope: Callable


PYTHON_FILES = ("pyproject.toml", "pytest.ini")
GRADLE_FILES = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
RUNNERS = {
    "mvn": Runner(("pom.xml",), ("mvnw",), java_scope),
    "gradle": Runner(GRADLE_FILES, ("gradlew",), java_scope),
    "pytest": Runner(PYTHON_FILES, ("py.test",), python_scope),
    "unittest": Runner(PYTHON_FILES, (), python_scope),
    "npm": Runner(("package.json",), ("pnpm", "yarn"), test_subcommand),
    "go": Runner(("go.mod",), (), test_subcommand),
    "cargo": Runner(("Cargo.toml",), (), test_subcommand),
    "dart": Runner(("pubspec.yaml",), (), test_subcommand),
    "flutter": Runner(("pubspec.yaml",), (), test_subcommand),
    "swift": Runner(("Package.swift",), ("xcodebuild",), swift_scope),
}
ALIASES = {alias: name for name, tool in RUNNERS.items() for alias in tool.aliases}
MARKERS = tuple(m for name in JAVA_TESTS for m in RUNNERS[name].markers)
PROJECT_FILES = {}
for name, tool in RUNNERS.items():
    for marker in tool.markers:
        PROJECT_FILES.setdefault(marker, set()).add(name)
NO_RUN = {"--collect-only", "--co", "-h", "--help", "--version", "--dry-run", "--test-dry-run",
          "--list", "--list-tests", "--listTests", "--no-run"}
FILTER_ENV = re.compile(r"(?:^|\s)(?:PYTEST_ADDOPTS|MAVEN_ARGS|GRADLE_OPTS|GOFLAGS)=")


class TestRun(NamedTuple):
    name: str
    project: Optional[str]
    scope: str
    output_format: str


def task_run(args, cwd, filtered):
    """任务包装命令使用内层 Java 工程去重，只认外层绿阶段的成功汇总。"""
    if args[:2] not in (["task", "green"], ["task", "red"]) or "--cmd" not in args:
        return None
    if "--project" in args:
        pos = args.index("--project")+1
        if pos >= len(args):
            return None
        cwd = os.path.join(cwd or ".", os.path.expanduser(args[pos]))
    pos = args.index("--cmd")+1
    if pos >= len(args):
        return None
    inner = inspect_run(args[pos], cwd, java_only=True)
    if not inner:
        return None
    full = args[1] == "green" and inner.scope == "full" and not filtered
    return TestRun(inner.name, inner.project, "full" if full else "blocked", "rulehub")


def inspect_run(command, cwd, *, java_only=False):
    """一次识别工具、工程、范围和输出格式。非测试返回 None，无效重跑仍使旧结果失效。"""
    exe, args, cwd = parse_command(command, cwd)
    if not exe:
        return None
    python_module = re.fullmatch(r"python[0-9.]*", exe)
    if python_module:
        if args[:1] == ["-B"]:
            args = args[1:]
        if len(args) < 2 or args[0] != "-m":
            return None
        exe, args = args[1], args[2:]
    raw = command if isinstance(command, str) else " ".join(command)
    filtered = FILTER_ENV.search(raw)
    if not python_module and not java_only and exe == "rulehub":
        return task_run(args, cwd, filtered)
    name = ALIASES.get(exe, exe)
    if name not in RUNNERS or (java_only and name not in JAVA_TESTS):
        return None
    scope_for = RUNNERS[name].scope
    if python_module and scope_for is not python_scope:
        return None
    result = scope_for(exe if scope_for is swift_scope else name, args, cwd)
    if result is None:
        return None
    scope, project = result
    if any(a.partition("=")[0] in NO_RUN for a in args):
        scope = "blocked"
    elif scope == "full" and filtered:
        scope = "targeted"
    return TestRun(name, os.path.realpath(project) if project else None, scope, name)


def suite(command, cwd, *, java_only=False):
    """保留原有的 (全套候选, 工程路径) 查询接口。"""
    run = inspect_run(command, cwd, java_only=java_only)
    return (run.scope == "full", run.project) if run else (False, None)


def confirmed_result(command, output):
    run = inspect_run(command, None)
    return bool(run and run.scope != "blocked" and passed_count(run.output_format, output))
