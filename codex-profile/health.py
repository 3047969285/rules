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
        keys = {str(real/'hooks.json')+SUFFIX: '实际路径', str(alias/'hooks.json')+SUFFIX: '目录别名'}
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
                matches = [(h['currentHash'],keys[h['key']]) for row in entries for h in row['hooks']
                           if h['key'] in keys]
                if len(matches)!=1 or not re.fullmatch(r'sha256:[a-f0-9]{64}',matches[0][0]):
                    raise ValueError('无法唯一确定本地路由')
                return matches[0]
            finally:
                timer.cancel()
                server.kill()


def fingerprint(raw):
    """单路径只需一次隔离查询。"""
    return probe(raw, True)[0]


def diagnose(home, raw):
    config = home/'config.toml'
    try:
        text = config.read_text()
        enabled, _ = record(text, PLUGIN)
        plugin = {None: '未确认', False: '已关闭', True: '配置已启用'}[enabled]
        resolved = home.resolve()
        physical = record(text, str(resolved/'hooks.json') + SUFFIX)
        logical = record(text, str(home/'hooks.json') + SUFFIX)
        # 客户端默认目录和显式 CODEX_HOME 可能使用不同的配置键。只陈述各自的记录。
        rows = [("实际路径", physical)]
        modes = []
        current = None
        if home != resolved:
            rows.append(("目录别名", logical))
            for name, explicit in (("默认目录", False), ("指定 CODEX_HOME ", True)):
                digest, key = probe(raw, explicit)
                if current is not None and current != digest:
                    return "两种启动方式的指纹不同，请在使用的客户端核对 Hooks"
                modes.append((name, key))
                current = digest
        elif physical[0] and physical[1]:
            current = fingerprint(raw)
        states = {}
        for label, (on, saved) in rows:
            if on is False:
                status = "已关闭"
            elif on is None or not saved:
                status = "未找到可核对的记录"
            elif saved == current:
                status = "信任指纹匹配"
            else:
                status = "信任指纹不匹配"
            states[label] = status
        if home.resolve()!=resolved or config.read_text()!=text or (home/'hooks.json').read_bytes()!=raw:
            return '检查期间配置变化，请重试'
        paths = "，".join(k + v for k,v in states.items())
        lines = ["插件同步状态检查" + plugin, "本机入口完整性检查 UserPromptSubmit " + paths]
        if modes:
            lines.append("隔离 CLI 检查 " + "。".join(f"{name}使用{key}，{states[key]}" for name,key in modes))
        if "SessionStart" in json.loads(raw).get("hooks", {}):
            lines.append("恢复和压缩另用 SessionStart，请在客户端单独核对该项信任。")
        if any(state != "信任指纹匹配" for state in states.values()):
            lines.append("请在使用的客户端核对设置 → Hooks → Local Codex routing v4")
        return "\n".join(lines + ["实际会话调用尚未验证"])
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
