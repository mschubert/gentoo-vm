"""Disk safety tests use tiny real qcow2 files; no VM or network required."""
import importlib.util
import json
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
        # Snakemake removes/rebuilds the ready stamp, not provenance or disk.
        (self.state / "image.ready").unlink()
        with patch.object(vm, "run", side_effect=AssertionError("must not recreate the disk")):
            self.workspace.image()
        self.assertEqual(vm.digest(self.workspace.disk), original)
        self.assertEqual((self.root / "vm/OVMF_VARS.fd").read_bytes(), b"changed by guest")
        self.assertTrue((self.state / "image.ready").exists())

    def test_changed_source_cannot_replace_existing_disk(self):
        self.workspace.image()
        original = vm.digest(self.workspace.disk)
        self.workspace.lock["sha256"] = "0" * 64
        with self.assertRaisesRegex(RuntimeError, "preserved"):
            self.workspace.image()
        self.assertEqual(vm.digest(self.workspace.disk), original)

    def test_unknown_disk_is_never_adopted_or_overwritten(self):
        self.workspace.disk.write_bytes(b"existing user disk")
        with self.assertRaisesRegex(RuntimeError, "provenance"):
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

    def test_missing_submodule_fails_without_cloning_or_starting_vm(self):
        self.workspace.disk.touch()
        vm.KEY.parent.mkdir()
        vm.KEY.touch()
        self.workspace.repos = {"gentoo": {"resolved": self.root / "gentoo"}}
        with patch.object(vm, "run") as run, patch.object(self.workspace, "ssh_config") as ssh_config:
            with self.assertRaisesRegex(RuntimeError, "git submodule update --init --recursive"):
                self.workspace.start()
            run.assert_not_called()
            ssh_config.assert_not_called()
        self.assertFalse((self.root / "gentoo").exists())

    def test_start_configures_repository_mounts_before_returning(self):
        self.workspace.disk.touch()
        vm.KEY.parent.mkdir()
        vm.KEY.touch()
        self.workspace.config["ssh_timeout"] = 1
        qemu_args = ["qemu-system-x86_64", "test"]
        signature = vm.hashlib.sha256(json.dumps(qemu_args).encode()).hexdigest()
        vm.write_json(self.state / "launch.json", signature)
        with patch.object(self.workspace, "pid", return_value=123), \
             patch.object(self.workspace, "ssh_config"), \
             patch.object(self.workspace, "qemu_args", return_value=qemu_args), \
             patch.object(vm.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)), \
             patch.object(self.workspace, "configure") as configure:
            self.workspace.start()
            configure.assert_called_once_with()

    def test_compact_preserves_guest_visible_disk_contents(self):
        self.workspace.image()
        subprocess.run(["qemu-io", "-f", "qcow2", "-c", "write -P 0x5a 1M 1M", self.workspace.disk], check=True, capture_output=True)
        snapshot = self.root / "original.qcow2"
        subprocess.run(["qemu-img", "convert", "-O", "qcow2", self.workspace.disk, snapshot], check=True)
        self.workspace.compact()
        subprocess.run(["qemu-img", "compare", snapshot, self.workspace.disk], check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()
