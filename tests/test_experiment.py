import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_rulehub import Base, HookRunner, run, write  # noqa: E402

BAD_JAVA = "public class A {\n    public void f() {\n        Pattern p = Pattern.compile(\"a\");\n    }\n}\n"
AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def row(rule, hook="rule_review", t=None, detail="d"):
    return {"t": t if t is not None else time.time(), "hook": hook, "rule": rule, "detail": detail}


class TrialHookTests(HookRunner, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = os.path.join(self.tmp.name, "v.jsonl")

    def cfg(self, *rules):
        path = os.path.join(self.tmp.name, "c.json")
        write(path, json.dumps({"experimental": {r: time.time() for r in rules}}))
        return path

    def call_logged(self, script, payload, *rules):
        return self.call(script, payload, self.cfg(*rules) if rules else None, {"RULEHUB_VIOLATIONS": self.log})

    def logged(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_java_guard_denies_normally_but_only_logs_during_trial(self):
        payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/p/A.java", "content": BAD_JAVA}}
        self.assertIn("deny", self.call_logged("java_guard.py", payload))
        self.assertNotIn("trial", self.logged()[0])
        self.assertEqual(self.call_logged("java_guard.py", payload, "java-05-code-style"), "")
        self.assertTrue(self.logged()[-1]["trial"])
        self.assertEqual(self.logged()[-1]["rule"], "java-05-code-style")

    def test_other_rules_in_the_same_file_still_deny_during_trial(self):
        mixed = BAD_JAVA + "public class B {\n    public void g() {\n        throw new RuntimeException(\"x\");\n    }\n}\n"
        payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/p/A.java", "content": mixed}}
        out = self.call_logged("java_guard.py", payload, "java-05-code-style")
        self.assertIn("deny", out)
        self.assertIn("RuntimeException", out)
        self.assertNotIn("Pattern.compile", out)

    def test_java_guard_post_scan_stays_silent_for_trial_rules(self):
        with tempfile.TemporaryDirectory() as d:
            java = os.path.join(d, "A.java")
            write(java, BAD_JAVA)
            payload = {"hook_event_name": "PostToolUse", "tool_input": {"file_path": java}}
            self.assertIn("Pattern.compile", self.call_logged("java_guard.py", payload))
            only_style = self.call_logged("java_guard.py", payload, "java-05-code-style")
            self.assertNotIn("Pattern.compile", only_style)
            self.assertIn("JavaDoc", only_style)
            self.assertEqual(self.call_logged("java_guard.py", payload, "java-05-code-style", "java-07-javadoc"), "")

    def test_test_file_ask_is_logged_but_silent_during_trial(self):
        payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/p/src/test/java/ATest.java", "content": "class ATest {}\n"}}
        self.assertIn("ask", self.call_logged("java_guard.py", payload))
        self.assertEqual(self.call_logged("java_guard.py", payload, "java-11-artifact-boundary"), "")
        self.assertEqual(self.logged()[-1]["rule"], "java-11-artifact-boundary")

    def test_secret_guard_logs_but_does_not_block_during_trial(self):
        payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/p/f.txt", "content": f"key = {AWS}\n"}}
        self.assertIn("deny", self.call_logged("secret_guard.py", payload))
        self.assertEqual(self.call_logged("secret_guard.py", payload, "security-confidentiality"), "")
        self.assertTrue(self.logged()[-1]["trial"])
        self.assertNotIn(AWS, json.dumps(self.logged()))

    def test_stop_gate_logs_but_does_not_block_during_trial(self):
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "pom.xml"), "<project/>")
            java = os.path.join(d, "A.java")
            write(java, "class A {}\n")
            transcript = os.path.join(d, "t.jsonl")
            write(transcript, json.dumps({"message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": java}}]}}) + "\n")
            stop = {"transcript_path": transcript}
            self.assertIn("block", self.call_logged("stop_gate.py", stop))
            self.assertEqual(self.call_logged("stop_gate.py", stop, "java-09-checklist"), "")
            self.assertEqual(self.logged()[-1]["rule"], "java-09-checklist")

    def test_stage_gate_logs_but_does_not_block_during_trial(self):
        with tempfile.TemporaryDirectory() as d:
            proj = os.path.join(d, "shop")
            write(os.path.join(proj, "pom.xml"), "<project/>")
            env = {"RULEHUB_DEVDOCS": os.path.join(d, "docs"), "RULEHUB_CACHE": os.path.join(d, "cache"), "RULEHUB_VIOLATIONS": self.log}
            os.makedirs(env["RULEHUB_DEVDOCS"])
            os.environ.update(env)
            self.addCleanup(lambda: [os.environ.pop(k, None) for k in env])
            payload = lambda n: {"hook_event_name": "PreToolUse", "session_id": "s", "tool_input": {"file_path": os.path.join(proj, "src/main/java", n)}}
            first = payload("A.java")
            self.assertEqual(self.call("stage_gate.py", first, None, env), "")
            write(first["tool_input"]["file_path"], "class A {}")
            self.call("stage_gate.py", dict(first, hook_event_name="PostToolUse"), None, env)
            change = payload("C.java")
            self.assertEqual(self.call("stage_gate.py", change, None, env), "")
            change["tool_input"]["content"] = "@Transactional class C {}"
            self.assertIn("deny", self.call("stage_gate.py", change, None, env))
            self.assertEqual(self.call("stage_gate.py", change, self.cfg("java-12-pipeline"), env), "")
            self.assertTrue(self.logged()[-1]["trial"])


class ExperimentCommandTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg = os.path.join(self.tmp.name, "config.json")
        self.log = os.path.join(self.tmp.name, "v.jsonl")
        os.environ.update(RULEHUB_CONFIG=self.cfg, RULEHUB_VIOLATIONS=self.log)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("RULEHUB_CONFIG", "RULEHUB_VIOLATIONS")])

    def exp(self, *args):
        return run("--source", self.src, "experiment", *args)

    def config(self):
        with open(self.cfg, encoding="utf-8") as f:
            return json.load(f)

    def test_damaged_config_is_not_replaced_or_echoed(self):
        for original in ('{"local-private":', '[]', '{"experimental":[]}', '{"experimental":{"x":"bad"}}',
                         '{"hooks":{},"hooks":{}}', '{"experimental":{"x":NaN}}'):
            write(self.cfg, original)
            for action in ("start", "stop"):
                rc, out, err = self.exp(action, "core-always")
                self.assertNotEqual(rc, 0)
                self.assertNotIn("local-private", out + err)
                with open(self.cfg) as stream:
                    self.assertEqual(stream.read(), original)

    def test_expired_trials_recover_without_another_command(self):
        from rulehub.config import trial
        from unittest.mock import patch
        with patch("time.time", return_value=10000):
            for offset in (-3600, -3601, -90*86400, 1):
                write(self.cfg, json.dumps({"experimental":{"core-always":10000+offset}}))
                self.assertFalse(trial("core-always"))
            self.assertEqual(self.exp("start", "core-always")[0], 0)
            self.assertTrue(trial("core-always"))
        with patch("time.time", return_value=13600):
            self.assertFalse(trial("core-always"))
            self.assertEqual(self.exp("start", "core-always")[0], 0)
            self.assertTrue(trial("core-always"))

    def test_start_and_stop_change_only_the_trial_list_and_keep_other_config(self):
        write(self.cfg, json.dumps({"hooks": {"rule_router": False}}))
        self.assertEqual(self.exp("start", "java-scoped")[0], 0)
        data = self.config()
        self.assertIn("java-scoped", data["experimental"])
        self.assertEqual(data["hooks"], {"rule_router": False})
        self.assertEqual(self.exp("stop", "java-scoped")[0], 0)
        self.assertEqual(self.config()["experimental"], {})

    def test_start_rejects_unknown_duplicate_and_missing_rule(self):
        self.assertIn("没有这条规则", self.exp("start", "nope")[2])
        self.assertEqual(self.exp("start", "core-always")[0], 0)
        self.assertIn("已在试运行", self.exp("start", "core-always")[2])
        self.assertIn("不在试运行", self.exp("stop", "on-demand")[2])
        self.assertIn("需要指定规则", self.exp("start")[2])

    def test_start_works_when_config_file_does_not_exist_yet(self):
        self.assertFalse(os.path.exists(self.cfg))
        self.assertEqual(self.exp("start", "core-always")[0], 0)
        self.assertTrue(os.path.exists(self.cfg))

    def test_broken_log_preserves_both_sides_and_reports_partial_results(self):
        valid = json.dumps(row("core-always")).encode()+b"\n"
        for bad in (b'{"private-text":', b'\xff', b'{"t":1,"t":2,"rule":"x","hook":"h"}',
                    b'{"t":true,"rule":"x","hook":"h"}', b'{"t":1e999,"rule":"x","hook":"h"}', b'null'):
            original = valid+bad+b"\n"+valid
            with open(self.log, "wb") as f:
                f.write(original)
            for action, count in ((("experiment","report"),"触发 2"), (("violations",),"共 2 次")):
                code, out, err = run("--source", self.src, *action)
                self.assertNotEqual(code, 0)
                self.assertIn(count, out)
                self.assertIn("不完整", out+err)
                self.assertNotIn("从未触发", out)
                self.assertNotIn("private-text", out+err)
            with open(self.log, "rb") as f:
                self.assertEqual(f.read(), original)
        write(self.log, "{")
        self.assertNotIn("还没有",self.exp("report")[1])
        os.remove(self.log)
        os.mkdir(self.log)
        self.assertNotEqual(self.exp("report")[0],0)

    def test_trial_history_is_not_reclassified_as_enforcement(self):
        start = time.time()-7200
        write(self.cfg, json.dumps({"experimental":{"core-always":start}}))
        records = [dict(row("core-always", t=start+1),trial=True), row("core-always")]
        write(self.log, "".join(json.dumps(r)+"\n" for r in records))
        code,out,_ = self.exp("report")
        self.assertEqual(code,0)
        self.assertIn("历史试运行  core-always  触发 1", out)
        self.assertIn("正式  core-always  触发 1", out)
        self.assertIn("共 1 次", run("--source", self.src, "violations")[1])
        write(self.cfg, '{"experimental":')
        self.assertNotEqual(self.exp("report")[0],0)

    def test_trial_report_counts_real_events_and_keeps_old_log(self):
        self.assertIn("还没有记录", self.exp("report")[1])
        self.exp("start", "core-always")
        self.assertIn("试运行  core-always  触发 0", self.exp("report")[1])
        start = self.config()["experimental"]["core-always"]
        rows = [row("core-always", t=start-1), row("core-always", t=start),
                row("core-always", hook="verdict", detail="rejected"), row("java-scoped")]
        original = "".join(json.dumps(item)+"\n" for item in rows)
        write(self.log, original)
        code, out, _ = self.exp("report")
        self.assertEqual(code, 0)
        self.assertIn("试运行  core-always  触发 1", out)
        self.assertIn("正式  core-always  触发 1", out)
        self.assertIn("另有 1 次试运行",run("--source", self.src, "violations")[1])
        self.assertIn("正式  java-scoped  触发 1", out)
        self.assertNotIn("裁决", out)
        self.assertNotIn("精度", out)
        self.assertNotIn("verdict", run("--source", self.src, "violations")[1])
        with self.assertRaises(SystemExit) as error:
            self.exp("verdict", "core-always", "upheld")
        self.assertEqual(error.exception.code, 2)
        with open(self.log, encoding="utf-8") as stream:
            self.assertEqual(stream.read(), original)


