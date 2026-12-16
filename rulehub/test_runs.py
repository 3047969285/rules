"""测试过程和测试记录。任务模块负责阶段顺序，验证模块负责命令范围与结果解析。"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from . import files, review_run
from .verification import MARKERS, fresh_reports, incomplete, suite, totals


def project_id(project):
    return hashlib.sha256(os.fsencode(os.path.realpath(project))).hexdigest()


def source_digest(project):
    """测试报告和构建产物不参与，捕获 Hook 之外的源码、测试和构建文件变化。"""
    h = hashlib.sha256()
    for root, dirs, names in os.walk(project):
        dirs[:] = sorted(d for d in dirs if d not in {".git","target","build","node_modules",".gradle",".idea"})
        for name in sorted(names):
            if not (name.endswith((".java",".kt",".xml",".yml",".yaml",".properties",".sql",".gradle",".kts")) or name in MARKERS):
                continue
            p = Path(root)/name
            if not p.is_symlink():
                h.update(os.path.relpath(p, project).encode())
                h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def execute(tpath, kind, cmd, cwd, original):
    """先让旧结果失效，只在同一任务、同一版代码和本次运行仍有效时登记结果。"""
    path = Path(tpath)/(kind + ".json")
    full, target = suite(cmd, cwd, java_only=True)
    current = source_digest(cwd)
    token = time.time_ns()
    pending = json.dumps({"time": token, "pending": True}).encode()
    task = Path(tpath)/"state.json"
    files.commit({task: original, path: files.read(path)}, {path: pending})
    if kind == "green" and (not full or target != os.path.realpath(cwd)):
        raise ValueError("绿阶段要求本工程的独立全套测试命令，不能跳过、过滤或切换工程")
    if kind == "red" and target != os.path.realpath(cwd):
        raise ValueError("红阶段需要当前工程的测试命令")
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        raise ValueError("测试命令超过 900 秒，之前的记录已失效")
    output = r.stdout + r.stderr
    out = review_run.redact(output)[-1500:]
    counts = totals(output)
    if kind == "red" and r.returncode == 0:
        raise ValueError("红阶段要求测试先失败，但命令成功了。")
    if kind == "red" and (r.returncode in (126,127) or not re.search(
            r"(?i)assertion|failures?:\s*[1-9]|tests? failed|compilation error|cannot find symbol|test.*failed", output)):
        raise ValueError("未发现可复核的测试失败依据，检查命令和环境")
    if kind == "green":
        if r.returncode != 0 or incomplete(output):
            raise ValueError(f"全套测试失败、跳过或未执行，命令退出码 {r.returncode}\n" + out)
        counts = counts or fresh_reports(cwd, token)
        if not counts or counts["failed"] or counts["skipped"] or counts["passed"] <= 0:
            raise ValueError("未确认本轮有效测试数量，请核对测试输出和本次生成的 JUnit 报告")
    if current != source_digest(cwd):
        raise ValueError("测试过程中源码发生变化，请重新运行")
    data = dict(cmd=review_run.redact(cmd), exit=r.returncode, tail=out, time=time.time(),
                project=project_id(cwd), digest=current, full=full, totals=counts)
    files.commit({task: original, path: pending}, {path: json.dumps(data, ensure_ascii=False, indent=1).encode()})
    return data


def run_record(tpath, kind):
    try:
        data = json.loads(files.read(Path(tpath)/(kind + ".json")) or b"{}")
        if not isinstance(data, dict) or data.get("pending") or type(data.get("exit")) is not int:
            return None
        if type(data.get("time")) not in (int, float):
            return None
        if kind == "green":
            state = json.loads(files.read(Path(tpath)/"state.json") or b"{}")
            counts = data.get("totals") or {}
            if not isinstance(counts, dict) or any(type(counts.get(k)) is not int for k in ("total", "passed", "failed", "skipped")):
                return None
            if counts["failed"] or counts["skipped"] or counts["passed"] <= 0 or counts["passed"] != counts["total"]:
                return None
            if not state.get("project") or not data.get("full") or data.get("project") != project_id(state["project"]) or (
                    data.get("digest") != source_digest(state["project"])):
                return None
        return data
    except ValueError:
        return None
