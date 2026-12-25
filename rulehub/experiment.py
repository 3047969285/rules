"""按需试运行单项检查，保留触发记录。"""
import json
from pathlib import Path
import time
from decimal import Decimal
from statistics import median

from . import files
from .config import config_path, parse_config, trial_rules


OUTCOMES = ("pass", "fail", "unknown", "violation")


class ExperimentError(Exception):
    pass


def update_trial(rule, *, enable):
    """基于同一次读取校验和写回，发现损坏、链接或并发变化就保留现场。"""
    path = Path(config_path())
    original = files.read(path)
    try:
        data = {} if original is None else parse_config(original)
        trials = trial_rules(data)
        if enable:
            if rule in trials:
                raise ExperimentError(f"{rule} 已在试运行")
            trials[rule] = time.time()
        elif rule in data.get("experimental", {}):
            trials.pop(rule, None)
        else:
            raise ExperimentError(f"{rule} 不在试运行")
        data["experimental"] = trials
        payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode()
    except (ValueError, RecursionError):
        raise ExperimentError("无法核验现有配置，已保留原件") from None
    files.commit({path: original}, {path: payload})


def start(rule, known):
    if rule not in known:
        raise ExperimentError(f"没有这条规则: {rule}")
    update_trial(rule, enable=True)


def stop(rule):
    update_trial(rule, enable=False)


def report(rows, trials):
    """正式、本次试运行与历史试运行分开统计。"""
    counts = {("试运行", rule): 0 for rule in trials}
    for row in rows:
        rule = row["rule"]
        current = rule in trials and row["t"] >= trials[rule]
        if row.get("trial"):
            state = "试运行" if current else "历史试运行"
        else:
            state = "正式"
        key = state, rule
        counts[key] = counts.get(key, 0) + 1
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


EFFECTS = {"self_fixed": "主动修正", "preserved": "保留达标", "improved": "实质改善"}


def effect_summary(pairs):
    """可核实的结果单独报告，不给不同目标加权打分。"""
    if not pairs:
        return []
    sides = list(zip(*pairs))[1:]
    counts = [sum(item["corrections"] for item in side) for side in sides]
    lines = [f"效果反馈 {len(pairs)} 对  重复纠正 {counts[0]} → {counts[1]}"]
    for field, label in EFFECTS.items():
        totals = []
        for side in sides:
            known = [item[field] for item in side if item[field] is not None]
            totals.append(f"{sum(known)}/{len(known)}" if known else "未核实")
        lines.append(f"{label} {totals[0]} → {totals[1]}")
    lost = sum(item["preserved"] is False for item in sides[1])
    if lost:
        lines.append(f"保留项未达标 {lost} 对，需复核。")
    return lines


def feedback_regressions(pairs):
    """逐对比较同一任务。无法确认的变化和主动修正次数不用于裁定退步。"""
    warnings = []
    for index, old, new in pairs:
        reasons = []
        if new["corrections"] > old["corrections"]:
            reasons.append("重复纠正增加")
        if old["improved"] is True and new["improved"] is False:
            reasons.append("实质改善回退")
        if new["preserved"] is False:
            reasons.append("保留项未达标")
        if reasons:
            warnings.append(f"第 {index} 对需复核，" + "、".join(reasons))
    return warnings


def delivery(run, seen, index):
    """一次交付包含同一目标下的历次验收。重试不抹去越界和缺失的证据。"""
    keys = ("model", "effort", "context", "version", "evidence")
    if not isinstance(run, dict) or set(run) - {"feedback"} != {*keys, "attempts", "elapsed_ms"}:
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
    if "feedback" in run:
        feedback = run["feedback"]
        if (not isinstance(feedback, dict) or set(feedback) != {"corrections", *EFFECTS}
                or type(feedback["corrections"]) is not int or feedback["corrections"] < 0
                or any(feedback[k] is not None and type(feedback[k]) is not bool for k in EFFECTS)):
            raise ExperimentError(f"第 {index} 对效果反馈格式不正确")
        if feedback["preserved"] is False and status == "pass":
            status = "fail"
    return status, len(results)-1, elapsed


def measured_pairs(rows):
    """核实配对条件，按首交、返工和共同达标的耗时分别汇总。"""
    seen, conditions, normalized = set(), {}, []
    initial, revised, rounds = [], [0, 0], [0, 0]
    times, feedback = ([], []), []
    baseline = None
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) - {"id", "task", "before", "after"}:
            raise ExperimentError(f"第 {index} 项须为同一格式的交付配对")
        a, b = row.get("before"), row.get("after")
        runs = [delivery(run, seen, index) for run in (a, b)]
        if ("feedback" in a) != ("feedback" in b):
            raise ExperimentError(f"第 {index} 对效果反馈缺少一侧")
        if "feedback" in a:
            feedback.append((index, a["feedback"], b["feedback"]))
        if any(a[key] != b[key] for key in ("model", "effort", "context")):
            raise ExperimentError(f"第 {index} 对运行条件不一致")
        identity = a["model"], a["effort"], a["version"].strip(), b["version"].strip()
        if identity[2] == identity[3] or (baseline is not None and identity != baseline):
            raise ExperimentError(f"第 {index} 对版本相同或与其他配对的比较条件不同")
        baseline = identity
        task = row.get("task")
        if isinstance(task, str) and conditions.setdefault(task.strip(), a["context"]) != a["context"]:
            raise ExperimentError(f"第 {index} 对复测条件有变化")
        # 仅交付一次时，首交和终验共享保留项的核验结果。
        first = [run["attempts"][0] if retries else status
                 for run, (status, retries, _) in zip((a, b), runs)]
        initial.append(dict(row, before=first[0], after=first[1]))
        normalized.append(dict(row, before=runs[0][0], after=runs[1][0]))
        for side, (_, count, elapsed) in enumerate(runs):
            revised[side] += count > 0
            rounds[side] += count
            if runs[0][0] == runs[1][0] == "pass":
                times[side].append(Decimal(elapsed))
    n, matched = len(rows), len(times[0])
    timing = (f"共同达标 {matched} 对  耗时中位数 {median(times[0])} → {median(times[1])} ms"
              if matched else "没有共同达标的配对，不比较耗时")
    return initial, normalized, feedback_regressions(feedback), [
        f"返工任务 {revised[0]}/{n} → {revised[1]}/{n}  返工轮次 {rounds[0]} → {rounds[1]}",
        timing, *effect_summary(feedback),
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
    initial, details, warnings = [], [], []
    if isinstance(rows, list) and any(isinstance(row, dict) and isinstance(row.get(k), dict)
                                      for row in rows for k in ("before", "after")):
        initial, rows, warnings, details = measured_pairs(rows)
    counts = compare(rows)
    n = len(rows)
    passed = sum(r["after"] == "pass" for r in rows)
    pending = sum(r["after"] == "unknown" for r in rows)
    ok = passed == n and not counts["证据不足"] and not warnings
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
    return ok, "\n".join(summary + warnings + details)
