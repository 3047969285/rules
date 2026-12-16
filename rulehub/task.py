"""后端开发流水线 任务目录 阶段状态 产物校验 红绿记录 阶段评审 以及写源码前的阶段闸门"""
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from . import files
from .verification import MARKERS, fresh_reports, incomplete, is_source, is_test_file, project_root, suite, totals

from .config import config, enabled, log_violation, reviewers
from . import review_run
from .review_run import ask_reviewer, extract_json

DEFAULT_ROOT = "~/DevDocs"
STAGES = {"小": ["prd", "tests", "impl", "final"], "标准": ["prd", "api", "tests", "impl", "final"]}
ARTIFACT = {"prd": "prd.md", "api": "api.md", "tests": "test-plan.md"}
PRD_SECTIONS = {
    "标准": ["背景与目标", "功能范围", "涉及模块", "入参出参", "业务规则", "非功能要求", "约束与前置条件", "待确认点"],
    "小": ["背景与目标", "功能范围", "业务规则", "待确认点"],
}
API_SECTIONS = ["接口清单", "新增与修改文件清单", "事务与并发", "错误码与异常"]
API_WORDS = ["路径", "方法", "参数", "校验", "响应", "状态码", "鉴权", "幂等"]
DIMENSIONS = ["正常", "边界", "异常", "权限", "并发", "幂等", "数据一致性", "安全", "性能"]
REQUIRED_DIMS = {"小": DIMENSIONS[:3], "标准": DIMENSIONS}
PLACEHOLDER = "（待补全）"
PROTECTED = ("state.json", "red.json", "green.json")
SKIP_TTL = 3600
CHECKS = {
    "prd": ["需求是否具体可验收，没有臆造用户没提供的信息", "待确认点是否真实列出了会改变结果的未知项", "范围是否与用户原话一致，没有扩范围", "非功能要求与约束是否合理"],
    "api": ["接口不适用时理由是否充分，否则字段是否完整（路径、方法、参数、校验、响应、状态码、鉴权、幂等）", "是否覆盖需求里的全部业务规则",
            "涉及接口时是否遵守 Controller→Service→ServiceImpl→Mapper→XML 分层", "文件清单是否最小，是否复用已有能力而不是新建", "事务、并发、异常处理是否明确"],
    "tests": ["测试是否覆盖需求的业务规则和每个接口", "各维度用例是否有实质内容，不适用是否给了理由",
              "红阶段失败的原因是缺少实现，而不是测试本身写错（看红的输出）", "测试是否可重复，没有依赖外部环境的脆弱断言"],
    "impl": ["实现是否只改了清单内文件，没有越界", "是否遵守分层、异常、日志、事务规范", "测试是否由绿证明通过，且没有被改弱", "有无遗漏的业务规则或异常路径"],
    "final": ["需求、接口、测试、实现是否一致", "各阶段评审是否都通过且没有遗留问题", "有没有把待确认点默默当成已决定", "声明的难度是否与实际改动规模相符"],
}


class TaskError(Exception):
    pass


def devdocs_root():
    return os.path.expanduser(os.environ.get("RULEHUB_DEVDOCS") or config().get("devdocs_root") or DEFAULT_ROOT)


def cache_dir():
    return os.environ.get("RULEHUB_CACHE") or os.path.expanduser("~/.cache/rulehub")


def root_available():
    root = devdocs_root()
    return os.path.isdir(root) or os.path.isdir(os.path.dirname(root))


def load_state(tpath):
    with open(os.path.join(tpath, "state.json"), encoding="utf-8") as f:
        return json.load(f)


