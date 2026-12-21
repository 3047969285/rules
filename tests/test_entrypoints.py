"""运行发行入口，覆盖高风险误放行和正常补测误拦截。"""
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_rulehub as cli
from test_pipeline import PipelineBase
from test_rulehub import U, USE, RES, SAY
from rulehub import task, verification, package, config, model

ROOT = Path(__file__).resolve().parents[1]


def registered_command(event, tool=""):
    items = json.loads((ROOT/"hooks/hooks.json").read_text())["hooks"][event]
    command, = [h["command"] for group in items if re.fullmatch(group.get("matcher", ""), tool)
                for h in group["hooks"]]
    return shlex.split(command.replace("$" + "{CLAUDE_PLUGIN_ROOT}", str(ROOT)))


def registered_stop(events, transcript, cwd, final=None):
    """使用发布清单中的唯一 Stop 命令，测试记录始终留在临时目录。"""
    args = registered_command("Stop")
    transcript.write_text("\n".join(json.dumps(e) for e in events))
    payload = dict(hook_event_name="Stop", transcript_path=str(transcript), cwd=str(cwd), last_assistant_message=final)
    env = dict(os.environ, RULEHUB_VIOLATIONS=os.devnull)
    return subprocess.run(args, input=json.dumps(payload), env=env, text=True, capture_output=True, check=True).stdout


class WriteEntry(PipelineBase):
    def check_write(self, tool, text, disabled=()):
        cfg = Path(self.tmp.name)/"write.json"
        cfg.write_text(json.dumps({"hooks": {name: False for name in disabled}}))
        payload = dict(hook_event_name="PreToolUse", cwd=self.proj, session_id="combined",
                       tool_name=tool, tool_input={"command": text})
        env = dict(os.environ, RULEHUB_CONFIG=str(cfg), RULEHUB_VIOLATIONS=os.devnull)
        result = subprocess.run(registered_command("PreToolUse", tool), input=json.dumps(payload),
                                cwd=self.proj, text=True, capture_output=True, env=env, check=True)
        return json.loads(result.stdout or "{}").get("hookSpecificOutput", {})

    def test_combined_entry_keeps_switches_and_excludes_plain_commands(self):
        files = "*** Add File: ProbeMapper.xml\n+SELECT id, t.* FROM t\n*** Add File: notes.txt\n+"
        body = "*** Begin Patch\n" + files + "AK" + "IA" + "A"*16 + "\n*** End Patch"
        shell = "apply_patch <<'RULES'\n" + body + "\nRULES"
        for tool, command in (("apply_patch", body), ("Bash", shell), ("exec_command", shell)):
            all_hits = self.check_write(tool, command)
            self.assertEqual(all_hits["permissionDecision"], "deny")
            self.assertIn("SELECT", all_hits["permissionDecisionReason"])
            self.assertIn("凭证", all_hits["permissionDecisionReason"])
            remain = self.check_write(tool, command, ["java_guard", "stage_gate"])
            self.assertIn("凭证", remain["permissionDecisionReason"])
            self.assertNotIn("SELECT", remain["permissionDecisionReason"])
            self.assertEqual(self.check_write(tool, command, ["java_guard", "stage_gate", "secret_guard"]), {})
        for command in ("git status", "echo " + shell, "cat <<'EXAMPLE'\n" + shell + "\nEXAMPLE"):
            self.assertEqual(self.check_write("Bash", command), {})

    def test_blocked_patch_does_not_reserve_the_first_source_file(self):
        patch = "*** Begin Patch\n*** Add File: One.java\n+class One {} // " + "AK" + "IA" + "A"*16 + "\n*** End Patch"
        self.assertEqual(self.check_write("apply_patch", patch)["permissionDecision"], "deny")
        plain = "*** Begin Patch\n*** Add File: Two.java\n+class Two {}\n*** End Patch"
        self.assertEqual(self.check_write("apply_patch", plain), {})
        third = "apply_patch <<EOF\n" + plain.replace("Two", "Three") + "\nEOF"
        self.assertIn("流水线", self.check_write("Bash", third)["permissionDecisionReason"])


