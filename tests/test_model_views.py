"""离线核对取景约束和证据归属，测试数据仅为字节标记，不声称验证过成像。"""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
SCRIPT = HERE/"skills/game-reference-modeling/scripts/view_records.py"
spec = importlib.util.spec_from_file_location("view_records", SCRIPT)
records = importlib.util.module_from_spec(spec)
spec.loader.exec_module(records)


class ViewRecords(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root/"views.json"
        cameras = dict(front=[0, -1, 0], side=[1, 0, 0], back=[0, 1, 0])
        for name in cameras:
            (self.root/(name+".png")).write_bytes(name.encode())
        self.data = dict(sha256="a"*64, camera_directions=cameras, frame=3, pixels=256, span_m=2,
                         excluded=["stand"], view_sha256=records.image_digests(self.root))
        self.path.write_text(json.dumps(self.data))

    def test_same_basis_and_legacy_provenance(self):
        ref, face, source = records.load_reference(self.path, ["stand"])
        self.assertEqual((ref, face), (self.data, "-Y"))
        self.assertTrue(source["recorded_images_match"])
        records.verify_unchanged(self.path, source)
        self.data.pop("view_sha256")
        self.path.write_text(json.dumps(self.data))
        self.assertFalse(records.load_reference(self.path, ["stand"])[2]["recorded_images_match"])

    def test_changed_or_missing_side_view_rejected(self):
        side = self.root/"side.png"
        side.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "记录不符"):
            records.load_reference(self.path, ["stand"])
        side.unlink()
        with self.assertRaisesRegex(ValueError, "缺少"):
            records.load_reference(self.path, ["stand"])

    def test_cannot_hide_a_part_or_mix_camera_directions(self):
        with self.assertRaisesRegex(ValueError, "排除对象"):
            records.load_reference(self.path, ["stand", "extra"])
        self.data["camera_directions"]["back"] = [0, -1, 0]
        self.path.write_text(json.dumps(self.data))
        with self.assertRaisesRegex(ValueError, "机位"):
            records.load_reference(self.path, ["stand"])

    def test_cannot_switch_sources_in_the_middle(self):
        for target in (self.path, self.root/"front.png"):
            old = target.read_bytes()
            _, _, source = records.load_reference(self.path, ["stand"])
            target.write_bytes(old+b" ")
            with self.assertRaisesRegex(ValueError, "期间"):
                records.verify_unchanged(self.path, source)
            target.write_bytes(old)

    def test_bad_capture_settings_rejected(self):
        for key, value in (("sha256", None), ("span_m", True), ("span_m", float("nan")),
                           ("pixels", -1), ("pixels", 8192), ("frame", False)):
            self.path.write_text(json.dumps({**self.data, key:value}))
            with self.subTest(key=key), self.assertRaises(ValueError):
                records.load_reference(self.path, ["stand"])
