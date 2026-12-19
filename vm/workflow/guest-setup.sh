#!/bin/bash
set -euo pipefail

# vm.py configures mounts/profile and refreshes the @ebuild-dev set first.
emerge --select --update --deep --newuse --getbinpkg @ebuild-dev
command -v clang
command -v llvm-config
command -v eselect
command -v pkgdev
command -v pkgcheck
python3 --version
# TRIM only the guest root filesystem, never the shared host repositories.
fstrim -v /
systemctl enable --now fstrim.timer
