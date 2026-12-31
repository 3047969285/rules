"""提取独立测试命令的工程与范围，无法确认时不把它当作全套成功。"""
import os
import re
import shlex
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from .results import fresh_reports, incomplete, totals, passed_count


def is_source(path, text=""):
    """工程识别、阶段校验及编译检查共用同一个 Mapper 边界。"""
    name = "/" + path.replace("\\", "/").lower()
    if name.endswith((".java", "mapper.xml")):
        return True
    if not name.endswith(".xml"):
        return False
    if any(folder in name for folder in ("/mapper/", "/mappers/")):
        return True
    if not text and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as stream:
                text = stream.read(16384)
        except OSError:
            return False
    return bool(re.search(r"<mapper(?:\s|>)", re.sub(r"<!--.*?-->", "", text, flags=re.S)))


def is_test_file(path):
    """只以工程内的测试源集确认测试身份，名称不能豁免生产检查。"""
    real = os.path.realpath(os.fspath(path).replace("\\", "/"))
    if "/src/test/" not in real.replace("\\", "/"):
        return False
    root = project_root(real)
    name = (os.path.relpath(real, root) if root else real).replace("\\", "/")
    source = re.search(r"(?:^|/)src/(main|test)/(.+)$", name)
    if not source or source[1] != "test":
        return False
    return name.endswith(".java") or (root is not None and source[2].startswith("resources/"))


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
        if tests and not candidate:
            folder = Path(directory)
            if any((folder/marker).is_file() for marker in PROJECT_FILES):
                candidate = directory
            elif (folder.name not in ("tests", "test") and not (folder/"__init__.py").is_file()
                  and any(folder.glob("test_*.py"))):
                candidate = directory
        if os.path.exists(os.path.join(directory, ".git")) or directory == os.path.realpath(os.path.expanduser("~")):
            break
        directory = os.path.dirname(directory)
    return candidate


EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
PYTHON = re.compile(r"(?:python(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?", re.I)
PYTHON_FLAGS = re.compile(r"-[BESsIPuqv]+")
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}


def command_text(command):
    """原生参数数组只在真实 shell 调用时解包，python -c 的内容不能当成命令。"""
    if not isinstance(command, list):
        return command
    if not all(isinstance(arg, str) for arg in command):
        return ""
    if len(command) == 3 and command[1] in ("-c", "-lc") and os.path.basename(command[0]) in SHELLS:
        return command[-1]
    return shlex.join(command)


def parse_command(command, cwd):
    """编译和测试共用单条命令边界。保留原工作目录，拒绝复合命令。"""
    command = command_text(command)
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
    if args and os.path.basename(args[0]) == "env":
        args.pop(0)
    while args and re.match(r"^[A-Za-z_]\w*=", args[0]):
        args.pop(0)
    if len(args) > 2 and os.path.basename(args[0]) in ("uv", "poetry", "pipenv") and args[1] == "run":
        args = args[2:]
    if not args or any(re.fullmatch("[();&|<>]+", a) for a in args):
        return "", [], None
    exe = os.path.basename(args.pop(0)).removesuffix(".cmd").removesuffix(".bat")
    return exe, args, cwd


def java_target(exe, args, cwd, goals):
    """解析 Maven、Gradle 工程选项及实际目标，选项中的路径不能充当构建目标。"""
    maven = exe.startswith("mvn")
    options = ("-f", "--file") if maven else ("-p", "--project-dir")
    values = ({"-P", "--activate-profiles", "-s", "--settings", "-gs", "--global-settings",
               "-l", "--log-file", "-T", "--threads", "-pl", "--projects", "-rf", "--resume-from",
               "-t", "--toolchains", "-D", "--define", "-b", "--builder"} if maven else
              {"-x", "--exclude-task", "-I", "--init-script", "--tests", "--group", "--task",
               "--console", "--warning-mode", "--max-workers", "-g", "--gradle-user-home"})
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
        elif a in values:
            if not next(rest, ""):
                return False, None
        elif a in goals:
            run = True
    return run, cwd


JAVA_TESTS = {"mvn": {"test", "verify", "install", "package"}, "gradle": {"test", "check", "build"}}
JAVA_BUILDS = {"mvn": JAVA_TESTS["mvn"] | {"compile", "test-compile"},
               "gradle": {"compileJava", "classes", "test", "build", "check"}}
JAVA_LIMITS = ("-pl", "-rf", "--resume-from", "--projects", "-x", "--exclude-task",
               "-Dmaven.main.skip", "-Dmaven.compiler.skip")


