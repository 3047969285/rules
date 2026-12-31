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

    def test_declared_skill_dependencies_match_release_and_real_checks(self):
        from rulehub import audit
        self.deploy()
        installed = self.entry.parent/"skills"
        self.assertIn("未安装", self.profile("status"))
        for name, expected in audit.SKILL_FILES.items():
            source = ROOT/"skills"/name
            files = {p.relative_to(source).as_posix() for p in source.rglob("*")
                     if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith(".")}
            self.assertEqual(files, set(expected))
            shutil.copytree(source, installed/name)
        self.assertNotEqual(run(*self.args, "check")[0], 0)
        self.profile("enable")
        self.profile("check")
        commands = [["bin/rulehub", *self.args, action] for action in ("doctor", "check", "audit")]
        commands.append(["codex-profile/profile.py", "check"])
        env = dict(os.environ, CODEX_HOME=str(self.entry.parent))
        for name in ("game-reference-modeling/scripts/view_records.py", "frontend-design/SKILL.md",
                     "frontend-design/references/visual.md"):
            path = installed/name
            data = path.read_bytes()
            if name.endswith(".py"):
                path.unlink()
            else:
                path.write_text("changed")
            for command in commands:
                result = subprocess.run([sys.executable, "-B", *command], cwd=self.driver.parent, env=env,
                                        text=True, capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                message = result.stdout + result.stderr
                self.assertIn(name, message)
                self.assertNotIn("路由不一致", message)
            path.write_bytes(data)
        self.profile("check")
        self.assertEqual(audit.skill_issues(self.entry.parent), [])

    def test_diagnostics_agree_on_an_edited_active_entry(self):
        self.deploy()
        self.assertEqual(run(*self.args, "doctor")[0], 0)
        self.entry.write_text(self.entry.read_text() + "changed")
        for action in ("doctor", "check", "audit"):
            rc, output, _ = run(*self.args, action)
            self.assertEqual(rc, 1, action)
            self.assertIn("入口过期", output)
            self.assertNotIn(".codex 与规则源一致", output)

    def test_frontend_review_is_discoverable_and_optional(self):
        entry = self.deploy()
        self.assertNotIn("rs-frontend-ui", entry)
        self.assertNotIn("frontend-design", entry)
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
        self.assertEqual(len(routes), 0)
        self.assertIn("game-reference-modeling", (self.entry.parent / "skills/rs-game-design/SKILL.md").read_text())
        skill = self.entry.parent / "skills/rs-game-design/SKILL.md"
        self.assertTrue(skill.is_file())
        skill.unlink()
        rc, output, error = run(*self.args, "check")
        self.assertNotEqual(rc, 0)
        self.assertIn("rs-game-design", output + error)

    def test_only_a_skill_body_changes_and_the_session_can_refresh(self):
        def submit():
            event = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id":"old", "prompt": "继续"})
            driver, = self.entry.parent.glob("local-codex-router-*.py")
            return subprocess.run([sys.executable, "-I", "-B", str(driver)], input=event,
                text=True, env=dict(os.environ, CODEX_HOME=str(self.entry.parent)),
                capture_output=True, check=True, timeout=5).stdout
        first = self.deploy()
        base = self.entry.with_name("AGENTS.md").read_bytes()
        hook = self.entry.with_name("hooks.json").read_bytes()
        notice = submit()
        self.assertIn(first.split()[2][:20], notice)
        self.assertEqual(submit(), "")
        src = next(self.src.rglob("game-design.mdc"))
        src.write_text(src.read_text()+"\nSKILL_ONLY_TEST_CHANGE\n")
        latest = self.deploy()
        self.assertEqual(base, self.entry.with_name("AGENTS.md").read_bytes())
        self.assertEqual(hook, self.entry.with_name("hooks.json").read_bytes())
        self.assertNotIn("SKILL_ONLY_TEST_CHANGE", latest)
        self.assertNotEqual(first, latest)
        message = json.loads(submit())["hookSpecificOutput"]["additionalContext"]
        self.assertIn(latest.split()[2][:20], message)
        self.assertIn("## 判断原则",message)
        self.assertNotIn("SKILL_ONLY_TEST_CHANGE",message)
        self.assertEqual(submit(), "")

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
            payload=json.loads(result.stdout)["hookSpecificOutput"]
            self.assertEqual(payload["hookEventName"],"UserPromptSubmit")
            self.assertIn(guidance,payload["additionalContext"])
            self.assertNotIn("用户原话",payload["additionalContext"])
        self.assertEqual(entry, self.entry.read_text())

    def test_tuning_scope_and_reuse_reach_the_compact_entry(self):
        body = self.deploy()
        self.assertIn("共用实现和默认值", body)
        detail = (self.entry.parent/"skills/rs-quality-gate-advisor/SKILL.md").read_text()
        self.assertNotIn("定向测试", body)
        for term in ("定向测试", "关联回归", "全套", "失败不得缩小范围", "专项强制验证优先"):
            self.assertIn(term, detail)
        self.assertNotIn("非 Java 改动跑已有全套测试", body)

    def test_principles_are_present_once_in_each_global_entry(self):
        body = self.deploy()
        core = next(r.body for r in model.load_rules(self.src)[0] if r.id == "00-core-digest")
        clause = core.split("## 判断原则", 1)[-1].split("## 工作约定", 1)[0].strip()
        labels = ("目的优先", "主要矛盾", "独立思考", "因果分析", "动态决策", "适度原则",
                  "反向验证", "实践检验", "永远不能让衡量目标的指标取代目标本身。")
        for term in labels:
            self.assertEqual(clause.count(term), 1, term)
        claude = "\n".join(p.read_text() for p in (self.home/".claude/rules").glob("rs-*.md"))
        cursor = (self.home/".cursor/rulehub/user-rules-paste.txt").read_text()
        for entry in (body, claude, cursor):
            self.assertEqual(entry.count(clause), 1)
            self.assertEqual(entry.count("主动审查"), 1)
            self.assertEqual(entry.count("立即清理"), 1)
            for obsolete in ("已有备份", "和回退版本", "只读不写入、不建任务", "按反馈迭代到达标", "代码改动查 quality-gate-advisor", "汇总前单列退步", "首交前从用户入口"):
                self.assertNotIn(obsolete, entry)
            for term in ("独立构思", "关键差异", "事后编造", "最接近目标的版本", "优先用指定版本",
                         "延续有效目标、约束和未完成事项", "补充要求不清空待验改动", "只问必要决策",
                         "弄清目标、约束和验收标准", "一次做完整，主动验收", "所有语言都遵守项目规范",
                         "流程按实质影响和风险取舍", "优先自动化、批量检查", "覆盖充分即停", "首次交付就达到当前条件下的最佳效果", "最小充分验证",
                         "本轮修正并复验", "达标后只做收益明确的改进", "不例行写计划",
                         "局部通过不代表整体完成", "用户入口核实最终效果", "声称改善须同条件对照",
                         "复用有效证据", "变化后重验受影响部分", "高风险交付独立复核",
                         "每个项目只维护一个工作目录", "只留最新可用版", "一次性测试产物用完即删",
                         "原地修改，不另建副本，不设置或生成备份", "任务仅需分析或明确要求只读时，不改文件、不建任务。",
                         "同一任务沿用有效授权和限制，不因追问或重载规则重复确认。", "遵守暂停、撤回及新增限制", "未经明确授权不外传本地内容", "只暂停受阻部分"):
                self.assertEqual(entry.count(term), 1, term)

    def test_independence_guard_survives_compilation(self):
        """核对断言完整性。是否随观点改变事实判断，另做同条件行为对照。"""
        codex = self.deploy()
        claude = "\n".join(p.read_text() for p in (self.home/".claude/rules").glob("rs-*.md"))
        cursor = (self.home/".cursor/rulehub/user-rules-paste.txt").read_text()
        for entry in (codex, claude, cursor):
            principle, = [line for line in entry.splitlines() if line.startswith("- 独立思考")]
            for requirement in ("尊重偏好", "事实凭证据", "不盲从用户", "旧方案", "权威", "己见",
                                "分歧讲依据", "主动提出更优解"):
                self.assertIn(requirement, principle)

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
        self.assertNotIn("稳定步骤", body)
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
            self.assertIn("稳定步骤", text)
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

    def test_java_inventory_is_one_entry_with_individually_checked_chapters(self):
        self.deploy()
        directory = self.entry.parent/"skills"
        self.assertEqual(list(directory.glob("rs-java-*/SKILL.md")),
                         [directory/"rs-java-12-pipeline/SKILL.md"])
        pipeline = (directory/"rs-java-12-pipeline/SKILL.md").read_text()
        chapters = list((directory/"rs-java-12-pipeline/references").glob("*.md"))
        self.assertEqual(len(chapters), 11)
        for p in chapters:
            self.assertEqual(pipeline.count("references/" + p.name), 1)
            self.assertIn(next(self.src.rglob(p.stem[3:] + ".mdc")).read_text().split("---",2)[2].strip(),
                          p.read_text())
        chapters[0].write_text("personal edit")
        self.assertNotEqual(run(*self.args, "audit")[0], 0)
        self.assertNotEqual(run(*self.args, "sync")[0], 0)
        self.assertEqual(chapters[0].read_text(), "personal edit")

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
