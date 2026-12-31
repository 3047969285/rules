"""Codex-only profile compiler. Original AGENTS.md, skill files and trust records stay untouched."""
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from lifecycle import V4_DRIVER, active_router, apply, canonical_home, digest, locked, read, router_files

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from rulehub import audit, targets, files
from rulehub.config import backups_enabled
HOME = canonical_home(Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser().absolute())
BASE = HOME/"AGENTS.md"
OUT = HOME/"AGENTS.override.md"
START, END = "<!-- rulehub:begin -->", "<!-- rulehub:end -->"


REQUIRED = {"00-core-digest", "competitive-collab", "prompt-optimize", "reply-style-core",
            "craft-excellence", "code-first-facts", "security-confidentiality"}


def managed(text):
    """预览、复核和部署只认同一段受管内容。"""
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) >= text.index(END):
        raise ValueError("原始入口标记不完整，未改动")
    a, b = text.index(START), text.index(END) + len(END)
    return text[:a], text[a:b], text[b:]


def required_java():
    """按已复核发行基线保护原有十二分册。扩展分册独立增减。"""
    baseline = json.loads((HERE/"rules-baseline.json").read_text())
    names = {key for key in baseline if re.fullmatch(r"rs-java-(?:0[1-9]|1[0-2])-[a-z0-9-]+", key)}
    if len(names) != 12 or "rs-java-12-pipeline" not in names or len({key[:10] for key in names}) != 12:
        raise ValueError("Java 发行基线不完整")
    return names


def compose(block, names, personal=()):
    headers = list(re.finditer(r"^### ([a-z0-9-]+|按需技能)$", block, re.M))
    if not headers or headers[-1][1] != "按需技能" or len({h[1] for h in headers}) != len(headers):
        raise ValueError("常驻分册标题缺失或重名，请核对原文")
    sections = {a[1]: block[a.end():b.start()].strip() for a,b in zip(headers,headers[1:])}
    if not REQUIRED.issubset(sections) or not all(sections.values()):
        raise ValueError("核心分册缺失，停止部署")
    if not re.search(r"(?ms)^## 代码规范\n(?:(?!^## ).)*?\S", sections["craft-excellence"]):
        raise ValueError("未找到通用代码规范，停止部署")
    required = required_java()
    missing = sorted(required.difference(names))
    if missing:
        raise ValueError("缺少 Java 路由 " + "、".join(missing))
    # 仅去掉个人区已有的同文核心条款。保密、代码规范及其他分册均保留原文。
    core = "\n".join(line for line in sections.pop("00-core-digest").splitlines()
                     if not (line.startswith("- ") and line in personal))
    parts = [core, (HERE/"core.md").read_text().strip(), *sections.values()]
    extensions = [n for n in names if n.startswith("rs-java-") and n not in required]
    if extensions:
        parts.append("Java 扩展分册按触发条件读取 " + "、".join(extensions))
    return "\n\n".join(parts)


def build(data, reviewed=None, baseline=None, skills=None):
    prefix, block, suffix = managed(data.decode("utf-8"))
    if digest(block.encode()) != (reviewed or (HERE/"reviewed.sha256").read_text().strip()):
        raise ValueError("原始规则已变化，请先恢复原版并重新核对，避免遗漏新约束")
    names = re.findall(r"^- (rs-[a-z0-9-]+)：", block.partition("### 按需技能\n")[2], re.M)
    if baseline is None:
        baseline = json.loads((HERE/"rules-baseline.json").read_bytes())
    if not isinstance(baseline, dict) or len(names) != len(baseline) or set(names) != set(baseline):
        raise ValueError("原始规则目录与审核清单不一致")
    for name in names:
        content = skills.get(name) if skills is not None else read(files.child(HOME, targets.codex_path(name)))
        if not content or digest(content) != baseline[name]:
            raise ValueError("分册缺失或与审核版本不一致，请用同版 rule-hub 同步后再试 "+name)
    personal = (prefix + "\n" + suffix).replace("；", "。").splitlines()
    template = compose(block, names, set(personal))
    # 专项分册正文变化时，目录和常驻正文可能完全相同。将审核过的分册集计入入口版本。
    if problems := audit.skill_issues(HOME, notices=False):
        raise ValueError("\n".join(problems))
    edition = audit.skill_edition(HOME, baseline)
    body = (prefix + template + f"\n\n<!-- rulehub-skills {edition} -->" + suffix).encode()
    result = f"<!-- codex-profile-v4 {digest(body)} {digest(data)} -->\n".encode()+body
    if len(result)>32768:
        raise ValueError("超出入口大小预算")
    return result


