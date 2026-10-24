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

mount_share() {
    local tag=$1 target=$2 previous escaped
    mkdir -p "$target"
    # Migrate the earlier /var/db/repos/science mount to the host's sci path.
    while read -r previous; do
        if [ -n "$previous" ] && [ "$previous" != "$target" ] && mountpoint -q "$previous"; then
            umount "$previous"
        fi
    done < <(awk -v tag="$tag" '$1 == tag { print $2 }' /etc/fstab)
    sed -i "\|^$tag |d" /etc/fstab
    escaped=${target// /\\040}
    echo "$tag $escaped 9p trans=virtio,version=9p2000.L,msize=1048576,rw,nofail 0 0" >> /etc/fstab
    if ! mountpoint -q "$target"; then
        if ! mount "$target"; then
            echo "Cannot mount $tag; restart the VM to load the current QEMU shares." >&2
            return 1
        fi
    elif findmnt -n -o OPTIONS --mountpoint "$target" | grep -Eq '(^|,)ro(,|$)'; then
        mount -o remount,rw "$target"
    fi
}

ensure_tracking_branch() {
    local target=$1 branch=gentoo-vm upstream
    if git -C "$target" symbolic-ref --quiet HEAD >/dev/null; then
        return
    fi
    upstream=$(git -C "$target" symbolic-ref --quiet refs/remotes/origin/HEAD) || {
        echo "Detached checkout $target has no origin/HEAD; select a tracking branch before syncing." >&2
        return 1
    }
    if git -C "$target" show-ref --verify --quiet "refs/heads/$branch"; then
        if [ "$(git -C "$target" rev-parse "$branch")" != "$(git -C "$target" rev-parse HEAD)" ]; then
            echo "Existing $branch branch differs from detached HEAD in $target; select a branch manually." >&2
            return 1
        fi
    else
        git -C "$target" branch --no-track "$branch" HEAD
    fi
    git -C "$target" branch --set-upstream-to="$upstream" "$branch"
    # Attach HEAD at its current commit without checking out or resetting files.
    git -C "$target" symbolic-ref HEAD "refs/heads/$branch"
}

main() {
    local name target
    modprobe 9pnet_virtio
    mkdir -p /etc/portage /var/db/repos
    mount_share git_metadata /var/db/repos/.git/modules
    while IFS=$'\t' read -r name target; do
        mount_share "repo_$name" "$target"
        test "$(cat "$target/profiles/repo_name")" = "$name"
        # QEMU writes as the host owner; guest root must trust these exact paths.
        if ! git config --global --get-all safe.directory | grep -Fxq "$target"; then
            git config --global --add safe.directory "$target"
        fi
        ensure_tracking_branch "$target"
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
