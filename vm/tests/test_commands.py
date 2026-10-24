"""Command forwarding and stopped-VM behavior without starting a guest."""
import importlib.util
from pathlib import Path
import shlex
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

    def test_stopped_vm_fails_without_starting_or_connecting(self):
        with patch.object(self.workspace, "pid", return_value=None), \
             patch.object(self.workspace, "start") as start, \
             patch.object(self.workspace, "ssh_config") as config, \
             patch.object(vm, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "VM is not running"):
                self.workspace.guest_command("emerge", ["--pretend", "dev-lang/python"])
            start.assert_not_called()
            config.assert_not_called()
            run.assert_not_called()

    def test_remote_shell_receives_literal_arguments(self):
        arguments = ["--pretend", "--usepkg-exclude", "a b", ">=dev-lang/python-3.14[ssl]",
                     "$(touch /tmp/should-not-exist)", "a; exit 1", ""]
        with patch.object(self.workspace, "pid", return_value=123), \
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
                    self.assertEqual(shlex.split(command[-1]), [name, *arguments])

    def test_repository_directory_is_mapped_with_literal_spaces_and_quotes(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "sci"
            cwd = repo / "sci-biology" / "package with 'quotes'"
            cwd.mkdir(parents=True)
            self.workspace.repos = {"science": {"resolved": repo}}
            with patch.object(vm, "ROOT", Path(directory)), \
                 patch.object(self.workspace, "pid", return_value=123), \
                 patch.object(self.workspace, "ssh_config"), \
                 patch.object(self.workspace, "ssh_args", return_value=["ssh", "gentoo-dev"]), \
                 patch.object(vm.sys.stdin, "isatty", return_value=False), \
                 patch.object(vm, "run") as run:
                guest = "/var/db/repos/sci/sci-biology/package with 'quotes'"
                ebuild = cwd / "package-1.ebuild"
                mapped = guest + "/package-1.ebuild"
                cases = [
                    ("pkgcheck", ["scan", "."], cwd, ["scan", "."]),
                    ("ebuild", ["--force", ebuild.name, "manifest"], cwd, ["--force", mapped, "manifest"]),
                    ("ebuild", [str(ebuild), "test"], cwd, [mapped, "test"]),
                    ("ebuild", [str(ebuild.relative_to(directory)), "clean"], Path(directory), [mapped, "clean"]),
                ]
                for command, arguments, invocation, expected in cases:
                    with self.subTest(command=command, arguments=arguments):
                        self.workspace.guest_command(command, arguments, cwd=invocation)
                        prefix = ["cd", "--", guest, "&&", "exec"] if invocation == cwd else []
                        self.assertEqual(shlex.split(run.call_args.args[0][-1]), [*prefix, command, *expected])

if __name__ == "__main__":
    unittest.main()
