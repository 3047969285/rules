"""调用最便宜的模型做只读复核 结束钩子与流水线阶段评审共用"""
import json
import os
import re
import subprocess
import tempfile

from hooks._secrets import redact


last_error = ""


def ask_reviewer(prompt, model, timeout=90, *, authorized=False):
    """返回模型原始输出 失败返回空串并把原因记在 last_error 子进程里所有钩子关闭 避免递归"""
    global last_error
    if authorized is not True:
        last_error = "未获本次外发授权"
        return ""
    last_error = ""
    stub = os.environ.get("RULEHUB_REVIEWER_CMD")
    cmd = [stub] if stub else ["claude", "-p", "--model", model, "--tools", "", "--no-session-persistence",
                               "--disable-slash-commands", "--setting-sources", "", "--output-format", "text"]
    try:
        with tempfile.TemporaryDirectory(prefix="rulehub-review-") as cwd:
            r = subprocess.run(cmd, input=redact(prompt), capture_output=True, text=True, timeout=timeout,
                               cwd=cwd, env=dict(os.environ, RULEHUB_REVIEW="1"))
        last_error = f"复核命令退出码 {r.returncode}" if r.returncode else ""
        return redact(r.stdout) if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError) as e:
        last_error = type(e).__name__
        return ""


def extract_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
