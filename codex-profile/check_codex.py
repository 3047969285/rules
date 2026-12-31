"""Local-only tests: no model calls, authentication or modification of the real profile."""
import hashlib
from profile import required_java, managed, targets
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

base = Path(__file__).resolve().parent
real = Path(os.getenv("CODEX_HOME") or Path.home()/".codex").expanduser().absolute()
names = [real/targets.codex_path(name) for name in json.loads((base/"rules-baseline.json").read_bytes())]


def snapshot():
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in [real/"AGENTS.md"]+names}


def invoke(action, ok=True):
    proc = subprocess.run(["/usr/bin/python3", "-B", str(base/"profile.py"), action],
                          cwd=work, env=env, text=True, capture_output=True, timeout=10)
    assert (proc.returncode == 0)==ok, (action, proc.stderr, proc.stdout)
    return proc.stdout


def render():
    proc = subprocess.run(["codex","debug","prompt-input","只读检查 Mapper 查询"],
                          cwd=work,env=env,capture_output=True,text=True,timeout=30,check=True)
    return json.dumps(json.loads(proc.stdout),ensure_ascii=False)


before=snapshot()
with tempfile.TemporaryDirectory() as d:
    home=Path(d)/"codex"
    work=Path(d)/"repo"
    home.mkdir()
    work.mkdir()
    env=dict(os.environ,HOME=d,CODEX_HOME=str(home),RULEHUB_CONFIG=str(home/"config.json"))
    orig=home/"AGENTS.md"
    out=home/"AGENTS.override.md"
    shutil.copyfile(real/"AGENTS.md",orig)
    for p in names:
        dest=home/p.relative_to(real)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p,dest)
    (work/"AGENTS.md").write_text("LOCAL_PROJECT_SENTINEL")
    first=render()
    assert "LOCAL_PROJECT_SENTINEL" in first and "### prompt-optimize" in first
    assert "未启用" in invoke("status")
    invoke("enable")
    lean=out.read_bytes()
    prefix, _, rest = orig.read_bytes().partition(b"<!-- rulehub:begin -->")
    _, _, suffix = rest.partition(b"<!-- rulehub:end -->")
    body = lean.split(b"\n",1)[1]
    assert body.startswith(prefix) and body.endswith(suffix)
    personal = len(prefix) + len(suffix)
    assert len(lean) < len(orig.read_bytes()) and len(lean) <= 32768
    assert "内容一致" in invoke("enable")
    second=render()
    security=orig.read_text().split("### security-confidentiality\n")[1].split("\n### ")[0].strip()
    assert security in lean.decode()
    assert "LOCAL_PROJECT_SENTINEL" in second
    _, block, _ = managed(orig.read_text())
    for section in block.partition("### 按需技能")[0].split("\n### ")[1:]:
        name, _, text = section.partition("\n")
        if name == "00-core-digest":
            lines = lean.decode().replace("；", "。").splitlines()
            assert all(lines.count(line) == 1 for line in text.splitlines() if line.startswith("- ")), name
        else:
            assert lean.decode().count(text.strip()) == 1, name
    assert second.count(json.dumps(lean.decode().strip(),ensure_ascii=False)[1:-1])==1
    java=sorted(required_java())
    assert len(names)==len(set(names)) and all(home/targets.codex_path(name) in
        [home/p.relative_to(real) for p in names] for name in java)
    pipeline=(home/targets.codex_path(targets.PIPELINE)).read_text()
    assert targets.PIPELINE in second and "09-checklist" in pipeline
    for name in java:
        if name != targets.PIPELINE:
            assert name not in second and name+".md" in pipeline and (home/targets.codex_path(name)).is_file()
    print('CLI profile bytes',orig.stat().st_size,len(lean),'rendered JSON bytes',len(first.encode()),len(second.encode()))
    print('Java skill metadata visible',sum(s in first for s in java),sum(s in second for s in java))
    print('Security block, project instructions, Java references OK', len(java))
    orig.write_bytes(orig.read_bytes()+b'\nLOCAL_NOTE\n')
    invoke("status",False)
    invoke("enable")
    assert "LOCAL_NOTE" in out.read_text() and not any(home.glob("ruleprofile-backup-*"))
    old=out.read_bytes()
    orig.write_bytes(orig.read_bytes().replace(b"<!-- rulehub:begin -->", b"<!-- rulehub:begin -->\nchanged"))
    invoke("enable",False)
    assert out.read_bytes()==old
    invoke("restore")
    assert not out.exists() and 'LOCAL_NOTE' in render()
    orig.write_bytes((real/"AGENTS.md").read_bytes())
    out.symlink_to(orig)
    for a in ("restore","enable","status"):invoke(a,False)
    out.unlink()
    (home/targets.codex_path(java[0])).write_text("")
    invoke("enable",False)
    assert not out.exists()
    print('Re-enable, restore, source change, symlink and missing rule checks OK')
assert before==snapshot()
print('Unmodified originals',len(before))