def build_project(command, cwd, output=""):
    """编译证据按对应构建器判定。参数、排除任务和裁剪模块不充当全工程编译。"""
    exe, args, cwd = parse_command(command, cwd)
    name = ALIASES.get(exe, exe)
    if not cwd:
        return None
    if name == "rulehub" and args[:2] == ["task", "green"]:
        run = task_run(args, cwd, False)
        if not run or run.scope == "blocked":
            return None
        if "--project" in args:
            cwd = os.path.join(cwd, os.path.expanduser(args[args.index("--project")+1]))
        return build_project(args[args.index("--cmd")+1], cwd, output)
    if name not in JAVA_BUILDS:
        return None
    for a in args:
        if a.partition("=")[0] in NO_RUN or a in ("-v", "--fail-never", "-fn", "-m", "-N", "--non-recursive"):
            return None
        if a.startswith(JAVA_LIMITS) and not (a.startswith("-D") and a.endswith("=false")):
            return None
    goals = JAVA_BUILDS[name]
    if name == "gradle" and "check" in args and not re.search(
            r"(?m)^> Task (?:[^\s:]*:)+compileJava(?: UP-TO-DATE| FROM-CACHE)?[ \t]*$", output):
        goals = goals - {"check"}
    goal, target = java_target(name, args, cwd, goals)
    root = project_root(target) if goal and target else None
    return root if root and matches_project(root, name) else None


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
        args = [arg for arg in args if arg not in ("-v", "-q", "--verbose", "--quiet", "-b", "--buffer", "-f", "--failfast")]
        rest = iter(args[1:])
        full = (not args or args[0] == "discover") and all(
            a in ("-v", "-q", "-b", "--verbose", "--quiet", "--buffer", "--failfast", "-f") or
            (a in ("-s", "--start-directory", "-t", "--top-level-directory") and
             next(rest, "") in (".", "tests", "test", "tests/", "test/")) for a in rest)
    else:
        full = all(a in (".", "tests", "tests/", "test", "test/", "-s", "-x",
                         "--disable-warnings", "--strict-markers", "--doctest-modules")
                   or re.fullmatch(r"-[qvs]+|-r[aAfEsxXpP]+|--maxfail=\d+|--(?:tb|color|capture|durations)=.+", a)
                   for a in args)
    return ("full" if full else "targeted"), cwd


def test_subcommand(exe, args, cwd):
    """区分测试脚本和安装、构建等同工具命令。"""
    if exe == "npm" and args[:1] in (["run"], ["run-script"]):
        args = args[1:]
    if args[:1] != ["test"]:
        return None
    options = args[1:]
    if exe == "npm":
        full = options in ([], ["--", "--runInBand"])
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
    if args.count("--cmd") != 1 or args.count("--project") > 1:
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
    scope = inner.scope if args[1] == "green" and not filtered else "blocked"
    return TestRun(inner.name, inner.project, scope, "rulehub" if scope == "full" else "rulehub-selected")


def inspect_run(command, cwd, *, java_only=False):
    """一次识别工具、工程、范围和输出格式。非测试返回 None，无效重跑仍使旧结果失效。"""
    exe, args, cwd = parse_command(command, cwd)
    if not exe:
        return None
    python_module = PYTHON.fullmatch(exe)
    disabled = False
    if python_module:
        if exe.lower() in ("py", "py.exe") and args and re.fullmatch(r"-3(?:\.\d+)?", args[0]):
            args = args[1:]
        while args and args[0] != "-m":
            flag, args = args[0], args[1:]
            if flag in ("-W", "-X") and args and not args[0].startswith("-"):
                args = args[1:]
            elif re.fullmatch(r"-[WX].+", flag) or PYTHON_FLAGS.fullmatch(flag):
                continue
            elif re.fullmatch(r"-[BESsIPuqvO]+", flag):
                disabled = True
            else:
                return None
        if len(args) < 2:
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
    if disabled or any(a.partition("=")[0] in NO_RUN for a in args):
        scope = "blocked"
    elif scope == "full" and filtered:
        scope = "targeted"
    return TestRun(name, os.path.realpath(project) if project else None, scope, name)


HEREDOC = re.compile(r"""([\w./-]+(?: +-[BESsIPuqv]+)*) +- +<<\s*(['"])(\w+)\2""")


