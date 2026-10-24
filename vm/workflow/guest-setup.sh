#!/bin/bash
set -euo pipefail

# QEMU exports each checkout independently; root in the guest never needs to
# traverse the host workspace. 9p needs no privileged host mount or daemon.
modprobe 9pnet_virtio
mkdir -p /etc/portage/sets
while read -r name; do
    target="/var/db/repos/$name"
    mkdir -p "$target"
    # Replace only entries owned by this workflow.
    sed -i "\|^repo_$name |d" /etc/fstab
    echo "repo_$name $target 9p trans=virtio,version=9p2000.L,msize=1048576,ro,nofail 0 0" >> /etc/fstab
    mountpoint -q "$target" || mount "$target"
    test "$(cat "$target/profiles/repo_name")" = "$name"
done < /root/ebuild-dev-repositories
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload
fi

# Disable old image repo definitions so they cannot sync over shared checkouts.
# Keep their contents for inspection rather than deleting them.
if [ ! -f /etc/portage/.ebuild-dev-configured ]; then
    if [ -e /etc/portage/repos.conf ]; then
        mv /etc/portage/repos.conf /etc/portage/repos.conf.image-backup
    fi
    mkdir -p /etc/portage/repos.conf
    touch /etc/portage/.ebuild-dev-configured
fi
install -m 644 /root/ebuild-dev-repos.conf /etc/portage/repos.conf/ebuild-dev.conf
install -m 644 /root/ebuild-dev-packages /etc/portage/sets/ebuild-dev
# Preserve this set during emerge --depclean and @world updates.
emerge --noreplace --getbinpkg @ebuild-dev
emerge --update --deep --newuse --getbinpkg @ebuild-dev
command -v clang
command -v llvm-config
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
