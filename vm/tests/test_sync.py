"""Check native Git sync settings and detached submodule handling using local Git."""
import configparser
import importlib.util
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "vm/workflow/guest-configure.sh"
SPEC = importlib.util.spec_from_file_location("vm_sync", ROOT / "vm/workflow/vm.py")
vm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vm)


class NativeSync(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native sync test ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
        self.source = self.root / "upstream"
        self.host = self.root / "workspace"
        for repo in [self.source, self.host]:
            self.git("init", "-b", "master", repo)
            self.git("-C", repo, "config", "user.name", "Test Developer")
            self.git("-C", repo, "config", "user.email", "test@example.invalid")
        (self.source / "upstream-file").write_text("initial\n")
        self.git("-C", self.source, "add", ".")
        self.git("-C", self.source, "commit", "-m", "initial")
        self.git("-C", self.host, "submodule", "add", self.source, "sci")
        self.checkout = self.host / "sci"
        self.git("-C", self.checkout, "checkout", "--detach")
        self.workspace = vm.Workspace.__new__(vm.Workspace)
        self.workspace.repos = {"science": {"resolved": self.checkout}}
        with patch.object(vm, "ROOT", self.host):
            text = self.workspace.repository_configuration()
        self.configuration = configparser.ConfigParser(interpolation=None)
        self.configuration.read_string(text)
        self.sync_env = dict(self.env, **dict(
            assignment.split("=", 1) for assignment in shlex.split(self.configuration["science"]["sync-git-env"])))

    def git(self, *arguments, env=None, check=True):
        return subprocess.run(["git", *map(str, arguments)], env=env or self.env,
                              check=check, text=True, capture_output=True)

    def attach(self, checkout=None):
        return subprocess.run(["bash", "-c", 'source "$1"; ensure_tracking_branch "$2"',
                               "tracking-test", SCRIPT, checkout or self.checkout],
                              env=self.env, text=True, capture_output=True)

    def test_portage_sync_is_enabled_without_destructive_or_shallow_resets(self):
        repo = self.configuration["science"]
        self.assertEqual(repo["location"], "/var/db/repos/sci")
        self.assertEqual(repo["sync-type"], "git")
        self.assertEqual(repo["auto-sync"], "yes")
        self.assertEqual(repo["volatile"], "yes")
        self.assertEqual(repo["sync-depth"], "0")
        self.assertEqual(self.sync_env["GIT_CONFIG_VALUE_0"], "only")

    def test_attaching_detached_head_preserves_staged_and_unstaged_changes(self):
        before = self.git("-C", self.checkout, "rev-parse", "HEAD").stdout
        (self.checkout / "new-file").write_text("staged\n")
        self.git("-C", self.checkout, "add", "new-file")
        (self.checkout / "upstream-file").write_text("local edit\n")
        changes = self.git("-C", self.checkout, "status", "--porcelain").stdout
        result = self.attach()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("-C", self.checkout, "rev-parse", "HEAD").stdout, before)
        self.assertEqual(self.git("-C", self.checkout, "status", "--porcelain").stdout, changes)
        self.assertEqual(self.git("-C", self.checkout, "rev-parse", "--abbrev-ref", "@{upstream}").stdout.strip(), "origin/master")
        self.assertEqual(self.attach().returncode, 0)

    def test_existing_branches_are_retained(self):
        self.git("-C", self.checkout, "switch", "master")
        result = self.attach()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("-C", self.checkout, "branch", "--show-current").stdout.strip(), "master")

    def test_mirrored_submodule_paths_keep_git_metadata_usable(self):
        guest = self.root / "guest/var/db/repos"
        shutil.copytree(self.host / ".git/modules", guest / ".git/modules")
        shutil.copytree(self.checkout, guest / "sci")
        result = self.attach(guest / "sci")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("-C", guest / "sci", "rev-parse", "--show-toplevel").stdout.strip(), str(guest / "sci"))

    def test_configured_git_update_fast_forwards_and_preserves_unrelated_edits(self):
        self.assertEqual(self.attach().returncode, 0)
        (self.checkout / "local-only").write_text("keep me\n")
        (self.source / "upstream-file").write_text("new upstream\n")
        self.git("-C", self.source, "commit", "-am", "upstream change")
        self.git("-C", self.checkout, "fetch", "origin", env=self.sync_env)
        self.git("-C", self.checkout, "merge", "refs/remotes/origin/master", env=self.sync_env)
        self.assertEqual((self.checkout / "upstream-file").read_text(), "new upstream\n")
        self.assertEqual((self.checkout / "local-only").read_text(), "keep me\n")

    def test_configured_git_update_refuses_diverged_history(self):
        self.assertEqual(self.attach().returncode, 0)
        self.git("-C", self.checkout, "config", "user.name", "Test Developer")
        self.git("-C", self.checkout, "config", "user.email", "test@example.invalid")
        (self.checkout / "local-commit").write_text("keep commit\n")
        self.git("-C", self.checkout, "add", "local-commit")
        self.git("-C", self.checkout, "commit", "-m", "local change")
        local_head = self.git("-C", self.checkout, "rev-parse", "HEAD").stdout
        (self.source / "upstream-file").write_text("diverged upstream\n")
        self.git("-C", self.source, "commit", "-am", "upstream change")
        self.git("-C", self.checkout, "fetch", "origin", env=self.sync_env)
        result = self.git("-C", self.checkout, "merge", "refs/remotes/origin/master", env=self.sync_env, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("-C", self.checkout, "rev-parse", "HEAD").stdout, local_head)
        self.assertEqual((self.checkout / "local-commit").read_text(), "keep commit\n")

    def test_sync_refuses_to_overwrite_conflicting_uncommitted_edits(self):
        self.assertEqual(self.attach().returncode, 0)
        before = self.git("-C", self.checkout, "rev-parse", "HEAD").stdout
        (self.checkout / "upstream-file").write_text("local development\n")
        (self.source / "upstream-file").write_text("upstream development\n")
        self.git("-C", self.source, "commit", "-am", "upstream change")
        self.git("-C", self.checkout, "fetch", "origin", env=self.sync_env)
        result = self.git("-C", self.checkout, "merge", "refs/remotes/origin/master", env=self.sync_env, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("-C", self.checkout, "rev-parse", "HEAD").stdout, before)
        self.assertEqual((self.checkout / "upstream-file").read_text(), "local development\n")


if __name__ == "__main__":
    unittest.main()
