"""Regression checks for console streaming and bounded SSH probes."""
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

    def test_slow_boot_does_not_print_probe_errors_or_progress_messages(self):
        failures = [subprocess.CompletedProcess([], 255, stderr=(
                        "Connection timed out during banner exchange\n"
                        "Connection to 127.0.0.1 port 2222 timed out")),
                    subprocess.TimeoutExpired("ssh", 0.1)]
        for failure in failures:
            with self.subTest(failure=failure):
                self.workspace.config["ssh_timeout"] = 120
                output = io.StringIO()
                with patch.object(self.workspace, "pid", return_value=123), \
                     patch.object(vm.subprocess, "run", side_effect=[failure, subprocess.CompletedProcess([], 0)]), \
                     patch.object(vm.time, "sleep"), contextlib.redirect_stderr(output):
                    self.workspace.wait_for_ssh()
                self.assertEqual(output.getvalue(), "")

    def test_console_streams_live_and_drains_output_on_exit(self):
        console = self.state / "console.log"
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            with vm.console_output(from_start=True):
                console.write_bytes(b"Booting Gentoo\r\n")
                deadline = time.monotonic() + 2
                while not output.getvalue() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(output.getvalue(), "Booting Gentoo\r\n")
                with console.open("ab") as log:
                    log.write(b"Ready\r\n")
        self.assertEqual(output.getvalue(), "Booting Gentoo\r\nReady\r\n")

    def test_console_follower_stops_on_error(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            with self.assertRaisesRegex(RuntimeError, "startup failed"):
                with vm.console_output(from_start=True):
                    (self.state / "console.log").write_text("Boot failed\n")
                    raise RuntimeError("startup failed")
        self.assertEqual(output.getvalue(), "Boot failed\n")

    def test_console_filters_cursor_queries_even_when_split_between_reads(self):
        console = self.state / "console.log"
        for split in range(1, len(b"\x1b[6n")):
            with self.subTest(split=split):
                output = io.StringIO()
                first = b"\x1b[32mBooting\x1b[0m" + b"\x1b[6n"[:split]
                console.write_bytes(first)
                with contextlib.redirect_stdout(output), vm.console_output(from_start=True):
                    deadline = time.monotonic() + 2
                    while not output.getvalue() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(output.getvalue(), "\x1b[32mBooting\x1b[0m")
                    with console.open("ab") as log:
                        log.write(b"\x1b[6n"[split:] + b"\r\nReady\x1b[6n")
                self.assertEqual(output.getvalue(), "\x1b[32mBooting\x1b[0m\r\nReady")
                self.assertEqual(console.read_bytes(), first + b"\x1b[6n"[split:] + b"\r\nReady\x1b[6n")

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
        console = self.state / "console.log"
        console.write_text("Previous boot\n")
        output = io.StringIO()

        def shutdown(command):
            with console.open("a") as log:
                log.write("Shutting down\nPower down\n")

        with patch.object(self.workspace, "pid", side_effect=[123, None, None]), \
             patch.object(self.workspace, "ssh", side_effect=shutdown) as ssh, \
             patch.object(vm.os, "kill") as kill, contextlib.redirect_stdout(output):
            self.workspace.stop()
            self.assertIn("poweroff", ssh.call_args.args[0])
            kill.assert_not_called()
        self.assertEqual(output.getvalue(), "Shutting down\nPower down\n")

    def test_start_streams_new_boot_without_replaying_previous_log(self):
        self.workspace.disk = self.state / "system.qcow2"
        self.workspace.disk.touch()
        self.workspace.repos = {}
        key = self.state / "key"
        key.touch()
        console = self.state / "console.log"
        console.write_text("Previous boot\n")
        output = io.StringIO()

        def launch(args):
            console.write_text("Booting Gentoo\n")

        def configure():
            with console.open("a") as log:
                log.write("Guest configured\n")

        with patch.object(vm, "KEY", key), patch.object(self.workspace, "pid", return_value=None), \
             patch.object(self.workspace, "ssh_config"), \
             patch.object(self.workspace, "qemu_args", return_value=["qemu"]), \
             patch.object(vm, "run", side_effect=launch), \
             patch.object(self.workspace, "wait_for_ssh"), \
             patch.object(self.workspace, "configure", side_effect=configure), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()) as errors:
            self.workspace.start()
        self.assertEqual(output.getvalue(), "Booting Gentoo\nGuest configured\n")
        self.assertEqual(errors.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
