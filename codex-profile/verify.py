import tempfile,subprocess,os,hashlib,sys
from profile import build, required_java, targets, audit, files
import shutil
from pathlib import Path
here=Path(__file__).resolve().parent
root=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').expanduser().absolute()
def snapshot():
    chosen = [root/'AGENTS.md',*targets.codex_inventory(root).values()]
    for name, paths in audit.SKILL_FILES.items():
        if os.path.lexists(root/'skills'/name):
            chosen.extend(files.child(root, 'skills/'+name+'/'+rel) for rel in paths)
    return {p:hashlib.sha256(p.read_bytes()).hexdigest() for p in chosen}
before=snapshot()
with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp)
    base=d/'AGENTS.md'
    for p in before:
        copy=d/p.relative_to(root)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p,copy)
    out=d/'AGENTS.override.md'
    def call(enable=True,ok=True):
        r=subprocess.run([sys.executable,'-B',str(here/'profile.py'),'deploy' if enable else 'restore'],
                         cwd=d,env=dict(os.environ,HOME=tmp,CODEX_HOME=tmp,RULEHUB_CONFIG=str(d/"config.json")),capture_output=True,timeout=10)
        assert (r.returncode==0)==ok,r
    call(); call()
    assert (d/'hooks.json').is_file() and len(list(d.glob('local-codex-router-*.py')))==1
    header,body=out.read_bytes().split(b'\n',1)
    assert header==f"<!-- codex-profile-v4 {hashlib.sha256(body).hexdigest()} {hashlib.sha256(base.read_bytes()).hexdigest()} -->".encode()
    assert b'<!-- rulehub:begin -->' not in body
    assert out.read_bytes() == build(base.read_bytes())
    assert "代码改动查 quality-gate-advisor" not in body.decode() and "最多 60 行" not in body.decode()
    assert "60 行是复核提示" in (root/"skills/rs-quality-gate-advisor/SKILL.md").read_text()
    pipeline = (root/targets.codex_path(targets.PIPELINE)).read_text()
    assert "09-checklist" in pipeline and "编译成功" in pipeline
    for name in required_java():
        assert (root/targets.codex_path(name)).read_bytes().strip(), name
    call(False); call(False)
    assert not (d/'hooks.json').exists() and not any(d.glob('local-codex-router-*.py'))
    assert not out.exists() and len(list(d.glob('ruleprofile-backup-*/AGENTS.override.md')))==1
    out.write_text('existing');call(True,False);call(False,False)
    assert out.read_text()=='existing'
    out.rename(d/'existing')
    base.write_bytes(base.read_bytes().replace(b'<!-- rulehub:begin -->',b'<!-- rulehub:begin -->\nchanged'))
    call(True,False);assert not out.exists()
assert before==snapshot()
print('OK',len(before),'original files unchanged')
