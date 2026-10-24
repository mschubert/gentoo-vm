"""Exercise profile repair on real temporary files without root or a guest."""
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "workflow/guest-configure.sh"


class ProfileRepair(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.link = self.root / "make.profile"
        self.target = self.root / "profiles/default/systemd"
        self.target.mkdir(parents=True)

    def repair(self):
        return subprocess.run(["bash", "-c", 'source "$1"; ensure_profile "$2" "$3"',
                               "profile-test", SCRIPT, self.link, self.target], capture_output=True, text=True)

    def test_missing_profile_becomes_a_valid_symlink(self):
        result = self.repair()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(self.link.resolve(), self.target)

    def test_valid_custom_profile_is_preserved(self):
        custom = self.root / "custom-profile"
        custom.mkdir()
        self.link.symlink_to(custom)
        result = self.repair()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.link.resolve(), custom)
        self.assertEqual(list(self.root.glob("make.profile.before-ebuild-dev.*")), [])

    def test_dangling_symlink_is_backed_up_and_repaired(self):
        old = self.root / "missing-profile"
        self.link.symlink_to(old)
        result = self.repair()
        self.assertEqual(result.returncode, 0, result.stderr)
        backup, = self.root.glob("make.profile.before-ebuild-dev.*")
        self.assertEqual(backup.readlink(), old)
        self.assertEqual(self.link.resolve(), self.target)

    def test_existing_file_and_directory_contents_are_backed_up(self):
        for kind in ["file", "directory"]:
            with self.subTest(kind=kind):
                if kind == "file":
                    self.link.write_text("original configuration")
                else:
                    self.link.mkdir()
                    (self.link / "make.defaults").write_text("original configuration")
                result = self.repair()
                self.assertEqual(result.returncode, 0, result.stderr)
                backup, = self.root.glob("make.profile.before-ebuild-dev.*")
                contents = backup if kind == "file" else backup / "make.defaults"
                self.assertEqual(contents.read_text(), "original configuration")
                self.assertEqual(self.link.resolve(), self.target)
                self.link.unlink()
                contents.unlink()
                if kind == "directory":
                    backup.rmdir()

    def test_missing_fallback_does_not_modify_existing_configuration(self):
        self.target.rmdir()
        self.link.write_text("original configuration")
        result = self.repair()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Profile does not exist", result.stderr)
        self.assertEqual(self.link.read_text(), "original configuration")
        self.assertEqual(list(self.root.glob("make.profile.before-ebuild-dev.*")), [])


if __name__ == "__main__":
    unittest.main()