def python_steps(command, cwd):
    """只识别同一解释器的一组受限操作。引用的 here-document 视为数据，绝不执行记录。"""
    command = command_text(command)
    if not isinstance(command, str):
        return []
    line, _, body = command.strip().partition("\n")
    stdin, prefix = None, ""
    if body:
        prefix, _, header = line.rpartition("&&")
        match = HEREDOC.fullmatch(header.strip())
        if not match:
            return []
        _, separator, suffix = ("\n" + body + "\n").partition("\n" + match[3] + "\n")
        if not separator or (prefix and suffix.strip()):
            return []
        stdin = match[1].split()
        line = prefix or suffix.strip()
    if line and not re.fullmatch(r"[\w./ =-]+(?:&&[\w./ =-]+)*", line):
        return []
    steps = [part.split() for part in line.split("&&")] if line else []
    if stdin:
        steps.insert(len(steps) if prefix else 0, stdin)
    if not steps or not all(steps) or not PYTHON.fullmatch(os.path.basename(steps[0][0])):
        return []
    actions = []
    for step in steps:
        if step[0] in ("ls", "pwd") and actions and all(re.fullmatch("-[alhA]+", a) for a in step[1:]):
            actions.append("view")
            continue
        if step[0] != steps[0][0]:
            return []
        if step is stdin:
            actions.append("sample")
            continue
        if candidate := inspect_run(step, cwd):
            if candidate.name not in ("unittest", "pytest") or candidate.scope != "full":
                return []
            actions.append(candidate)
            continue
        args = [x for x in step[1:] if not PYTHON_FLAGS.fullmatch(x)]
        doc = args[:2] == ["-m", "doctest"]
        files = args[2:] if doc else args
        if len(files) != 1 or not re.fullmatch(r"[\w./][\w./-]*\.py", files[0]):
            return []
        actions.append("doc" if doc else "sample")
    return actions


def test_attempts(command, cwd):
    """普通复合命令只标记重跑。受限的 Python 组合还需完整的逐项结果才能采信。"""
    direct = inspect_run(command, cwd)
    if direct:
        yield direct
        return
    command = command_text(command)
    if not isinstance(command, str) or not re.search(r"[;&|<>\n]", command):
        return
    steps = python_steps(command, cwd)
    tests = [step for step in steps if isinstance(step, TestRun)]
    if len(steps) > 1 and len(tests) == 1:
        test = tests[0]
        position = "first" if steps[0] == test else "tail" if steps[-1] == test else "repeat"
        yield test._replace(output_format=f"{test.name}-{position}")
        return
    try:
        lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        pieces = list(lexer)
    except ValueError:
        return
    args = []
    for token in [*pieces, ";"]:
        if not re.fullmatch(r"[;&|<>()]+", token):
            args.append(token)
            continue
        if len(args) == 2 and args[0] == "cd":
            cwd = os.path.join(cwd or ".", os.path.expanduser(args[1]))
        elif args:
            run = inspect_run(args, cwd)
            if run:
                yield run._replace(scope="blocked")
        args.clear()


def review_runs(uses, succeeded, results):
    """仅向获授权的复核提供命令及本版结果。按工程和运行器去重，不读取回复。"""
    names, latest, details, finished = {}, {}, {}, {}
    for use in uses:
        uid, params = use["id"], use["input"]
        if use["name"] != "Bash":
            path = params.get("file_path")
            if use["name"] not in EDIT_TOOLS or uid not in succeeded or not isinstance(path, str) or "\0" in path:
                continue
            root = project_root(path, tests=True) or os.path.dirname(os.path.realpath(path))
            # 未知工程的测试无法排除本次写入。其他工程仍可独立验证。
            for project in (root, None):
                finished[project] = max(finished.get(project, 0), use.get("completed", 0))
            for key in [k for k in latest if k[0] in (None, root)]:
                del latest[key]
                details.pop(key, None)
            continue
        for run in test_attempts(params.get("command"), params.get("workdir")):
            names.setdefault(uid, run.name)
            key = run.project, run.name
            cases = set()
            count = 0
            fresh = not finished.get(run.project) or use.get("invoked", 0) > finished[run.project]
            if fresh and run.scope != "blocked" and uid in succeeded and matches_project(*key):
                count = passed_count(run.output_format, results.get(uid, ""),
                                     selected=run.scope == "targeted", identities=cases)
            if run.output_format.endswith("-repeat") and (not cases or cases != details.get(key)):
                count = 0
            if not count:
                latest.pop(key, None)
                details.pop(key, None)
            elif run.scope == "full" or key not in latest or latest[key][1] != "full":
                # 同版补测成功不覆盖全套，失败或未结束的重跑使旧结果失效。
                latest[key] = uid, run.scope, count
                details[key] = cases
    return names, latest


def suite(command, cwd, *, java_only=False):
    """保留原有的 (全套候选, 工程路径) 查询接口。"""
    run = inspect_run(command, cwd, java_only=java_only)
    return (run.scope == "full", run.project) if run else (False, None)


def confirmed_result(command, output):
    run = inspect_run(command, None)
    return bool(run and run.scope != "blocked" and passed_count(run.output_format, output))