class Commands(PipelineBase):
    def test_gradle_options_do_not_prove_compilation(self):
        gradle = Path(self.tmp.name)/"gradle"
        cli.write(str(gradle/"build.gradle"), "")
        for cmd in ("gradle check -x :test -x :compileJava", "./gradlew check --exclude-task=:compileJava",
                    "gradle -x test help", "gradle check -x compileJava", "gradle --dry-run build",
                    "gradle tasks --group build", "mvn compile", "gradle check -x :test"):
            self.assertIsNone(verification.build_project(cmd, str(gradle)), cmd)
        self.assertIsNone(verification.build_project("gradle check", str(gradle), "> Task :compileJava SKIPPED"))
        build = verification.build_project("gradle check", str(gradle), "> Task :compileJava UP-TO-DATE")
        self.assertEqual(build, str(gradle.resolve()))
        for cmd in ("gradle classes", "./gradlew build", "gradle compileJava"):
            self.assertEqual(verification.build_project(cmd, str(gradle)), str(gradle.resolve()))
        for cmd in ("mvn -P test help:active-profiles", "mvn -DskipTests -pl :other package", "mvn check"):
            self.assertIsNone(verification.build_project(cmd, self.proj), cmd)

    def test_single_stop_requires_java_build_independently_of_text(self):
        transcript = Path(self.tmp.name)/"turn.jsonl"

        def stop(cmd, out, msg, disabled=""):
            if disabled:
                cli.write(os.environ["RULEHUB_CONFIG"],json.dumps({"hooks":{disabled:False}}))
            events = [U("修改"), USE("a","Edit",file_path=self.src()), RES("a"),
                      USE("b","Bash",command=cmd), RES("b",out), SAY(msg)]
            events[4]["message"]["content"][0]["is_error"] = False
            return registered_stop(events, transcript, self.proj)

        config_path = str(Path(self.tmp.name)/"cfg.json")
        with patch.dict(os.environ, RULEHUB_CONFIG=config_path):
            green = 'rulehub task green --cmd "./mvnw test"'
            self.assertIn("缺少同一工程",stop("ls","ok","已完成"))
            self.assertEqual("",stop("mvn compile","ok","测试通过"))
            for text in ("2 项测试通过", "3 项测试通过"):
                self.assertEqual("",stop(green,"已记录绿（退出码 0），通过 2 项",text))
            self.assertIn("缺少同一工程",stop("ls","ok","已完成","evidence_gate"))
            self.assertEqual("",stop("ls","ok","测试通过","stop_gate"))

    def test_source_and_build_violations_arrive_together_without_verdict(self):
        path = Path(self.proj)/"compute.py"
        path.write_text("def compute():\n" + "    run()\n" * 60)
        events = [U("继续"), USE("a", "Edit", file_path=self.src()), RES("a"),
                  USE("b", "Edit", file_path=str(path)), RES("b")]
        transcript = Path(self.tmp.name)/"turn.jsonl"
        response = json.loads(registered_stop(events, transcript, self.proj))
        self.assertEqual(response["decision"], "block")
        for text in ("缺少同一工程", "超过 60 行"):
            self.assertIn(text, response["reason"])
        self.assertNotIn("verdict", response["reason"])

    def test_brief_review_and_scope_upgrade(self):
        def run(*args):
            return cli.run("task", *args, "--project", self.proj)[0]
        flags = ("--name", "format", "--reason", "单模块格式化，边界值和空值按原约定", "--brief")
        self.assertNotEqual(run("new", "--level", "标准", *flags), 0)
        self.assertEqual(run("new", "--level", "小", *flags), 0)
        path = Path(task.active_task(self.proj))
        self.assertFalse(list(path.glob("*.md")))
        self.assertIsNone(task.gate_decision(self.src(), "s"))
        self.assertEqual(task.gate_decision(self.src(), "s", standard=True)[0], "deny")
        review = ("review", "final", "--local-verdict", "pass", "--note", "已核对输入输出与失败路径", "--advance")
        self.assertNotEqual(run(*review), 0)
        self.assertEqual(run("green", "--cmd", "./mvnw test -Dtest=FormatTest"), 0)
        self.assertNotEqual(run("review", "final", "--allow-external", "--advance"), 0)
        cli.write(self.src(), "class Format {}")
        self.assertNotEqual(run(*review), 0)
        self.assertEqual(run("green", "--cmd", "./mvnw test"), 0)
        self.assertEqual(run(*review), 0)
        self.assertIsNone(task.active_task(self.proj))
        self.assertEqual(run("new", "--level", "小", *flags), 0)
        self.assertEqual(run("escalate", "--reason", "涉及事务"), 0)
        upgraded = Path(task.active_task(self.proj))
        self.assertTrue((upgraded/"api.md").is_file())
        self.assertEqual(task.gate_decision(self.src(),"s")[0], "deny")


