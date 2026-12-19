"""Exercise guest configuration on temporary files without root or a VM."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "workflow/guest-configure.sh"
SPEC = importlib.util.spec_from_file_location("vm_configure", SCRIPT.with_name("vm.py"))
vm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vm)


class Settings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.src = Path(temp.name) / "root"
        self.src.mkdir()
        self.etc = Path(temp.name) / "etc"
        self.portage = self.etc / "portage"
        (self.portage / "profile").mkdir(parents=True)
        self.conf = self.portage / "make.conf"

        def upload(data, target):
            (self.src / Path(target).name).write_bytes(data)

        workspace = vm.Workspace()
        with patch.object(workspace, "upload", side_effect=upload), \
             patch.object(workspace, "ssh"), patch.object(workspace, "configure_git"):
            workspace.configure()

    def install(self):
        subprocess.run(["bash", "-c", 'source "$1"; install_settings "$2" "$3"',
                        "settings-test", SCRIPT, self.src, self.etc], check=True)
        return {p.relative_to(self.etc): p.read_bytes() for p in self.etc.rglob("*") if p.is_file()}

    def test_file_settings_preserve_local_content_and_refresh(self):
        self.conf.write_text('USE="local"\n')
        mask = self.portage / "profile/use.mask"
        mask.write_text("custom_mask\n")
        installed = self.install()
        self.assertEqual(installed, self.install())
        fragment = self.portage / "ebuild-dev.conf"
        self.assertEqual(self.conf.read_text(), f'USE="local"\n\nsource {fragment}\n')
        self.assertEqual(fragment.read_bytes(), (vm.VM / "portage/make.conf").read_bytes())
        self.assertEqual((mask / "00-local").read_text(), "custom_mask\n")
        for path, source in [("portage/profile/use.mask/90-ebuild-dev", "portage/profile/use.mask"),
                             ("python-exec/python-exec.conf", "python-exec/python-exec.conf"),
                             ("portage/sets/ebuild-dev", "portage/sets/ebuild-dev")]:
            self.assertEqual(installed[Path(path)], (vm.VM / source).read_bytes())
        (self.src / "ebuild-dev-make.conf").write_text("OMP_NUM_THREADS=2\n")
        self.install()
        self.assertEqual(fragment.read_text(), "OMP_NUM_THREADS=2\n")

    def test_directory_settings_preserve_local_fragments(self):
        self.conf.mkdir()
        (self.conf / "00-local").write_text('USE="local"\n')
        self.assertEqual(self.install(), self.install())
        self.assertEqual((self.conf / "00-local").read_text(), 'USE="local"\n')
        self.assertEqual((self.conf / "90-ebuild-dev").read_bytes(), (vm.VM / "portage/make.conf").read_bytes())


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
