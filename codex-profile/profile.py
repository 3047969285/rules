"""Codex-only profile compiler. Original AGENTS.md, skill files and trust records stay untouched."""
import json
import os
import re
import sys
from pathlib import Path
from lifecycle import V4_DRIVER, active_router, apply, digest, locked, read, router_files

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser().absolute()
BASE = HOME/"AGENTS.md"
OUT = HOME/"AGENTS.override.md"
START, END = "<!-- rulehub:begin -->", "<!-- rulehub:end -->"


# 只有与已复核的精简模板对应的原文才允许压缩。正文变化时保留该分册全文。
COMPACT = {
    "00-core-digest": "618a318ceac499f7cec8e6baf0155561d120e7b87e594e1158e764450905fafe",
    "competitive-collab": "e1d83687f960a781cf09a59eb204ba97a2cc82cc2669efe762099a901ca17cf9",
    "prompt-optimize": "a04e1038852aca240fae53aa70494b3c82fcd31d7e99acde071b4cbf71d9e12f",
    "reply-style-core": "fc878a465ba003809f29197999f1297e2ade7081a73fec02c0d799c0333f7b54",
    "craft-excellence": "7e4bbbe038b5652ed5c58d1892d0c0418c0a5cd63e37e9341d67e2f589033ea1",
    "code-first-facts": "581a040ebe9621aadad9101c4773570e71e29a0b3c7f0b6b2a4baa2d18566e38",
}


def required_java():
    """Java 模板列出的必需分册必须齐全，另行登记的分册不占固定编号。"""
    text = (HERE/"java.md").read_text()
    names = {"rs-java-" + key for key in re.findall(r"\b(\d{2}-[a-z][a-z0-9-]*)\b", text)}
    if "rs-java-12-pipeline" not in names:
        raise ValueError("缺少 Java 流程入口")
    return names


def compose(block, names):
    headers = list(re.finditer(r"^### ([a-z0-9-]+|按需技能)$", block, re.M))
    if not headers or headers[-1][1] != "按需技能" or len({h[1] for h in headers}) != len(headers):
        raise ValueError("常驻分册标题缺失或重名，请核对原文")
    sections = {a[1]: block[a.end():b.start()].strip() for a,b in zip(headers,headers[1:])}
    security = sections.pop("security-confidentiality", "")
    if not security or any(not sections.get(key) for key in COMPACT):
        raise ValueError("核心分册缺失，停止部署")
    required = required_java()
    missing = sorted(required.difference(names))
    if missing:
        raise ValueError("缺少 Java 路由 " + "、".join(missing))
    parts = [(HERE/file).read_text().strip() for file in ("core.md", "java.md")]
    extensions = [n for n in names if n.startswith("rs-java-") and n not in required]
    if extensions:
        parts.append("Java 扩展分册按触发条件读取 " + "、".join(extensions))
    parts.append(security)
    quality = sections["craft-excellence"]
    code = re.search(r"(?ms)^## 代码规范\n.+?(?=^## |\Z)", quality)
    if not code:
        raise ValueError("未找到通用代码规范，停止部署")
    for key, content in sections.items():
        # 代码规范始终原样保留，只有准备省略的内容才需要与精简模板核对。
        omitted = content[:code.start()] + content[code.end():] if key == "craft-excellence" else content
        if digest(omitted.encode()) != COMPACT.get(key):
            parts.append("### " + key + "\n" + content)
        elif key == "craft-excellence":
            parts.append(code.group().strip())
    return "\n\n".join(parts)


