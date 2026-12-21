"""Check the SSH hang regression and graceful versus forced shutdown."""
from pathlib import Path
import signal
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from vm.workflow import vm


class Startup(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(vm, "STATE", state))
        self.workspace = vm.Workspace()

    def test_hanging_probe_is_killed_and_overall_deadline_is_respected(self):
        self.workspace.config = {"ssh_timeout": 0.15, "ssh_probe_timeout": 0.05}
        command = [sys.executable, "-c", "import time; time.sleep(60)"]
        before = time.monotonic()
        with patch.object(self.workspace, "pid", return_value=123), \
             patch.object(self.workspace, "ssh_args", return_value=command):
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
