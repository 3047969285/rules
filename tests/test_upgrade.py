"""Release regressions. Temporary projects only. Never contact a remote."""
import json
import os
from pathlib import Path
import subprocess
from unittest import mock

from test_rulehub import Base, run, write, ONDEMAND, ALWAYS
from test_pipeline import PipelineBase, api
from rulehub import config, history, task, targets


class RuleMaintenanceTests(Base):
    def setUp(self):
        super().setUp()
        self.srcdir = Path(self.src)
        self.manifest = self.srcdir / '00-总纲与清单/rule-manifest.json'
        write(str(self.manifest), json.dumps({'alwaysApply': ['core-always.mdc']}))
        self.doc = Path(self.tmp.name) / 'guide.md'
        self.doc.write_text('# 资源关闭\n\n当任务启动子进程时，退出前检查回收结果。\n')
        self.args = ('--source', self.src, '--home', self.home)

    def test_preview_then_publish_rule_and_register_it(self):
        cmd = (*self.args, 'add', str(self.doc), '--id', 'resource-cleanup',
               '--when', '启动子进程', '--kind', 'always', '--manual', '核对退出状态')
        self.assertEqual(run(*cmd)[0], 0)
        self.assertFalse((self.srcdir/'enforcers.json').exists())
        self.assertFalse(list(self.srcdir.rglob('resource-cleanup.mdc')))
        self.assertEqual(run(*cmd, '--apply')[0], 0)
        self.assertIn('resource-cleanup.mdc', json.loads(self.manifest.read_text())['alwaysApply'])
        self.assertIn('resource-cleanup', json.loads((self.srcdir/'enforcers.json').read_text()))
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual(run(*self.args, 'check')[0], 0)
        self.assertNotEqual(run(*cmd, '--apply')[0], 0)

    def test_preview_reports_budget_targets_and_intersections_without_body(self):
        line = ALWAYS.splitlines()[-1].lstrip("- ")
        self.doc.write_text("# 补充说明\n\n1. " + line + "\n- 只用于导出\n")
        before = history.collect(self.src)
        for kind in ("always", "ondemand", "scoped"):
            args = ("--globs", "*.sql") if kind == "scoped" else ()
            rc, out, err = run(*self.args, "add", str(self.doc), "--kind", kind, "--when", "导出", *args)
            self.assertEqual(rc, 0, err)
            self.assertIn("guide (" + kind + ")", out)
            self.assertRegex(out, r"常驻正文 \d+ → \d+ / 10240")
            self.assertRegex(out, r"Codex 受管区 \d+ → \d+ / 32768")
            self.assertIn("Codex 1" if kind == "always" else "Codex 2", out)
            self.assertIn("Claude 1", out)
            self.assertIn("Cursor 项目 1", out)
            self.assertIn("复核重复条款", out)
            self.assertIn("core-always", out)
            self.assertIn("java-scoped", out)
            self.assertNotIn(line, out)
        self.assertEqual(history.collect(self.src), before)
        self.assertEqual(history.list_snapshots(self.home), [])

    def test_preview_skips_preexisting_duplicates_and_fenced_examples(self):
        line = ALWAYS.splitlines()[-1]
        for fence in ("```", "~~~"):
            self.doc.write_text("# 示例\n" + fence + "text\n" + line + "\n" + fence + "\n")
            rc, out, err = run(*self.args, "add", str(self.doc), "--when", "演示")
            self.assertEqual(rc, 0, err)
            self.assertNotIn("复核重复条款", out)

    def test_explicit_empty_manual_is_not_defaulted(self):
        before = history.collect(self.src)
        rc, _, err = run(*self.args, "add", str(self.doc), "--when", "演示", "--manual", "", "--apply")
        self.assertNotEqual(rc, 0)
        self.assertIn("验收依据", err)
        self.assertEqual(before, history.collect(self.src))

    def test_preview_budget_matches_managed_file_and_refuses_nested_markers(self):
        args = (*self.args, "add", str(self.doc), "--kind", "always", "--when", "启动进程")
        rc, out, err = run(*args)
        self.assertEqual(rc, 0, err)
        self.assertEqual(run(*args, "--apply")[0], 0)
        self.assertEqual(self.sync()[0], 0)
        size = (Path(self.home)/".codex/AGENTS.md").stat().st_size
        self.assertIn(f"→ {size} / {targets.AGENTS_LIMIT}", out)
        self.doc.write_text("不应嵌入边界\n" + targets.BEGIN + "\n")
        original = history.collect(self.src)
        self.assertNotEqual(run(*args, "--id", "conflict", "--apply")[0], 0)
        self.assertEqual(history.collect(self.src), original)

    def test_preview_preserves_different_numeric_requirements_and_only_hints_on_partial_overlap(self):
        text = "用户触发文件导出任务时必须先核实输入的版本和文件归属。"
        (self.srcdir/"c/on-demand.mdc").write_text(ONDEMAND + "60 " + text)
        args = (*self.args, "add", str(self.doc), "--when", "导出")
        self.doc.write_text("61 " + text)
        self.assertNotIn("复核重复条款", run(*args)[1])
        self.doc.write_text("# 新条件\n60 " + text)
        rc, out, err = run(*args, "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("复核重复条款 1 条，涉及 on-demand", out)

    def test_sync_rejects_edits_between_render_and_snapshot(self):
        prepare = targets.prepare

        def change_source(*args):
            plan = prepare(*args)
            self.manifest.write_text(self.manifest.read_text() + "\n")
            return plan

        with mock.patch.object(targets, "prepare", side_effect=change_source):
            code, _, err = self.sync()
        self.assertNotEqual(code, 0)
        self.assertIn("规则源", err)
        self.assertEqual(history.list_snapshots(self.home), [])
        for name in (".claude", ".codex", ".cursor"):
            self.assertFalse((Path(self.home)/name).exists())

    def test_duplicate_extension_and_malformed_registry_rejected(self):
        data = json.loads(self.manifest.read_text())
        data["extensions"] = ["on-demand", "on-demand"]
        self.manifest.write_text(json.dumps(data))
        self.assertNotEqual(run(*self.args, "lint")[0], 0)
        data["extensions"].pop()
        self.manifest.write_text(json.dumps(data))
        (self.srcdir/"enforcers.json").write_text('{"on-demand":{"hooks":"unregistered"}}')
        self.assertNotEqual(run(*self.args, "audit")[0], 0)
        self.assertNotEqual(run(*self.args, "add", str(self.doc), "--when", "test", "--apply")[0], 0)

    def test_bad_overwrite_keeps_original_and_rejects_escaping_paths(self):
        before = self.srcdir/'c/on-demand.mdc'
        self.doc.write_text('')
        self.assertNotEqual(run(*self.args, 'import', str(self.doc), '--dir', 'c',
                                '--id', 'on-demand', '--force')[0], 0)
        self.assertEqual(before.read_text(), ONDEMAND)
        self.doc.write_text('usable')
        self.assertNotEqual(run(*self.args, 'import', str(self.doc), '--dir', '../escape')[0], 0)
        self.assertFalse((self.doc.parent/'escape').exists())

    def test_generated_name_collision_and_duplicate_body(self):
        for rid, body in [('on_demand', '不同内容'), ('copy-on-demand', ONDEMAND)]:
            self.doc.write_text(body)
            self.assertNotEqual(run(*self.args, 'add', str(self.doc), '--id', rid, '--when', '测试', '--apply')[0], 0)
        self.assertEqual(len(list(self.srcdir.rglob('*.mdc'))), 3)

    def test_add_rejects_empty_trigger_budget_and_credentials(self):
        for body, when in [('x', ''), ('x'*11000, '常驻'), ('AKIA' + 'ABCDEFGHIJKLMNOP','测试')]:
            self.doc.write_text(body)
            self.assertNotEqual(run(*self.args, 'add', str(self.doc), '--id', 'bad', '--kind', 'always',
                                    '--when', when, '--apply')[0], 0)
        self.assertFalse((self.srcdir/'enforcers.json').exists())

    def test_snapshot_keeps_oldest_while_restoring_and_tracks_control_files(self):
        source = self.srcdir/'a/core-always.mdc'
        for i in range(30):
            source.write_text(ALWAYS + str(i))
            (self.srcdir/'enforcers.json').write_text(json.dumps({'v': i}))
            history.snapshot(self.src, self.home)
        oldest = history.list_snapshots(self.home)[-1]
        source.write_text(ALWAYS+'current')
        count, _ = history.restore(self.src, self.home, oldest)
        self.assertEqual(count, 3)
        self.assertEqual(source.read_text(), ALWAYS+'0')
        self.assertEqual(json.loads((self.srcdir/'enforcers.json').read_text())['v'], 0)

    def test_default_import_uses_isolated_home(self):
        self.assertEqual(Path.home(), Path(self.home))
        self.assertEqual(run("--source", self.src, "import", str(self.doc))[0], 0)
        self.assertFalse(history.list_snapshots(self.home))

    def test_restore_without_backups_preserves_only_the_requested_snapshot(self):
        name = history.snapshot(self.src, self.home)
        (self.srcdir/"a/core-always.mdc").write_text(ALWAYS + "changed")
        _, saved = history.restore(self.src, self.home, name)
        self.assertIsNone(saved)
        self.assertEqual(history.list_snapshots(self.home), [name])
        self.assertEqual((self.srcdir/"a/core-always.mdc").read_text(), ALWAYS)

    def test_other_source_cannot_prune_or_restore_my_snapshots(self):
        mine = history.snapshot(self.src, self.home, keep=1)
        other = Path(self.tmp.name)/"another-source"
        other.mkdir()
        for i in range(4):
            (other/"core.mdc").write_text(ALWAYS + str(i))
            history.snapshot(str(other), self.home, keep=1)
        self.assertIn(mine, history.list_snapshots(self.home))
        self.assertEqual(len(history.list_snapshots(self.home)), 2)
        with self.assertRaises(history.files.Conflict):
            history.restore(str(other), self.home, mine)

    def test_damaged_snapshot_is_never_applied(self):
        name = history.snapshot(self.src,self.home)
        root = Path(history.base_dir(self.home))/name
        (root/'a/core-always.mdc').unlink()
        self.assertNotEqual(run(*self.args,'restore',name,'--yes')[0],0)
        self.assertTrue((self.srcdir/'a/core-always.mdc').exists())

    def test_hand_changes_and_private_cache_are_preserved(self):
        self.sync()
        local = Path(self.home)/'.codex/skills/rs-on-demand/SKILL.md'
        local.write_text('local changes')
        (self.srcdir/'c/on-demand.mdc').unlink()
        self.assertNotEqual(self.sync()[0], 0)
        self.assertEqual(local.read_text(), 'local changes')

    def test_stale_override_reported(self):
        self.sync()
        entry = Path(self.home)/'.codex/AGENTS.override.md'
        entry.write_text('<!-- codex-profile-v4 ' + '0'*64+' '+'0'*64+' -->\nstale')
        self.assertNotEqual(run(*self.args,'check')[0],0)
        self.assertNotEqual(run(*self.args,'audit')[0],0)

    def test_violation_has_no_home_or_absolute_cwd(self):
        log = Path(self.tmp.name)/'events'
        with mock.patch.dict(os.environ, RULEHUB_VIOLATIONS=str(log)):
            config.log_violation('example','example','local '+str(Path.home()/'demo'))
        self.assertNotIn(os.getcwd(),log.read_text())
        self.assertNotIn(str(Path.home()),log.read_text())


class PipelineSafetyTests(PipelineBase):
    def test_task_switch_during_test_leaves_no_success(self):
        folder = self.new("小")
        state = Path(folder)/"state.json"

        def change(*args, **kwargs):
            state.write_text(state.read_text() + "\n")
            return subprocess.CompletedProcess([], 0, "Tests run: 3, Failures: 0, Errors: 0, Skipped: 0", "")

        with mock.patch.object(subprocess, "run", side_effect=change):
            self.assertNotEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
        self.assertIsNone(task.run_record(folder, "green"))
        self.assertTrue(state.read_text().endswith("\n"))

    def test_new_source_after_impl_cannot_keep_prior_approval(self):
        folder = self.new("小")
        self.to_stage(folder, "小", "impl")
        write(self.src(), "class Changed {}")
        self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
        rc, _, err = self.t("review", "final")
        self.assertNotEqual(rc, 0)
        self.assertIn("reopen impl", err)
        self.assertEqual(self.t("reopen", "impl")[0], 0)
        self.assertEqual(task.load_state(folder)["stages"], ["prd", "tests"])
        self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
        self.advance_ok(folder, "impl")
        self.advance_ok(folder, "final")

    def test_same_sources_can_rerun_green_but_missing_impl_review_blocks_final(self):
        folder = self.new("小")
        self.to_stage(folder, "小", "impl")
        self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
        self.assertEqual(self.t("review", "final")[0], 0)
        report = Path(folder)/"reviews/impl.md"
        report.write_text("内容不同")
        self.assertNotEqual(self.t("advance", "final")[0], 0)
        report.unlink()
        self.assertNotEqual(self.t("review", "final")[0], 0)

    def test_evidence_change_during_save_rolls_back_report_and_verdict(self):
        folder = Path(self.new("小"))
        self.fill(folder, "小")
        original = task.files.replace
        doc = folder/"prd.md"
        updated = doc.read_text() + "\n补充边界"

        def change_during_save(path, data):
            original(path, data)
            if path.parent.name == "reviews" and data is not None:
                doc.write_text(updated)

        with mock.patch.object(task.files, "replace", side_effect=change_during_save):
            self.assertNotEqual(self.t("review", "prd")[0], 0)
        self.assertFalse((folder/"reviews/prd.md").exists())
        self.assertEqual(task.load_state(folder)["reviews"], {})
        self.assertEqual(doc.read_text(), updated)

    def test_review_report_removed_or_changed_before_advance(self):
        folder = Path(self.new("小"))
        self.fill(folder, "小")
        report = folder/"reviews/prd.md"
        self.assertEqual(self.t("review", "prd")[0], 0)
        report.write_text("人工修改")
        self.assertNotEqual(self.t("advance", "prd")[0], 0)
        self.assertEqual(report.read_text(), "人工修改")
        report.unlink()
        self.assertNotEqual(self.t("advance", "prd")[0], 0)
        self.advance_ok(folder, "prd")

    def test_source_changed_while_reviewing_green(self):
        folder = self.new("小")
        self.to_stage(folder, "小", "tests")
        self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)

        def edit(*args, **kwargs):
            write(self.src(), "class OrderController {}")
            return '{"verdict":"pass","findings":[]}'

        with mock.patch.object(task, "ask_reviewer", side_effect=edit):
            self.assertNotEqual(self.t("review", "impl")[0], 0)
        self.assertNotIn("impl", task.load_state(folder)["reviews"])

    def test_review_rejects_a_changed_document_or_task_without_overwriting_it(self):
        folder = Path(self.new("小"))
        self.fill(folder, "小")
        for rel in ("prd.md", "state.json", "reviews/prd.md"):
            path = folder/rel
            path.parent.mkdir(exist_ok=True)
            changed = (path.read_text() if path.exists() else "") + "\n "

            def edit(*args, **kwargs):
                path.write_text(changed)
                return '{"verdict":"pass","findings":[]}'

            with mock.patch.object(task, "ask_reviewer", side_effect=edit):
                rc, _, _ = self.t("review", "prd")
            self.assertNotEqual(rc, 0, rel)
            self.assertEqual(path.read_text(), changed)
            self.assertEqual(task.load_state(folder)["reviews"], {})
            if rel != "reviews/prd.md":
                self.assertFalse((folder/"reviews/prd.md").exists())

    def test_changed_red_record_needs_fresh_review_and_test_edit_needs_rerun(self):
        folder = self.new("小")
        self.to_stage(folder, "小", "prd")
        red = ("red", "--cmd", "./mvnw test -Dfixture=fail")
        self.assertEqual(self.t(*red)[0], 0)
        self.assertEqual(self.t("review", "tests")[0], 0)
        self.assertEqual(self.t(*red)[0], 0)
        self.assertNotEqual(self.t("advance", "tests")[0], 0)
        write(self.src(test=True), "class OrderTest {}")
        self.assertNotEqual(self.t("review", "tests")[0], 0)
        self.assertEqual(self.t(*red)[0], 0)
        self.advance_ok(folder, "tests")
        write(self.src(), "class OrderController {}")
        self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
        self.advance_ok(folder, "impl")

    def test_failed_review_file_write_does_not_mark_stage_passed(self):
        folder = Path(self.new("小"))
        self.fill(folder, "小")
        original = task.files.replace

        def fail_report(path, data):
            if path.name == "prd.md":
                raise OSError("write failed")
            original(path, data)

        with mock.patch.object(task.files, "replace", side_effect=fail_report):
            self.assertNotEqual(self.t("review", "prd")[0], 0)
        self.assertFalse((folder/"reviews/prd.md").exists())
        self.assertEqual(task.load_state(folder)["reviews"], {})

    def test_small_task_escalates_and_can_restart(self):
        p=self.new('小')
        self.to_stage(p,'小','tests')
        self.assertEqual(task.gate_decision(self.src(), standard=True, preview=True)[0], 'deny')
        self.assertEqual(self.t('escalate', '--reason', '增加事务')[0],0)
        self.assertEqual(task.load_state(p)['level'],'标准')
        self.assertEqual(task.next_stage(task.load_state(p)), 'prd')
        self.assertTrue((Path(p)/'api.md').is_file())

    def test_exact_manifest_and_reopen_changed_api(self):
        p=self.new()
        self.to_stage(p,'标准','tests')
        other = self.src().replace('com/shop', 'com/other')
        self.assertEqual(task.gate_decision(other, preview=True)[0],'deny')
        write(os.path.join(p,'api.md'),api('- src/main/java/com/shop/Extra.java'))
        self.assertEqual(task.gate_decision(self.src('Extra.java'),preview=True)[0],'deny')
        self.assertEqual(self.t('reopen','api')[0],0)
        self.assertEqual(task.next_stage(task.load_state(p)),'api')

    def test_failed_latest_run_invalidates_old_success(self):
        p=self.new('小')
        self.to_stage(p,'小','tests')
        self.t('green','--cmd','./mvnw test')
        self.assertEqual(self.t('review','impl')[0],0)
        self.assertNotEqual(self.t('green','--cmd','./mvnw test -Dfixture=fail')[0],0)
        self.assertNotEqual(self.t('advance','impl')[0],0)

    def test_timeout_invalidates_old_success(self):
        p=self.new('小')
        self.to_stage(p,'小','tests')
        self.t('green','--cmd','./mvnw test')
        with mock.patch.object(subprocess,'run',side_effect=subprocess.TimeoutExpired('test',10)):
            self.assertNotEqual(self.t('green','--cmd','./mvnw test')[0],0)
        self.assertNotEqual(self.t('review','impl')[0],0)

    def test_green_binds_to_source_even_without_an_edit_event(self):
        p=self.new('小')
        self.to_stage(p,'小','tests')
        self.assertEqual(self.t('green','--cmd','./mvnw test')[0],0)
        write(self.src(),'class Changed {}')
        self.assertNotEqual(self.t('review','impl')[0],0)

    def test_green_rejects_wrong_runner_empty_and_partial_evidence(self):
        self.new('小')
        for cmd in ("pytest", "npm run build test", "mvn test --resume-from=module"):
            with mock.patch.object(subprocess, "run", side_effect=AssertionError("wrong command")):
                self.assertEqual(self.t("green", "--cmd", cmd)[0], 2)
        for output in ("", "BUILD SUCCESS", "Tests run: 2, Failures: 0, Errors: 0, Skipped: 1",
                       "Tests run: 1, Failures: 1, Errors: 0, Skipped: 0\\nTests run: 1, Failures: 0, Errors: 0, Skipped: 0"):
            with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")):
                self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 2, output)

    def test_fresh_reports_require_current_complete_xml(self):
        from rulehub.verification import fresh_reports
        import time
        report = Path(self.proj)/"build/test-results/test/TEST-Example.xml"
        report.parent.mkdir(parents=True)
        data = '<testsuite tests="1" errors="0" failures="0" skipped="0"><testcase/></testsuite>'
        report.write_text(data)
        self.assertEqual(fresh_reports(self.proj, time.time_ns()+10000), {})
        self.assertEqual(fresh_reports(self.proj, 0)["passed"], 1)
        for bad in (data[:-12], data.replace('tests="1"', 'tests="4"'),
                    data.replace('<testcase/>', '<testcase><skipped/></testcase>')):
            report.write_text(bad)
            self.assertEqual(fresh_reports(self.proj, 0), {})

    def test_green_rejects_non_tests_and_skips(self):
        self.new('小')
        for cmd in ('true','mvn -DskipTests package','./mvnw test -Dtest=Sample','mvn test --help'):
            with mock.patch.object(subprocess,'run',side_effect=AssertionError('no execution')):
                self.assertEqual(self.t('green','--cmd',cmd)[0],2)