def save_state(tpath, state):
    with open(os.path.join(tpath, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tasks_of(project):
    base = os.path.join(devdocs_root(), os.path.basename(os.path.realpath(project)))
    names = sorted((n for n in os.listdir(base) if os.path.isfile(os.path.join(base, n, "state.json"))), reverse=True) if os.path.isdir(base) else []
    return [os.path.join(base, n) for n in names]


def session_key(session_id):
    """只保存会话摘要，缺失标识时绝不授予跳过权限。"""
    return sha(session_id.strip()) if isinstance(session_id, str) and session_id.strip() else ""


def active_task(project, session_id=""):
    """同名项目按真实路径隔离，已启动的普通任务永久取代之前的跳过授权。"""
    project = os.path.realpath(project)
    key, now = session_key(session_id), time.time()
    skip, granted_at, last_task = None, 0, 0
    for t in tasks_of(project):
        state = load_state(t)
        if not state.get("project") or os.path.realpath(state["project"]) != project:
            continue
        created = state.get("created", 0)
        if state["level"] != "跳过":
            if not state.get("done"):
                return t
            last_task = max(last_task, created)
        elif key and state.get("session_hash") == key and granted_at < created:
            granted_at = created
            skip = t if not state.get("done") and 0 <= now - created < SKIP_TTL else None
    return skip if granted_at > last_task else None


def sections(text):
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"##\s+(.*\S)\s*$", line)
        if m:
            cur = m.group(1)
            out[cur] = []
        elif cur is not None:
            out[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def filled(body):
    return bool(body) and PLACEHOLDER not in body


def validate_prd(level, text):
    sec = sections(text)
    return [f"需求文档缺少或未填写「{h}」" for h in PRD_SECTIONS[level] if not filled(sec.get(h, ""))]


def manifest(text):
    entries = []
    for line in sections(text).get("新增与修改文件清单", "").splitlines():
        m = re.match(r"\s*[-*]\s*[`\s]*([\w./$-]+)", line)
        if m and PLACEHOLDER not in line:
            entries.append(m.group(1))
    return entries


def validate_api(text):
    sec = sections(text)
    problems = [f"接口文档缺少或未填写「{h}」" for h in API_SECTIONS if not filled(sec.get(h, ""))]
    endpoints = sec.get("接口清单", "")
    if not re.fullmatch(r"不适用[，,:： ]+\s*\S.{1,}", endpoints):
        problems += [f"接口文档里没有出现「{w}」，接口要素不全" for w in API_WORDS if w not in endpoints]
    if any(Path(e).is_absolute() or ".." in Path(e).parts for e in manifest(text)):
        problems.append("文件清单需要完整的工程相对路径")
    if not manifest(text):
        problems.append("「新增与修改文件清单」里至少要有一个文件，用 - 开头逐行列出")
    return problems


def validate_tests(level, text):
    sec, problems = sections(text), []
    for dim in REQUIRED_DIMS[level]:
        body = sec.get(dim)
        if body is None:
            problems.append(f"测试计划缺少「## {dim}」维度")
            continue
        cases = [l for l in body.splitlines() if l.strip().startswith("-") and PLACEHOLDER not in l]
        reason = re.search(r"不适用[:：]?\s*(\S.{3,})", body)
        if not cases and not reason:
            problems.append(f"测试计划「{dim}」维度既没有用例，也没有写明不适用的理由")
    return problems


def validate(level, stage, tpath):
    if stage not in ARTIFACT:
        return []
    text = read(os.path.join(tpath, ARTIFACT[stage]))
    if stage == "prd":
        return validate_prd(level, text)
    if stage == "api":
        return validate_api(text)
    if stage == "tests":
        return validate_tests(level, text)
    return []


TEMPLATES = {"prd": lambda level: "# 需求文档\n\n" + "".join(f"## {h}\n{PLACEHOLDER}\n\n" for h in PRD_SECTIONS[level]),
             "api": lambda level: "# 接口文档\n\n" + "".join(f"## {h}\n{PLACEHOLDER}\n\n" for h in API_SECTIONS)
             + "要素提示：每个接口写明 路径、方法、参数、校验、响应、状态码、鉴权、幂等。文件清单用 - 逐行列出路径。\n",
             "tests": lambda level: "# 测试计划\n\n" + "".join(f"## {d}\n{PLACEHOLDER}\n\n" for d in REQUIRED_DIMS[level])
             + "写法：每个维度用 - 逐行列出用例；确实不适用时写「不适用：理由」。\n"}


def make_task_dir(proj, slug):
    """目录名带时间 同一秒重名时加序号 绝不覆盖"""
    base = os.path.join(devdocs_root(), os.path.basename(os.path.realpath(proj)), time.strftime("%Y%m%d-%H%M%S") + "-" + slug)
    for i in range(1, 100):
        path = base if i == 1 else f"{base}-{i}"
        try:
            os.makedirs(path)
            return path
        except FileExistsError:
            continue
    raise TaskError("无法创建任务目录")


def new_task(project, name, level, reason):
    if level not in STAGES:
        raise TaskError(f"难度只能是 小 或 标准，极简不需要任务，用户要求直接做用 skip；收到 {level!r}")
    if not reason.strip():
        raise TaskError("必须写出难度判断的理由 --reason")
    proj = project_root(project)
    if not proj:
        raise TaskError(f"{project} 不在 Maven 或 Gradle 工程里")
    if not root_available():
        raise TaskError(f"固态文档目录不可用: {devdocs_root()}")
    current = active_task(proj)
    if current:
        raise TaskError(f"该项目还有未完成的任务 {current}，先完成它")
    slug = re.sub(r"[^A-Za-z0-9-]+", "-", name).strip("-") or "task-" + sha(name)[:6]
    tpath = make_task_dir(proj, slug)
    for stage in STAGES[level]:
        if stage in ARTIFACT:
            with open(os.path.join(tpath, ARTIFACT[stage]), "w", encoding="utf-8") as f:
                f.write(TEMPLATES[stage](level))
    save_state(tpath, {"level": level, "reason": review_run.redact(reason), "project": proj, "name": review_run.redact(name), "stages": [], "done": False,
                       "created": time.time(), "files_written": [], "last_source_write": 0, "reviews": {}})
    return tpath


def skip_task(project, reason, session_id=""):
    proj = project_root(project)
    if not proj or not reason.strip() or not root_available():
        raise TaskError("需要在工程里执行、写明用户要求直接做的原因，且固态文档目录可用")
    key = session_key(session_id)
    if not key:
        raise TaskError("缺少当前会话标识，请用 --session-id 指定")
    if active_task(proj, session_id):
        raise TaskError("本项目有未完成任务或当前会话已有跳过记录，不能重复跳过")
    tpath = make_task_dir(proj, "skip")
    save_state(tpath, {"level": "跳过", "reason": review_run.redact(reason), "project": proj, "name": "skip", "stages": [], "done": False,
                       "session_hash": key,
                       "created": time.time(), "files_written": [], "last_source_write": 0, "reviews": {}})
    log_violation("stage_gate", "java-12-pipeline", "用户要求直接做，仅当前会话临时跳过")
    return tpath


def end_skip(project, session_id):
    proj = project_root(project)
    tpath = active_task(proj, session_id) if proj and session_key(session_id) else None
    if not tpath:
        raise TaskError("当前会话没有有效的跳过记录，请核对 --session-id")
    state = load_state(tpath)
    if state["level"] != "跳过":
        raise TaskError("普通任务不能用 end-skip 结束")
    state["done"] = True
    save_state(tpath, state)
    return tpath


def next_stage(state):
    return next((s for s in STAGES[state["level"]] if s not in state["stages"]), None)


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


def check_previous(tpath, state):
    for stage in state["stages"]:
        if stage in ARTIFACT and state["reviews"].get(stage, {}).get("stamp") != stamp(tpath, state, stage):
            raise TaskError(f"{ARTIFACT[stage]} 已变更，先执行 rulehub task reopen {stage} 并重新评审")


def reopen(tpath, stage, escalate=False, reason=""):
    state = load_state(tpath)
    if escalate:
        if state["level"] != "小" or not reason.strip():
            raise TaskError("仅小型任务可升级到标准，须说明 --reason")
        state.update(level="标准", reason=review_run.redact(reason))
        stage = "prd"
    order = STAGES[state["level"]]
    if stage not in order or (not escalate and stage not in state["stages"]):
        raise TaskError("只能重新打开已通过的阶段")
    before, after = {}, {}
    if escalate:
        for key in ("prd", "api", "tests"):
            path = Path(tpath)/ARTIFACT[key]
            before[path] = files.read(path)
            original = (before[path] or b"").decode()
            template = TEMPLATES[key]("标准")
            extra = "".join(f"\n## {name}\n{PLACEHOLDER}\n" for name in sections(template) if name not in sections(original))
            after[path] = (original + extra if original else template).encode()
    keep = order[:order.index(stage)]
    state["stages"] = keep
    state["reviews"] = {k: v for k, v in state["reviews"].items() if k in keep}
    for key in ("red", "green"):
        if key == "red" and "tests" in keep:
            continue
        path = Path(tpath)/(key + ".json")
        before[path] = files.read(path)
        after[path] = None
    path = Path(tpath)/"state.json"
    before[path] = files.read(path)
    after[path] = json.dumps(state, ensure_ascii=False, indent=1).encode()
    files.commit(before, after)
    return stage


def stamp(tpath, state, stage):
    if stage in ARTIFACT:
        return sha(read(os.path.join(tpath, ARTIFACT[stage])))
    return sha(str(state["last_source_write"]) + read(os.path.join(tpath,"green.json")))


def record_run(tpath, kind, cmd, cwd):
    state = load_state(tpath)
    check_previous(tpath, state)
    path = Path(tpath)/(kind + ".json")
    full, target = suite(cmd, cwd, java_only=True)
    current = source_digest(cwd)
    token = time.time_ns()
    pending = json.dumps({"time": token, "pending": True}).encode()
    files.commit({path: files.read(path)}, {path: pending})
    if kind == "green" and (not full or target != os.path.realpath(cwd)):
        raise TaskError("绿阶段要求本工程的独立全套测试命令，不能跳过、过滤或切换工程")
    if kind == "red" and target != os.path.realpath(cwd):
        raise TaskError("红阶段需要当前工程的测试命令")
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        raise TaskError("测试命令超过 900 秒，之前的记录已失效")
    output = r.stdout + r.stderr
    out = review_run.redact(output)[-1500:]
    counts = totals(output)
    if kind == "red" and r.returncode == 0:
        raise TaskError("红阶段要求测试先失败，但命令成功了。")
    if kind == "red" and (r.returncode in (126,127) or not re.search(
            r"(?i)assertion|failures?:\s*[1-9]|tests? failed|compilation error|cannot find symbol|test.*failed", output)):
        raise TaskError("未发现可复核的测试失败依据，检查命令和环境")
    if kind == "green":
        if r.returncode != 0 or incomplete(output):
            raise TaskError(f"全套测试失败、跳过或未执行，命令退出码 {r.returncode}\n" + out)
        counts = counts or fresh_reports(cwd, token)
        if not counts or counts["failed"] or counts["skipped"] or counts["passed"] <= 0:
            raise TaskError("未确认本轮有效测试数量，请核对测试输出和本次生成的 JUnit 报告")
    if current != source_digest(cwd):
        raise TaskError("测试过程中源码发生变化，请重新运行")
    data = dict(cmd=review_run.redact(cmd), exit=r.returncode, tail=out, time=time.time(),
                project=sha(os.path.realpath(cwd)), digest=current, full=full, totals=counts)
    files.commit({path: pending}, {path: json.dumps(data, ensure_ascii=False, indent=1).encode()})
    return r.returncode, out


def run_record(tpath, kind):
    try:
        data = json.loads(read(os.path.join(tpath, kind + ".json")))
        if not isinstance(data, dict) or data.get("pending") or type(data.get("exit")) is not int:
            return None
        if kind == "green":
            state = load_state(tpath)
            counts = data.get("totals") or {}
            if not isinstance(counts, dict) or counts.get("failed") or counts.get("skipped") or not counts.get("passed"):
                return None
            if not data.get("full") or data.get("project") != sha(os.path.realpath(state["project"])) or (
                    data.get("digest") != source_digest(state["project"])):
                return None
        return data
    except ValueError:
        return None


def stage_prompt(tpath, state, stage):
    parts = [f"难度: {state['level']}"]
    for s in ("prd", "api", "tests"):
        if s in STAGES[state["level"]] and (s == stage or STAGES[state["level"]].index(s) < STAGES[state["level"]].index(stage)):
            path = os.path.join(tpath, ARTIFACT[s])
            if os.path.islink(path):
                raise TaskError("评审材料不能使用链接")
            body = review_run.redact(read(path))
            parts.append(f"=== {ARTIFACT[s]} ===\n{body[:6000]}" + ("（已截断）" if len(body) > 6000 else ""))
    records = ("red", "green") if stage in ("tests", "impl", "final") else ()
    for kind in records:
        rec = run_record(tpath, kind)
        if rec:
            parts.append(f"=== {kind} 记录 ===\n退出码 {rec['exit']}")
    if stage == "final":
        done = [f"{s}: {state['reviews'][s]['verdict']}（{state['reviews'][s]['model']}）" for s in STAGES[state["level"]] if s in state["reviews"] and s != stage]
        parts.append("=== 各阶段评审结论 ===\n" + ("\n".join(done) or "无"))
    if stage in ("impl", "final"):
        project = os.path.realpath(state["project"])
        paths = [os.path.relpath(os.path.realpath(f), project) for f in state["files_written"]
                 if os.path.realpath(f).startswith(project + os.sep)]
        parts.append("=== 本任务登记的文件（只含相对路径，源码须在本地核对）===\n" + "\n".join(paths)[:2000])
    items = "\n".join(f"{i + 1}. {c}" for i, c in enumerate(CHECKS[stage]))
    return ("你是后端开发流水线的阶段评审员，只读。对照清单评审下面的产物，只报告有明确证据的问题。\n"
            f"评审阶段: {stage}\n清单:\n{items}\n\n"
            '只输出一个 JSON：{"verdict":"pass 或 fail","findings":[{"rule":"清单序号","evidence":"一句话引用事实"}]}；'
            "有任何具体问题 verdict 必须是 fail，没有明确问题才是 pass。\n\n" + "\n\n".join(parts))


def stage_inputs(tpath, stage, *, advancing=False):
    """评审与推进使用同一组依据。记录原始内容供写入前后比对。"""
    path = files.child(tpath, "state.json")
    original = {path: files.read(path)}
    state = json.loads(original[path] or b"{}")
    if state.get("level") not in STAGES:
        raise TaskError("任务没有可推进的阶段")
    if stage != next_stage(state):
        if advancing:
            raise TaskError(f"下一阶段是 {next_stage(state)}，不能直接到 {stage}")
        raise TaskError(f"现在该评审的阶段是 {next_stage(state)}，不是 {stage}")
    inputs = [ARTIFACT[s] for s in [*state["stages"], stage] if s in ARTIFACT]
    if stage in ("tests", "impl", "final"):
        inputs.extend(("red.json", "green.json"))
    inputs.append(f"reviews/{stage}.md")
    for name in inputs:
        path = files.child(tpath, name)
        original[path] = files.read(path)
    check_previous(tpath, state)
    problems = validate(state["level"], stage, tpath)
    if problems:
        raise TaskError("产物还不完整，先补全再评审:\n- " + "\n- ".join(problems))
    digest = None
    if stage == "tests":
        red = run_record(tpath, "red") or {}
        project = os.path.realpath(state["project"])
        if not original[Path(tpath)/"red.json"] or not red.get("exit") or red.get("project") != sha(project):
            raise TaskError("测试阶段需要当前工程的红的记录，请重新执行 rulehub task red")
        if red.get("digest") != source_digest(project):
            raise TaskError("测试阶段需要当前工程和版本的红的记录，请重新执行 rulehub task red")
        digest = red["digest"]
    elif stage in ("impl", "final"):
        green = run_record(tpath, "green")
        if not green or green["exit"] != 0 or green["time"] < state["last_source_write"]:
            raise TaskError("需要在最后一次修改源码之后有一次绿的全套测试记录：rulehub task green --cmd \"<测试命令>\"")
        digest = green["digest"]
    return state, original, digest


def external_verdict(prompt, authorized):
    """只采纳格式完整的外部结论，限制记录长度并脱敏。"""
    model = reviewers()["claude"]
    data = extract_json(ask_reviewer(prompt, model, 120, authorized=authorized)) or {}
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        data = {}
    findings = [{"rule": review_run.redact(str(f.get("rule", "")))[:80],
                 "evidence": review_run.redact(str(f["evidence"]))[:500]}
                for f in data.get("findings", []) if isinstance(f, dict) and str(f.get("evidence", "")).strip()]
    passed = data.get("verdict") == "pass" and not data["findings"]
    verdict = "pass" if passed else "fail" if data else "unavailable"
    return {"verdict": verdict, "findings": findings[:8], "model": model,
            "error": review_run.last_error if verdict == "unavailable" else ""}


def review(tpath, stage, *, allow_external=False, local=None, note=""):
    state, original, digest = stage_inputs(tpath, stage)
    reviewed = stamp(tpath, state, stage)
    if local is not None:
        if local not in ("pass", "fail") or not note.strip() or allow_external:
            raise TaskError("本地独立复核需要 pass 或 fail 及 --note 脱敏依据，不能同时请求外部复核")
        evidence = review_run.redact(note.strip())[:500]
        findings = [{"rule": "local", "evidence": evidence}] if local == "fail" else []
        rec = {"verdict": local, "model": "local", "findings": findings, "note": evidence}
    elif not enabled("stage_review"):
        rec = {"verdict": "skipped", "findings": [], "model": "-"}
    elif not allow_external:
        raise TaskError("未调用外部服务。请先独立复核，随后用 --local-verdict pass|fail --note <脱敏依据> 记录结论。"
                        "仅在用户明确同意本阶段材料外发时才可用 --allow-external。")
    else:
        rec = external_verdict(stage_prompt(tpath, state, stage), allow_external)
    if digest and digest != source_digest(state["project"]):
        raise TaskError("评审期间源码或测试已改变，请重新测试和评审")
    rec.update(time=time.time(), stamp=reviewed)
    if stage == "tests":
        rec["red_stamp"] = hashlib.sha256(original[Path(tpath)/"red.json"]).hexdigest()
    report = [f"# {stage} 评审：{rec['verdict']}（{rec['model']}）", ""]
    report.extend(f"- [{x.get('rule', '')}] {x['evidence']}" for x in rec["findings"])
    if rec.get("note") and not rec["findings"]:
        report.append(rec["note"])
    content = ("\n".join(report) + "\n").encode()
    rec["report_digest"] = hashlib.sha256(content).hexdigest()
    state["reviews"][stage] = rec
    files.commit(original, {
        Path(tpath)/"reviews"/(stage + ".md"): content,
        Path(tpath)/"state.json": json.dumps(state, ensure_ascii=False, indent=1).encode(),
    })
    if rec["findings"]:
        log_violation("stage_review", "java-12-pipeline", f"{stage} 评审未通过")
    return rec


def advance(tpath, stage):
    state, original, _ = stage_inputs(tpath, stage, advancing=True)
    rev = state["reviews"].get(stage)
    if not rev or rev["verdict"] not in ("pass", "skipped"):
        raise TaskError(f"评审没有通过（当前: {rev['verdict'] if rev else '未评审'}），先运行 rulehub task review {stage}")
    if rev["stamp"] != stamp(tpath, state, stage):
        raise TaskError("评审之后产物或源码又改动过，需要重新评审")
    report = original[Path(tpath)/"reviews"/(stage + ".md")]
    if not report or rev.get("report_digest") != hashlib.sha256(report).hexdigest():
        raise TaskError("评审文件缺失、已变更或旧记录无摘要，请重新评审当前阶段")
    if stage == "tests" and rev.get("red_stamp") != hashlib.sha256(original[Path(tpath)/"red.json"]).hexdigest():
        raise TaskError("测试失败记录已更新，请重新评审测试阶段")
    state["stages"].append(stage)
    state["done"] = stage == "final"
    files.commit(original, {Path(tpath)/"state.json": json.dumps(state, ensure_ascii=False, indent=1).encode()})
    return state


def status_lines(tpath):
    state = load_state(tpath)
    if state["level"] == "跳过":
        expiry = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(state["created"] + SKIP_TTL))
        return [f"本会话已临时跳过，最晚 {expiry} 失效，可用 rulehub task end-skip 提前结束"]
    nxt = next_stage(state)
    lines = [f"任务 {tpath}", f"难度 {state['level']}（{state['reason']}）", f"已完成 {state['stages'] or '无'}　下一阶段 {nxt or ('已完成' if state['done'] else '无')}"]
    if nxt:
        rev = state["reviews"].get(nxt)
        lines.append(f"下一阶段评审: {rev['verdict'] if rev else '未评审'}；产物问题: {validate(state['level'], nxt, tpath) or '无'}")
    return lines


def entry_matches(entry, path, project):
    root = os.path.realpath(project)
    candidate = os.path.realpath(os.path.join(root, entry))
    return candidate.startswith(root + os.sep) and candidate == os.path.realpath(path)


def tests_allowed(path, session_id=""):
    """已有任务且需求或接口阶段已通过 此时写测试文件不必再询问"""
    proj = project_root(path)
    t = active_task(proj, session_id) if proj and root_available() else None
    if not t:
        return False
    state = load_state(t)
    return state["level"] == "跳过" or ("prd" if state["level"] == "小" else "api") in state["stages"]


def session_files(session_id, proj):
    key = session_key(session_id) or "nosession"
    path = os.path.join(cache_dir(), "sessions", f"{key}-{sha(os.path.realpath(proj))[:16]}.json")
    try:
        return path, set(json.loads(read(path)))
    except ValueError:
        return path, set()


def gate_decision(path, session_id="", *, standard=False, multiple=False, preview=False):
    """写文件前的阶段闸门 返回 (deny, 原因) 或 None 表示不表态"""
    real = os.path.realpath(path)
    root = os.path.realpath(devdocs_root())
    if real.startswith(root + os.sep):
        rel = os.path.relpath(real, root).replace(os.sep, "/")
        if os.path.basename(real) in PROTECTED or "/reviews/" in "/" + rel:
            return "deny", "任务状态、红绿记录和评审记录只能由 rulehub task 命令写入，不能直接修改"
        return None
    if not is_source(path):
        return None
    proj = project_root(path)
    if not proj or not enabled("stage_gate") or not root_available():
        if proj and enabled("stage_gate"):
            log_violation("stage_gate", "java-12-pipeline", "固态文档目录不可用 闸门放行")
        return None
    t = active_task(proj, session_id)
    if t is None:
        if standard:
            return "deny", "本次涉及接口、事务或 Mapper SQL。请按标准变更确认方案并建任务。"
        if multiple:
            return "deny", "同一次补丁修改多个源文件，请先按小型或标准变更建任务。"
        sf, files = session_files(session_id, proj)
        if real in files or not files:
            if preview:
                return None
            os.makedirs(os.path.dirname(sf), exist_ok=True)
            with open(sf, "w", encoding="utf-8") as f:
                json.dump(sorted(files | {real}), f)
            return None
        return "deny", ("本次会话已改过一个源文件，现在要改第二个，说明不是极简改动。请先判断难度并建任务：\n"
                        'rulehub task new --project "' + proj + '" --name <任务名> --level 小|标准 --reason "<难度理由>"\n'
                        '用户明确要求直接做时：rulehub task skip --project "' + proj + '" --reason "<原因摘要>" --session-id "<当前会话标识>"')
    state = load_state(t)
    if state["level"] == "跳过":
        return None
    if standard and state["level"] == "小":
        return "deny", "风险已扩大，请确认方案并执行 rulehub task escalate --reason <原因>，按标准变更复核"
    try:
        check_previous(t, state)
    except TaskError as error:
        return "deny", str(error)
    if is_test_file(path):
        need = "prd" if state["level"] == "小" else "api"
        if need not in state["stages"]:
            return "deny", f"测试要在{'需求' if need == 'prd' else '接口'}阶段通过评审之后才能写。当前任务 {t}\n下一步: rulehub task review {next_stage(state)}"
        return None
    if "tests" not in state["stages"]:
        return "deny", f"先写测试并留下红的记录、通过测试阶段评审，才能写实现。当前下一阶段是 {next_stage(state)}。任务 {t}"
    if state["level"] == "标准":
        entries = manifest(read(os.path.join(t, "api.md")))
        if not any(entry_matches(e, path, proj) for e in entries):
            return "deny", f"{os.path.basename(path)} 不在接口文档的「新增与修改文件清单」里。先更新 api.md 并重新评审，或改用清单内的文件。任务 {t}"
    if preview:
        return None
    state["files_written"] = sorted(set(state["files_written"]) | {real})
    state["last_source_write"] = time.time()
    save_state(t, state)
    return None
