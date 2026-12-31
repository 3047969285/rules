"""只读审计，不调用客户端、不更改信任。"""
import hashlib
import json
from pathlib import Path
import re
import os
import subprocess
import sys

from . import config, enforcers, files, targets


def sha(data):
    return hashlib.sha256(data).hexdigest()


# 随发行版提供，插件缓存无需包含独立能力的第二份正文。
SKILL_FILES = {
    "frontend-design": {
        "SKILL.md": "acec1de040e2ab28b81a36d4c566bb0f5d76c8e6628a8951eda49765e19c8fbc",
        "agents/openai.yaml": "fe94c337696781bef1f7a74955d49bac2d057e0954528420dccbd17e974a33e7",
        "references/interaction.md": "ce22bbf3bd445929edeb290a8712538c67be2d376e3e55f1572d93c1d2f90770",
        "references/verify.md": "ce342af187e5c4e3b0df44f8501dbbb835761b8f26799409a1f6e2372afeeed8",
        "references/visual.md": "bf6a2b3701f0ae2e2c9f3f5a83a9d29a0422874953ce8dcf4f1944b4c4f539ba"
    },
    "game-reference-modeling": {
        "SKILL.md": "1c767c1c0f68f9e18b34bbc814b1847f41f58e7c362f3952326a48314be2c3ab",
        "agents/openai.yaml": "ec9de6b306c1047f967cbba379364f2b881bef3b443f123e22cc2b0d8e9b4c1b",
        "scripts/audit_model.py": "93123aa7eee388b9ba1effdc0cf70c137e3b4466e165031bd8872290a9ba7797",
        "scripts/render_views.py": "41d6943533c32ae22a28412be63293c3b54f57f4b0e9caf0e8da10c50e8b479f",
        "scripts/view_records.py": "a03279c2b178c4fca4ef85c8f3e8c38356de084e5652effd330edf5a69c62382"
    }
}


def skill_edition(root, baseline):
    """同一份已复核清单决定入口版本。未安装的可选能力不影响版本。"""
    active = {name: manifest for name, manifest in SKILL_FILES.items()
              if os.path.lexists(Path(root)/"skills"/name)}
    payload = {"rules": baseline, "dependencies": active}
    return sha(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())[:20]


def skill_issues(root, *, notices=True):
    """缺省的可选能力只提示回退。已安装则逐项核对发行文件，不导入本地代码。"""
    issues, absent = [], []
    base = Path(root)/"skills"
    for name, expected in SKILL_FILES.items():
        directory = base/name
        if not directory.exists() and not directory.is_symlink():
            absent.append(name)
            continue
        for relative, digest in expected.items():
            key = name + "/" + relative
            try:
                data = files.read(files.child(base, key))
                if data is None:
                    issues.append("依赖文件缺失 " + key)
                elif sha(data) != digest:
                    issues.append("依赖文件与发行版不一致 " + key)
            except (OSError, files.Conflict):
                issues.append("无法核验依赖文件 " + key)
    if absent and notices:
        print("可选能力未安装，使用分册回退，未核验 " + "、".join(absent))
    return issues


def override_issues(home):
    root = Path(home).expanduser()/".codex"
    override = root/"AGENTS.override.md"
    if override.is_symlink():
        return ["Codex 覆盖入口为链接，需人工核对"]
    if not override.exists():
        return []
    data = override.read_bytes()
    if not data.startswith(b"<!-- codex-profile-"):
        return ["存在自定义 Codex 覆盖入口，无法确认受管规则实际加载"]
    header, _, body = data.partition(b"\n")
    match = re.fullmatch(rb"<!-- codex-profile-v4 ([0-9a-f]{64}) ([0-9a-f]{64}) -->", header)
    base = root/"AGENTS.md"
    if not match or not base.is_file() or (sha(body).encode(), sha(base.read_bytes()).encode()) != match.groups():
        return ["Codex V4 入口过期或被改动，请复核基线并重新部署"]
    issues = []
    directory = Path(__file__).resolve().parents[1]/"codex-profile"
    if (directory/"rules-baseline.json").is_file():
        expected = json.loads((directory/"rules-baseline.json").read_bytes())
        try:
            actual = {name: sha(p.read_bytes()) for name, p in targets.codex_inventory(root).items()}
        except (ValueError, files.Conflict) as exc:
            return [str(exc)]
        if expected != actual:
            issues.append("Codex 分册与发行基线不一致，请检查 profile.py review")
        stamp = f"<!-- rulehub-skills {skill_edition(root, expected)} -->".encode()
        if stamp not in body:
            issues.append("Codex 分册或依赖版本变化，请复核后重新部署")
        block = base.read_text()
        a, b = block.find(targets.BEGIN), block.find(targets.END)
        if a < 0 or b < a or sha(block[a:b+len(targets.END)].encode()) != (directory/"reviewed.sha256").read_text().strip():
            issues.append("Codex 常驻区与发行基线不一致")
    return issues


