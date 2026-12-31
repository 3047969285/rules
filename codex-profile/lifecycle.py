"""Local Codex file operations. No editing of plugin caches, trust records, or shared config."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import tempfile


V3_DRIVER = "fd64a00ea853e3b094c64a98e8c8453cd552522407e74d3bbd057b5a2acf680f"
V4_ORIGINAL_DRIVER = "4a18f4b7b8ba18c3237ea3710c02dac7e7ca02b5dda81a31fd16b8d00cf197b5"
V4_PREVIOUS_DRIVER = "55e8cec7c901c41811d6e9e22a821de65440bd3821e1388055783c0ffe74eb59"
V4_CONTEXT_DRIVER = "bbe06fe425e8a6fa01dc5890568d8a301f65d83486b65927237369eb42b92373"
V4_NATIVE_DRIVER = "45664f49435ff0c2e964b50e765770b5571082514bfa6486185d7b7ffbd15e71"
V4_DELTA_DRIVER = "e6d036bf4e96da6b209a4719a0028c07e3afb1661b035f02d7f4f410da8961a2"
V4_DRIVER = "502c551269cdb6f2cfe905d89a0aa1d111af5f7c4ef1693c3f1a634fa36e6c73"
V4_BACKUP_DRIVER = "e50df45dc7c9152b3d835a83a19f469f9ce0cb83d9a6166b4e2217ccd5177ad3"
V4_WINDOW_DRIVER = "ad94ac134619cb7f77eb7f8106f16496fd2baf0f3dfd2bc9a2887cd7d4ed10ba"
V4_DESKTOP_DRIVER = "ea08201044aa4e1e907af1416862c56a32217f5a0b58b4261d7e636ddeb9e500"
RELEASES = {V4_BACKUP_DRIVER: "v4", V4_WINDOW_DRIVER: "v4", V4_DESKTOP_DRIVER: "v4", V4_DELTA_DRIVER: "v4", V4_NATIVE_DRIVER: "v4", V4_CONTEXT_DRIVER: "v4", V3_DRIVER: "v3", V4_ORIGINAL_DRIVER: "v4", V4_PREVIOUS_DRIVER: "v4",
            "0af5e3ee1278806c1172ebca3ddd89c4df9748f512388a800bcca673d688244c": "v4",
            "09eccc2f49fc5fbc50b4da9a3e1fe983fb302c1da6f853fb4cced4978b67c1c6": "v4",
            "91811c2bd8a387c76fd5bdf55cc703fd8bd57134fc6468e337a63214c470c52f": "v4",
            "59c86b055759f52cc1eb77ce9099d94a5802204d597aa30720fd8bcf277a52be": "v4",
            "80409c15182e0aa1f848dd9fb5d4dc1aa1412c7e9eadd4de262a6a33d3341aba": "v4",
            "92905569efbc73e96d0694ea7734824c7bfd7269c33446102ca675af4f742c73": "v4",
            "b2da4572db0e9f3f89afea0eaee51d1dbbb71ac036c1aa3a2aa478d7e3ee8500": "v4",
            "7cc4b2e70edc8a90fbb0c14a934bf3337a855745eab95a1e5425d09aa47cbdf7": "v4",
            "36a4a1f9e1df3cb28f90ee54af60b7a929ce79d4d9e40421f1f07dc9f28e868f": "v4", V4_DRIVER: "v4"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("拒绝修改链接或非普通文件 " + str(path))
    return path.read_bytes() if path.exists() else None


def canonical_home(home):
    """同一默认目录仅生成一条命令，独立配置目录保持独立。"""
    alias = Path.home()/".codex"
    if home != alias and alias.is_symlink() and home.is_dir() and home.resolve() == alias.resolve():
        return alias
    return home


def router_files(home, script):
    stamp = digest(script)
    version = RELEASES.get(stamp)
    if not version:
        raise ValueError("路由脚本未通过版本核验，未写入")
    driver = home / ("local-codex-router-" + stamp[:16] + ".py")
    command_path = canonical_home(home)/driver.name if stamp == V4_DRIVER else driver
    handler = {"type": "command", "command": "/usr/bin/python3 -I -B " + shlex.quote(str(command_path)), "timeout": 5}
    config = {"description": "Local Codex routing " + version, "hooks": {"UserPromptSubmit": [{"hooks": [handler]}]}}
    if stamp in (V4_CONTEXT_DRIVER, V4_NATIVE_DRIVER, V4_DELTA_DRIVER, V4_DESKTOP_DRIVER, V4_WINDOW_DRIVER, V4_BACKUP_DRIVER, V4_DRIVER):
        config["hooks"]["SessionStart"] = [{"matcher": "^(resume|compact|fork)$", "hooks": [handler]}]
    return {driver: script, home / "hooks.json": (json.dumps(config, ensure_ascii=False, indent=2)+"\n").encode()}


def active_router(home):
    """Recognize only our exact generated pair, never arbitrary user commands."""
    hook = home / "hooks.json"
    raw = read(hook)
    drivers = list(home.glob("local-codex-router-*.py"))
    if raw is None and not drivers:
        return {}
    if len(drivers)>1 or (drivers and raw is None):
        raise ValueError("路由脚本重复或缺少 hooks.json，保留现场，请检查")
    for path in drivers:
        data = read(path)
        if data is not None:
            for root in dict.fromkeys((home, home.resolve())):
                expected = router_files(root, data)
                if root/path.name in expected and raw == expected[root/"hooks.json"]:
                    return {home/p.name: value for p, value in expected.items()}
    raise ValueError("存在其他 hooks.json 或手工修改，本工具不覆盖。可单独使用精简入口。")


def stage(target, content):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            Path(f.name).unlink()
            raise
        return Path(f.name)


def apply(home, before, desired):
    """Only publish fully written files. Retain originals and roll back completed steps on failure."""
    changes = [p for p in desired if before[p] != desired[p]]
    if not changes:
        return
    pending, saved, done = {}, {}, []
    folder = None
    try:
        for p in changes:
            if desired[p] is not None:
                pending[p] = stage(p, desired[p])
        if any(read(p) != data for p, data in before.items()):
            raise ValueError("检查期间文件变化，已停止")
        for p in changes:
            if read(p) != before[p]:
                raise ValueError("文件已被其他程序修改")
            if before[p] is not None:
                if folder is None:
                    folder = Path(tempfile.mkdtemp(prefix="ruleprofile-backup-", dir=home))
                    print("上一个版本保存在", folder)
                backup = folder / p.name
                p.rename(backup)
                saved[p] = backup
                if read(backup) != before[p]:
                    raise ValueError("归档内容变化，已停止")
            if p in pending:
                os.link(pending[p], p)
                done.append(p)
        if any(read(p) != data for p, data in desired.items()):
            raise ValueError("切换后校验失败")
    except BaseException:
        # Never remove a concurrent writer's file, even if its text matches.
        for p in reversed(done):
            if not p.is_symlink() and p.exists() and os.path.samefile(p, pending[p]):
                p.unlink()
        for p, backup in saved.items():
            if not os.path.lexists(p):
                os.link(backup, p)
        raise
    finally:
        for tmp in pending.values():
            tmp.unlink(missing_ok=True)


def locked(home, operation):
    fd = os.open(home, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return operation()
    finally:
        os.close(fd)
