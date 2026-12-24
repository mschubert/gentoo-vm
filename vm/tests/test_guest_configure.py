"""Exercise guest configuration on temporary files without root or a VM."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from vm.workflow import vm

SCRIPT = vm.VM / "workflow/guest-configure.sh"


class Settings(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = root / "archive"
        self.src.mkdir()
        self.etc = root / "etc"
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
            install_maintenance() { echo maintenance; }
            systemctl() { echo "$*"; }
            main configure test-profile
            main setup test-profile
        """
        result = subprocess.run(["bash", "-c", script], cwd=self.src, text=True, capture_output=True, check=True)
        enable = ["maintenance", "enable ebuild-dev-clean.service", "enable --now fstrim.timer"]
        self.assertEqual(result.stdout.splitlines(), ["portage", "git", *enable, "portage", "packages", "git", *enable])

    def test_weekly_cleanup_requires_all_exported_repositories(self):
        (self.src / "repositories").write_text("gentoo\t/var/db/repos/gentoo\nscience\t/var/db/repos/sci checkout\n")
        subprocess.run(["bash", "-c", 'source "$1"; install_maintenance "$2" "$3"',
                        "maintenance-test", SCRIPT, self.src, self.etc.parent], check=True)
        helper = self.etc.parent / "usr/local/libexec/ebuild-dev/expire_builds.py"
        self.assertEqual(helper.read_bytes(), (vm.VM / "workflow/expire_builds.py").read_bytes())
        unit = self.etc / "systemd/system/ebuild-dev-clean.service"
        self.assertEqual(unit.read_bytes(), (vm.VM / "workflow" / unit.name).read_bytes())
        conditions = unit.parent / (unit.name + ".d/repositories.conf")
        self.assertEqual(conditions.read_text().splitlines(), [
            "[Unit]", "ConditionPathIsMountPoint=/var/db/repos/gentoo",
            "ConditionPathIsMountPoint=/var/db/repos/sci checkout"])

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
        self.assertEqual(mask.read_text(), "custom_mask\n")
        for path in ("python-exec/python-exec.conf", "portage/sets/ebuild-dev"):
            self.assertEqual(installed[Path(path)], (vm.VM / path).read_bytes())
        (self.src / "portage/make.conf").write_text("OMP_NUM_THREADS=2\n")
        self.install()
        self.assertEqual(fragment.read_text(), "OMP_NUM_THREADS=2\n")

    def test_directory_settings_preserve_local_fragments(self):
        self.conf.mkdir()
        (self.conf / "00-local").write_text('USE="local"\n')
        self.assertEqual(self.install(), self.install())
        self.assertEqual((self.conf / "00-local").read_text(), 'USE="local"\n')
        self.assertEqual((self.conf / "90-ebuild-dev").read_bytes(), (vm.VM / "portage/make.conf").read_bytes())

    def test_only_the_original_python_unmask_is_removed(self):
        mask = self.portage / "profile/use.mask"
        mask.mkdir()
        (mask / "00-local").write_text("custom_mask\n")
        old = mask / "90-ebuild-dev"
        old.write_text("-python_targets_python3_15\n")
        self.assertEqual(self.install(), self.install())
        self.assertFalse(old.exists())
        self.assertEqual((mask / "00-local").read_text(), "custom_mask\n")
        old.write_text("-python_targets_python3_15\nlocal_edit\n")
        self.install()
        self.assertEqual(old.read_text(), "-python_targets_python3_15\nlocal_edit\n")


class ProfileRepair(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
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

    def test_existing_file_is_backed_up(self):
        self.link.write_text("original configuration")
        self.assertEqual(self.repair().returncode, 0)
        backup, = self.root.glob("make.profile.before-ebuild-dev.*")
        self.assertEqual(backup.read_text(), "original configuration")
        self.assertEqual(self.link.resolve(), self.target)

    def test_existing_directory_is_backed_up(self):
        self.link.mkdir()
        (self.link / "make.defaults").write_text("original configuration")
        self.assertEqual(self.repair().returncode, 0)
        backup, = self.root.glob("make.profile.before-ebuild-dev.*")
        self.assertEqual((backup / "make.defaults").read_text(), "original configuration")
        self.assertEqual(self.link.resolve(), self.target)

    def test_missing_fallback_does_not_modify_existing_configuration(self):
        self.target.rmdir()
        self.link.write_text("original configuration")
        result = self.repair()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Profile does not exist", result.stderr)
        self.assertEqual(self.link.read_text(), "original configuration")
        self.assertEqual(list(self.root.glob("make.profile.before-ebuild-dev.*")), [])
