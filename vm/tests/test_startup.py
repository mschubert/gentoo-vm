"""Regression checks for bounded SSH probes and firmware boot recovery."""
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

    def test_hung_probe_can_be_retried_successfully(self):
        with patch.object(self.workspace, "pid", return_value=123), \
             patch.object(vm.subprocess, "run", side_effect=[subprocess.TimeoutExpired("ssh", 0.1),
                                                            subprocess.CompletedProcess([], 0)]) as run, \
             patch.object(vm.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
            self.workspace.wait_for_ssh()
            self.assertEqual(run.call_count, 2)
            self.assertTrue(all(0 < call.kwargs["timeout"] <= 0.1 for call in run.call_args_list))

    def test_last_ssh_error_is_reported(self):
        self.workspace.config["ssh_timeout"] = 0.01
        result = subprocess.CompletedProcess([], 255, stderr="Host key verification failed")
        with patch.object(self.workspace, "pid", return_value=123), \
             patch.object(vm.subprocess, "run", return_value=result), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "Host key verification failed"):
                self.workspace.wait_for_ssh()

    def test_firmware_pxe_failure_is_reported_without_waiting_for_ssh_deadline(self):
        (self.state / "console.log").write_text(">>Start PXE over IPv4.\nPXE-E16: No valid offer received.\n")
        with patch.object(self.workspace, "pid", return_value=123), \
             patch.object(vm.subprocess, "run", return_value=subprocess.CompletedProcess([], 255, stderr="SSH failed")), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "UEFI is attempting network boot"):
                self.workspace.wait_for_ssh()

    def test_system_disk_has_explicit_boot_priority(self):
        self.workspace.config.update({"accel": "tcg", "cpus": 1, "memory": "512M", "ssh_port": 2222,
                                      "firmware_code": "/firmware/code.fd"})
        self.workspace.disk = self.state / "system.qcow2"
        self.workspace.repos = {}
        args = self.workspace.qemu_args()
        self.assertIn("virtio-blk-pci,drive=systemdisk,bootindex=1", args)
        self.assertIn("virtio-blk-pci,drive=seed", args)
        drives = [args[i + 1] for i, argument in enumerate(args) if argument == "-drive"]
        self.assertTrue(any(f"file={self.workspace.disk},if=none,id=systemdisk," in drive for drive in drives))
        self.assertEqual(sum("bootindex=" in argument for argument in args), 1)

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