def target_issues(root, generated, block, home, *, notices=True):
    """三个检查入口核对同一套文件、有效入口和依赖。"""
    issues = [f"{root}: {msg}" for msg in targets.drift(root, generated)]
    for relative, content in generated.items():
        issues.extend(f"{relative}: {msg}" for msg in targets.validate(relative, content))
    if block and root == os.path.dirname(block[0]):
        issues.extend(targets.agents_drift(*block))
        issues.extend(override_issues(home))
        issues.extend(skill_issues(root, notices=notices))
        for relative in generated:
            if relative.startswith("skills/") and (Path(home).expanduser()/".agents"/relative).is_file():
                issues.append(f"发现与 Codex 重名的技能 .agents/{relative}，请核对并归档重复来源")
    return issues


def plugin_issues(home, clients):
    """只核对指定客户端的发行副本，不能由仓库自身的检查推断客户端已更新。"""
    if not clients:
        return []
    repo = Path(__file__).resolve().parents[1]
    manifest = ".claude-plugin/plugin.json"
    try:
        version = json.loads((repo/manifest).read_bytes()).get("version")
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            return ["插件清单版本无效"]
        paths = [manifest, "bin/rulehub", "hooks/hooks.json", "rulehub/JavaStructure.java", "rulehub/frontend.cjs"]
        for folder in ("rulehub", "hooks"):
            paths.extend(p.relative_to(repo).as_posix() for p in (repo/folder).glob("*.py"))
        expected = {rel: (repo/rel).read_bytes() for rel in paths}
    except (OSError, AttributeError, ValueError):
        return ["无法核对插件发行清单或同步程序"]
    issues = []
    for client in dict.fromkeys(clients):
        root = Path(home).expanduser()/("."+client)
        for rel, data in expected.items():
            try:
                path = files.child(root, f"plugins/cache/rule-hub/rule-hub/{version}/{rel}")
                if files.read(path) == data:
                    continue
            except (OSError, files.Conflict):
                pass
            issues.append(f"{client} 插件 {version} 缺失或不一致，请更新并复核 {rel}")
            break
    return issues


def report(args, rules, src, known=()):
    auto, manual, missing, gaps, stale = enforcers.report(rules, enforcers.load(src))
    external, prompt, local = [], [], []
    for key, entry in auto.items():
        handlers = entry["hooks"]
        bucket = (external if all(s.startswith("rule_review") for s in handlers) else
                  prompt if all(s.startswith("rule_router") for s in handlers) else local)
        bucket.append(key)
    print(f"执行方式登记（非运行证明） 本地检查或命令 {len(local)}，仅授权外审 {len(external)}，"
          f"仅提示 {len(prompt)}，人工 {len(manual)}")
    for key in gaps:
        print(f"部分覆盖 {key}  {gaps[key]}")
    print(f"未登记 {len(missing)}，过期 {len(stale)}，试运行 {len(config.trial_rules())}")
    root = Path(args.home).expanduser()/".codex"
    issues = list(missing) + list(stale) + plugin_issues(args.home, getattr(args, "plugin", None))
    if (root/"AGENTS.override.md").is_file():
        drivers = list(root.glob("local-codex-router-*.py"))
        hooks = root/"hooks.json"
        if len(drivers) != 1 or not hooks.is_file():
            issues.append("V4 本地路由未安装或重复")
        else:
            path = drivers[0]
            expected = Path(__file__).resolve().parents[1]/"codex-profile/codex_router.py"
            if (path.is_symlink() or path.name != "local-codex-router-"+sha(path.read_bytes())[:16]+".py"
                    or (expected.is_file() and expected.read_bytes() != path.read_bytes())
                    or str(path) not in hooks.read_text()):
                issues.append("路由文件与配置或发行版不一致")
        compiler = Path(__file__).resolve().parents[1]/"codex-profile/profile.py"
        if sys.platform == "darwin" and compiler.is_file() and not issues:
            # 编译器检查模式只读取本地入口和文件。不会启动客户端或修改信任。
            try:
                result = subprocess.run([sys.executable, "-B", str(compiler), "check"],
                    env=dict(os.environ, CODEX_HOME=str(root.absolute())), capture_output=True, timeout=10)
                if result.returncode:
                    details = result.stderr.decode(errors="replace").strip().splitlines()
                    if not details or any(line not in known for line in details):
                        issues.append("V4 入口、模板或路由不一致，请核对 profile.py status")
            except subprocess.TimeoutExpired:
                issues.append("V4 本地复验超时")
        print("实际信任与运行状态需另查客户端 Hooks 和事件记录")
    return issues
