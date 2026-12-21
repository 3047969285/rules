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
import profile as compiler

CASES = [
    ('改一下 "Foo.java"', "Java 变更"), ("暂停 Java 开发", ""), ("取消 Java 接口重构", ""),
    ("别把 Java 模块改成新实现", "Java 分析"), ("取消订单后修改 Java 接口", "标准流程"),
    ("谁让你修改 Java 接口了", ""), ("我没让你重构 Java 服务", ""),
    ("取消这次 Java 接口修改", ""), ("停止重构 Java 模块", ""),
    ("我让你重构 Java 服务了吗", ""), ('解释示例 "重构 Java 登录模块"', ""),
    ("修改 Java 取消订单接口", "标准流程"), ("新增 Java 暂停任务接口", "标准流程"),
    ("我没让你改数据库，只修复 Java 登录按钮", "Java 变更"),
    ("游戏角色按原稿重绘高清版", "rs-game-design"), ("为二段跳补个特效", "rs-game-design"),
    ("别再做游戏了", ""), ("小说女主角换一件衣服", ""),
    ("继续做游戏，手感不好", "rs-game-design"), ("游戏画面太丑", "rs-game-design"),
    ("帮我写一段游戏提示词", "rs-game-design"), ("只修游戏打包崩溃", ""),
    ("解释示例 “继续做游戏”", ""), ("只讨论别人的游戏画面", ""),
    ("帮我加一条规则", "rs-rule-maintenance"), ("新增个人规则，先不改", "遵守原请求"),
    ("可以改 Java 接口了，别提交", "Java 变更"),
    ("可以改 Java 接口吗？", "Java 分析"),
    ("不可以改 Java 接口", "Java 分析"),
    ("修改订单计费逻辑，规则保持不变", ""), ("新增规则分册", "rs-rule-maintenance"),
    ("你好", ""), ("继续", ""), ("今天有点累", ""), ("我女朋友在用 JavaScript", ""),
    ("JavaScript 新增一个登录接口", ""), ("优化 springboard 的动画", ""),
    ("修复 Android 的布局 XML", ""), ("更新 application.yml 的含义是什么", ""),
    ("Spring Boot 有什么特点", ""), ("Java 的实现原理是什么", ""),
    ("他在项目中完成了吗", ""), ("修一下截图里这个颜色", ""),
    ("解释一下```Java\n// 实现一个接口\n```", ""),
    ("只看 Java 为什么报错，不要改", "Java 分析"),
    ("审查 MyBatis 的更新语句，只读", "Java 分析"),
    ("先不要修改 Java 接口，只给方案", "Java 分析"),
    ("Java 修改为什么失败了", "Java 分析"),
    ("排查 Spring Boot 日志，不要改工程", "Java 分析"),
    ("Review UserMapper.xml without changes", "Java 分析"),
    ("只分析 Foo.java，不执行", "Java 分析"),
    ("修复 Java 登录接口", "标准流程"),
    ("修改 Spring Boot 事务范围", "标准流程"),
    ("给 MyBatis 新增 SQL 查询", "03-mapper-xml"),
    ("修复订单的 OrderMapper.xml 动态查询", "03-mapper-xml"),
    ("Java 修改 application.yml 现有配置", "10-config-boundary"),
    ("Java 优化错误日志的脱敏处理", "06-error-log-security"),
    ("Refactor the Java service", "Java 变更"),
    ("帮我优化整个规则体系", "规则维护"),
    ("帮我分析一下 Java 接口，再修复这个问题", "Java 变更"),
    ("把 Java 接口改好，但别提交 GitHub", "仅在授权范围内修改"),
    ("只改 Java 的日志，接口和 SQL 不动", "Java 变更"),
    ("不要改规则体系，只修复 Java 接口", "Java 变更"),
    ("帮我修改“OrderService.java”里的逻辑", "Java 变更"),
    ("帮我修改订单优惠规则", ""),
    ("给游戏新增一条规则", ""),
    ("只修游戏的崩溃，再调整游戏的手感", "rs-game-design"),
    ("帮我核对来源", "证据核对"),
    ("只读查看 Java 的修改", "Java 分析"),
    ("Java 修改需求" + "x" * 8300 + "不要改", ""),
    ("修复SpringBoot事务", "标准流程"),
    ("更新Maven依赖", "Java 变更"),
    ("修改Foo.java文件", "Java 变更"),
    ("Review Java update without editing files", "Java 分析"),
    ("修复JavaScript API", ""),
    ("检查 Codex 规则", "规则维护"),
    ("新增Java接口？先评审", "Java 分析"),
    ("只评估 Java 重构成本", "Java 分析"),
    ("Java 登录接口要不要改成异步", "Java 分析"),
    ("讲解一下 Spring Boot 的实现", "Java 分析"),
    ("评审 Java 新增接口的计划", "Java 分析"),
    ("帮我分析一下 Java 更新失败的原因", "Java 分析"),
    ("Java 重构给点思路，只给建议", "Java 分析"),
    ("能不能优化 Java 线程池", "Java 分析"),
    ("Java 接口新增字段可行吗", "Java 分析"),
    ("Java 修改方案，不允许编辑", "Java 分析"),
    ("Assess Java update risks", "Java 分析"),
    ("Can we refactor Java DAO?", "Java 分析"),
    ("解释这段需求“修改 Java 登录接口”", ""),
    ("这是上一轮的消息「新增 MyBatis 查询」", ""),
    ("> 修改 Java 接口\n继续看", ""),
    ("代码示例\n~~~java\n// 修改 Java 接口\n~~~", ""),
    ("JavaScript 项目删除接口", ""),
    ("嗯嗯，可以昂", ""),
    ("先不改了，继续", ""),
    ("把 Java 线程池改为可配置", "标准流程"),
    ("修复 Java 死锁", "标准流程"),
    ("优化 Spring Boot 跨服务调用", "标准流程"),
    ("Java 添加唯一索引", "标准流程"),
    ("调整 MyBatis 隔离级别", "标准流程"),
    ("Java 增加乐观锁", "标准流程"),
    ("Migrate Java database schema", "标准流程"),
    ("Replace Java service factory", "Java 变更"),
    ("给 UserMapper.xml 补上空值条件", "03-mapper-xml"),
    ("Java 删除重复日志", "06-error-log-security"),
    ("Java 替换旧配置", "10-config-boundary"),
    ("修复 Java 接口，不要修改数据库，只给方案", "Java 分析"),
    ("先看看 Java 接口的修改", "Java 分析"),
    ("帮我看看 Java 这次修改", "Java 分析"),
    ("Java 新增接口，只出设计", "Java 分析"),
    ("修改 Java 代码的风险有哪些", "Java 分析"),
    ("Java 接口这次修改有问题吗", "Java 分析"),
    ("修复 Java 接口，别提交", "仅在授权范围内修改"),
    ("修复 Java 接口，不要修改文档", "仅在授权范围内修改"),
    ("修改 Java 接口，但别改数据库", "仅在授权范围内修改"),
    ("优化 Java 事务，先分析再实现", "标准流程"),
    ("先看看再修改 Java 事务", "标准流程"),
    ("先分析再实现 Java 接口，但现在不要动代码", "Java 分析"),
    ("Java 只看日志，不要改数据库", "Java 分析"),
    ("Java 接口不要修改文档", ""),
    ("Java 接口，不要修改数据库和代码", "Java 分析"),
    ("Java 修改接口，不要改数据库，先不要写代码", "Java 分析"),
    ("只读检查 Java 接口，别提交", "Java 分析"),
    ("不要改 Java 接口，别提交", "Java 分析"),
    ("Java 新增接口，仅做评估", "Java 分析"),
    ("继续，之前说的都不改", ""),
    ("不要优化 Java 接口", "Java 分析"),
    ("暂时别重构 Java Service", "Java 分析"),
    ("Do not refactor Java API", "Java 分析"),
    ("不要删除 Java 里的旧方法", "Java 分析"),
    ("不要新增 Java 接口，别提交", "Java 分析"),
    ("只帮我看看 Java 接口的修改", "Java 分析"),
    ("Java 先分析再实现？只给方案", "Java 分析"),
    ("你看看我的规则体系", "规则维护"),
    ("你再从架构和细节上全面排查一下我的规则体系", "规则维护"),
    ("把这个做成通用规则，不能光针对游戏", "规则维护"),
    ("这个做法写进规则体系", "规则维护"),
    ("别把这个做成通用规则", ""),
    ("排查一下订单规则体系的异常", ""),
    ("帮我优化业务规则体系", ""),
    ("只读分析这个规则体系", "规则维护"),
    ("帮我修复完善这个规则体系", "规则维护"),
    ("规则体系，帮我瞅瞅", "规则维护"),
    ("看一下 Codex 规则", "规则维护"),
    ("请评估 rule-hub", "规则维护"),
    ("解释这句话“看看我的规则体系”", ""),
    ("你看看这个 Java 接口的修改有没有影响", "Java 分析"),
    ("Java 这个改造有没有风险", "Java 分析"),
    ("修改 Java 接口会不会影响前端", "Java 分析"),
    ("Java 接口新增字段有什么影响", "Java 分析"),
    ("帮我瞅瞅 Java 的修改", "Java 分析"),
    ("看一眼 Foo.java 这次的更新", "Java 分析"),
    ("你先看看 Java 接口，再修改", "标准流程"),
    ("先看一下 Java 接口然后修复，别提交", "仅在授权范围内修改"),
    ("帮我看看 Java 接口再修改", "标准流程"),
    ("你帮我修改 Java 接口，再看看日志", "标准流程"),
    ("修复 Java 接口，不要改 SQL", "仅在授权范围内修改"),
    ("先看看 Java 接口再修改，只给方案", "Java 分析"),
    ("只看 MyBatis 的 SQL 查询，不要修改", "Java 分析"),
    ("修复订单的 OrderMapper.xml 动态查询", "标准流程"),
    ("给 MyBatis 新增 SQL 查询", "标准流程"),
    ("修改MyBatis的SQL查询条件", "标准流程"),
    ("修改 Java 接口、MyBatis SQL、配置和权限，别提交", "标准流程"),
]