def candidate():
    """只在内存核验调用方提交的生成内容，不读取或更新用户基线。"""
    data = json.load(sys.stdin)
    base = data["base"]
    _, block, _ = managed(base)
    skills = {name: raw.encode() for name, raw in data["skills"].items()}
    baseline = {name: digest(body) for name, body in skills.items()}
    result = build(base.encode(), digest(block.encode()), baseline, skills)
    print(len(result))


def current():
    raw=read(OUT)
    if raw is not None:
        header,_,body=raw.partition(b"\n")
        stamp=digest(body).encode()
        if not re.fullmatch(
                rb"<!-- codex-profile-v[34] "+stamp+rb" [0-9a-f]{64} -->",header):
            raise ValueError("已有其他覆盖文件或手工修改，原样保留")
    return raw


def current_release():
    # Older signed-off drivers are accepted only as the source of an upgrade.
    script = (HERE/"codex_router.py").read_bytes()
    if digest(script) != V4_DRIVER:
        raise ValueError("安装包路由与当前审核版不符，未覆盖")
    return router_files(HOME, script)


def review(accept=""):
    """预览候选摘要。只在复核后提供同一摘要时更新基线，不批准 Hook。"""
    base = BASE.read_bytes()
    _, block, _ = managed(base.decode())
    inventory = targets.codex_inventory(HOME)
    skills = {name: read(p) for name,p in inventory.items()}
    baseline = {k: digest(v) for k, v in sorted(skills.items())}
    reviewed = digest(block.encode())
    result = build(base, reviewed, baseline, skills)
    desired = {HERE/"reviewed.sha256": reviewed.encode(),
               HERE/"rules-baseline.json": (json.dumps(baseline,indent=2,ensure_ascii=False)+"\n").encode()}
    before = {p: read(p) for p in desired}
    before[BASE] = base
    before.update({inventory[k]: v for k,v in skills.items()})
    token = digest(result + b"".join(desired.values()))
    from health import rule_changes
    print("候选分册",len(skills),"入口字节数",len(result))
    print(*rule_changes(HOME),sep="\n")
    if not accept:
        print("复核来源与模板后使用 review --accept", token)
        return
    if accept != token:
        raise ValueError("候选摘要已变化，未修改")
    publish(HERE, before, desired)
    print("审核基线已更新，尚未部署")


def publish(root, before, desired):
    """无备份模式仍校验并发修改，失败时从本次读入的原文恢复。"""
    if not backups_enabled():
        files.commit(before, desired)
    else:
        apply(root, before, desired)


def install(action, old, before, result):
    if action=="enable" and old and old.startswith(b"<!-- codex-profile-v3 "):
        raise ValueError("从 V3 升级需同时更新路由，请用 deploy")
    desired={OUT:result}
    if action=="deploy":
        existing=active_router(HOME)
        new=current_release()
        before.update(existing)
        for path in new:
            if path not in before:
                if os.path.lexists(path):
                    raise ValueError("目标已存在，未覆盖 "+str(path))
                before[path]=None
        desired.update(new)
        desired.update({p:None for p in existing if p not in new})
    if all(before[p]==v for p,v in desired.items()):
        print("入口文件已安装，内容一致")
        if action=="deploy":
            print("本机负责常驻规则刷新，插件检查同步状态。实际调用以客户端为准。")
        return
    if build(BASE.read_bytes())!=result:
        raise ValueError("规则已变化，请重试")
    publish(HOME, before, desired)
    print("Codex 入口已写入并校验。")
    if action=="deploy" and existing != new:
        print("请在 Codex 的 Hooks 中审查 Local Codex routing v4 的 UserPromptSubmit 和 SessionStart。")
    elif action=="deploy":
        print("Hook 定义未变。已启用的会话在下次提交或恢复时接收新版常驻规则。")


