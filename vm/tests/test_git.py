"""Forward host Git configuration without copying it into the guest."""
import importlib.util
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("vm_git", Path(__file__).resolve().parents[1] / "workflow/vm.py")
vm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vm)


class GitForwarding(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.host = self.root / "host"
        self.host.mkdir()
        environment = patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(self.root / "host.gitconfig"),
                                             "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.root)}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.git("init", "-q")
        self.workspace = vm.Workspace.__new__(vm.Workspace)
        self.workspace.repos = {}

    def git(self, *args, **kwargs):
        return subprocess.run(["git", *args], cwd=self.host, check=True, text=True, capture_output=True, **kwargs)

    def config(self, key, value, *, local=False):
        self.git("config", "--local" if local else "--global", key, value)

    def forwarded(self):
        with patch.object(vm, "run") as run, patch.object(self.workspace, "upload") as upload:
            self.workspace.guest_command(["pkgdev", "commit"], self.host, git=True)
        upload.assert_not_called()
        command = run.call_args.args[0]
        self.assertIn("-A", command[:-1])
        remote = shlex.split(command[-1])
        self.assertEqual(remote[0], "env")
        self.assertEqual(remote[-2:], ["pkgdev", "commit"])
        return dict(assignment.split("=", 1) for assignment in remote[1:-2])

    def effective(self, environment):
        return {environment[f"GIT_CONFIG_KEY_{i}"]: environment[f"GIT_CONFIG_VALUE_{i}"]
                for i in range(int(environment["GIT_CONFIG_COUNT"]))}

    def test_live_repository_settings_and_public_key_are_forwarded_literally(self):
        self.config("user.name", "Global Developer")
        self.config("user.name", "Local 'Developer' $(exit 1)", local=True)
        self.config("user.email", "developer@example.invalid", local=True)
        self.config("gpg.format", "ssh")
        self.config("commit.gpgsign", "true")
        self.config("credential.helper", "host-only-helper")
        key = self.host / "key with spaces.pub"
        key.write_text("ssh-ed25519 AAAATEST public-comment\n")
        self.config("user.signingkey", key.name, local=True)
        settings = self.effective(self.forwarded())
        self.assertEqual(settings, {"user.name": "Local 'Developer' $(exit 1)",
                                    "user.email": "developer@example.invalid",
                                    "user.signingkey": "key::ssh-ed25519 AAAATEST", "gpg.format": "ssh",
                                    "commit.gpgsign": "true", "tag.gpgsign": "false"})
        self.config("user.name", "Updated Developer", local=True)
        self.assertEqual(self.effective(self.forwarded())["user.name"], "Updated Developer")

    def test_unset_host_settings_override_stale_guest_signing_settings(self):
        guest = self.root / "guest.gitconfig"
        guest.write_text('[user]\nname = Guest\nsigningkey = /missing/key\n'
                         '[gpg]\nformat = ssh\n[commit]\ngpgsign = true\n')
        environment = dict(os.environ, **self.forwarded(), GIT_CONFIG_GLOBAL=str(guest))
        for key, expected in [("gpg.format", "openpgp"), ("commit.gpgsign", "false"),
                              ("tag.gpgsign", "false"), ("user.signingkey", ""), ("user.name", "")]:
            with self.subTest(key=key):
                self.assertEqual(self.git("config", "--get", key, env=environment).stdout.rstrip("\n"), expected)

    def test_ssh_public_key_formats_and_private_key_filename(self):
        self.config("gpg.format", "ssh")
        key = self.host / "signing-key.pub"
        key.write_text("ssh-ed25519 AAAATEST comment\n")
        for value in ("signing-key", "signing-key.pub", str(key), "key::ssh-ed25519 AAAATEST comment",
                      "ssh-ed25519 AAAATEST comment"):
            with self.subTest(value=value):
                self.config("user.signingkey", value)
                self.assertEqual(self.effective(self.forwarded())["user.signingkey"],
                                 "key::ssh-ed25519 AAAATEST")

    def test_missing_public_key_fails_before_ssh(self):
        self.config("gpg.format", "ssh")
        self.config("user.signingkey", "missing-key")
        with patch.object(vm, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "SSH public signing key missing"):
                self.workspace.guest_command(["pkgdev", "commit"], self.host, git=True)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
