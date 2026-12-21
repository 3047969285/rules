"""按需试运行单项检查，保留触发记录。"""
import json
import os
import tempfile
import time

from .config import config, config_path, trial_rules


class ExperimentError(Exception):
    pass


def save_trials(trials):
    path = config_path()
    data = config()
    data["experimental"] = trials
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def start(rule, known):
    if rule not in known:
        raise ExperimentError(f"没有这条规则: {rule}")
    trials = trial_rules()
    if rule in trials:
        raise ExperimentError(f"{rule} 已在试运行")
    save_trials({**trials, rule: time.time()})


def stop(rule):
    trials = trial_rules()
    if rule not in trials:
        raise ExperimentError(f"{rule} 不在试运行")
    save_trials({k: v for k, v in trials.items() if k != rule})


def report(rows, trials):
    """试运行只统计本次开始后的触发。未触发的试运行也显示。"""
    counts = dict.fromkeys(trials, 0)
    for row in rows:
        rule = row["rule"]
        if row.get("t", 0) >= trials.get(rule, 0):
            counts[rule] = counts.get(rule, 0) + 1
    return counts