class Delivery(cli.HookRunner, unittest.TestCase):
    setUp = cli.EvidenceGateTests.setUp
    gate = cli.EvidenceGateTests.gate

    def test_failed_runs_are_not_a_reason_to_block_discussion(self):
        for cmd in ("pytest && echo OK", "pytest || true", "echo go; pytest", "pytest | tee log",
                    "python3 -m pytest > report", "pytest -k one"):
            calls = [U("分析"), USE("b", "Bash", command=cmd, workdir=self.proj)]
            for results in ([], [RES("b", "1 failed")]):
                self.assertIsNone(self.gate(calls + results + [SAY("失败了，不能说全部测试通过。")]), cmd)

    def test_no_test_script_keeps_manual_verification_separate(self):
        app = Path(self.tmp.name)/"frontend"
        cli.write(str(app/"package.json"), '{"scripts":{"build":"example"}}')
        calls = [U("改"), USE("a","Edit",file_path=str(app/"panel.js")),RES("a"),
                 USE("b","Bash",command="npm run build",workdir=str(app)),RES("b","ok")]
        note = SAY("已完成，只构建和实测页面，没有自动化测试。")
        self.assertIsNone(self.gate(calls+[note]))
        self.assertIsNone(self.gate(calls+[SAY("全套测试通过")]))
        cli.write(str(app/"package.json"), '{"scripts":{"test":"vitest"}}')
        self.assertIsNone(self.gate(calls+[note]))

    def test_rejected_actions_are_not_requests(self):
        turns = (
            ("谁让你修改 Java 接口了", "backend-flow"),
            ("没让你替换 Java 登录模块啊", "backend-flow"),
            ("我让你重构 Java 服务了吗", "backend-flow"),
            ("先暂停这次 Java 重构", "backend-flow"),
            ("取消这次 Java 接口修改", "backend-flow"),
            ('示例里写的是 "重构 Java 服务"', "backend-flow"),
            ("别给我写提示词", "#role:"),
            ("不是让你写提示词", "#task:"),
            ("别再让我写提示词", "#role:"),
            ("取消 Java 接口重构", "backend-flow"),
            ("没让你直接做", "rs-agent-exec-minimal"),
            ("谁让你叫我宝贝了", "girlfriend-pro"),
            ("不要给我写提示词，先只看", "#role:"),
        )
        for text, wrong in turns:
            with self.subTest(text=text):
                self.assertNotIn(wrong, self.call("rule_router.py", {"prompt": text}))

    def test_new_request_after_correction(self):
        for text, expected in (
            ("帮我修改 Java 取消订单接口", "backend-flow"),
            ("我没让你改数据库，只修复 Java 登录按钮", "backend-flow"),
            ("不要写提示词，直接做", "rs-agent-exec-minimal"),
            ("别生成图片，帮我写一段提示词", "#role:"),
            ("没让你改代码，只给我整理成提示词", "#task:"),
        ):
            self.assertIn(expected, self.call("rule_router.py", {"prompt": text}), text)

    def test_short_corrections_preserve_ambiguity(self):
        for fragment in ("风格也换", "你连金额都改了", "标题也删了"):
            note = self.call("rule_router.py", {"prompt": fragment})
            self.assertIn("纠错和追加", note)
            self.assertNotIn("rs-agent-exec-minimal", note)
            self.assertNotIn(fragment, note)

    def test_role_art_depends_on_project_and_context(self):
        with tempfile.TemporaryDirectory() as name:
            def hint(text):
                return self.call("rule_router.py", {"prompt": text, "cwd": name})
            role = "把女主角按原图重新绘制高清版本"
            self.assertNotIn("rs-game-design", hint(role))
            Path(name, "project.godot").touch()
            for turn in (role, "男主和队友的造型要搭配", "二段跳调整动作", "我的主角"):
                self.assertIn("rs-game-design", hint(turn), turn)
            for turn in ("重写第一章", "人物对白太假了", "改一下，太平了"):
                self.assertIn("rs-game-design", hint(turn), turn)
            for turn in ("不要", "别再做游戏了", "解释小说里女主角的性格", "只修游戏角色加载崩溃"):
                self.assertNotIn("rs-game-design", hint(turn), turn)

    def test_reference_modeling_uses_the_shared_router(self):
        for turn in ("按这张图建模", "按照片做三维模型，只改车轮", "只评审原图和模型的差异",
                     "用 Blender 做一批道具", "做一套3D游戏资产", "用 CadQuery 建模"):
            with self.subTest(turn=turn):
                hint = self.call("rule_router.py", {"prompt": turn})
                self.assertIn("game-reference-modeling", hint)
                self.assertIn("只读", hint)
        for turn in ("图像分类模型训练", "按原图画插画", "不要建模，先写游戏剧情", "做个 Blender 插件", "优化 GLB 下载"):
            self.assertNotIn("game-reference-modeling", self.call("rule_router.py", {"prompt": turn}))

    def test_game_and_non_requests(self):
        for msg in ("继续做游戏，主角手感太差","帮我写一段游戏提示词","游戏画面太丑",
                    "游戏剧情太水了", "游戏改动太小，整个重做"):
            self.assertIn("rs-game-design",self.call("rule_router.py",{"prompt":msg}))
        for msg in ("排查骚扰拦截逻辑","解释示例 “帮我修改 Java 接口”","解释 Java 实现，不改代码",
                    "只修游戏打包崩溃","继续"):
            text = self.call("rule_router.py",{"prompt":msg})
            for role in ("girlfriend-pro","backend-flow","rs-game-design"):
                self.assertNotIn(role,text,msg)


