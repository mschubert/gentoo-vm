#!/bin/bash
set -euo pipefail

# vm.py configures mounts/profile and refreshes the @ebuild-dev set first.
emerge --update --deep --newuse --getbinpkg @ebuild-dev
command -v clang
command -v llvm-config
command -v eselect
command -v pkgdev
command -v pkgcheck
python3 --version
# TRIM only the guest root filesystem, never the shared host repositories.
fstrim -v /
if [ -d /run/systemd/system ]; then
    systemctl enable --now fstrim.timer
else
    mkdir -p /etc/cron.weekly
    cat > /etc/cron.weekly/ebuild-dev-trim <<'EOF'
#!/bin/sh
exec fstrim /
EOF
    chmod 755 /etc/cron.weekly/ebuild-dev-trim
fi
