"""Codex profile acceptance tests. Run with /usr/bin/python3 -B -m unittest test_codex_arch."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import shlex

import lifecycle
import codex_router
import context_audit
from concurrent.futures import ThreadPoolExecutor
import profile as compiler


class ProfileFixture(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="profile QA ")
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        self.dest=self.home/"AGENTS.override.md"
        self.hooks=self.home/"hooks.json"
        self.base=self.home/"AGENTS.md"
        shutil.copyfile(compiler.BASE,self.base)
        for name in json.loads((compiler.HERE/"rules-baseline.json").read_bytes()):
            source = compiler.HOME/compiler.targets.codex_path(name)
            dest = self.home/compiler.targets.codex_path(name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        self.env=dict(os.environ,CODEX_HOME=str(self.home),RULEHUB_CONFIG=str(self.home/"config.json"))

    def call(self,action,ok=True):
        p=subprocess.run(["/usr/bin/python3","-B",str(compiler.HERE/"profile.py"),action],env=self.env,
                         text=True,capture_output=True,timeout=8)
        self.assertEqual(p.returncode==0,ok,p.stderr)
        return p.stdout+p.stderr

    def submit(self, prompt, event="UserPromptSubmit", **extra):
        handlers=json.loads(self.hooks.read_bytes())["hooks"]
        hook=handlers[event if event=="SessionStart" else "UserPromptSubmit"][0]["hooks"][0]
        args=shlex.split(hook["command"])
        self.assertEqual(args[:3],["/usr/bin/python3","-I","-B"])
        p=subprocess.run(args,input=json.dumps(dict(prompt=prompt,hook_event_name=event,**extra)),
                         env=self.env,text=True,capture_output=True,timeout=5,check=True)
        if not p.stdout:return ""
        payload=json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual(payload["hookEventName"],event)
        return payload["additionalContext"]


class NativeReceipt(ProfileFixture):
    def setUp(self):
        super().setUp()
        self.call("deploy")
        self.sid="019da102-8447-7ad8-98ae-e18332e06817"
        self.path=self.home/"sessions/2026/01/02"/f"rollout-2026-01-02T10-03-00-{self.sid}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.meta=dict(session_id=self.sid,transcript_path=str(self.path))
        self.cache=self.home/codex_router.STATE
        self.body=self.dest.read_text().strip()

    def native(self,body=None,role="user"):
        text="# AGENTS.md instructions\n\n<INSTRUCTIONS>\n"+(body or self.body)+"\n</INSTRUCTIONS>"
        return json.dumps(dict(type="response_item",payload=dict(type="message",role=role,
            content=[dict(type="input_text",text=text)])),ensure_ascii=False)+"\n"

    def opening(self, turn, prior=""):
        def record(kind, **data):
            return json.dumps(dict(type=kind,payload=data))+"\n"
        return (prior+record("event_msg",type="task_started",turn_id=turn)
                +record("response_item",type="additional_tools",role="developer")
                +record("world_state",full=True)+record("turn_context",turn_id=turn)
                +record("event_msg",type="thread_settings_applied"))

    def test_client_publishes_native_after_hook_and_confirms_later(self):
        turn = self.sid[:-1]+"2"
        self.path.write_text(self.opening(turn))
        hint = self.submit("first",turn_id=turn,**self.meta)
        self.assertIn("AGENTS.override.md",hint)
        self.assertNotIn("## 判断原则",hint)
        self.assertLess(len(hint.encode()),256)
        self.assertEqual("", self.submit("duplicate",turn_id=turn,**self.meta))
        with patch.dict(os.environ, CODEX_SESSION_ID=self.sid):
            version = codex_router.verified_version(self.home)
            info = compiler.current_notice(codex_router.read_versions(self.cache),version)
            self.assertIn("尚未核实",info)
        self.assertNotIn(turn,self.cache.read_text())
        turn2 = self.sid[:-1]+"3"
        self.path.write_text(self.opening(turn2,self.path.read_text()+self.native()))
        self.assertEqual("",self.submit("second",turn_id=turn2,**self.meta))
        self.assertIn("native:"+version,self.cache.read_text())

    def test_resume_then_prompt_share_notice_until_replacement_arrives(self):
        self.path.write_text(self.native())
        self.assertEqual("",self.submit("old",**self.meta))
        self.change_entry(("反向验证","反向验证并核实证据"),("优先组合","优先用组合"))
        turn = self.sid[:-1]+"2"
        self.path.write_text(self.opening(turn,self.native()))
        hint = self.submit("","SessionStart",source="resume",**self.meta)
        self.assertIn("缺少该版",hint)
        self.assertNotIn("## 判断原则",hint)
        dev = dict(type="message",role="developer",content=[dict(type="input_text",text=hint)])
        row = json.dumps(dict(type="response_item",payload=dev),ensure_ascii=False)+"\n"
        self.path.write_text(self.path.read_text()+row)
        self.assertEqual("",self.submit("go",turn_id=turn,**self.meta))
        fresh = self.native(self.dest.read_text().strip())
        self.path.write_text(self.path.read_text()+fresh)
        self.assertEqual("",self.submit("","SessionStart",source="resume",**self.meta))
        self.assertIn("native:",self.cache.read_text())

    def test_missing_native_is_not_acknowledged_and_gets_full_fallback(self):
        turn = self.sid[:-1]+"2"
        self.path.write_text(self.opening(turn))
        self.assertIn("先按现有权限读取",self.submit("first",turn_id=turn,**self.meta))
        turn2 = self.sid[:-1]+"3"
        self.path.write_text(self.opening(turn2,self.path.read_text()))
        actual = self.submit("next",turn_id=turn2,**self.meta)
        self.assertIn(codex_router.verified_entry(self.home)[1],actual)
        self.assertNotIn("pending:",self.cache.read_text())
        self.assertEqual("",self.submit("again",turn_id=turn2,**self.meta))

    def test_unreliable_timing_and_reset_do_not_defer_delivery(self):
        turn = self.sid[:-1]+"2"
        raw = self.opening(turn)
        for content in (raw.replace(turn,self.sid,1), raw.replace(turn,self.sid),
                        raw[:-1], raw+'{"type":"compacted","payload":{}}\n',
                        raw.split("\n",1)[1],raw+'{"type":"event_msg","payload":{"type":"task_complete"}}\n',
                        raw.replace('"developer"', '"user"')):
            self.path.write_text(content)
            self.assertIn("## 判断原则",self.submit("next",turn_id=turn,**self.meta))
            self.cache.unlink()
        self.path.write_text(raw)
        self.cache.write_text("unknown")
        self.assertIn("## 判断原则",self.submit("next",turn_id=turn,**self.meta))
        self.assertEqual("unknown",self.cache.read_text())

    def test_desktop_multi_block_matches_only_full_native_entry(self):
        row = json.loads(self.native())
        blocks = row["payload"]["content"]
        env = dict(type="input_text", text="<environment_context>\n<cwd>/sample</cwd>\n</environment_context>")
        blocks.append(env)
        self.path.write_text(json.dumps(row, ensure_ascii=False)+"\n")
        self.assertEqual("", self.submit("ask", **self.meta))
        self.assertEqual("", self.submit("", "SessionStart", source="resume", **self.meta))
        for invalid in (blocks[::-1], blocks*2, blocks[:1]+[None], [*blocks[:1], blocks[0]],
                        [*blocks[:1], dict(env, type="input_image")], [*blocks[:1], dict(env, text="plain")],
                        [*blocks[:1], dict(env, text="<environment_context>")],
                        [dict(blocks[0], text=blocks[0]["text"].replace("## 判断原则","stale")), env]):
            row["payload"]["content"] = invalid
            self.path.write_text(json.dumps(row, ensure_ascii=False)+"\n")
            self.assertIn("## 判断原则", self.submit("", "SessionStart", source="resume", **self.meta))

    def test_large_first_turn_keeps_bounded_native_check_and_reset(self):
        row = json.loads(self.native())
        row["payload"]["content"].append(dict(type="input_text",text="<environment_context></environment_context>"))
        prefix = json.dumps(row,ensure_ascii=False)+"\n"
        def image(size):
            block = dict(type="input_image",image_url="x"*size)
            item = dict(type="message", role="user", content=[block])
            return json.dumps(dict(type="response_item",payload=item))+"\n"
        wide = prefix+image(384*1024)
        self.path.write_text(wide)
        self.assertEqual("",self.submit("ask",**self.meta))
        self.assertNotIn("input_image",self.cache.read_text())
        self.assertNotIn("## 判断原则",self.cache.read_text())
        for raw in (wide+'{"type":"compacted","payload":{}}\n',
                    prefix+image(codex_router.FIRST_WINDOW),wide[:-1]):
            self.cache.unlink()
            self.path.write_text(raw)
            self.assertIn("## 判断原则",self.submit("ask",**self.meta))

    def test_only_report_aggregate_usage_for_matching_first_turn(self):
        def line(kind, **data):
            return json.dumps(dict(type=kind, payload=data))+"\n"
        meta = line("session_meta", originator="Codex Desktop")
        usage = line("token_usage_record", usage={"input_tokens":9000})
        note = line("response_item", type="message", role="developer", content=[
            dict(text="用户全局偏好 codex-profile-v4 "+codex_router.verified_entry(self.home)[1]),
            dict(text="<skills_instructions>\n- rs-a\n- other\n</skills_instructions>"),
            dict(text="<tools>abc</tools>")])
        raw = meta+self.native()+note+usage
        self.path.write_text(raw+usage)
        report = context_audit.report(self.home,10)
        self.assertEqual((report["samples"],report["duplicates"]), (1,1))
        self.assertEqual(report["median"]["input_tokens"],9000)
        self.assertEqual(report["median"]["tools_bytes"],3)
        self.assertEqual(report["median"]["rules_bytes"],6)
        self.assertNotIn("用户全局偏好",str(report))
        self.assertEqual(self.path.read_text(),raw+usage)
        for invalid in (raw.replace("## 判断原则","stale"), raw[:-4], raw.replace("Codex Desktop","cli"),
                        meta+self.native()+line("event_msg",type="task_complete")+usage):
            self.path.write_text(invalid)
            self.assertEqual(context_audit.report(self.home,10), {"samples":0})

    def test_client_load_then_submit_keeps_one_copy(self):
        self.path.write_text(self.native()+json.dumps(dict(type="turn_context"))+"\n")
        self.assertEqual(self.submit("next",**self.meta),"")
        self.env["CODEX_SESSION_ID"]=self.sid
        report=self.call("status")
        self.assertIn("当前会话已核对原生入口",report)
        self.assertNotIn("当前会话有本版正文发送记录",report)
        self.assertNotIn(self.sid,self.cache.read_text())
        self.path.unlink()
        self.assertEqual(self.submit("next",**self.meta),"")
        self.base.write_bytes(self.base.read_bytes()+b"\nchanged")
        self.call("deploy")
        self.assertIn("## 判断原则",self.submit("upgrade",**self.meta))
        self.assertEqual(self.submit("again",**self.meta),"")

    def test_native_resume_and_reset(self):
        self.path.write_text(self.native())
        self.assertEqual("",self.submit("","SessionStart",source="resume",**self.meta))
        for src in ("compact","fork"):
            self.assertIn("## 判断原则",self.submit("","SessionStart",source=src,**self.meta))
            self.assertEqual("",self.submit("next",**self.meta))

    def test_incomplete_foreign_or_stale_record_cannot_hide_rules(self):
        old=self.native(self.body.replace("## 判断原则","stale"))
        for raw in (old,self.native(role="assistant"),self.native()+old,
                    self.native()+'{"type":"compacted","payload":{}}\n',
                    self.native()+'{"type":"response_item"',
                    self.native()+json.dumps(dict(type="event_msg",payload={"type":"thread_rolled_back"}))+"\n",
                    self.native()+"x"*300000):
            self.path.write_text(raw)
            self.assertIn("## 判断原则",self.submit("continue",**self.meta))
            self.cache.unlink()
        self.path.write_text(self.native())
        self.assertIn("## 判断原则",self.submit("x",session_id="another",transcript_path=str(self.path)))
        outside=self.home/self.path.name
        self.path.rename(outside)
        self.path.symlink_to(outside)
        self.assertIn("## 判断原则",self.submit("x",**self.meta))
        self.assertEqual(outside.read_text(),self.native())

    def test_realistic_envelope_and_fast_path_do_not_expose_private_content(self):
        row = self.native().replace("instructions\\n\\n", "instructions for project\\n\\n")
        row = row.replace("<INSTRUCTIONS>\\n", "<INSTRUCTIONS>\\nprivate header\\n\\n")
        self.path.write_text(row)
        self.assertEqual("", self.submit("private message", **self.meta))
        stamp = codex_router.verified_version(self.home)
        with patch("codex_router.recent_records", side_effect=AssertionError("redundant read")), \
                patch("codex_router.emit") as output:
            codex_router.refresh(self.home, self.sid, stamp, transcript=str(self.path))
            output.assert_not_called()
        for value in ("private", self.sid, str(self.path), "## 判断原则"):
            self.assertNotIn(value, self.cache.read_text())

    def test_compaction_invalidates_native_observation_on_resume(self):
        self.path.write_text(self.native())
        self.assertEqual("", self.submit("first", **self.meta))
        self.path.write_text(self.native()+'{"type":"compacted","payload":{}}\n')
        self.assertIn("## 判断原则", self.submit("", "SessionStart", source="resume", **self.meta))
        self.assertEqual("", self.submit("again", **self.meta))

    def change_entry(self, *pairs):
        previous = self.dest.read_bytes()
        backup = Path(tempfile.mkdtemp(prefix="ruleprofile-backup-",dir=self.home))/self.dest.name
        backup.write_bytes(previous)
        header, _, body = previous.partition(b"\n")
        changed = body
        for before, after in pairs:
            self.assertIn(before.encode(), changed)
            changed = changed.replace(before.encode(),after.encode())
        header = header.replace(lifecycle.digest(body).encode(), lifecycle.digest(changed).encode())
        self.dest.write_bytes(header+b"\n"+changed)
        return backup

    def test_update_precedes_native_message_and_never_resends_unchanged_sections(self):
        self.assertIn("## 代码规范",self.submit("first",**self.meta))
        self.path.write_text(self.native())
        self.change_entry(("反向验证","反向验证并核实证据"))
        result = self.submit("continue",**self.meta)
        self.assertIn("反向验证并核实证据",result)
        self.assertNotIn("## 代码规范",result)
        self.assertLess(len(result),len(self.body)//2)
        with patch.dict(os.environ, CODEX_SESSION_ID=self.sid):
            stamp = codex_router.verified_version(self.home)
            notice = compiler.current_notice(codex_router.read_versions(self.cache),stamp)
            self.assertIn("当前会话有本版章节补发记录",notice)
        self.assertIn("入口与当前规则有差异",self.call("status",False))
        self.path.write_text(self.native(self.dest.read_text().strip()))
        self.assertEqual("",self.submit("next",**self.meta))
        self.assertEqual("",self.submit("","SessionStart",source="resume",**self.meta))
        self.assertIn("## 代码规范",self.submit("","SessionStart",source="compact",**self.meta))
        self.assertIn("## 代码规范",self.submit("fresh",session_id="new"))

    def test_native_record_can_supply_verified_baseline(self):
        self.path.write_text(self.native())
        self.assertEqual("",self.submit("first",**self.meta))
        self.change_entry(("反向验证","反向验证并核实证据"))
        change = self.submit("next",**self.meta)
        self.assertIn("反向验证并核实证据",change)
        self.assertNotIn("## 代码规范",change)
        self.assertNotIn("核实证据",self.cache.read_text())
        self.change_entry(("核实证据","对照证据"))
        self.assertIn("## 代码规范",self.submit("second change",**self.meta))

    def test_unreliable_baseline_or_wider_changes_keep_full_delivery(self):
        self.submit("first",**self.meta)
        self.path.write_text(self.native())
        backup = self.change_entry(("反向验证","反向验证并核实证据"))
        backup.write_bytes(backup.read_bytes()+b"untrusted")
        result=self.submit("next",**self.meta)
        self.assertIn("## 代码规范",result)
        self.assertNotIn("untrusted",result)
        self.change_entry(("核实证据","对照证据"),("优先组合","优先用组合"))
        self.assertIn("## 代码规范",self.submit("wider",**self.meta))
        self.change_entry(("对照证据","核实事实"))
        self.path.write_text(self.native()+'{"type":"compacted","payload":{}}\n')
        self.assertIn("## 代码规范",self.submit("compacted",**self.meta))

    def test_first_submit_after_resume_or_rollback_keeps_the_full_fallback(self):
        self.submit("first",**self.meta)
        self.change_entry(("反向验证","反向验证并核实证据"))
        self.assertIn("## 代码规范",self.submit("","SessionStart",source="resume",**self.meta))
        self.change_entry(("核实证据","对照证据"))
        self.path.write_text('{"type":"event_msg","payload":{"type":"thread_rolled_back"}}\n')
        self.assertIn("## 代码规范",self.submit("rollback",**self.meta))

    def test_tool_output_cannot_mask_an_entry_or_pose_as_one(self):
        self.assertIn("## 代码规范",self.submit("first",**self.meta))
        self.change_entry(("反向验证","反向验证并核实证据"))
        tools = json.dumps(dict(type="response_item",payload=dict(
            type="custom_tool_call_output",output=self.dest.read_text())))+"\n"
        turn = json.dumps(dict(type="turn_context",payload={}))+"\n"
        self.path.write_text(tools+turn)
        delta=self.submit("next",**self.meta)
        self.assertIn("反向验证并核实证据",delta)
        self.assertNotIn("## 代码规范",delta)
        self.path.write_text(self.native(self.dest.read_text().strip())+tools+turn)
        self.assertEqual("",self.submit("","SessionStart",source="resume",**self.meta))

    def test_invalid_cache_uses_native_evidence_without_overwriting(self):
        self.cache.write_bytes(b"unrelated")
        self.path.write_text(self.native())
        self.assertEqual("",self.submit("continue",**self.meta))
        self.path.unlink()
        self.assertIn("## 判断原则",self.submit("continue",**self.meta))
        self.assertEqual(b"unrelated",self.cache.read_bytes())


class SessionRefresh(ProfileFixture):
    def test_existing_session_receives_actual_updated_rules_without_user_text(self):
        self.base.write_bytes(b"private-before\n"+self.base.read_bytes()+b"\nprivate-after")
        self.call("deploy")
        key = "existing"
        first = self.submit("irrelevant",session_id=key)
        self.assertIn("## 判断原则", first)
        self.assertNotIn("private-before",first)
        self.assertNotIn("private-after",first)
        self.assertEqual(self.submit("same",session_id=key),"")
        self.assertLessEqual(len(first.encode()),codex_router.MAX_CONTEXT)
        template = self.home/"edited"
        template.mkdir()
        for name in ("core.md","rules-baseline.json","reviewed.sha256"):
            shutil.copyfile(compiler.HERE/name,template/name)
        (template/"core.md").write_text("新验收要求保持前后状态一致。")
        with patch.multiple(compiler,HOME=self.home,HERE=template,BASE=self.base,OUT=self.dest):
            compiler.run("enable")
        changed=self.submit("private-question",session_id=key)
        self.assertIn("新验收要求",changed)
        self.assertNotIn("private-",changed)
        self.assertNotIn("新验收要求",first)
        self.assertEqual(self.submit("same",session_id=key),"")
        self.assertEqual(self.submit("anything",session_id="parallel"),changed)

    def test_resume_and_compaction_restore_the_current_context(self):
        self.call("deploy")
        registered=json.loads(self.hooks.read_bytes())["hooks"]["SessionStart"][0]
        first=self.submit("payload",session_id="same")
        for source in ("resume","compact","fork"):
            self.assertRegex(source,registered["matcher"])
            self.assertEqual(first,self.submit("", "SessionStart", source=source, session_id="same"))
            self.assertEqual("",self.submit("next",session_id="same"))
        self.assertEqual("",self.submit("", "SessionStart", source="irrelevant", session_id="same"))

    def test_oversize_and_failed_output_do_not_consume_the_version(self):
        self.call("deploy")
        stamp = codex_router.verified_version(self.home)
        with patch("codex_router.MAX_CONTEXT",100), patch("codex_router.emit") as output:
            codex_router.refresh(self.home,"s",stamp)
            self.assertIn("超出预算",output.call_args.args[0])
            self.assertNotIn("## 判断原则",output.call_args.args[0])
        with patch("codex_router.emit", side_effect=BrokenPipeError):
            with self.assertRaises(BrokenPipeError):
                codex_router.refresh(self.home,"s",stamp)
        self.assertFalse((self.home/codex_router.STATE).exists())
        self.assertIn("## 判断原则",self.submit("again",session_id="s"))

    def test_changed_entry_during_delivery_cannot_mark_the_old_version_sent(self):
        self.call("deploy")
        stamp = codex_router.verified_version(self.home)
        self.base.write_bytes(self.base.read_bytes()+b"\nnew-private")
        self.call("deploy")
        with patch("codex_router.emit") as output:
            codex_router.refresh(self.home,"s",stamp)
            output.assert_not_called()
        self.assertFalse((self.home/codex_router.STATE).exists())
        self.assertIn("## 判断原则",self.submit("again",session_id="s"))

    def test_read_only_cache_does_not_suppress_delivery(self):
        self.call("deploy")
        stamp=codex_router.verified_version(self.home)
        with patch("codex_router.tempfile.NamedTemporaryFile",side_effect=PermissionError), \
                patch("codex_router.emit") as output:
            codex_router.refresh(self.home,"test",stamp)
        output.assert_called_once()
        self.assertIn("## 判断原则",output.call_args.args[0])
        self.assertFalse((self.home/codex_router.STATE).exists())

    def test_legacy_notice_is_not_a_delivery_receipt(self):
        self.call("deploy")
        import hashlib
        legacy=self.home/".rulehub-session-versions.json"
        key=hashlib.sha256(b"same").hexdigest()[:32]
        original=json.dumps({"rulehub-v1":{key:codex_router.verified_version(self.home)}})
        legacy.write_text(original)
        legacy.chmod(0o600)
        self.assertIn("## 判断原则",self.submit("continue",session_id="same"))
        self.assertEqual(original,legacy.read_text())

    def test_sessionless_delivery_uses_no_shared_key(self):
        self.call("deploy")
        for prompt in ("继续","换个目标"):
            self.assertIn("## 判断原则",self.submit(prompt))
        self.assertFalse((self.home/codex_router.STATE).exists())


    def test_receipt_is_scoped_to_the_current_session_and_version(self):
        self.call("deploy")
        session = "private-session-fixture"
        self.env.pop("CODEX_THREAD_ID", None)
        self.env["CODEX_SESSION_ID"] = session
        self.submit("start", session_id="someone-else")
        self.assertIn("当前会话未见本版正文发送记录", self.call("status"))
        self.submit("start", session_id=session)
        report = self.call("status")
        self.assertIn("当前会话有本版正文发送记录", report)
        self.assertNotIn(session, report)
        self.base.write_bytes(self.base.read_bytes()+b"\nnew-version")
        self.call("deploy")
        self.assertIn("当前会话未见本版正文发送记录", self.call("status"))
        self.env.pop("CODEX_SESSION_ID")
        self.assertIn("缺少会话标识", self.call("status"))

    def test_context_per_session_per_version_and_rollback(self):
        self.call("deploy")
        first = self.dest.read_bytes()
        original = self.base.read_bytes()
        hook = self.hooks.read_bytes()
        key = "local-qa-session-12345"
        probe_prompt = "private-prompt-probe"
        msg = self.submit(probe_prompt, session_id=key, transcript_path=str(self.base))
        self.assertIn(codex_router.verified_version(self.home), msg)
        self.assertIn("AGENTS.override.md", msg)
        cache = self.home/codex_router.STATE
        info = cache.stat()
        self.assertEqual(info.st_mode & 0o777, 0o600)
        self.assertNotIn(key, msg+cache.read_text())
        self.assertNotIn(probe_prompt, msg+cache.read_text())
        self.assertNotIn(str(self.home), msg+cache.read_text())
        self.assertIn("## 代码规范", msg)
        self.assertNotIn("代码规范",cache.read_text())
        self.assertEqual(self.submit("别改了", session_id=key), "")
        self.assertEqual(self.submit("换语境", session_id=key, cwd="/another"), "")
        self.assertEqual(cache.stat().st_ino, info.st_ino)
        self.assertEqual(self.submit("", session_id="other"), msg)
        self.assertIn("缓存会话数 2", self.call("status"))
        self.base.write_bytes(original+b"\nUSER_CHANGE_QA")
        self.assertIn("已更新", self.submit("继续", session_id=key))
        self.call("deploy")
        later = self.submit("继续", session_id=key)
        self.assertIn(codex_router.verified_version(self.home), later)
        self.assertNotEqual(later, msg)
        self.assertNotIn("USER_CHANGE_QA", later)
        self.assertEqual(self.submit("继续", session_id=key), "")
        self.assertEqual(self.submit("继续", session_id="other"), later)
        self.base.write_bytes(original)
        self.call("deploy")
        self.assertEqual(self.dest.read_bytes(), first)
        self.assertEqual(self.hooks.read_bytes(), hook)
        self.assertEqual(self.submit("返回", session_id=key), msg)

    def test_parallel_submits_do_not_duplicate_or_lose_a_session(self):
        self.call("deploy")
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda key:self.submit("ok", session_id=key), ["s"]*8+["a","b","c","d"]))
        self.assertEqual(sum(bool(item) for item in results[:8]), 1)
        self.assertTrue(all(results[8:]))
        self.assertEqual(len(codex_router.read_versions(self.home/codex_router.STATE)), 5)
        for key in ("a","b","c","d","s"):
            self.assertEqual(self.submit("ok", session_id=key), "")

    def test_bad_session_or_unrelated_event_is_inert(self):
        self.call("deploy")
        for key in ("", "   ", [], 4, "z"*257):
            self.assertEqual(self.submit("anything", session_id=key), "")
        self.assertEqual(self.submit("anything", "Stop", session_id="s"), "")
        self.assertFalse((self.home/codex_router.STATE).exists())
        self.dest.write_bytes(self.dest.read_bytes()+b"\nMANUAL")
        msg = self.submit("anything", session_id="s")
        self.assertIn("手动更改", msg)
        self.assertNotIn("MANUAL", msg)
        self.assertFalse((self.home/codex_router.STATE).exists())

    def test_unknown_or_linked_cache_stays_untouched(self):
        self.call("deploy")
        cache = self.home/codex_router.STATE
        original = self.base.read_bytes()
        cache.symlink_to(self.base)
        self.assertIn("## 判断原则",self.submit("s", session_id="s"))
        self.assertTrue(cache.is_symlink())
        self.assertEqual(self.base.read_bytes(), original)
        cache.unlink()
        for body in (b"foreign", b'{"other":"content"}', b'x'*40000, b'{"rulehub-v1":{"a":"b"}}'):
            cache.write_bytes(body)
            cache.chmod(0o600)
            self.assertIn("## 判断原则",self.submit("s", session_id="s"))
            self.assertEqual(cache.read_bytes(), body)
        self.assertIn("版本记录不可用", self.call("status"))

    def test_version_cache_bounded_and_failed_write_cleans_temp(self):
        self.call("deploy")
        before = set(self.home.iterdir())
        stamp = codex_router.verified_version(self.home)
        with patch("codex_router.json.dump", side_effect=OSError("full")):
            with patch("codex_router.emit") as output:
                codex_router.refresh(self.home, "abc", stamp)
                output.assert_called_once()
        self.assertFalse((self.home/codex_router.STATE).exists())
        self.assertEqual(set(self.home.iterdir()), before)
        with patch("codex_router.LIMIT", 2), patch("codex_router.emit") as notify:
            for session in ("a","a","b","c","b","a"):
                codex_router.refresh(self.home, session, stamp)
            self.assertEqual(notify.call_count, 4)
        self.assertEqual(len(codex_router.read_versions(self.home/codex_router.STATE)), 2)

    def test_change_while_publishing_cache_preserves_new_file(self):
        self.call("deploy")
        stamp = codex_router.verified_version(self.home)
        cache = self.home/codex_router.STATE
        original = json.dump
        def change(*args, **kwargs):
            original(*args, **kwargs)
            cache.write_text("occupied")
        with patch("codex_router.json.dump", side_effect=change), patch("codex_router.emit") as output:
            codex_router.refresh(self.home, "abc", stamp)
            output.assert_called_once()
        self.assertEqual(cache.read_text(), "occupied")


class Installation(ProfileFixture):
    def test_dependency_release_refreshes_only_affected_profiles(self):
        from rulehub import audit
        import hashlib
        with patch.object(compiler, "HOME", self.home):
            base = self.base.read_bytes()
            initial = compiler.build(base)
            folder = self.home/"skills/frontend-design"
            manifest = audit.SKILL_FILES["frontend-design"]
            relative = "references/visual.md"
            update = b"revised"
            revised = {relative: hashlib.sha256(update).hexdigest()}
            with patch.dict(manifest, revised):
                self.assertEqual(compiler.build(base), initial)
            shutil.copytree(compiler.HERE.parent/"skills/frontend-design", folder)
            installed = compiler.build(base)
            self.assertNotEqual(installed, initial)
            (folder/relative).write_bytes(update)
            with self.assertRaisesRegex(ValueError, "visual.md"):
                compiler.build(base)
            with patch.dict(manifest, revised):
                upgraded = compiler.build(base)
                self.assertNotEqual(installed, upgraded)
                self.assertEqual(upgraded, compiler.build(base))
                self.dest.write_bytes(installed)
                v1 = codex_router.verified_version(self.home)
                self.dest.write_bytes(upgraded)
                v2 = codex_router.verified_version(self.home)
                with patch("codex_router.emit") as emit:
                    for v in (v1, v1, v2, v2):
                        self.dest.write_bytes(installed if v == v1 else upgraded)
                        codex_router.refresh(self.home, "one-session", v)
                    self.assertEqual(emit.call_count, 2)

    def test_review_stale_candidate_cannot_approve_changed_skill(self):
        # 在副本中运行，避免验收修改发行目录。
        copy = self.home / "compiler"
        copy.mkdir()
        shutil.copytree(compiler.HERE.parent/"rulehub", self.home/"rulehub")
        for name in ("profile.py", "lifecycle.py", "health.py", "core.md",
                     "rules-baseline.json", "reviewed.sha256"):
            shutil.copyfile(compiler.HERE/name, copy/name)
        def review(*args):
            return subprocess.run(["/usr/bin/python3", "-B", str(copy/"profile.py"), "review", *args],
                                  env=self.env, capture_output=True, text=True, timeout=8)
        token = review().stdout.strip().split()[-1]
        baseline = copy/"rules-baseline.json"
        old = baseline.read_bytes()
        skill = self.home/"skills/rs-rule-maintenance/SKILL.md"
        skill.write_text(skill.read_text()+"\n验证条款\n")
        self.assertNotEqual(review("--accept", token).returncode, 0)
        self.assertEqual(baseline.read_bytes(), old)
        self.assertEqual(review("--accept", review().stdout.strip().split()[-1]).returncode, 0)
        self.assertNotEqual(baseline.read_bytes(), old)
        self.assertFalse(self.dest.exists())

    def test_check_rebuilds_even_if_both_header_digests_match(self):
        self.call("deploy")
        self.call("check")
        header, body = self.dest.read_bytes().split(b"\n", 1)
        altered = body + b"old template"
        self.dest.write_bytes(header.replace(lifecycle.digest(body).encode(), lifecycle.digest(altered).encode())
                              + b"\n" + altered)
        self.call("check", ok=False)

    def test_in_place_update_keeps_existing_history(self):
        config = self.home/"update.json"
        config.write_text('{"backup_on_update": false}')
        self.env["RULEHUB_CONFIG"] = str(config)
        self.call("deploy")
        original = self.dest.read_bytes()
        self.base.write_text("local\n" + self.base.read_text())
        self.call("deploy")
        self.assertNotEqual(self.dest.read_bytes(), original)
        self.assertFalse(list(self.home.glob("ruleprofile-backup-*")))
        self.call("check")

    def test_full_code_policy_is_retained(self):
        self.call("deploy")
        policy = self.base.read_text().split("## 代码规范\n", 1)[1].split("\n## ", 1)[0].strip()
        detail = (self.home/"skills/rs-quality-gate-advisor/SKILL.md").read_text()
        self.assertNotIn("60 行", policy)
        self.assertNotIn("代码改动查 quality-gate-advisor", policy)
        self.assertIn("共用实现和默认值", policy)
        self.assertEqual(self.dest.read_text().count(policy), 1)
        for clause in ("60 行是复核提示", "严格验收不加 --review-length",
                       "形参或调用实参分行写按 1 行算", "禁止把只用一次的一两行"):
            self.assertIn(clause, detail)
            self.assertNotIn(clause, self.dest.read_text())

    def test_round_trip(self):
        self.call("deploy")
        stamp=self.dest.stat().st_ino
        self.call("deploy")
        self.assertEqual(self.dest.stat().st_ino,stamp)
        self.assertIn("内容一致",self.call("status"))
        for turn in ("你好", "继续改规则体系", "修改 Java 接口", "建模", "x"*9000):
            self.assertIn("## 判断原则",self.submit(turn))
        self.assertEqual(self.submit("修改 Java 接口","Stop"),"")
        self.assertEqual(len(list(self.home.glob("local-codex-router-*.py"))),1)
        self.call("restore")
        self.call("restore")
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.hooks.exists())
        self.assertEqual(list(self.home.glob("local-codex-router-*.py")),[])
        self.assertEqual(self.base.read_bytes(),compiler.BASE.read_bytes())

    def test_upgrade_known_driver_and_recover_original(self):
        # An inert fixture with a synthetic release digest, confined to this test.
        script = b"# prior release fixture\n"
        body = b"previous entry\n"
        original = f"<!-- codex-profile-v3 {lifecycle.digest(body)} {lifecycle.digest(self.base.read_bytes())} -->\n".encode()+body
        self.dest.write_bytes(original)
        with patch.object(compiler, "backups_enabled", return_value=True), \
                patch.dict(lifecycle.RELEASES, {lifecycle.digest(script): "v3"}), patch.multiple(
                compiler, HOME=self.home, BASE=self.base, OUT=self.dest):
            previous = lifecycle.router_files(self.home, script)
            for path,data in previous.items():
                path.write_bytes(data)
            with self.assertRaises(ValueError):
                compiler.run("enable")
            compiler.run("deploy")
        self.assertIn("routing v4",self.hooks.read_text())
        self.assertTrue(self.dest.read_bytes().startswith(b"<!-- codex-profile-v4 "))
        self.assertIn("## 判断原则",self.submit("Java 添加唯一索引"))
        self.assertEqual(len(list(self.home.glob("local-codex-router-*.py"))),1)
        backup, = self.home.glob("ruleprofile-backup-*")
        for path,data in {**previous,self.dest:original}.items():
            self.assertEqual((backup/path.name).read_bytes(),data)
        self.assertIn("未知操作", self.call("rollback",False))
        self.call("deploy")
        self.call("restore")
        self.assertFalse(self.hooks.exists())
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.base.read_bytes(),compiler.BASE.read_bytes())

    def test_new_install_and_custom_text_outside_managed_block(self):
        text = self.base.read_text()
        block = text[text.index(compiler.START):text.index(compiler.END)+len(compiler.END)]
        for prefix,suffix in [("", "\n"), ("LOCAL_PREFIX\n", "\nLOCAL_SUFFIX\n")]:
            with self.subTest(prefix=prefix):
                original = (prefix + block + suffix).encode()
                self.base.write_bytes(original)
                self.call("deploy")
                body = self.dest.read_text().split("\n", 1)[1]
                self.assertIn("## 工作约定",body)
                self.assertIn("产品需求说明书",body)
                self.assertIn("非工作项目已获默认授权",body)
                self.assertIn("不自动推送",body)
                self.assertIn("# 保密与安全",body)
                self.assertTrue(body.startswith(prefix))
                self.assertTrue(body.endswith(suffix))
                self.call("restore")
                self.assertEqual(self.base.read_bytes(),original)

    def test_preserve_personal_preference_without_repeating_identical_core_text(self):
        source = self.base.read_text()
        block = source[source.index(compiler.START):source.index(compiler.END) + len(compiler.END)]
        spec = next(line for line in block.splitlines() if "产品需求说明书" in line)
        for preference, count in ((spec, 1), ("- 个人备注里也有产品需求说明书", 2)):
            with self.subTest(preference=preference):
                base = (preference + "\n" + block).encode()
                entry = compiler.build(base)
                body = entry.decode().split("\n", 1)[1]
                self.assertTrue(body.startswith(preference + "\n"))
                self.assertEqual(body.count("产品需求说明书"), count)

    def test_mismatched_skill_preserves_installation_and_can_restore(self):
        self.call("deploy")
        original = {**lifecycle.active_router(self.home),self.dest:self.dest.read_bytes()}
        path = self.home/"skills"/"rs-java-12-pipeline"/"SKILL.md"
        path.write_bytes(path.read_bytes()+b"\nforeign revision\n")
        for action in ("status", "enable", "deploy"):
            self.assertIn("rs-java-12-pipeline",self.call(action,False))
            for target,data in original.items():
                self.assertEqual(target.read_bytes(),data)
        self.call("restore")
        self.assertFalse(self.dest.exists())
        self.assertTrue(path.read_bytes().endswith(b"foreign revision\n"))

    def test_missing_entry(self):
        self.call("deploy")
        self.dest.unlink()
        self.assertIn("入口缺失",self.submit("你好"))
        self.call("restore")
        self.assertFalse(self.hooks.exists())
        self.assertFalse(any(self.home.glob("local-codex-router-*.py")))

    def test_modified_driver(self):
        self.call("deploy")
        driver=next(self.home.glob("local-codex-router-*.py"))
        driver.write_text("# manual")
        for action in ("status","deploy","restore"):
            self.call(action,False)
        self.assertEqual(driver.read_text(),"# manual")
        self.assertTrue(self.dest.is_file())

    def test_drift(self):
        self.call("deploy")
        self.base.write_bytes(self.base.read_bytes()+b"\nnew user preference")
        self.assertIn("已更新",self.submit("你好"))
        self.call("status",False)
        self.call("deploy")
        for turn in ("你好", "继续改规则体系", "修改 Java 接口", "建模", "x"*9000):
            reply=self.submit(turn)
            self.assertIn("## 判断原则",reply)
            self.assertNotIn("new user preference",reply)
        self.assertIn("new user preference",self.dest.read_text())

    def test_unknown_hook_is_not_merged(self):
        self.hooks.write_text('{"hooks":{}}')
        self.call("deploy",False)
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.hooks.read_text(),'{"hooks":{}}')
        self.call("enable")
        self.call("restore")
        self.assertEqual(self.hooks.read_text(),'{"hooks":{}}')

    def test_edited_hook_is_preserved(self):
        self.call("deploy")
        self.hooks.write_text('{"hooks":{}}')
        self.call("restore",False)
        self.assertTrue(self.dest.is_file())
        self.assertEqual(self.hooks.read_text(),'{"hooks":{}}')

    def test_failure_in_middle(self):
        files=[self.home/n for n in ["one","two","three"]]
        old={files[0]:b"previous",files[1]:None,files[2]:None}
        new={p:b"new" for p in files}
        files[0].write_bytes(old[files[0]])
        link=os.link
        def fail_last(src,dest):
            if dest==files[2]:raise OSError("injected failure")
            return link(src,dest)
        with patch("lifecycle.os.link",side_effect=fail_last):
            with self.assertRaises(OSError):
                lifecycle.apply(self.home,old,new)
        self.assertEqual({p:lifecycle.read(p) for p in files},old)

    def test_concurrent_writer(self):
        before={self.dest:None}
        self.dest.write_bytes(b"other")
        with self.assertRaises(ValueError):
            lifecycle.apply(self.home,before,{self.dest:b"new"})
        self.assertEqual(self.dest.read_bytes(),b"other")