class Distribution(cli.Base):
    def test_cursor_independent_or_user_mode_and_back(self):
        project = str(Path(self.tmp.name)/"project")
        args = ("--source",self.src,"--home",self.home,"--project",project,"--target","cursor")
        always = Path(project)/".cursor/rules/rs-core-always.mdc"
        self.assertEqual(cli.run(*args,"sync")[0],0)
        self.assertTrue(always.is_file())
        self.assertEqual(cli.run(*args,"--cursor-user-rules","sync")[0],0)
        self.assertFalse(always.exists())
        self.assertEqual(cli.run(*args,"sync")[0],0)
        self.assertTrue(always.is_file())

    def test_one_copy_per_combined_cursor_install(self):
        rules, issues = model.load_rules(ROOT/"rules-source")
        self.assertFalse(issues)
        files = package.build_files(rules,config.reviewers())
        for platform in package.PLATFORMS:
            data = [v for k,v in files.items() if k.startswith(platform+"/cursor/")]
            for rule in rules:
                self.assertEqual(sum(rule.body.strip() in body for body in data),1,rule.id)
        self.assertTrue(all(r.kind == "ondemand" for r in rules if r.id.startswith("java-")))

    def test_manifest_rejects_invalid_java_catalogue(self):
        source = Path(self.tmp.name)/"release"
        shutil.copytree(ROOT/"rules-source",source)
        path = next(source.rglob("rule-manifest.json"))
        data = json.loads(path.read_text())
        data["java"]["byIntent"].pop()
        path.write_text(json.dumps(data))
        self.assertTrue(any("V4" in reason for _,_,reason in model.load_rules(source)[1]))
        path.write_text("[]")
        self.assertTrue(any(kind == "error" for kind,_,_ in model.load_rules(source)[1]))

    def test_hook_skips_unchanged_but_detects_user_edits(self):
        args = ("--source",self.src,"--home",self.home,"sync","--hook","--quiet")
        self.assertEqual(cli.run(*args)[0],0)
        self.assertEqual(cli.run(*args)[0],0)
        with patch("rulehub.cli.plan",side_effect=AssertionError("重复生成")):
            self.assertEqual(cli.run(*args)[0],0)
        file = Path(self.home)/".codex"/"skills"/"rs-on-demand"/"SKILL.md"
        file.write_text(file.read_text()+"manual")
        self.assertIn("手动修改",cli.run(*args)[1])
        self.assertTrue(file.read_text().endswith("manual"))

    def test_only_final_audit_can_say_pass(self):
        self.assertEqual(self.sync()[0],0)
        with patch("rulehub.audit.report", return_value=["审计异常"]):
            rc, out, _ = cli.run("--source",self.src,"--home",self.home,"audit")
        self.assertNotEqual(rc,0)
        self.assertNotIn("通过",out.splitlines())

    @unittest.skipUnless(sys.platform == "darwin" and (ROOT/"codex-profile").is_dir(), "需要 Mac V4")
    def test_release_verifier_on_isolated_profile(self):
        driver = ROOT/"codex-profile"
        rc,_,_ = cli.run("--source",str(ROOT/"rules-source"),"--home",self.home,"sync")
        self.assertEqual(rc,0)
        home = Path(self.home)/".codex"
        result = subprocess.run(["/usr/bin/python3","-B",str(driver/"verify.py")],
                                env=dict(os.environ,CODEX_HOME=str(home)),capture_output=True,timeout=25)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse((home/"AGENTS.override.md").exists())

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("codex"), "需要 Mac Codex CLI")
    def test_actual_upgrade_script_accepts_previous_valid_entry(self):
        driver = ROOT/"codex-profile"
        rc,_,_ = cli.run("--source",str(ROOT/"rules-source"),"--home",self.home,"sync")
        self.assertEqual(rc,0)
        home = Path(self.home)/".codex"
        # 先部署有效入口，再更新受管区之外的用户偏好，触发真实的升级差异。
        env = dict(os.environ,CODEX_HOME=str(home),PATH=os.environ["PATH"])
        for name in ("启用Codex分层规则","升级到V4","检查Codex规则","恢复原始规则"):
            if name == "升级到V4":
                base = home/"AGENTS.md"
                base.write_text(base.read_text()+"\nSENTINEL_USER_CONTENT\n")
            result = subprocess.run([str(driver/(name+".command"))],env=env,capture_output=True,timeout=150)
            self.assertEqual(result.returncode,0,result.stderr[-800:])
            if name == "检查Codex规则":
                self.assertIn("SENTINEL_USER_CONTENT",(home/"AGENTS.override.md").read_text())
        self.assertFalse((home/"AGENTS.override.md").exists())