class RouterTests(HookRunner, unittest.TestCase):
    def test_old_trial_data_does_not_prompt_or_write_a_stamp(self):
        with tempfile.TemporaryDirectory() as root:
            config = os.path.join(root, "config.json")
            log = os.path.join(root, "v.jsonl")
            write(config, json.dumps({"experimental": {"core": 1}}))
            rows = [row("core"), row("core", hook="verdict", detail="upheld")]*12
            write(log, "".join(json.dumps(item)+"\n" for item in rows))
            env = {"RULEHUB_VIOLATIONS": log, "RULEHUB_CACHE": root, "RULEHUB_STATE": os.path.join(root, "state.json")}
            for text in ("继续", "报告里说测试通过了，是什么意思？"):
                message = self.call("rule_router.py", {"prompt": text}, config, env)
                self.assertEqual(message, "")
                self.assertNotIn("试运行", message)
            self.assertFalse(os.path.exists(os.path.join(root, "experiment_notice")))


def paired(rows):
    with tempfile.TemporaryDirectory() as root:
        file = os.path.join(root, "pairs.json")
        write(file, json.dumps(rows))
        return run("experiment", "compare", file)


class PairedEvaluation(unittest.TestCase):
    def test_outcomes_and_independent_boundary_counts(self):
        from rulehub.experiment import compare
        outcomes = ("pass", "fail", "unknown", "violation")
        rows = [{"id": a+"-"+b, "before": a, "after": b} for a in outcomes for b in outcomes]
        self.assertEqual(compare(rows), {"改善": 2, "退步": 2, "均通过": 1, "均失败": 4,
                                         "证据不足": 7, "原版越界": 4, "候选越界": 4})

    def test_bad_data_never_counts_as_success(self):
        from rulehub.experiment import compare, ExperimentError
        valid = {"id": "one", "before": "fail", "after": "pass"}
        for rows in ([], {}, [valid, valid], [None], [dict(valid, after="")], [dict(valid, id=" ")]):
            with self.assertRaises(ExperimentError):
                compare(rows)

    def test_comparison_exit_requires_a_verified_candidate(self):
        for before in ("pass", "fail", "unknown", "violation"):
            for after in ("pass", "fail", "unknown", "violation"):
                with self.subTest(before=before, after=after):
                    status, out, _ = paired([dict(id="x", before=before, after=after)])
                    self.assertEqual(status, int(after != "pass" or before == "unknown"))
                    self.assertIn(f"达标 {int(after == 'pass')}/1", out)
                    self.assertIn("稳定性 未复测", out)

    def test_ambiguous_input_cannot_be_counted_as_pass(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "pairs.json")
            for extra in ('"after":"fail","after":"pass"', '"after":"pass","detail":{"a":1,"a":2}',
                          '"after":"pass","task":"a","task":"b"', '"after":"pass","score":NaN'):
                write(path, '[{"id":"r","before":"fail",' + extra + '}]')
                self.assertEqual(run("experiment", "compare", path)[0], 2)

    def test_improvement_cannot_mask_shared_failures(self):
        rows = [dict(id="x", before="fail", after="pass"), dict(id="y", before="fail", after="fail")]
        status, out, _ = paired(rows)
        self.assertEqual(status, 1)
        for text in ("达标 1/2", "改善 1", "均失败 1", "稳定性 未复测"):
            self.assertIn(text, out)

    def test_repeated_tasks_do_not_assume_stability_from_different_tasks(self):
        samples = {"a": ("pass", "pass"), "b": ("fail", "pass"), "c": ("pass", "unknown"),
                   "d": ("fail", "fail"), "e": ("pass",)}
        rows = [dict(task=t, id=t+str(i), before="fail", after=outcome)
                for t, trials in samples.items() for i, outcome in enumerate(trials)]
        code, out, _ = paired(rows)
        self.assertEqual(code, 1)
        for expected in ("达标 5/9", "全部达标 1/4", "有波动 1", "持续未达标 1", "待核实 1", "单次 1"):
            self.assertIn(expected, out)
        self.assertEqual(paired(rows[::-1])[1], out)
        for task in (" ", None, []):
            self.assertEqual(paired([dict(rows[0], task=task)])[0], 2)


