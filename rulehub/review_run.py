"""调用最便宜的模型做只读复核 结束钩子与流水线阶段评审共用"""
import json
import os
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
    except (OSError, UnicodeError, subprocess.SubprocessError) as e:
        last_error = type(e).__name__
        return ""


def parse_evidence(text):
    """每层字段只能出现一次。歧义不能由字段顺序决定，不把原始内容回显到日志。"""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("证据字段重复")
        return result

    def nonfinite(_):
        raise ValueError("证据含非法数值")

    try:
        return json.loads(text, object_pairs_hook=unique, parse_constant=nonfinite)
    except RecursionError:
        raise ValueError("证据嵌套过深") from None


def extract_json(text):
    """仅接收完整的单个评审对象。"""
    try:
        data = parse_evidence(text or "")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
