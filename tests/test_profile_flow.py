"""临时规则源 → add → 三端同步 → V4 复核、部署和回读。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from test_rulehub import run
from rulehub import history, model

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "darwin" and (ROOT/"codex-profile/profile.py").is_file(), "需 macOS V4 驱动")
class ProfileFlow(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.src = root/"rules"
        self.driver = root/"codex-profile"
        self.home = root/"home"
        self.entry = self.home/".codex/AGENTS.override.md"
        shutil.copytree(ROOT/"rules-source", self.src)
        shutil.copytree(ROOT/"codex-profile", self.driver)
        for part in ("bin", "rulehub", "hooks", "agents", "config"):
            shutil.copytree(ROOT/part, root/part)
        self.args = ("--source", str(self.src), "--home", str(self.home))
        self.doc = root/"sample.md"
        self.doc.write_text("# 分页排序\n查询前确认同值的排序约定。\n")

    def profile(self, *args):
        cli = [sys.executable, "-B", str(self.driver/"profile.py"), *args]
        env = dict(os.environ, CODEX_HOME=str(self.entry.parent))
        result = subprocess.run(cli, env=env, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def deploy(self):
        rc, _, err = run(*self.args, "sync")
        self.assertEqual(rc, 0, err)
        token = self.profile("review").strip().split()[-1]
        self.profile("review", "--accept", token)
        self.profile("deploy")
        self.profile("check")
        check = [sys.executable, "-B", str(self.driver.parent/"bin/rulehub"), *self.args, "check"]
        result = subprocess.run(check, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.entry.read_text()

    def test_frontend_review_is_discoverable_and_optional(self):
        entry = self.deploy()
        self.assertEqual(entry.count("rs-frontend-ui"), 1)
        self.assertIn("纯文案或仅改后端不触发", entry)
        skill = self.entry.parent / "skills/rs-frontend-ui/SKILL.md"
        self.assertIn("frontend-design", skill.read_text())
        self.assertNotIn("# 前端界面设计与验收", entry)
        skill.unlink()
        rc, output, error = run(*self.args, "check")
        self.assertNotEqual(rc, 0)
        self.assertIn("rs-frontend-ui", output + error)

    def test_game_continuation_survives_compaction_and_missing_skill_is_detected(self):
        entry = self.deploy()
        routes = [line for line in entry.splitlines() if "rs-game-design" in line]
        self.assertEqual(len(routes), 1)
        self.assertIn("继续", routes[0])
        skill = self.entry.parent / "skills/rs-game-design/SKILL.md"
        self.assertTrue(skill.is_file())
        skill.unlink()
        rc, output, error = run(*self.args, "check")
        self.assertNotEqual(rc, 0)
        self.assertIn("rs-game-design", output + error)

    def test_followups_keep_the_common_rule_without_domain_hints(self):
        entry = self.deploy()
        rules, issues = model.load_rules(self.src)
        self.assertFalse(issues)
        guidance = next(rule.body.strip() for rule in rules if rule.id == "prompt-optimize")
        self.assertEqual(entry.count(guidance), 1)
        for turn in ("不要", "我说的是原稿", "你连格式也换了", "只改这个", "先停一下"):
            event = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": turn, "cwd": str(self.home)})
            result = subprocess.run([sys.executable, "-B", str(self.driver/"codex_router.py")],
                                    input=event, text=True, env=dict(os.environ, CODEX_HOME=str(self.entry.parent)),
                                    capture_output=True, check=True, timeout=5)
            if turn == "你连格式也换了":
                note = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("纠错和追加", note)
                self.assertNotIn("rs-", note)
            else:
                self.assertEqual(result.stdout, "", turn)
        self.assertEqual(entry, self.entry.read_text())

    def test_tuning_scope_and_reuse_reach_the_compact_entry(self):
        body = self.deploy()
        self.assertIn("共用实现和默认值", body)
        self.assertIn("定向测试", body)
        self.assertIn("其余改动跑已有全套", body)
        self.assertNotIn("非 Java 改动跑已有全套测试", body)

    def test_every_always_rule_reaches_the_active_entry_once(self):
        body = self.deploy()
        rules, issues = model.load_rules(self.src)
        self.assertFalse(issues)
        for rule in rules:
            if rule.always:
                self.assertEqual(body.count(rule.body.strip()), 1, rule.id)
        self.assertEqual(body.count("产品需求说明书"), 1)
        for instruction in ("每次编程或软件开发任务", "实际开发查 rs-agent-exec-minimal", "交付查 rs-quality-gate-advisor"):
            self.assertNotIn(instruction, body)
        self.assertNotIn("每句提问", body)

    def test_profile_does_not_restore_a_removed_document_template(self):
        core = next(self.src.rglob("00-core-digest.mdc"))
        lines = [line for line in core.read_text().splitlines() if "产品需求说明书" not in line]
        core.write_text("\n".join(lines) + "\n")
        body = self.deploy()
        self.assertNotIn("产品需求说明书", body)
        self.assertIn("## 代码规范", body)
        self.assertIn("## 验证与交付", body)

    def test_architecture_choices_are_available_on_demand_across_languages(self):
        body = self.deploy()
        self.assertIn("优先组合", body)
        self.assertNotIn("模板方法", body)
        project = self.home/"sample"
        project.mkdir()
        rc, out, err = run(*self.args, "--target", "cursor", "--project", str(project), "sync")
        self.assertEqual(rc, 0, out + err)
        skill = "skills/rs-00-architect-stance/SKILL.md"
        for path in (self.home/".codex"/skill, self.home/".claude"/skill,
                     project/".cursor/rules/rs-00-architect-stance.mdc"):
            text = path.read_text()
            self.assertIn("设计模式", text.split("---")[1])
            self.assertNotIn("*.java", text.split("---")[1])
            self.assertIn("模板方法", text)
        self.assertFalse((self.home/".claude/rules/rs-00-architect-stance.md").exists())

    def test_independent_java_extensions_are_discoverable(self):
        for name in ("java-pagination", "java-13-pagination"):
            self.doc.write_text("# " + name + "\n查询前确认同值的排序约定。\n")
            cmd = (*self.args, "add", str(self.doc), "--id", name, "--when", "分页")
            old = history.collect(self.src)
            snapshots = history.list_snapshots(self.home)
            rc, out, err = run(*cmd)
            self.assertEqual(rc, 0, err)
            self.assertIn("V4 候选入口编译通过", out)
            self.assertEqual(history.list_snapshots(self.home), snapshots)
            self.assertFalse(self.entry.parent.exists())
            self.assertEqual(history.collect(self.src), old)
            self.assertEqual(run(*cmd, "--apply")[0], 0)
        body = self.deploy()
        for name in ("rs-java-pagination", "rs-java-13-pagination"):
            self.assertIn(name, body)
            self.assertTrue((self.entry.parent/"skills"/name/"SKILL.md").is_file())

    def test_updates_to_compacted_sections_survive_review(self):
        names = ("00-core-digest", "prompt-optimize", "competitive-collab", "reply-style-core",
                 "code-first-facts", "craft-excellence", "security-confidentiality")
        for name in names:
            path = next(self.src.rglob(name + ".mdc"))
            path.write_text(path.read_text() + f"\n## 新增条款\n验收标记-{name}\n")
        body = self.deploy()
        for name in names:
            self.assertEqual(body.count("验收标记-" + name), 1, name)

    def test_missing_required_java_skill_fails_before_apply(self):
        path = next(self.src.rglob("java-05-code-style.mdc"))
        path.rename(path.with_name("custom-style.mdc"))
        before = history.collect(self.src)
        rc, _, err = run(*self.args, "add", str(self.doc), "--id", "java-pagination", "--when", "分页", "--apply")
        self.assertNotEqual(rc, 0)
        self.assertIn("V4", err)
        self.assertIn("java-05-code-style.mdc", err)
        self.assertEqual(history.collect(self.src), before)
        self.assertFalse(self.home.exists())
