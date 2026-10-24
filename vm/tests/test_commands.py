"""Command forwarding and stopped-VM behavior without starting a guest."""
import importlib.util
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


class EmergeCommand(unittest.TestCase):
    def setUp(self):
        self.workspace = vm.Workspace.__new__(vm.Workspace)

    def test_stopped_vm_fails_without_starting_or_connecting(self):
        with patch.object(self.workspace, "pid", return_value=None), \
             patch.object(self.workspace, "start") as start, \
             patch.object(self.workspace, "ssh_config") as config, \
             patch.object(vm, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "VM is not running"):
                self.workspace.emerge(["--pretend", "dev-lang/python"])
            start.assert_not_called()
            config.assert_not_called()
            run.assert_not_called()

    def test_remote_shell_receives_literal_arguments(self):
        arguments = ["--pretend", "--usepkg-exclude", "a b", ">=dev-lang/python-3.14[ssl]",
                     "$(touch /tmp/should-not-exist)", "a; exit 1", ""]
        with patch.object(self.workspace, "pid", return_value=123), \
             patch.object(self.workspace, "ssh_config"), \
             patch.object(self.workspace, "ssh_args", return_value=["ssh", "gentoo-dev"]), \
             patch.object(vm.sys.stdin, "isatty", return_value=False), \
             patch.object(vm, "run") as run:
            self.workspace.emerge(arguments)
            command = run.call_args.args[0]
            self.assertEqual(command[:-1], ["ssh", "gentoo-dev"])
            self.assertEqual(shlex.split(command[-1]), ["emerge", *arguments])

    def test_terminal_prompts_get_a_remote_tty(self):
        with patch.object(self.workspace, "pid", return_value=123), \
             patch.object(self.workspace, "ssh_config"), \
             patch.object(self.workspace, "ssh_args", return_value=["ssh", "gentoo-dev"]), \
             patch.object(vm.sys.stdin, "isatty", return_value=True), \
             patch.object(vm.sys.stdout, "isatty", return_value=True), \
             patch.object(vm, "run") as run:
            self.workspace.emerge(["--ask", "dev-lang/python"])
            self.assertEqual(run.call_args.args[0][:3], ["ssh", "-t", "gentoo-dev"])


class ExecutableWrappers(unittest.TestCase):
    def test_wrappers_work_from_other_directories_and_preserve_exit_status(self):
        with tempfile.TemporaryDirectory(prefix="vm wrapper test ") as directory:
            # Replace only Python to observe argv without connecting to a guest.
            python = Path(directory) / "python"
            python.write_text('#!/bin/bash\nprintf \'%s\\0\' "$@"\nexit 37\n')
            python.chmod(0o755)
            env = dict(os.environ, PATH=directory + os.pathsep + os.environ["PATH"])
            for name, arguments in [("gentoo-vm", ["status"]),
                                    ("emerge", ["--help", "--ask", "a b", ">=dev-lang/python-3.14[ssl]"])]:
                with self.subTest(wrapper=name):
                    result = subprocess.run([ROOT / "bin" / name, *arguments], cwd=directory,
                                            env=env, capture_output=True)
                    self.assertEqual(result.returncode, 37, result.stderr.decode())
                    forwarded = [part.decode() for part in result.stdout.split(b"\0")[:-1]]
                    self.assertEqual(Path(forwarded[0]).resolve(), ROOT / "vm/workflow/vm.py")
                    self.assertEqual(forwarded[1:], (["emerge"] if name == "emerge" else []) + arguments)


if __name__ == "__main__":
    unittest.main()
