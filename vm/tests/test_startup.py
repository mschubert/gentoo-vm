"""Check the SSH hang regression and graceful versus forced shutdown."""
import contextlib
import importlib.util
import io
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("vm_startup", Path(__file__).resolve().parents[1] / "workflow/vm.py")
vm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vm)


class Startup(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        patcher = patch.object(vm, "STATE", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.workspace = vm.Workspace.__new__(vm.Workspace)
        self.workspace.config = {"ssh_timeout": 1, "ssh_probe_timeout": 0.1}

    def test_hanging_probe_is_killed_and_overall_deadline_is_respected(self):
        self.workspace.config = {"ssh_timeout": 0.15, "ssh_probe_timeout": 0.05}
        command = [sys.executable, "-c", "import time; time.sleep(60)"]
        before = time.monotonic()
        with patch.object(self.workspace, "pid", return_value=123), \
             patch.object(self.workspace, "ssh_args", return_value=command), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "SSH did not become ready.*probe exceeded"):
                self.workspace.wait_for_ssh()
        self.assertLess(time.monotonic() - before, 2)

    def test_force_stop_does_not_require_ssh_and_waits_for_exit(self):
        with patch.object(self.workspace, "pid", side_effect=[123, None, None]), \
             patch.object(self.workspace, "ssh") as ssh, patch.object(vm.os, "kill") as kill:
            self.workspace.stop(force=True)
            ssh.assert_not_called()
            kill.assert_called_once_with(123, signal.SIGTERM)

    def test_normal_stop_uses_guest_shutdown_without_signaling_qemu(self):
        with patch.object(self.workspace, "pid", side_effect=[123, None, None]), \
             patch.object(self.workspace, "ssh") as ssh, patch.object(vm.os, "kill") as kill:
            self.workspace.stop()
            self.assertIn("poweroff", ssh.call_args.args[0])
            kill.assert_not_called()

if __name__ == "__main__":
    unittest.main()