class Routing(unittest.TestCase):
    def test_mapper_changes_without_database_intent(self):
        for prompt in ["修改 UserMapper.xml 的注释", "调整 MyBatis 日志格式", "修复 Java 的 ObjectMapper 配置",
                       "修改 MyBatis SQL 日志格式", "修改 UserMapper.xml 的 SQL 注释"]:
            with self.subTest(prompt=prompt):
                hint=codex_router.route(prompt)
                self.assertIn("Java 变更",hint)
                self.assertNotIn("标准流程",hint)

    def test_short_game_continuation_needs_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(codex_router.route("继续",tmp), "")
            (Path(tmp)/"project.godot").touch()
            self.assertIn("rs-game-design", codex_router.route("继续",tmp))
            self.assertEqual(codex_router.route("继续看日志",tmp), "")
            for turn in ("女角色按原图重绘高清版", "男主跟女主搭配", "我的女主角"):
                self.assertIn("rs-game-design", codex_router.route(turn, tmp))
            for turn in ("不要", "只修角色打包失败", "游戏暂时不做了", "男主角为什么离开"):
                self.assertEqual(codex_router.route(turn, tmp), "")

    def test_reference_modeling_preserves_the_users_scope(self):
        for turn in ("按这张图建模", "用照片做个三维道具", "照图做 3D 模型", "给你一张图，帮我做建模",
                     "对照三视图用 Blender 建模", "把这张图片做成可旋转的模型", "参考图和模型差距很大，继续优化",
                     "模型对照原图只改壶嘴", "只分析模型和原图哪里不像，不要修改", "游戏角色照参考图重新建模",
                     "按图还原成 GLB", "只改 Blender 模型的轮廓", "把道具建模，按我发的图来",
                     "别换人，照着我的图建模", "按这个图做一个模型", "对照我给的图片做建模",
                     "这个图，做 建模", "用这张图生成模型", "按图做个3D", "图生3D", "根据图建模",
                     "把图里的角色做成三维", "照图建模，保留骨骼数据", "模型和原图哪里不一样"):
            with self.subTest(turn=turn):
                hint = codex_router.route(turn)
                self.assertIn("game-reference-modeling", hint)
                self.assertIn("rs-game-design", hint)
                self.assertIn("只读", hint)
                self.assertNotIn("默认大改", hint)
        for turn in ("数据建模", "用图片训练分类模型", "按图建模数据库", "看图解释数学建模",
                     "根据图片设计数据模型", "模型换成另一个", "把这张图画成三视图", "按图画个头像",
                     "别按原图建模，写故事", "只修 GLB 导入崩溃", "按图建模只是例子，先别做",
                     "解释示例 “按图建模”", "继续", "用游戏模型做数据分析", "只修三维模型加载报错",
                     "这张图是 GLB 报错信息，怎么修复", "机器学习，基于参考图片建模型",
                     "帮我按流程图做业务建模", "这是 Blender 的报错截图", "根据图片训练模型"):
            with self.subTest(turn=turn):
                self.assertNotIn("game-reference-modeling", codex_router.route(turn))
        self.assertIn("规则维护", codex_router.route("把按图建模的要求写进通用规则"))
        for turn in ("建模", "给我做 建模", "帮我建个模"):
            self.assertIn("若是", codex_router.route(turn))

    def test_asset_creation_needs_no_reference_and_keeps_tool_and_scope(self):
        for turn in ("用 Blender 做一批道具", "用 Blender 做游戏道具", "做一套3D游戏资产", "用 Blender 建模，做一把椅子",
                     "没有参考图，做个三维角色", "帮我做个可编辑的 GLB 模型", "帮我搭一个三维场景，工具你定",
                     "用 CadQuery 生成外壳", "用 ZBrush 雕刻一个胸像", "只评审 Blender 资产，别改"):
            with self.subTest(turn=turn):
                hint = codex_router.route(turn)
                self.assertIn("game-reference-modeling", hint)
                self.assertIn("只读", hint)
                self.assertNotIn("按原图还原", hint)
                self.assertNotIn("默认大改", hint)
        for turn in ("用 Blender 做个插件", "用 Blender 做视频教程", "三维资产管理系统开发", "用 3D 打印机",
                     "优化 GLB 下载", "不要做3D模型", "做个3D柱状图", "怎么安装 FreeCAD", "优化数据建模",
                     "做一款3D游戏", "建模是什么意思", "用 Blender 做视频", "帮我做一个培训资产表", "只修 GLB 导入失败", "Maya 是谁"):
            self.assertNotIn("game-reference-modeling", codex_router.route(turn), turn)
        self.assertIn("规则维护", codex_router.route("把 Blender 资产制作的经验写进我的规则体系"))

    def test_game_writing_and_local_limits(self):
        for turn in ("游戏剧情太平了，重写第一章", "给游戏写一段对白", "这游戏改动太小，整个重做",
                     "只改游戏里的台词，别动人设", "游戏开场看不下去", "改写支线任务的对白"):
            with self.subTest(turn=turn):
                hint = codex_router.route(turn)
                self.assertIn("rs-game-design", hint)
                self.assertIn("只改", hint)
        for turn in ("给小说改对白", "游戏剧情接口只修崩溃", "只检查游戏剧情加载报错",
                     "解释示例 “把游戏剧情大改一下”", "剧情太平了", "改一下，太平了", "撤销游戏改动"):
            self.assertNotIn("rs-game-design", codex_router.route(turn), turn)

    def test_short_creative_requests_use_the_project_not_the_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            child = root/"lib"/"scene"
            child.mkdir(parents=True)
            manifest = root/"pubspec.yaml"
            for doc in ("dependencies:\n  flutter:\n    sdk: flutter\n", "# flame: 1.0\n",
                        "name: flame\n", "dependencies:\n  flame_audio: ^2.0\n", "dev_dependencies:\n  flame: ^1\n"):
                manifest.write_text(doc)
                self.assertEqual(codex_router.route("剧情很平", str(child)), "")
            manifest.write_text("dependencies:\n  flame: ^1.2.3\n")
            for turn in ("剧情很平", "继续", "对白很尬", "推倒重写第一章", "开场没意思", "改一下，太平了"):
                self.assertIn("rs-game-design", codex_router.route(turn, str(child)), turn)
            for turn in ("小说剧情太平了", "解释电影的结局", "只修剧情存档的报错", "别改游戏剧情",
                         "男主角为什么离开", "继续看日志", "继续改付款接口", "统计剧情字数"):
                self.assertNotIn("rs-game-design", codex_router.route(turn, str(child)), turn)
            manifest.unlink()
            (root/"project.godot").touch()
            self.assertIn("rs-game-design", codex_router.route("继续", str(child)))
            (child/".git").mkdir()
            self.assertEqual(codex_router.route("继续", str(child)), "")

    def test_ellipsis_is_contextual_not_a_new_action(self):
        for turn in ("格式也换", "你连日期都改了", "签名也删了啊", "Java 配置也改了", "其余继续"):
            self.assertEqual(codex_router.route(turn), codex_router.CONTEXT_HINT)
        for turn in ("直接把标题也换成黑色", "明确取消这项", "解释“日期也改了”", "不要"):
            self.assertEqual(codex_router.route(turn), "")

    def test_matrix(self):
        for prompt, expected in CASES:
            with self.subTest(prompt=prompt):
                hint=codex_router.route(prompt)
                if expected:
                    self.assertIn(expected,hint)
                else:
                    self.assertEqual(hint,"")
                if expected=="Java 分析":
                    self.assertNotIn("Java 变更",hint)
                self.assertLessEqual(len(hint.encode()),320)

    def test_untrusted_text_is_not_in_output(self):
        sentinel="TEST_ONLY_PRIVATE_13141"
        hint=codex_router.route("修改 Java 接口和日志配置，MyBatis "+sentinel)
        self.assertNotIn(sentinel,hint)
        self.assertIn("06-error-log-security",hint)
        self.assertLessEqual(len(hint.encode()),320)


