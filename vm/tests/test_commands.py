"""Command forwarding and stopped-VM behavior without starting a guest."""
import io
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from vm.workflow import vm


class GuestCommand(unittest.TestCase):
    def setUp(self):
        self.workspace = vm.Workspace()
        self.enterContext(patch.dict(os.environ, clear=True))
        self.execute = self.enterContext(patch.object(os, "execvp"))

    def test_guest_commands_and_status_bypass_management_lock(self):
        with patch.object(vm, "Workspace", return_value=self.workspace), \
             patch.object(vm.os, "chdir"), patch.object(vm.fcntl, "flock") as lock, \
             patch.object(self.workspace, "pid") as pid, patch.object(self.workspace, "start") as start, \
             patch.object(self.workspace, "ssh_config") as write_config, \
             patch.object(self.workspace, "status") as status:
            with patch.object(vm.sys, "argv", ["gentoo-vm", "exec", "emerge", "--help"]):
                vm.main()
            with patch.object(vm.sys, "argv", ["gentoo-vm", "status"]):
                vm.main()
            self.execute.assert_called_once()
            pid.assert_not_called()
            start.assert_not_called()
            status.assert_called_once()
            write_config.assert_not_called()
            lock.assert_not_called()

    def test_management_holds_exclusive_lock_during_action(self):
        def check_lock():
            with (vm.STATE / "workflow.lock").open() as other:
                with self.assertRaises(BlockingIOError):
                    vm.fcntl.flock(other, vm.fcntl.LOCK_EX | vm.fcntl.LOCK_NB)

        with tempfile.TemporaryDirectory() as state, patch.object(vm, "STATE", Path(state)), \
             patch.object(vm.os, "chdir"), patch.object(vm, "Workspace", return_value=self.workspace), \
             patch.object(vm.sys, "argv", ["gentoo-vm", "start"]), \
             patch.object(self.workspace, "start", side_effect=check_lock) as start:
            vm.main()
            start.assert_called_once()

    def test_invalid_commands_are_rejected(self):
        for args in (["exec"], ["exec", "--git"], ["exec", "--map-ebuilds", "--"],
                     ["ebuild", "--help"], ["stop", "--foo"], ["start", "--git"]):
            with self.subTest(args=args), patch.object(vm.sys, "argv", ["gentoo-vm", *args]), \
                 patch.object(vm.sys, "stderr", new_callable=io.StringIO), patch.object(vm, "Workspace") as workspace:
                with self.assertRaises(SystemExit) as error:
                    vm.main()
                self.assertEqual(error.exception.code, 2)
                workspace.assert_not_called()

    def test_exec_preserves_tty_without_implicit_git_forwarding(self):
        with patch.object(self.workspace, "git_environment") as git, \
             patch.object(vm.sys.stdin, "isatty", return_value=True), \
             patch.object(vm.sys.stdout, "isatty", return_value=True):
            self.workspace.guest_command(["pkgdev", "commit"], vm.ROOT)
            git.assert_not_called()
            self.assertEqual(self.execute.call_args.args[1],
                             ["ssh", "-t", "-F", str(vm.VM / "ssh/config"), "gentoo-dev", "pkgdev commit"])

    def test_repository_directory_and_optional_ebuild_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "sci"
            cwd = repo / "sci-biology" / "package with 'quotes'"
            cwd.mkdir(parents=True)
            self.workspace.repos = {"science": repo}
            guest = "/var/db/repos/sci/sci-biology/package with 'quotes'"
            ebuild = cwd / "package-1.ebuild"
            mapped = guest + "/" + ebuild.name
            cases = [
                (["cat", "a file"], cwd, False, ["cat", "a file"]),
                (["ebuild", ebuild.name], cwd, False, ["ebuild", ebuild.name]),
                (["ebuild", "--force", ebuild.name, "manifest"], cwd, True, ["ebuild", "--force", mapped, "manifest"]),
                (["cat", str(ebuild)], cwd, True, ["cat", mapped]),
                (["ebuild", str(ebuild.relative_to(root)), "test"], root, True, ["ebuild", mapped, "test"]),
            ]
            with patch.object(vm, "ROOT", root):
                for argv, invocation, translate, expected in cases:
                    with self.subTest(argv=argv):
                        self.workspace.guest_command(argv, invocation, map_ebuilds=translate)
                        prefix = ["cd", "--", guest, "&&", "exec"] if invocation == cwd else []
                        self.assertEqual(shlex.split(self.execute.call_args.args[1][-1]), prefix + expected)


class WrapperCommands(unittest.TestCase):
    def test_wrappers_and_exec_forward_literal_arguments_and_only_selected_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            ssh = Path(directory) / "ssh"
            ssh.write_text('#!/bin/bash\nprintf "%s\\0" "$@"\nexit 42\n')
            ssh.chmod(0o755)
            (Path(directory) / ".gitconfig").write_text("[user]\nname = Test 'Author' $(exit 1)\n")
            environment = {
                "PATH": directory + os.pathsep + os.environ["PATH"],
                "HOME": directory, "GIT_CONFIG_NOSYSTEM": "1",
                "FEATURES": "test -network-sandbox", "USE": "test $(exit 1)", "MAKEOPTS": "-j2",
                "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "3", "NUMEXPR_NUM_THREADS": "4",
                "NUMBA_NUM_THREADS": "5", "SECRET_TOKEN": "must not be forwarded",
            }
            arguments = ["--", "--git", "--map-ebuilds", "--help", "a b", "a; exit 1", "", "a'b"]
            repo = next(iter(vm.Workspace().repos.values()))
            path = (repo / "example.ebuild").relative_to(vm.ROOT)
            for name in ("ebuild", "emerge", "eselect", "pkgcheck", "pkgdev", "gentoo-vm"):
                with self.subTest(name=name):
                    prefix = ["exec", "pkgdev"] if name == "gentoo-vm" else []
                    result = subprocess.run([vm.ROOT / "bin" / name, *prefix, *arguments, str(vm.ROOT / path)],
                                            cwd=directory, env=environment, stdin=subprocess.DEVNULL,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 42, result.stderr)
                    self.assertEqual(result.stderr, "")
                    *options, remote, _ = result.stdout.split("\0")
                    self.assertEqual("-A" in options, name == "pkgdev")
                    argv = shlex.split(remote)
                    self.assertEqual(argv[:4], ["env", "FEATURES=test -network-sandbox", "USE=test $(exit 1)",
                                                "MAKEOPTS=-j2"])
                    command = "pkgdev" if prefix else name
                    expected_path = Path("/var/db/repos") / path if name == "ebuild" else vm.ROOT / path
                    expected = [command, *arguments, str(expected_path)]
                    self.assertEqual(argv[-len(expected):], expected)
                    extra = argv[4:-len(expected)]
                    if name == "pkgdev":
                        self.assertIn("GIT_CONFIG_VALUE_0=Test 'Author' $(exit 1)", extra)
                        self.assertTrue(all(arg.startswith("GIT_CONFIG_") for arg in extra))
                    else:
                        self.assertEqual(extra, [])
