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


def fingerprint(raw):
    """Use an empty temporary profile, no accounts, permissions, plugins or chats copied."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root/'hooks.json').write_bytes(raw)
        env = dict(PATH=os.environ['PATH'], HOME=str(root), CODEX_HOME=str(root))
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
                matches = [h['currentHash'] for row in entries for h in row['hooks']
                           if h['key']==str(root/'hooks.json')+SUFFIX]
                if len(matches)!=1 or not re.fullmatch(r'sha256:[a-f0-9]{64}',matches[0]):
                    raise ValueError('无法唯一确定本地路由')
                return matches[0]
            finally:
                timer.cancel()
                server.kill()


def diagnose(home, raw):
    config = home/'config.toml'
    try:
        text = config.read_text()
        old,_ = record(text,PLUGIN)
        # Codex 以解析软链接后的实际目录登记状态，旧别名记录不足以证明已信任。
        enabled,saved = record(text,str(home.resolve()/'hooks.json')+SUFFIX)
        plugin = {None:'未确认',False:'已关闭',True:'未关闭，检查是否重复加载'}[old]
        if enabled is False:
            status = '已关闭'
        elif enabled is None or not saved:
            status = '未找到可核对的信任记录'
        elif fingerprint(raw) != saved:
            status = '当前版本与信任记录不匹配，请在 Codex 设置 → Hooks 审查并信任新版'
        else:
            status = '信任指纹匹配，实际会话调用尚未验证'
        if config.read_text()!=text or (home/'hooks.json').read_bytes()!=raw:
            return '检查期间配置变化，请重试'
        return '旧插件提示路由' + plugin + '\n本机提示路由' + status
    except (OSError,ValueError,KeyError,TypeError,AttributeError,subprocess.SubprocessError):
        return '无法验证信任状态，请查看 Codex 设置 → Hooks'


def rule_changes(home):
    """Report drift without rewriting original skills or silently refreshing the baseline."""
    from lifecycle import digest
    baseline = json.loads(Path(__file__).with_name('rules-baseline.json').read_text())
    current = {p.parent.name:digest(p.read_bytes()) for p in (home/'skills').glob('rs-*/SKILL.md')}
    changes = {
        '新增': current.keys() - baseline.keys(),
        '缺失': baseline.keys() - current.keys(),
        '正文变更': {k for k in current.keys() & baseline.keys() if baseline[k] != current[k]},
    }
    return [label+' '+'、'.join(sorted(names)) for label,names in changes.items() if names]
