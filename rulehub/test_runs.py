"""测试过程和测试记录。任务模块负责阶段顺序，验证模块负责命令范围与结果解析。"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from . import files, review_run
from .results import fresh_reports, incomplete, totals
from .verification import MARKERS, inspect_run


def project_id(project):
    return hashlib.sha256(os.fsencode(os.path.realpath(project))).hexdigest()


OUTPUT_DIRS = {".git", "target", "build", "node_modules", ".gradle", ".idea", "out"}
INPUT_DIRS = {"src", "resources", "gradle", ".mvn", "buildSrc", "test", "tests"}
BUILD_FILES = {*MARKERS, "mvnw", "mvnw.cmd", "gradlew", "gradlew.bat", "gradle.lockfile"}
INPUT_TYPES = (".java", ".kt", ".scala", ".groovy", ".xml", ".yml", ".yaml", ".properties",
               ".sql", ".gradle", ".kts", ".toml", ".versions", ".feature")


def input_files(project):
    """构建目录按位置排除。源码包里的 build、target 和任意格式测试数据都属于输入。"""
    def unreadable(error):
        raise ValueError("无法完整读取工程输入，未核验版本") from error

    for root, dirs, names in os.walk(project, onerror=unreadable):
        relative = Path(root).relative_to(project)
        parts = set(relative.parts)
        source = bool(parts & (INPUT_DIRS - {"buildSrc"}))
        dirs[:] = sorted(d for d in dirs if d != ".git" and (source or d not in OUTPUT_DIRS))
        for name in dirs:
            if (Path(root)/name).is_symlink() and (source or name in INPUT_DIRS):
                raise ValueError("构建或源码目录包含链接，需单独核实输入范围")
        for name in sorted(names):
            if source or name in BUILD_FILES or name.endswith(INPUT_TYPES):
                path = Path(root)/name
                if path.is_symlink() or not path.is_file():
                    raise ValueError("构建输入含链接或特殊文件，无法核实版本")
                yield path


def source_digest(project):
    """分块读取二进制资源，只保留按相对路径排序的版本摘要。"""
    version = hashlib.sha256(b"rulehub-inputs-v2")
    for path in input_files(project):
        version.update(os.fsencode(path.relative_to(project))+b"\0")
        content = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(131072), b""):
                content.update(block)
        version.update(content.digest())
    return version.hexdigest()


def execute(tpath, kind, cmd, cwd, original):
    """先让旧结果失效，只在同一任务、同一版代码和本次运行仍有效时登记结果。"""
    path = Path(tpath)/(kind + ".json")
    run = inspect_run(cmd, cwd, java_only=True)
    token = time.time_ns()
    pending = json.dumps({"time": token, "pending": True}).encode()
    task = Path(tpath)/"state.json"
    # 红绿共享最新执行顺序。任何新运行在启动前先使旧绿失效，迟到结果不能覆盖更新的运行。
    green = Path(tpath)/"green.json"
    updates = {green: pending, path: pending}
    files.commit({task: original, **{p: files.read(p) for p in updates}}, updates)
    current = source_digest(cwd)
    valid = run and run.scope != "blocked" and run.project == os.path.realpath(cwd)
    state = review_run.parse_evidence(original)
    brief = state.get("brief") and state.get("level") == "小"
    if kind == "green" and (not valid or (not brief and run.scope != "full")):
        if brief:
            raise ValueError("简化任务需要本工程的独立测试命令，不能跳过或切换工程")
        raise ValueError("绿阶段要求本工程的独立全套测试命令，不能跳过、过滤或切换工程")
    if kind == "red" and not valid:
        raise ValueError("红阶段需要当前工程的测试命令")
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        raise ValueError("测试命令超过 900 秒，之前的记录已失效")
    output = r.stdout + r.stderr
    out = review_run.redact(output)[-1500:]
    counts = totals(output, run.name)
    if kind == "red" and r.returncode == 0:
        raise ValueError("红阶段要求测试先失败，但命令成功了。")
    if kind == "red" and (r.returncode in (126,127) or not re.search(
            r"(?i)assertion|failures?:\s*[1-9]|tests? failed|compilation error|cannot find symbol|test.*failed", output)):
        raise ValueError("未发现可复核的测试失败依据，检查命令和环境")
    if kind == "green":
        if r.returncode != 0 or incomplete(output):
            raise ValueError(f"测试失败、跳过或未执行，命令退出码 {r.returncode}\n" + out)
        reports = fresh_reports(cwd, token, run.name)
        if reports and counts and reports != counts:
            raise ValueError("本轮 XML 与控制台汇总不一致，请核实模块与执行范围")
        counts = reports or counts
        if not counts or counts["failed"] or counts["skipped"] or counts["passed"] <= 0:
            raise ValueError("未确认本轮有效测试数量，请核对测试输出和本次生成的 JUnit 报告")
    if current != source_digest(cwd):
        raise ValueError("测试过程中源码发生变化，请重新运行")
    data = dict(cmd=review_run.redact(cmd), exit=r.returncode, tail=out, time=time.time(),
                project=project_id(cwd), digest=current, full=run.scope == "full", totals=counts)
    files.commit({task: original, **updates}, {path: json.dumps(data, ensure_ascii=False, indent=1).encode()})
    return data


def run_record(tpath, kind):
    try:
        data = review_run.parse_evidence(files.read(Path(tpath)/(kind + ".json")) or b"{}")
        if not isinstance(data, dict) or data.get("pending") or type(data.get("exit")) is not int:
            return None
        if type(data.get("time")) not in (int, float):
            return None
        if kind == "green":
            state = review_run.parse_evidence(files.read(Path(tpath)/"state.json") or b"{}")
            counts = data.get("totals") or {}
            if not isinstance(counts, dict) or any(type(counts.get(k)) is not int for k in ("total", "passed", "failed", "skipped")):
                return None
            if counts["failed"] or counts["skipped"] or counts["passed"] <= 0 or counts["passed"] != counts["total"]:
                return None
            if not state.get("project") or (not data.get("full") and not (
                    state.get("brief") and state.get("level") == "小")) or data.get("project") != project_id(state["project"]) or (
                    data.get("digest") != source_digest(state["project"])):
                return None
        return data
    except ValueError:
        return None
