"""Verify version recognition and offline trust diagnostics without changing the live profile."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import health
import lifecycle

SOURCE = Path(__file__).with_name('codex_router.py').read_bytes()


class Health(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='路由 QA ')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.hooks = self.home/'hooks.json'
        self.config = self.home/'config.toml'
        self.files = lifecycle.router_files(self.home, SOURCE)
        for path,data in self.files.items():
            path.write_bytes(data)
        self.key = str(self.hooks)+health.SUFFIX
        self.saved = 'sha256:'+'a'*64
        self.record = ('[hooks.state."'+health.PLUGIN+'"]\nenabled = false\n'
                       '[hooks.state."'+self.key+'"]\ntrusted_hash = "'+self.saved+'"\n')
        self.config.write_text(self.record)

    def report(self):
        return health.diagnose(self.home,self.files[self.hooks])

    def test_body_drift_without_renaming(self):
        import shutil
        from profile import HOME
        for src in (HOME/'skills').glob('rs-*/SKILL.md'):
            dest = self.home/'skills'/src.parent.name/'SKILL.md'
            dest.parent.mkdir(parents=True)
            shutil.copyfile(src,dest)
        self.assertEqual(health.rule_changes(self.home),[])
        original = self.home/'skills'/'rs-java-12-pipeline'/'SKILL.md'
        original.write_bytes(original.read_bytes()+b"\nchanged")
        self.assertEqual(health.rule_changes(self.home),['正文变更 rs-java-12-pipeline'])
        original.unlink()
        self.assertEqual(health.rule_changes(self.home),['缺失 rs-java-12-pipeline'])

    def test_match_is_not_execution(self):
        with patch('health.fingerprint',return_value=self.saved):
            result = self.report()
        self.assertIn('旧插件提示路由已关闭',result)
        self.assertIn('实际会话调用尚未验证',result)

    def test_physical_codex_home_takes_precedence_over_alias(self):
        alias = self.home / "alias"
        alias.symlink_to(self.home, target_is_directory=True)
        other = str(alias / "hooks.json") + health.SUFFIX
        self.config.write_text(self.record + '[hooks.state."' + other + '"]\nenabled = false\n')
        with patch("health.fingerprint", return_value=self.saved):
            self.assertIn("信任指纹匹配", health.diagnose(alias, self.files[self.hooks]))
        self.config.write_text(self.record.replace(self.key, other))
        with patch("health.fingerprint", return_value=self.saved):
            self.assertIn("未找到", health.diagnose(alias, self.files[self.hooks]))

    def test_stale_hash(self):
        with patch('health.fingerprint',return_value='sha256:'+'b'*64):
            self.assertIn('不匹配',self.report())

    def test_previous_plugin_not_disabled(self):
        self.config.write_text(self.record.replace('enabled = false','enabled = true'))
        with patch('health.fingerprint',return_value=self.saved):
            self.assertIn('重复加载',self.report())

    def test_disabled_overrides_saved_trust(self):
        self.config.write_text(self.record+'enabled = false\n')
        with patch('health.fingerprint') as probe:
            self.assertIn('本机提示路由已关闭',self.report())
            probe.assert_not_called()

    def test_duplicate_or_unrelated_setting(self):
        for text in [self.record*2,self.record.replace(self.key,'another')]:
            self.config.write_text(text)
            self.assertIn('未找到',self.report())

    def test_cli_missing(self):
        with patch('health.fingerprint',side_effect=FileNotFoundError()):
            self.assertIn('无法验证',self.report())

    def test_change_during_check(self):
        def change(_):
            self.config.write_text('')
            return self.saved
        with patch('health.fingerprint',side_effect=change):
            self.assertIn('重试',self.report())

    def test_unknown_but_self_consistent_script(self):
        driver = next(p for p in self.files if p.suffix=='.py')
        content = b'# unrecognized version'
        other = self.home/('local-codex-router-'+lifecycle.digest(content)[:16]+'.py')
        driver.rename(other)
        other.write_bytes(content)
        self.hooks.write_text(self.hooks.read_text().replace(driver.name,other.name))
        with self.assertRaises(ValueError):
            lifecycle.active_router(self.home)
        self.assertEqual(other.read_bytes(),content)

    def test_orphan_or_duplicate(self):
        extra = self.home/'local-codex-router-extra.py'
        extra.write_bytes(b'unknown')
        with self.assertRaises(ValueError):
            lifecycle.active_router(self.home)
        extra.unlink()
        self.hooks.unlink()
        with self.assertRaises(ValueError):
            lifecycle.active_router(self.home)

    def test_real_cli_fingerprint_is_repeatable(self):
        before = self.config.read_bytes()
        first = health.fingerprint(self.files[self.hooks])
        self.assertEqual(first,health.fingerprint(self.files[self.hooks]))
        self.assertEqual(before,self.config.read_bytes())
        self.assertEqual(self.files,lifecycle.active_router(self.home))
