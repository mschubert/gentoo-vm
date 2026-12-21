"""Forward host Git configuration without copying it into the guest."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from vm.workflow import vm


class GitForwarding(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = self.root / "host"
        self.host.mkdir()
        self.enterContext(patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", clear=True))
        self.git("init", "-q")
        self.workspace = vm.Workspace()

    def git(self, *args, **kwargs):
        return subprocess.run(["git", *args], cwd=self.host, check=True, text=True, capture_output=True, **kwargs)

    def config(self, key, value, *, local=False):
        self.git("config", "--local" if local else "--global", key, value)

    def forwarded(self):
        return dict(entry.split("=", 1) for entry in self.workspace.git_environment(self.host))

    def effective(self):
        environment = self.forwarded()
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
        settings = self.effective()
        self.assertEqual(settings, {"user.name": "Local 'Developer' $(exit 1)",
                                    "user.email": "developer@example.invalid",
                                    "user.signingkey": "key::ssh-ed25519 AAAATEST", "gpg.format": "ssh",
                                    "commit.gpgsign": "true", "tag.gpgsign": "false"})
        self.config("user.name", "Updated Developer", local=True)
        self.assertEqual(self.effective()["user.name"], "Updated Developer")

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
                self.assertEqual(self.effective()["user.signingkey"],
                                 "key::ssh-ed25519 AAAATEST")

    def test_missing_public_key_fails_before_ssh(self):
        self.config("gpg.format", "ssh")
        self.config("user.signingkey", "missing-key")
        with patch.object(vm.os, "execvp") as execute:
            with self.assertRaisesRegex(RuntimeError, "SSH public signing key missing"):
                self.workspace.guest_command(["pkgdev", "commit"], self.host, git=True)
        execute.assert_not_called()
