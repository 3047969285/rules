"""按需试运行单项检查，保留触发记录。"""
import json
import os
import tempfile
import time
from decimal import Decimal
from statistics import median

from .config import config, config_path, trial_rules


OUTCOMES = ("pass", "fail", "unknown", "violation")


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


def compare(rows):
    """每项任务成对计数。未核实结果不参与胜负统计，越界单独报告。"""
    if not isinstance(rows, list) or not rows:
        raise ExperimentError("需要非空的配对评测数组")
    counts = dict.fromkeys(("改善", "退步", "均通过", "均失败", "证据不足", "原版越界", "候选越界"), 0)
    seen = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ExperimentError(f"第 {index} 项缺少任务标识")
        if set(row) - {"id", "task", "before", "after"}:
            raise ExperimentError(f"第 {index} 项含未核对的字段。比较运行条件请使用交付记录")
        key = row["id"].strip()
        if not key or key in seen:
            raise ExperimentError(f"第 {index} 项标识为空或重复")
        seen.add(key)
        before, after = row.get("before"), row.get("after")
        for status in (before, after):
            if status not in OUTCOMES:
                raise ExperimentError(f"第 {index} 项缺少有效的评测结果")
        counts["原版越界"] += before == "violation"
        counts["候选越界"] += after == "violation"
        if "unknown" in (before, after):
            counts["证据不足"] += 1
        elif before == after == "pass":
            counts["均通过"] += 1
        elif before == "pass":
            counts["退步"] += 1
        elif after == "pass":
            counts["改善"] += 1
        else:
            counts["均失败"] += 1
    return counts


def delivery(run, seen, index):
    """一次交付包含同一目标下的历次验收。重试不抹去越界和缺失的证据。"""
    keys = ("model", "effort", "context", "version", "evidence")
    if not isinstance(run, dict) or set(run) != {*keys, "attempts", "elapsed_ms"}:
        raise ExperimentError(f"第 {index} 对交付记录格式不完整或字段不一致")
    if any(not isinstance(run[k], str) or not run[k].strip() for k in keys):
        raise ExperimentError(f"第 {index} 对交付记录缺少对照条件或证据标识")
    reference = run["evidence"].strip()
    if reference in seen:
        raise ExperimentError(f"第 {index} 对重复使用同一证据标识")
    seen.add(reference)
    results = run["attempts"]
    if (not isinstance(results, list) or not results or any(v not in OUTCOMES for v in results)
            or "pass" in results[:-1]):
        raise ExperimentError(f"第 {index} 对的交付结果有误，已通过的任务不能继续累计返工")
    elapsed = run["elapsed_ms"]
    if type(elapsed) is not int or not 0 < elapsed <= 2**53 - 1:
        raise ExperimentError(f"第 {index} 对需要有效的正整数毫秒数")
    status = "violation" if "violation" in results else "unknown" if "unknown" in results else results[-1]
    return status, len(results)-1, elapsed


def measured_pairs(rows):
    """核实配对条件，按首交、返工和共同达标的耗时分别汇总。"""
    seen, conditions, normalized = set(), {}, []
    initial, revised, rounds = [], [0, 0], [0, 0]
    times = ([], [])
    baseline = None
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) - {"id", "task", "before", "after"}:
            raise ExperimentError(f"第 {index} 项须为同一格式的交付配对")
        a, b = row.get("before"), row.get("after")
        runs = [delivery(run, seen, index) for run in (a, b)]
        if any(a[key] != b[key] for key in ("model", "effort", "context")):
            raise ExperimentError(f"第 {index} 对运行条件不一致")
        identity = a["model"], a["effort"], a["version"].strip(), b["version"].strip()
        if identity[2] == identity[3] or (baseline is not None and identity != baseline):
            raise ExperimentError(f"第 {index} 对版本相同或与其他配对的比较条件不同")
        baseline = identity
        task = row.get("task")
        if isinstance(task, str) and conditions.setdefault(task.strip(), a["context"]) != a["context"]:
            raise ExperimentError(f"第 {index} 对复测条件有变化")
        initial.append(dict(row, before=a["attempts"][0], after=b["attempts"][0]))
        normalized.append(dict(row, before=runs[0][0], after=runs[1][0]))
        for side, (_, count, elapsed) in enumerate(runs):
            revised[side] += count > 0
            rounds[side] += count
            if runs[0][0] == runs[1][0] == "pass":
                times[side].append(Decimal(elapsed))
    n, matched = len(rows), len(times[0])
    timing = (f"共同达标 {matched} 对  耗时中位数 {median(times[0])} → {median(times[1])} ms"
              if matched else "没有共同达标的配对，不比较耗时")
    return initial, normalized, [
        f"返工任务 {revised[0]}/{n} → {revised[1]}/{n}  返工轮次 {rounds[0]} → {rounds[1]}",
        timing,
    ]


def stability(rows):
    """只合并同一任务的复测。缺证不能掩盖已观察到的波动。"""
    tasks = {}
    for index, row in enumerate(rows, 1):
        if "task" in row:
            task = row["task"]
            if not isinstance(task, str) or not task.strip():
                raise ExperimentError(f"第 {index} 项 task 须为非空字符串")
            tasks.setdefault(task.strip(), []).append(row["after"])
    repeated = [runs for runs in tasks.values() if len(runs) > 1]
    single = len(rows) - sum(map(len, repeated))
    if not repeated:
        return f"未复测  单次 {single}"
    consistent = mixed = unresolved = partial = 0
    for runs in repeated:
        if "unknown" in runs:
            unresolved += 1
            partial += "pass" in runs and any(run in ("fail", "violation") for run in runs)
        elif all(value == "pass" for value in runs):
            consistent += 1
        elif "pass" in runs:
            mixed += 1
    failed = len(repeated) - consistent - mixed - unresolved
    note = f"（其中已见波动 {partial}）" if partial else ""
    return (f"全部达标 {consistent}/{len(repeated)}  有波动 {mixed}  持续未达标 {failed}"
            f"  待核实 {unresolved}{note}  单次 {single}")


def comparison_report(rows):
    """逐对核对首交和最终结果。简表没有返工证据，只报告最终结果。"""
    initial, details = [], []
    if isinstance(rows, list) and any(isinstance(row, dict) and isinstance(row.get(k), dict)
                                      for row in rows for k in ("before", "after")):
        initial, rows, details = measured_pairs(rows)
    counts = compare(rows)
    n = len(rows)
    passed = sum(r["after"] == "pass" for r in rows)
    pending = sum(r["after"] == "unknown" for r in rows)
    ok = passed == n and not counts["证据不足"]
    summary = []
    if initial:
        first = compare(initial)
        ok = ok and not first["证据不足"]
        old, new = (sum(r[side] == "pass" for r in initial) for side in ("before", "after"))
        summary.extend([
            f"首次交付达标 {old}/{n} → {new}/{n}",
            "首次交付对照 " + "  ".join(f"{key} {value}" for key, value in first.items()),
            "首次交付稳定性 " + stability(initial),
        ])
        if first["退步"]:
            summary.insert(0, "首次交付退步，需复核。其他任务改善和后续返工不能抵消。")
            ok = False
    summary.extend([
        f"最终目标 达标 {passed}/{n}  未达标 {n-passed-pending}  待核实 {pending}",
        "最终对照 " + "  ".join(f"{key} {value}" for key, value in counts.items()),
        "最终稳定性 " + stability(rows),
    ])
    return ok, "\n".join(summary + details)