class Installation(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="profile QA ")
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)
        self.dest=self.home/"AGENTS.override.md"
        self.hooks=self.home/"hooks.json"
        self.base=self.home/"AGENTS.md"
        shutil.copyfile(compiler.BASE,self.base)
        for name in json.loads((compiler.HERE/"rules-baseline.json").read_bytes()):
            source = compiler.HOME/"skills"/name/"SKILL.md"
            dest = self.home/"skills"/name/"SKILL.md"
            dest.parent.mkdir(parents=True)
            shutil.copyfile(source, dest)
        self.env=dict(os.environ,CODEX_HOME=str(self.home))

    def call(self,action,ok=True):
        p=subprocess.run(["/usr/bin/python3","-B",str(compiler.HERE/"profile.py"),action],env=self.env,
                         text=True,capture_output=True,timeout=8)
        self.assertEqual(p.returncode==0,ok,p.stderr)
        return p.stdout+p.stderr

    def submit(self,prompt,event="UserPromptSubmit"):
        hook=json.loads(self.hooks.read_bytes())["hooks"]["UserPromptSubmit"][0]["hooks"][0]
        args=shlex.split(hook["command"])
        self.assertEqual(args[:3],["/usr/bin/python3","-I","-B"])
        p=subprocess.run(args,input=json.dumps(dict(prompt=prompt,hook_event_name=event)),
                         env=self.env,text=True,capture_output=True,timeout=5,check=True)
        if not p.stdout:return ""
        return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_review_stale_candidate_cannot_approve_changed_skill(self):
        # 在副本中运行，避免验收修改发行目录。
        copy = self.home / "compiler"
        copy.mkdir()
        for name in ("profile.py", "lifecycle.py", "health.py", "core.md", "java.md",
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

    def test_full_code_policy_is_retained(self):
        self.call("deploy")
        policy = self.base.read_text().split("## 代码规范\n", 1)[1].split("\n## ", 1)[0].strip()
        for clause in ("最多 60 行", "30～40 行作参考", "60 行以内能写清楚就不要拆",
                       "形参或调用实参分行写按 1 行算", "禁止把只用一次的一两行"):
            self.assertIn(clause, policy)
        self.assertEqual(self.dest.read_text().count(policy), 1)

    def test_round_trip(self):
        self.call("deploy")
        stamp=self.dest.stat().st_ino
        self.call("deploy")
        self.assertEqual(self.dest.stat().st_ino,stamp)
        self.assertIn("内容一致",self.call("status"))
        self.assertEqual(self.submit("你好"),"")
        self.assertEqual(self.submit("修改 Java 接口","Stop"),"")
        self.assertIn("标准流程",self.submit("修改 Java 接口"))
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
        with patch.dict(lifecycle.RELEASES, {lifecycle.digest(script): "v3"}), patch.multiple(
                compiler, HOME=self.home, BASE=self.base, OUT=self.dest):
            previous = lifecycle.router_files(self.home, script)
            for path,data in previous.items():
                path.write_bytes(data)
            with self.assertRaises(ValueError):
                compiler.run("enable")
            compiler.run("deploy")
        self.assertIn("routing v4",self.hooks.read_text())
        self.assertTrue(self.dest.read_bytes().startswith(b"<!-- codex-profile-v4 "))
        self.assertIn("标准流程",self.submit("Java 添加唯一索引"))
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
        self.assertEqual(self.submit("你好"),"")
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