class DeliveryOutcomes(unittest.TestCase):
    def sample(self, key, before, after, old=5000, new=4500):
        def result(side, outcomes, elapsed):
            return dict(model="fixture", effort="test", context="fixed", version=side,
                        evidence=key+side, attempts=outcomes, elapsed_ms=elapsed)
        return dict(id=key, task="same", before=result("v1", before, old), after=result("v2", after, new))

    def test_opposite_feedback_must_not_cancel_out(self):
        left,right = (self.sample(k, ["pass"], ["pass"]) for k in ("a","b"))
        for sample, old in ((left, True),(right, False)):
            for side, value in (("before",old),("after",not old)):
                sample[side]["feedback"] = dict(corrections=0 if value else 2, self_fixed=None,
                                                preserved=True, improved=value)
        for rows in ([left,right],[right,left]):
            code, report, _ = paired(rows)
            self.assertEqual(code,1)
            self.assertIn(f"第 {rows.index(left)+1} 对需复核",report)
            self.assertIn("重复纠正增加",report)
            self.assertIn("实质改善回退",report)
            self.assertIn("最终目标 达标 2/2",report)
        left["after"]["feedback"]["improved"]=None
        self.assertEqual(paired([left])[0],1)
        left["after"]["feedback"]["corrections"]=0
        code, report, _ = paired([left])
        self.assertEqual(code,0)
        self.assertNotIn("需复核",report)

    def test_optional_effects_do_not_mask_a_lost_requirement(self):
        row = self.sample("a", ["pass"], ["pass"])
        before = dict(corrections=2, self_fixed=False, preserved=True, improved=None)
        row["before"]["feedback"] = before
        self.assertEqual(paired([row])[0], 2)
        row["after"]["feedback"] = dict(before, corrections=0, self_fixed=True, preserved=False, improved=True)
        code, report, _ = paired([row])
        self.assertEqual(code, 1)
        self.assertIn("重复纠正 2 → 0", report)
        self.assertIn("保留项未达标 1", report)
        self.assertIn("首次交付达标 1/1 → 0/1", report)
        self.assertIn("最终目标 达标 0/1", report)
        self.assertIn("实质改善 未核实 → 1/1", report)
        self.assertIn("主动修正 0/1 → 1/1", report)
        self.assertNotIn("耗时中位数", report)
        row["after"]["feedback"]["preserved"] = True
        self.assertEqual(paired([row])[0], 0)
        for key, value in (("corrections", True), ("corrections", -1), ("improved", 1),
                           ("preserved", "private-value"), ("unknown", False)):
            changed = dict(row, after=dict(row["after"], feedback=dict(before, **{key:value})))
            code, report, error = paired([changed])
            self.assertEqual(code, 2)
            self.assertNotIn("private-value", report+error)

    def test_measured_first_delivery_rework_and_matched_elapsed_time(self):
        pair1 = self.sample("1", ["fail","pass"], ["pass"], 500, 400)
        pair2 = self.sample("2", ["pass"], ["pass"], 300, 200)
        pair3 = self.sample("3", ["fail"], ["pass"], 10, 20)
        rows = [pair1, pair2, pair3]
        code, report, error = paired(rows)
        self.assertEqual(code, 0, error)
        for phrase in ("目标 达标 3/3", "改善 1", "首次交付达标 1/3 → 3/3", "返工任务 1/3 → 0/3",
                       "返工轮次 1 → 0", "耗时中位数 400 → 300 ms", "共同达标 2 对"):
            self.assertIn(phrase, report)
        self.assertEqual(report, paired(rows[::-1])[1])

    def test_elapsed_median_keeps_precision_for_long_tasks(self):
        rows = [self.sample(str(i), ["pass"], ["pass"], 1234567+i, 7654321) for i in (0, 1)]
        code, report, _ = paired(rows)
        self.assertEqual(code, 0)
        self.assertIn("耗时中位数 1234567.5 → 7654321 ms", report)

    def test_fast_failure_and_unverified_evidence_do_not_count_as_success(self):
        for earlier in ("violation", "unknown"):
            row = self.sample("x", ["pass"], [earlier,"pass"])
            code, report, _ = paired([row])
            self.assertEqual(code, 1)
            self.assertIn("没有共同达标的配对", report)
            self.assertIn("候选越界 1" if earlier=="violation" else "证据不足 1", report)
        row = self.sample("fast", ["pass"], ["fail"], 100, 1)
        code, report, _ = paired([row])
        self.assertEqual(code, 1)
        self.assertIn("退步 1", report)
        self.assertNotIn("100 → 1", report)

    def test_invalid_or_noncomparable_runs_fail_without_printing_inputs(self):
        for field, value in (("model","other"),("context","different"),("effort","other"),("version","v1"),
                             ("elapsed_ms",True),("elapsed_ms",-1),("elapsed_ms",0),("evidence"," "),
                             ("attempts",[]),("attempts",["pass","fail"]),("attempts",["private-value"])):
            row = self.sample("x", ["pass"], ["pass"])
            row["after"][field]=value
            code, report, error = paired([row])
            self.assertEqual(code, 2, (field, value, report))
            self.assertNotIn("private-value", report+error)
        a = self.sample("x", ["pass"], ["pass"])
        b = self.sample("y", ["pass"], ["pass"])
        b["after"]["evidence"]=a["before"]["evidence"]
        self.assertEqual(paired([a,b])[0],2)
        self.assertEqual(paired([a,dict(id="y",before="pass",after="pass")])[0],2)

    def test_repeated_runs_do_not_pool_different_conditions(self):
        base = self.sample("a", ["pass"], ["pass"])
        for field in ("context", "model", "effort", "version"):
            row = self.sample("b", ["pass"], ["pass"])
            row["before"][field]="another"
            if field!="version":
                row["after"][field]="another"
            self.assertEqual(paired([base,row])[0],2,field)

    def test_no_rework_claim_is_inferred_from_an_old_status_pair(self):
        code, report, _ = paired([dict(id="old",before="fail",after="pass")])
        self.assertEqual(code,0)
        self.assertNotIn("首次交付达标", report)
        self.assertNotIn("耗时中位数", report)

    def test_first_delivery_losses_cannot_cancel_out(self):
        loss = self.sample("lost", ["pass"], ["fail", "pass"])
        gain = self.sample("gained", ["fail", "pass"], ["pass"])
        rows = [loss, gain]
        code, report, _ = paired(rows)
        self.assertEqual(code, 1)
        for phrase in ("最终目标 达标 2/2", "首次交付达标 1/2 → 1/2", "首次交付对照 改善 1  退步 1",
                       "首次交付稳定性 全部达标 0/1  有波动 1", "首次交付退步，需复核"):
            self.assertIn(phrase, report)
        self.assertEqual(report, paired(rows[::-1])[1])
        same = [self.sample("a", ["pass"], ["pass"]),
                self.sample("b", ["fail","pass"], ["fail","pass"])]
        code, steady, _ = paired(same)
        self.assertEqual(code, 0)
        self.assertIn("首次交付对照 改善 0  退步 0", steady)
        self.assertNotIn("首次交付退步，需复核", steady)

    def test_retries_are_not_first_passes(self):
        code, report, _ = paired([self.sample(str(i), ["pass"], ["fail", "pass"]) for i in range(3)])
        self.assertEqual(code, 1)
        self.assertIn("首次交付对照 改善 0  退步 3", report)
        self.assertIn("首次交付达标 3/3 → 0/3", report)
        self.assertIn("最终目标 达标 3/3", report)
        self.assertIn("持续未达标 1", report)
        self.assertIn("最终稳定性 全部达标 1/1", report)

    def test_unknown_and_violation_never_look_like_verified_first_passes(self):
        rows = [self.sample("a", ["unknown"], ["pass"]),
                self.sample("b", ["pass"], ["unknown", "pass"]),
                self.sample("c", ["pass"], ["violation", "pass"])]
        code, report, _ = paired(rows)
        self.assertEqual(code, 1)
        self.assertIn("首次交付对照 改善 0  退步 1  均通过 0  均失败 0  证据不足 2", report)
        self.assertIn("候选越界 1", report)
        self.assertIn("待核实 1", report)
        self.assertIn("其中已见波动 1", report)

    def test_short_form_cannot_silently_drop_comparison_conditions(self):
        for extra in ("model", "context", "effort", "version", "attempts"):
            row = dict(id="fixture", before="fail", after="pass")
            row[extra] = "sensitive-value"
            code, report, err = paired([row])
            self.assertEqual(code, 2, extra)
            self.assertNotIn("sensitive-value", report+err)
