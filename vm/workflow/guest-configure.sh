#!/bin/bash
set -euo pipefail

ensure_profile() {
    local link=$1 target=$2
    # Restoring repository mounts can make an existing profile valid again.
    # Preserve valid custom profiles rather than silently switching ABIs.
    if [ -L "$link" ] && [ -d "$link" ]; then
        return
    fi
    if [ ! -d "$target" ]; then
        echo "Profile does not exist in the mounted Gentoo repository: $target" >&2
        return 1
    fi
    if [ -e "$link" ] || [ -L "$link" ]; then
        mv -- "$link" "$link.before-ebuild-dev.$(date +%s%N)"
    fi
    ln -s -- "$target" "$link"
}

main() {
    local name target
    modprobe 9pnet_virtio
    mkdir -p /etc/portage /var/db/repos
    while read -r name; do
        target="/var/db/repos/$name"
        mkdir -p "$target"
        # Replace only mount entries owned by this workflow.
        sed -i "\|^repo_$name |d" /etc/fstab
        echo "repo_$name $target 9p trans=virtio,version=9p2000.L,msize=1048576,ro,nofail 0 0" >> /etc/fstab
        mountpoint -q "$target" || mount "$target"
        test "$(cat "$target/profiles/repo_name")" = "$name"
    done < /root/ebuild-dev-repositories
    if [ -d /run/systemd/system ]; then
        systemctl daemon-reload
    fi

    # Preserve the image's original configuration outside repos.conf.
    if [ ! -f /etc/portage/.ebuild-dev-configured ]; then
        if [ -e /etc/portage/repos.conf ]; then
            mv /etc/portage/repos.conf "/etc/portage/repos.conf.before-ebuild-dev.$(date +%s%N)"
        fi
        mkdir -p /etc/portage/repos.conf
        touch /etc/portage/.ebuild-dev-configured
    fi
    install -m 644 /root/ebuild-dev-repos.conf /etc/portage/repos.conf/ebuild-dev.conf
    ensure_profile /etc/portage/make.profile "/var/db/repos/gentoo/profiles/$1"
    test -n "$(portageq envvar ARCH)"
    printf 'Portage profile: %s\n' "$(readlink -f /etc/portage/make.profile)"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi
