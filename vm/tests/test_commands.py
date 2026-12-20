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
        forwarding = patch.object(self.workspace, "git_environment", return_value=[])
        forwarding.start()
        self.addCleanup(forwarding.stop)

    def test_guest_commands_and_status_bypass_management_lock(self):
        self.workspace.repos = {}
        with patch.object(vm, "Workspace", return_value=self.workspace), \
             patch.object(vm.os, "chdir"), patch.object(vm.fcntl, "flock") as lock, \
             patch.object(self.workspace, "ssh_config") as write_config, \
             patch.object(self.workspace, "status") as status, patch.object(vm, "run") as run:
            for command in vm.GUEST_COMMANDS:
                with patch.object(vm.sys, "argv", ["gentoo-vm", command, "--help"]):
                    vm.main()
            with patch.object(vm.sys, "argv", ["gentoo-vm", "status"]):
                vm.main()
            self.assertEqual(run.call_count, len(vm.GUEST_COMMANDS))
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
                self.workspace.guest_command("emerge", ["--pretend", "dev-lang/python"])
            self.assertEqual(error.exception.returncode, 255)
            start.assert_not_called()

    def test_remote_shell_receives_literal_arguments(self):
        arguments = ["--pretend", "--usepkg-exclude", "a b", ">=dev-lang/python-3.14[ssl]",
                     "$(touch /tmp/should-not-exist)", "a; exit 1", ""]
        with patch.object(self.workspace, "pid", side_effect=AssertionError("must not inspect host processes")), \
             patch.object(self.workspace, "ssh_config"), \
             patch.object(self.workspace, "ssh_args", side_effect=lambda: ["ssh", "gentoo-dev"]), \
             patch.object(vm.sys.stdin, "isatty", return_value=False), \
             patch.object(vm, "run") as run:
            for name in vm.GUEST_COMMANDS:
                with self.subTest(command=name):
                    self.workspace.guest_command(name, arguments)
                    command = run.call_args.args[0]
                    self.assertEqual(command[:-1], ["ssh", "-A", "gentoo-dev"] if name == "pkgdev"
                                     else ["ssh", "gentoo-dev"])
                    self.assertEqual(shlex.split(command[-1]), arguments if name == "exec" else [name, *arguments])

    def test_exec_requires_a_command(self):
        with patch.object(vm.sys, "argv", ["gentoo-vm", "exec"]), \
             patch.object(vm.sys, "stderr", new_callable=io.StringIO) as stderr:
            with self.assertRaises(SystemExit) as error:
                vm.main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn("exec requires a guest command", stderr.getvalue())

    def test_exec_preserves_tty_without_agent_or_wrapper_environment(self):
        with patch.dict(os.environ, USE="test"), patch.object(vm, "run") as run, \
             patch.object(vm.sys.stdin, "isatty", return_value=True), \
             patch.object(vm.sys.stdout, "isatty", return_value=True):
            for name in ("pkgdev", "emerge"):
                self.workspace.guest_command("exec", [name, "--help"])
                self.assertEqual(run.call_args.args[0],
                                 ["ssh", "-t", "-F", str(vm.VM / "ssh/config"), "gentoo-dev", name + " --help"])

    def test_portage_environment_is_forwarded_as_literal_values(self):
        environment = {"FEATURES": "test -network-sandbox", "USE": "test $(touch /tmp/should-not-exist)",
                       "MAKEOPTS": "-j2", "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "3",
                       "NUMEXPR_NUM_THREADS": "4", "NUMBA_NUM_THREADS": "5",
                       "SECRET_TOKEN": "must not be forwarded"}
        with patch.dict(os.environ, environment, clear=True), \
             patch.object(self.workspace, "ssh_config"), \
             patch.object(self.workspace, "ssh_args", return_value=["ssh", "gentoo-dev"]), \
             patch.object(vm.sys.stdin, "isatty", return_value=False), \
             patch.object(vm, "run") as run:
            for name in vm.GUEST_COMMANDS:
                with self.subTest(command=name):
                    self.workspace.guest_command(name, ["--help"])
                    expected = ["--help"] if name == "exec" else [name, "--help"]
                    if name in ("emerge", "ebuild"):
                        expected = ["env", *[f"{key}={environment[key]}" for key in
                                            ("FEATURES", "USE", "MAKEOPTS", "OMP_NUM_THREADS",
                                             "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                                             "NUMBA_NUM_THREADS")], *expected]
                    self.assertEqual(shlex.split(run.call_args.args[0][-1]), expected)

    def test_repository_directory_is_mapped_with_literal_spaces_and_quotes(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "sci"
            cwd = repo / "sci-biology" / "package with 'quotes'"
            cwd.mkdir(parents=True)
            self.workspace.repos = {"science": {"resolved": repo}}
            with patch.object(vm, "ROOT", Path(directory)), \
                 patch.object(self.workspace, "pid", side_effect=AssertionError("must not inspect host processes")), \
                 patch.object(self.workspace, "ssh_config"), \
                 patch.object(self.workspace, "ssh_args", return_value=["ssh", "gentoo-dev"]), \
                 patch.object(vm.sys.stdin, "isatty", return_value=False), \
                 patch.object(vm, "run") as run:
                guest = "/var/db/repos/sci/sci-biology/package with 'quotes'"
                ebuild = cwd / "package-1.ebuild"
                mapped = guest + "/package-1.ebuild"
                cases = [
                    ("exec", ["cat", "a file"], cwd, ["cat", "a file"]),
                    ("pkgcheck", ["scan", "."], cwd, ["scan", "."]),
                    ("ebuild", ["--force", ebuild.name, "manifest"], cwd, ["--force", mapped, "manifest"]),
                    ("ebuild", [str(ebuild), "test"], cwd, [mapped, "test"]),
                    ("ebuild", [str(ebuild.relative_to(directory)), "clean"], Path(directory), [mapped, "clean"]),
                ]
                for command, arguments, invocation, expected in cases:
                    with self.subTest(command=command, arguments=arguments):
                        self.workspace.guest_command(command, arguments, cwd=invocation)
                        prefix = ["cd", "--", guest, "&&", "exec"] if invocation == cwd else []
                        argv = expected if command == "exec" else [command, *expected]
                        self.assertEqual(shlex.split(run.call_args.args[0][-1]), prefix + argv)

if __name__ == "__main__":
    unittest.main()
