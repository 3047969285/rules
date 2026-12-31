"""Read-only diagnostics. Compare saved records with Codex's own hash, never grant trust."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading

SUFFIX = ':user_prompt_submit:0:0'
PLUGIN = 'rule-hub@rule-hub:hooks/hooks.json' + SUFFIX
EVENTS = {'UserPromptSubmit': SUFFIX, 'SessionStart': ':session_start:0:0'}


def record(text, key):
    # Recognize only the single table form written by this Codex client.
    pattern = r'^\[hooks\.state\."' + re.escape(key) + r'"\][ \t]*$([^\[]*)'
    rows = re.findall(pattern, text, re.M)
    if len(rows) != 1:
        return None, None
    flags = re.findall(r'^enabled\s*=\s*(\S+)', rows[0], re.M)
    hashes = re.findall(r'^trusted_hash\s*=\s*"(sha256:[a-f0-9]{64})"', rows[0], re.M)
    enabled = {():True, ('true',):True, ('false',):False}.get(tuple(flags))
    return enabled, hashes[0] if len(hashes)==1 else None


def probe(raw, explicit):
    """Use an empty temporary profile, no accounts, permissions, plugins or chats copied."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        real, alias = root/'storage', root/'.codex'
        real.mkdir()
        alias.symlink_to(real, target_is_directory=True)
        (real/'hooks.json').write_bytes(raw)
        checks = {event: suffix for event, suffix in EVENTS.items() if event in json.loads(raw)["hooks"]}
        keys = {str(root/'hooks.json')+suffix: (event, label) for event, suffix in checks.items()
                for root, label in ((real, "实际路径"), (alias, "目录别名"))}
        env = dict(PATH=os.environ['PATH'], HOME=str(root))
        if explicit:
            env['CODEX_HOME'] = str(alias)
        with subprocess.Popen(['codex','app-server'], cwd=root, env=env, text=True,
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as server:
            timer = threading.Timer(6,server.kill)
            timer.start()
            try:
                def rpc(n,method,params):
                    print(json.dumps(dict(id=n,method=method,params=params)),file=server.stdin,flush=True)
                    for line in server.stdout:
                        msg = json.loads(line)
                        if msg.get('id')==n:
                            return msg['result']
                    raise ValueError('Codex 未返回状态')
                rpc(1,'initialize',dict(clientInfo=dict(name='profile_check',version='1'),
                                         capabilities=dict(experimentalApi=True)))
                print('{"method":"initialized"}',file=server.stdin,flush=True)
                entries = rpc(2,'hooks/list',dict(cwds=[str(root)]))['data']
                matches = [(h["currentHash"], *keys[h["key"]]) for row in entries for h in row["hooks"]
                           if h["key"] in keys]
                hashes = {event: digest for digest, event, _ in matches}
                labels = {label for _, _, label in matches}
                if (len(matches) != len(checks) or hashes.keys() != checks.keys() or len(labels) != 1
                        or not all(re.fullmatch(r'sha256:[a-f0-9]{64}', h) for h in hashes.values())):
                    raise ValueError("无法唯一确定本地路由")
                return hashes, labels.pop()
            finally:
                timer.cancel()
                server.kill()


def fingerprint(raw):
    """单路径只需一次隔离查询。"""
    return probe(raw, True)[0]


def trust_status(recorded, current):
    enabled, saved = recorded
    if enabled is False:
        return "已关闭"
    if enabled is None or not saved:
        return "未找到可核对的记录"
    return "信任指纹匹配" if saved == current else "信任指纹不匹配"


def trust_report(home, raw, text):
    resolved = home.resolve()
    paths = {"实际路径": resolved}
    if resolved != home:
        paths["目录别名"] = home
    checks = [(event, suffix) for event, suffix in EVENTS.items() if event in json.loads(raw)["hooks"]]
    records = {(event, label): record(text, str(root/"hooks.json")+suffix)
               for event, suffix in checks for label, root in paths.items()}
    modes, current = [], {}
    if len(paths) > 1:
        for name, explicit in (("默认目录", False), ("指定 CODEX_HOME ", True)):
            hashes, label = probe(raw, explicit)
            if current and current != hashes:
                raise ValueError("不同入口返回不同 Hook 指纹")
            modes.append((name, label))
            current = hashes
    elif any(on and saved for on, saved in records.values()):
        current = fingerprint(raw)
    if home.resolve()!=resolved or (home/'config.toml').read_text()!=text or (home/'hooks.json').read_bytes()!=raw:
        return ["检查期间配置变化，请重试"]
    lines, missing = [], False
    for event, _ in checks:
        states = {label: trust_status(records[event, label], current.get(event)) for label in paths}
        missing |= any(status != "信任指纹匹配" for status in states.values())
        lines.append("本机入口完整性检查 "+event+" "+"，".join(k+v for k,v in states.items()))
        if modes:
            lines.append("隔离 CLI 检查 "+"。".join(f"{name}使用{key}，{states[key]}" for name,key in modes))
    if missing:
        lines.append("请在实际使用的客户端核对设置 → Hooks → Local Codex routing v4")
    return lines


def diagnose(home, raw):
    try:
        text = (home/'config.toml').read_text()
        enabled, _ = record(text, PLUGIN)
        plugin = {None: "未确认", False: "已关闭", True: "配置已启用"}[enabled]
        lines = ["插件同步状态检查"+plugin, *trust_report(home, raw, text), "实际会话调用尚未验证"]
        return "\n".join(lines)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError):
        return '无法验证信任状态，请查看 Codex 设置 → Hooks'


def rule_changes(home):
    """Report drift without rewriting original skills or silently refreshing the baseline."""
    from lifecycle import digest
    baseline = json.loads(Path(__file__).with_name('rules-baseline.json').read_text())
    from rulehub.targets import codex_inventory
    current = {name: digest(p.read_bytes()) for name,p in codex_inventory(home).items()}
    changes = {
        '新增': current.keys() - baseline.keys(),
        '缺失': baseline.keys() - current.keys(),
        '正文变更': {k for k in current.keys() & baseline.keys() if baseline[k] != current[k]},
    }
    return [label+' '+'、'.join(sorted(names)) for label,names in changes.items() if names]
