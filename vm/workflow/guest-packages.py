#!/usr/bin/env python3
"""Refresh the baseline set without installing anything or altering emerge flags."""
from pathlib import Path

from portage._sets.files import WorldSelectedSetsSet
from portage.util import write_atomic


def main():
    directory = Path("/etc/portage/sets")
    directory.mkdir(parents=True, exist_ok=True)
    write_atomic(str(directory / "ebuild-dev"), Path("/root/ebuild-dev-packages").read_text())
    Path("/var/lib/portage").mkdir(parents=True, exist_ok=True)
    selected = WorldSelectedSetsSet("/")
    selected.lock()
    try:
        selected.load()
        if "@ebuild-dev" not in selected:
            selected.add("@ebuild-dev")
    finally:
        selected.unlock()


if __name__ == "__main__":
    main()
