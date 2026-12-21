"""Command forwarding and stopped-VM behavior without starting a guest."""
import importlib.util
import io
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("vm_commands", ROOT / "vm/workflow/vm.py")
vm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vm)


class GuestCommand(unittest.TestCase):
    def setUp(self):
        self.workspace = vm.Workspace.__new__(vm.Workspace)
        environment = patch.dict(os.environ, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.workspace.repos = {}

    def test_guest_commands_and_status_bypass_management_lock(self):
        with patch.object(vm, "Workspace", return_value=self.workspace), \
             patch.object(vm.os, "chdir"), patch.object(vm.fcntl, "flock") as lock, \
             patch.object(self.workspace, "ssh_config") as write_config, \
             patch.object(self.workspace, "status") as status, patch.object(vm, "run") as run:
            with patch.object(vm.sys, "argv", ["gentoo-vm", "exec", "emerge", "--help"]):
                vm.main()
            with patch.object(vm.sys, "argv", ["gentoo-vm", "status"]):
                vm.main()
            run.assert_called_once()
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

    def test_ssh_failure_is_propagated_without_inspecting_or_starting_vm(self):
        failure = subprocess.CalledProcessError(255, ["ssh"])
        with patch.object(self.workspace, "pid", side_effect=AssertionError("must not inspect host processes")), \
             patch.object(self.workspace, "start") as start, \
             patch.object(self.workspace, "ssh_config"), \
             patch.object(self.workspace, "ssh_args", return_value=["ssh", "gentoo-dev"]), \
             patch.object(vm, "run", side_effect=failure):
            with self.assertRaises(subprocess.CalledProcessError) as error:
                self.workspace.guest_command(["emerge", "--pretend", "dev-lang/python"], ROOT)
            self.assertEqual(error.exception.returncode, 255)
            start.assert_not_called()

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
        with patch.object(vm, "run") as run, patch.object(self.workspace, "git_environment") as git, \
             patch.object(vm.sys.stdin, "isatty", return_value=True), \
             patch.object(vm.sys.stdout, "isatty", return_value=True):
            self.workspace.guest_command(["pkgdev", "commit"], ROOT)
            git.assert_not_called()
            self.assertEqual(run.call_args.args[0],
                             ["ssh", "-t", "-F", str(vm.VM / "ssh/config"), "gentoo-dev", "pkgdev commit"])

    def test_repository_directory_and_optional_ebuild_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "sci"
            cwd = repo / "sci-biology" / "package with 'quotes'"
            cwd.mkdir(parents=True)
            self.workspace.repos = {"science": {"resolved": repo}}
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
            with patch.object(vm, "ROOT", root), patch.object(vm, "run") as run:
                for argv, invocation, translate, expected in cases:
                    with self.subTest(argv=argv):
                        self.workspace.guest_command(argv, invocation, map_ebuilds=translate)
                        prefix = ["cd", "--", guest, "&&", "exec"] if invocation == cwd else []
                        self.assertEqual(shlex.split(run.call_args.args[0][-1]), prefix + expected)


class WrapperCommands(unittest.TestCase):
    def test_wrappers_and_exec_forward_literal_arguments_and_only_selected_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            ssh = Path(directory) / "ssh"
            ssh.write_text('#!/bin/bash\nprintf "%s\\0" "$@"\nexit 42\n')
            ssh.chmod(0o755)
            environment = {
                "PATH": directory + os.pathsep + os.environ["PATH"],
                "HOME": directory, "GIT_CONFIG_NOSYSTEM": "1",
                "FEATURES": "test -network-sandbox", "USE": "test $(exit 1)", "MAKEOPTS": "-j2",
                "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "3", "NUMEXPR_NUM_THREADS": "4",
                "NUMBA_NUM_THREADS": "5", "SECRET_TOKEN": "must not be forwarded",
            }
            arguments = ["--", "--git", "--map-ebuilds", "--help", "a b", "a; exit 1", "", "a'b"]
            path = "sci/example.ebuild"
            for name in ("ebuild", "emerge", "eselect", "pkgcheck", "pkgdev", "gentoo-vm"):
                with self.subTest(name=name):
                    prefix = ["exec", "pkgdev"] if name == "gentoo-vm" else []
                    result = subprocess.run([ROOT / "bin" / name, *prefix, *arguments, str(ROOT / path)],
                                            cwd=directory, env=environment, stdin=subprocess.DEVNULL,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 42, result.stderr)
                    *options, remote, _ = result.stdout.split("\0")
                    self.assertEqual("-A" in options, name == "pkgdev")
                    argv = shlex.split(remote)
                    self.assertEqual(argv[:4], ["env", "FEATURES=test -network-sandbox", "USE=test $(exit 1)",
                                                "MAKEOPTS=-j2"])
                    command = "pkgdev" if prefix else name
                    expected_path = "/var/db/repos/" + path if name == "ebuild" else str(ROOT / path)
                    expected = [command, *arguments, expected_path]
                    self.assertEqual(argv[-len(expected):], expected)
                    extra = argv[4:-len(expected)]
                    if name == "pkgdev":
                        self.assertTrue(extra)
                        self.assertTrue(all(arg.startswith("GIT_CONFIG_") for arg in extra))
                    else:
                        self.assertEqual(extra, [])


if __name__ == "__main__":
    unittest.main()
