"""配置读取 钩子与命令行共用 文件 ~/.config/rulehub/config.json"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import math
import hashlib
import os
import time

DEFAULT_REVIEWERS = {"claude": "haiku", "codex": "gpt-6-luna", "cursor": "composer-2.5"}


def cache_dir():
    return os.environ.get("RULEHUB_CACHE") or os.path.expanduser("~/.cache/rulehub")


def config_path():
    return os.environ.get("RULEHUB_CONFIG") or os.path.expanduser("~/.config/rulehub/config.json")


TRIAL_TTL = 3600


def parse_config(raw):
    """无歧义地读取原配置。试运行的损坏字段不能隐式关闭正式检查。"""
    from .review_run import parse_evidence
    data = parse_evidence(raw)
    if not isinstance(data, dict):
        raise ValueError("配置顶层必须为对象")
    trials = data.get("experimental", {})
    if not isinstance(trials, dict) or any(
            not key.strip() or type(value) not in (int, float) or not -2**53 < value < 2**53
            or not math.isfinite(value) for key, value in trials.items()):
        raise ValueError("试运行配置无效")
    return data


_event_settings = ContextVar("rulehub_event_settings", default=None)


@contextmanager
def event_settings():
    """同一钩子内使用一致的配置。退出即释放，严格校验仍读原文件。"""
    token = _event_settings.set(config())
    try:
        yield
    finally:
        _event_settings.reset(token)


def config(*, strict=False):
    current = _event_settings.get()
    if not strict and current is not None:
        return current
    try:
        with open(config_path(), encoding="utf-8") as f:
            return parse_config(f.read())
    except FileNotFoundError:
        if not strict or not os.path.lexists(config_path()):
            return {}
    except (OSError, ValueError):
        if not strict:
            return {}
    raise ValueError("无法核验本地配置，停止个人交付")


def backups_enabled():
    """跨客户端使用同一开关。只有明确启用时才写历史副本。"""
    return config(strict=True).get("backup_on_update") is True


def enabled(name):
    """复核员自己的子进程里所有钩子一律关闭 避免递归"""
    if os.environ.get("RULEHUB_REVIEW"):
        return False
    hooks = config().get("hooks", {})
    return not (isinstance(hooks, dict) and hooks.get(name) is False)


def trial_rules(data=None):
    """只在有效期内降级，读取时不刷新开始时间、不回写配置。"""
    trials = (config() if data is None else data).get("experimental", {})
    now = time.time()
    return {key: start for key, start in trials.items() if 0 < start <= now < start + TRIAL_TTL}


def trial(rule):
    """试运行中的规则只记录不拦截"""
    return rule in trial_rules()


def in_scope(path, key="java_scope"):
    """配置了范围就只管范围内的路径 没配置则不限制"""
    roots = config().get(key)
    if not roots:
        return True
    real = os.path.realpath(path)
    return any(real == r or real.startswith(r + os.sep) for r in (os.path.realpath(os.path.expanduser(x)) for x in roots))


def reviewers():
    custom = config().get("reviewers")
    return {**DEFAULT_REVIEWERS, **(custom if isinstance(custom, dict) else {})}


def new_text(tool_input):
    """本次 Write Edit MultiEdit 将要写入的新内容"""
    if "content" in tool_input:
        return tool_input["content"]
    if "new_string" in tool_input:
        return tool_input["new_string"]
    return "\n".join(e.get("new_string", "") for e in tool_input.get("edits", []))


def violations_path():
    return os.environ.get("RULEHUB_VIOLATIONS") or os.path.expanduser("~/.local/share/rulehub/violations.jsonl")


def log_violation(hook, rule, detail=""):
    """记录一次违规或拦截 detail 必须已脱敏"""
    from hooks._secrets import redact
    try:
        path = violations_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        row = {"t": time.time(), "hook": hook, "rule": rule, "detail": redact(detail.replace(os.getcwd(), "[项目]"))[:200],
               "project_id": hashlib.sha256(os.path.realpath(os.getcwd()).encode()).hexdigest()[:16]}
        if trial(rule):
            row["trial"] = True
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_violations(days=None, *, trials=None):
    """保留有效行并返回坏行数，读取失败单独报错，不回显日志内容。"""
    from .review_run import parse_evidence
    cutoff = time.time() - days * 86400 if days else 0
    rows, bad = [], 0
    trials = trials or {}
    path = violations_path()
    try:
        with open(path, "rb") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    row = parse_evidence(line.decode("utf-8"))
                    if not isinstance(row, dict):
                        raise ValueError
                    if row.get("hook") == "verdict":
                        continue
                    stamp = row.get("t")
                    if (type(stamp) not in (int, float) or not 0 < stamp < 2**53
                            or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("hook", "rule"))
                            or type(row.get("trial", False)) is not bool):
                        raise ValueError
                except (ValueError, RecursionError):
                    bad += 1
                    continue
                if stamp >= cutoff:
                    # 旧记录可能没有模式标记，只能用仍可核实的试运行起点补足。
                    if "trial" not in row and row["rule"] in trials:
                        row["trial"] = stamp >= trials[row["rule"]]
                    rows.append(row)
    except OSError as exc:
        if not isinstance(exc, FileNotFoundError) or os.path.lexists(path):
            raise ValueError("无法读取触发日志，统计未完成") from None
    return rows, bad
