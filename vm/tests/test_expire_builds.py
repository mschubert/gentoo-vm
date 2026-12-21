"""Exercise build expiry in a temporary tree without installing Portage on the host."""
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from vm.workflow.expire_builds import expire_builds


class ExpireBuilds(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.build = self.root / "dev-test/example-1"
        (self.build / "build-info").mkdir(parents=True)
        (self.build / "temp").mkdir()
        self.log = self.build / "temp/build.log"
        self.log.touch()
        self.locks = Mock()
        self.enterContext(patch.dict(sys.modules, {
            "portage.exception": SimpleNamespace(TryAgain=BlockingIOError, DirectoryNotFound=FileNotFoundError),
            "portage.locks": self.locks,
            "portage.versions": SimpleNamespace(catpkgsplit=lambda cpv: cpv.endswith("-1")),
        }))

    def age(self, days=8):
        past = time.time() - days * 86400
        for path in self.root.rglob("*"):
            os.utime(path, (past, past), follow_symlinks=False)

    def test_only_old_builds_are_removed_without_following_links(self):
        local = self.root / "dev-test/unrelated-1"
        local.mkdir()
        (self.build / "files").symlink_to(local)
        (self.root / "dev-test/linked-1").symlink_to(self.build)
        self.age()
        expire_builds(self.root)
        self.assertFalse(self.build.exists())
        self.assertTrue(local.exists())
        self.assertTrue((self.root / "dev-test/linked-1").is_symlink())
        self.locks.lockdir.assert_called_once_with(str(self.build), flags=os.O_NONBLOCK)
        self.locks.unlockdir.assert_called_once_with(self.locks.lockdir.return_value)

    def test_recent_build_or_nested_change_keeps_the_whole_tree(self):
        self.age(days=6)
        expire_builds(self.root)
        self.assertTrue(self.log.exists())
        self.age()
        self.log.write_text("new output")
        expire_builds(self.root)
        self.assertTrue(self.log.exists())
        self.assertTrue((self.build / "build-info").is_dir())

    def test_locked_build_is_skipped(self):
        self.age()
        self.locks.lockdir.side_effect = BlockingIOError
        expire_builds(self.root)
        self.assertTrue(self.log.exists())
        self.locks.unlockdir.assert_not_called()
