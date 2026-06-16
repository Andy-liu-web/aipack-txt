import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class AIPackRoundtripTests(unittest.TestCase):
    def test_project_roundtrip_cli(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            src = tmp_path / "demo project"
            src.mkdir()
            (src / "empty.txt").write_bytes(b"")
            (src / "hello.py").write_text("print('hello')\n", encoding="utf-8")
            (src / "空目录").mkdir()

            pack = subprocess.run([sys.executable, str(root / "aipack.py"), "texts", str(src), "--max-texts", "3", "--clean", "--force"], cwd=root, text=True, capture_output=True)
            self.assertEqual(pack.returncode, 0, pack.stdout + pack.stderr)

            out = src.with_name(src.name + "_AIPACK_TEXTS")
            check = subprocess.run([sys.executable, str(root / "aipack.py"), "check-texts", str(out)], cwd=root, text=True, capture_output=True)
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

            restored = tmp_path / "restored"
            restore = subprocess.run([sys.executable, str(root / "aipack.py"), "restore-texts", str(out), "--out", str(restored), "--force"], cwd=root, text=True, capture_output=True)
            self.assertEqual(restore.returncode, 0, restore.stdout + restore.stderr)
            self.assertTrue((restored / "empty.txt").exists())
            self.assertEqual((restored / "empty.txt").read_bytes(), b"")
            self.assertEqual((restored / "hello.py").read_text(encoding="utf-8"), "print('hello')\n")
            self.assertTrue((restored / "空目录").is_dir())


if __name__ == "__main__":
    unittest.main()