def current_notice(sent, version):
    """只按客户端提供的标识核对本版记录，禁止以其他会话替代。"""
    session = os.environ.get("CODEX_SESSION_ID") or os.environ.get("CODEX_THREAD_ID")
    if not session or not session.strip():
        return "缺少会话标识，无法核实当前会话"
    key = hashlib.sha256(session.encode()).hexdigest()[:32]
    if sent.get(key, "").startswith("pending:") and sent[key].endswith(":"+version):
        return "当前会话只发出版本提示，尚未核实原生入口"
    if sent.get(key) == "delta:"+version:
        return "当前会话有本版章节补发记录"
    if sent.get(key) == "native:"+version:
        return "当前会话已核对原生入口，无需重复发送"
    return "当前会话有本版正文发送记录" if sent.get(key) == version else "当前会话未见本版正文发送记录"


def show_status(old, result):
    """只读区分已部署的文件、正文发送记录和客户端信任。"""
    if old is None:
        print("当前使用原版，未启用精简入口")
    elif old.startswith(b"<!-- codex-profile-v3 "):
        print("已安装 V3，V4 尚未启用")
    elif old!=result:
        raise ValueError("入口与当前规则有差异，请重新核对或恢复")
    else:
        print("入口文件已安装，内容一致")
    router=active_router(HOME)
    expected=current_release()
    print("本机入口检查", "与 V4 一致" if router==expected else "未安装" if not router else "需更新")
    if router == expected and old == result:
        from codex_router import STATE, read_versions, verified_version
        try:
            version = verified_version(HOME)
            sent = read_versions(HOME/STATE)
            print(current_notice(sent, version))
            print("用户规则版本", version, "已发出本版常驻正文的缓存会话数",
                  sum(stamp == version for stamp in sent.values()), "原生入口匹配",
                  sum(stamp == "native:"+version for stamp in sent.values()), "章节补发",
                  sum(stamp == "delta:"+version for stamp in sent.values()), "待核对",
                  sum(s.startswith("pending:") and s.endswith(":"+version) for s in sent.values()),
                  "（不代表模型已读取）")
        except (OSError, ValueError, RecursionError):
            print("会话版本记录不可用，保留原件。无法确认正文是否发出。")
    if router and (HOME/"config.toml").is_file():
        from health import diagnose
        print(diagnose(HOME,router[HOME/"hooks.json"]))


def run(action):
    base=BASE.read_bytes()
    if not base.strip():
        raise ValueError("原始入口为空，已停止")
    if action=="check":
        if current() != build(base):
            raise ValueError("当前入口与已核验的源或模板不一致")
        if active_router(HOME) != current_release():
            raise ValueError("当前路由与发行版不一致")
    if action in ("check", "status"):
        missing = [n for n in audit.SKILL_FILES if not os.path.lexists(HOME/"skills"/n)]
        if missing:
            print("可选能力未安装，使用分册回退，未核验 " + "、".join(missing))
    if action=="check":
        return
    if action=="preview":
        result=build(base)
        (HERE/"精简版预览.md").write_bytes(result)
        print("入口字节数",len(base),"→",len(result))
        return
    old=current()
    before={BASE:base,OUT:old}
    if action=="restore":
        router={}
        if any(HOME.glob("local-codex-router-*.py")):
            router=active_router(HOME)
        before.update(router)
        desired={p:None for p in reversed(router)}
        desired[OUT]=None
        publish(HOME, before, desired)
        print("已恢复原始入口。插件同步检查设置保持不变。")
        return
    if action not in ("status","enable","deploy"):
        raise ValueError("未知操作")
    print("当前入口",OUT if old is not None else BASE)
    if action=="status":
        from health import rule_changes
        changes = rule_changes(HOME)
        print("规范正文与 V4 基线一致" if not changes else "规范有变化，请复核\n" + "\n".join(changes))
    result=build(base)
    print("入口字节数",len(base),"→",len(result))
    if action=="status":
        show_status(old, result)
        return
    install(action, old, before, result)


if __name__=="__main__":
    try:
        if sys.argv[1:] == ["candidate"]:
            candidate()
            sys.exit(0)
        if sys.argv[1:2] == ["review"]:
            if len(sys.argv)==2:
                review()
            elif len(sys.argv)==4 and sys.argv[2]=="--accept":
                locked(HERE,lambda:review(sys.argv[3]))
            else:
                raise ValueError("用法 review [--accept 候选摘要]")
            sys.exit(0)
        action=sys.argv[1] if len(sys.argv)==2 else ""
        if action in ("enable","deploy","restore"):
            locked(HOME,lambda:run(action))
        else:
            run(action)
    except (OSError,ValueError,files.Conflict) as err:
        sys.exit(str(err))
