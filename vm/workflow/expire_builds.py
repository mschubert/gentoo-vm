"""Expire inactive Portage build trees without interrupting concurrent builds."""
import os
from pathlib import Path
import shutil
import stat
import time


def inactive(path, cutoff, device):
    # Check the whole tree, including logs and intermediate files, without following links
    info = path.lstat()
    if info.st_dev != device or info.st_mtime > cutoff:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return True
    return all(inactive(child, cutoff, device) for child in path.iterdir())


def expire_builds(root):
    from portage.exception import DirectoryNotFound, TryAgain
    from portage.locks import lockdir, unlockdir
    from portage.versions import catpkgsplit

    cutoff = time.time() - 7 * 86400
    if root.is_symlink() or not root.is_dir():
        return
    device = root.stat().st_dev
    for category in root.iterdir():
        if category.name.startswith(".") or category.is_symlink() or not category.is_dir() or category.is_mount():
            continue
        for build in category.glob("*"):
            if not catpkgsplit(f"{category.name}/{build.name}") or build.is_symlink() or build.is_mount():
                continue
            if not (build / "temp").is_dir() or not (build / "build-info").is_dir():
                continue
            # Use Portage's own nonblocking build lock through the check and removal
            try:
                lock = lockdir(str(build), flags=os.O_NONBLOCK)
            except (TryAgain, DirectoryNotFound):
                continue
            try:
                if build.is_dir() and not build.is_symlink() and inactive(build, cutoff, device):
                    print(f"Removing inactive build {build}", flush=True)
                    shutil.rmtree(build)
            finally:
                unlockdir(lock)


if __name__ == "__main__":
    expire_builds(Path("/var/tmp/portage"))
