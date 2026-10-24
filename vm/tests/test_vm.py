"""Disk safety tests use tiny real qcow2 files; no VM or network required."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

SPEC = importlib.util.spec_from_file_location("vm", Path(__file__).resolve().parents[1] / "workflow/vm.py")
vm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vm)


class DiskSafety(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "vm/state"
        self.state.mkdir(parents=True)
        for name, value in {"ROOT": self.root, "VM": self.root / "vm", "STATE": self.state,
                            "KEY": self.root / "vm/ssh/id_ed25519"}.items():
            patcher = patch.object(vm, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.base = self.root / "vm/cache/base.qcow2"
        self.base.parent.mkdir()
        subprocess.run(["qemu-img", "create", "-f", "qcow2", self.base, "16M"], check=True, capture_output=True)
        self.vars = self.root / "firmware-vars.fd"
        self.vars.write_bytes(b"test firmware")
        self.config = {"image": "vm/guest.qcow2", "disk_size": "32M", "firmware_vars": str(self.vars), "repositories": {}}
        (self.root / "vm/vm-config.yaml").write_text(yaml.safe_dump(self.config))
        self.lock = {"url": "https://example.invalid/base.qcow2", "sha256": vm.digest(self.base), "size": self.base.stat().st_size}
        (self.root / "vm/image.lock.json").write_text(json.dumps(self.lock))
        self.workspace = vm.Workspace()

    def test_repeated_image_preparation_preserves_disk_and_nvram(self):
        self.workspace.image()
        original = vm.digest(self.workspace.disk)
        (self.root / "vm/OVMF_VARS.fd").write_bytes(b"changed by guest")
        self.workspace.lock["sha256"] = "0" * 64
        self.workspace.config["disk_size"] = "64M"
        with patch.object(vm, "run", side_effect=AssertionError("must not recreate the disk")):
            self.workspace.image()
        self.assertEqual(vm.digest(self.workspace.disk), original)
        self.assertEqual((self.root / "vm/OVMF_VARS.fd").read_bytes(), b"changed by guest")

    def test_existing_disk_is_preserved_without_metadata(self):
        self.workspace.disk.write_bytes(b"existing user disk")
        with patch.object(vm, "run", side_effect=AssertionError("must not touch an existing disk")):
            self.workspace.image()
        self.assertEqual(self.workspace.disk.read_bytes(), b"existing user disk")

    def test_corrupt_download_is_rejected_before_creating_disk(self):
        partial = self.base.with_suffix(".qcow2.part")
        partial.write_bytes(b"x" * self.lock["size"])
        self.base.unlink()
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            self.workspace.download()
        self.assertFalse(self.base.exists())
        self.assertFalse(self.workspace.disk.exists())

    def test_compact_refuses_running_vm(self):
        with patch.object(self.workspace, "pid", return_value=123):
            with patch.object(vm, "run", side_effect=AssertionError("must not touch a live disk")):
                with self.assertRaisesRegex(RuntimeError, "Stop the VM"):
                    self.workspace.compact()

    def test_management_refuses_unverifiable_pid_without_mutation(self):
        self.workspace.image()
        original = vm.digest(self.workspace.disk)
        firmware = (self.root / "vm/OVMF_VARS.fd").read_bytes()
        pidfile = self.state / "qemu.pid"
        actions = [self.workspace.start, self.workspace.stop, lambda: self.workspace.stop(force=True),
                   self.workspace.compact, self.workspace.setup]
        for recorded in ("2147483647", "invalid", str(os.getpid())):
            pidfile.write_text(recorded)
            for action in actions:
                with self.subTest(pid=recorded, action=action), \
                     patch.object(vm, "run") as run, patch.object(vm.os, "kill") as kill, \
                     patch.object(self.workspace, "ssh") as ssh:
                    with self.assertRaisesRegex(RuntimeError, "host terminal"):
                        action()
                    run.assert_not_called()
                    kill.assert_not_called()
                    ssh.assert_not_called()
                    self.assertEqual(pidfile.read_text(), recorded)
        self.assertEqual(vm.digest(self.workspace.disk), original)
        self.assertEqual((self.root / "vm/OVMF_VARS.fd").read_bytes(), firmware)

    def test_compact_preserves_guest_visible_disk_contents(self):
        self.workspace.image()
        subprocess.run(["qemu-io", "-f", "qcow2", "-c", "write -P 0x5a 1M 1M", self.workspace.disk], check=True, capture_output=True)
        snapshot = self.root / "original.qcow2"
        subprocess.run(["qemu-img", "convert", "-O", "qcow2", self.workspace.disk, snapshot], check=True)
        self.workspace.compact()
        subprocess.run(["qemu-img", "compare", snapshot, self.workspace.disk], check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()