def build(data, reviewed=None, baseline=None, skills=None):
    text = data.decode("utf-8")
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) >= text.index(END):
        raise ValueError("原始入口标记不完整，未改动")
    a,b = text.index(START), text.index(END)+len(END)
    block = text[a:b]
    if digest(block.encode()) != (reviewed or (HERE/"reviewed.sha256").read_text().strip()):
        raise ValueError("原始规则已变化，请先恢复原版并重新核对，避免遗漏新约束")
    names = re.findall(r"^- (rs-[a-z0-9-]+)：", block.partition("### 按需技能\n")[2], re.M)
    if baseline is None:
        baseline = json.loads((HERE/"rules-baseline.json").read_bytes())
    if not isinstance(baseline, dict) or len(names) != len(baseline) or set(names) != set(baseline):
        raise ValueError("原始规则目录与审核清单不一致")
    for name in names:
        content = skills.get(name) if skills is not None else read(HOME/"skills"/name/"SKILL.md")
        if not content or digest(content) != baseline[name]:
            raise ValueError("分册缺失或与审核版本不一致，请用同版 rule-hub 同步后再试 "+name)
    template = compose(block, names)
    if "产品需求说明书" not in text[:a] + text[b:]:
        template = "软件开发按产品需求说明书、接口文档、测试组织，无接口时注明不适用。\n\n" + template
    body=(text[:a]+template+text[b:]).encode()
    result = f"<!-- codex-profile-v4 {digest(body)} {digest(data)} -->\n".encode()+body
    if len(result)>32768:
        raise ValueError("超出入口大小预算")
    return result


def candidate():
    """只在内存核验调用方提交的生成内容，不读取或更新用户基线。"""
    data = json.load(sys.stdin)
    base = data["base"]
    if base.count(START) != 1 or base.count(END) != 1:
        raise ValueError("受管区边界无效")
    block = base[base.index(START):base.index(END)+len(END)]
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
    text = base.decode()
    if text.count(START) != 1 or text.count(END) != 1 or text.index(END) < text.index(START):
        raise ValueError("受管区标记损坏")
    block = text[text.index(START):text.index(END)+len(END)]
    names = re.findall(r"^- (rs-[a-z0-9-]+)：", block.partition("### 按需技能\n")[2], re.M)
    skills = {p.parent.name: read(p) for p in (HOME/"skills").glob("rs-*/SKILL.md")}
    if set(names) != skills.keys() or len(names) != len(skills):
        raise ValueError("技能清单与已安装分册不一致")
    baseline = {k: digest(v) for k, v in sorted(skills.items())}
    reviewed = digest(block.encode())
    result = build(base, reviewed, baseline, skills)
    desired = {HERE/"reviewed.sha256": reviewed.encode(),
               HERE/"rules-baseline.json": (json.dumps(baseline,indent=2,ensure_ascii=False)+"\n").encode()}
    before = {p: read(p) for p in desired}
    before[BASE] = base
    before.update({HOME/"skills"/k/"SKILL.md":v for k,v in skills.items()})
    token = digest(result + b"".join(desired.values()))
    from health import rule_changes
    print("候选分册",len(skills),"入口字节数",len(result))
    print(*rule_changes(HOME),sep="\n")
    if not accept:
        print("复核来源与模板后使用 review --accept", token)
        return
    if accept != token:
        raise ValueError("候选摘要已变化，未修改")
    apply(HERE,before,desired)
    print("审核基线已更新，尚未部署")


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
            print("文件已就绪，请在 Codex 设置的 Hooks 中确认新路由已受信任且未重复。")
        return
    if build(BASE.read_bytes())!=result:
        raise ValueError("规则已变化，请重试")
    apply(HOME,before,desired)
    print("Codex 入口写入并校验成功，请新开会话。")
    if action=="deploy":
        print("在 Codex 设置的 Hooks 中审查 Local Codex routing v4。保持 rule-hub 的 UserPromptSubmit 停用，其余检查保持不变。")


def run(action):
    base=BASE.read_bytes()
    if not base.strip():
        raise ValueError("原始入口为空，已停止")
    if action=="check":
        if current() != build(base):
            raise ValueError("当前入口与已核验的源或模板不一致")
        if active_router(HOME) != current_release():
            raise ValueError("当前路由与发行版不一致")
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
        apply(HOME,before,desired)
        print("已恢复原始入口。若曾手动停用旧提示路由，请按需在 Codex 中恢复。")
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
        print("按需路由文件", "与 V4 一致" if router==expected else "未安装" if not router else "需更新")
        if router and (HOME/"config.toml").is_file():
            from health import diagnose
            print(diagnose(HOME,router[HOME/"hooks.json"]))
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
    except (OSError,ValueError) as err:
        sys.exit(str(err))
