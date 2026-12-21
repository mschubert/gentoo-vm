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

        with patch.object(vm.Workspace, "ssh") as ssh:
            vm.Workspace().configure()
        ssh.assert_called_once()
        subprocess.run(["tar", "-xf", "-"], cwd=self.src, input=ssh.call_args.kwargs["input"], check=True)

    def test_setup_installs_packages_before_git_and_configure_skips_install(self):
        script = """
            source workflow/guest-configure.sh
            configure_portage() { echo portage; }
            install_packages() { echo packages; }
            configure_git() { echo git; }
            main configure test-profile
            main setup test-profile
        """
        result = subprocess.run(["bash", "-c", script], cwd=self.src, text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.splitlines(), ["portage", "git", "portage", "packages", "git"])

    def test_mounts_reload_complete_fstab_before_mounting_without_git(self):
        fstab = self.etc / "fstab"
        fstab.write_text("root / ext4 defaults 0 1\n"
                         "repo_local /var/db/repos/local 9p trans=virtio,rw 0 0\n"
                         "repo_old /var/db/repos/old 9p trans=virtio,version=9p2000.L,msize=1048576,rw,nofail 0 0\n"
                         "repo_gentoo /old 9p defaults 0 0\n")
        repos = self.src / "repositories"
        repos.write_text("gentoo\tgentoo\nscience\tsci checkout\n")
        for name, path in [("gentoo", "gentoo"), ("science", "sci checkout")]:
            profiles = self.etc / path / "profiles"
            profiles.mkdir(parents=True)
            (profiles / "repo_name").write_text(name + "\n")
        script = r'''
            source "$1"
            git() { exit 127; }
            systemctl() { echo "$1"; cp fstab loaded; }
            mountpoint() { [[ -f "$2/.mounted" ]]; }
            mount() { cmp -s fstab loaded || exit 1; echo "$1"; touch "$1/.mounted"; }
            configure_mounts fstab "$2" metadata
            configure_mounts fstab "$2" metadata
        '''
        result = subprocess.run(["bash", "-c", script, "mount-test", SCRIPT, repos],
                                cwd=self.etc, check=True, capture_output=True, text=True)
        self.assertEqual(result.stdout.splitlines(),
                         ["daemon-reload", "metadata", "gentoo", "sci checkout", "daemon-reload"])
        lines = fstab.read_text().splitlines()
        self.assertEqual([line.split()[0] for line in lines],
                         ["root", "repo_local", "git_metadata", "repo_gentoo", "repo_science"])
        self.assertIn(r"sci\040checkout", lines[-1])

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
        (self.src / "portage/make.conf").write_text("OMP_NUM_THREADS=2\n")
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
