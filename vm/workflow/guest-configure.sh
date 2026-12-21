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

register_share() {
    local fstab=$1 tag=$2 target=$3 escaped
    mkdir -p "$target"
    sed -i "\|^$tag |d" "$fstab"
    escaped=${target// /\\040}
    echo "$tag $escaped 9p trans=virtio,version=9p2000.L,msize=1048576,rw,nofail 0 0" >> "$fstab"
}

mount_share() {
    local target=$1
    if ! mountpoint -q "$target" && ! mount "$target"; then
        echo "Cannot mount $target; restart the VM to load the current QEMU shares." >&2
        return 1
    fi
}

configure_mounts() {
    local fstab=$1 repositories=$2 metadata=$3 name target
    # Drop generated mounts for removed exports as well as current ones.
    sed -Ei '\|^repo_[a-zA-Z0-9_-]+ /var/db/repos/[^ ]+ 9p trans=virtio,version=9p2000\.L,msize=1048576,rw,nofail 0 0$|d' "$fstab"
    register_share "$fstab" git_metadata "$metadata"
    while IFS=$'\t' read -r name target; do
        register_share "$fstab" "repo_$name" "$target"
    done < "$repositories"

    # Let systemd regenerate all mount units before mount reads the new fstab.
    systemctl daemon-reload
    mount_share "$metadata"
    while IFS=$'\t' read -r name target; do
        mount_share "$target"
        test "$(cat "$target/profiles/repo_name")" = "$name"
    done < "$repositories"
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

install_settings() {
    local src=$1 etc=$2 original
    local conf="$etc/portage/make.conf" mask="$etc/portage/profile/use.mask"
    local fragment="$etc/portage/ebuild-dev.conf"
    if [[ -d $conf ]]; then
        install -m644 "$src/portage/make.conf" "$conf/90-ebuild-dev"
    else
        install -Dm644 "$src/portage/make.conf" "$fragment"
        if ! grep -Fxq "source $fragment" "$conf" 2>/dev/null; then
            printf '\nsource %s\n' "$fragment" >> "$conf"
        fi
    fi

    # Portage accepts a directory here. Preserve any existing local masks.
    if [[ -f $mask ]]; then
        original="$mask.before-ebuild-dev.$(date +%s%N)"
        mv -- "$mask" "$original"
        mkdir "$mask"
        mv -- "$original" "$mask/00-local"
    fi
    install -Dm644 "$src/portage/profile/use.mask" "$mask/90-ebuild-dev"
    install -Dm644 "$src/python-exec/python-exec.conf" "$etc/python-exec/python-exec.conf"
    install -Dm644 "$src/portage/sets/ebuild-dev" "$etc/portage/sets/ebuild-dev"
}

install_maintenance() {
    local src=$1 root=${2%/}
    install -Dm644 "$src/workflow/expire_builds.py" "$root/usr/local/libexec/ebuild-dev/expire_builds.py"
    # Skip cache cleanup if a missing checkout would make its downloads look obsolete
    local unit="$root/etc/systemd/system/ebuild-dev-clean.service" name target
    install -Dm644 "$src/workflow/ebuild-dev-clean.service" "$unit"
    mkdir -p "$unit.d"
    {
        echo '[Unit]'
        while IFS=$'\t' read -r name target; do
            printf 'ConditionPathIsMountPoint=%s\n' "${target//%/%%}"
        done < "$src/repositories"
    } > "$unit.d/repositories.conf"
}

configure_git() {
    local repositories=$1 name target
    if ! command -v git >/dev/null; then
        echo "Git is missing in the guest. Run gentoo-vm setup to install @ebuild-dev." >&2
        return 1
    fi
    while IFS=$'\t' read -r name target; do
        # QEMU writes as the host owner; guest root must trust these exact paths.
        if ! git config --global --fixed-value --get-all safe.directory "$target" >/dev/null; then
            git config --global --add safe.directory "$target"
        fi
        ensure_tracking_branch "$target"
    done < "$repositories"
}

configure_portage() {
    modprobe 9pnet_virtio
    mkdir -p /etc/portage /var/db/repos
    configure_mounts /etc/fstab repositories /var/db/repos/.git/modules

    # Preserve the image's original configuration outside repos.conf.
    if [ ! -f /etc/portage/.ebuild-dev-configured ]; then
        if [ -e /etc/portage/repos.conf ]; then
            mv /etc/portage/repos.conf "/etc/portage/repos.conf.before-ebuild-dev.$(date +%s%N)"
        fi
        mkdir -p /etc/portage/repos.conf
        touch /etc/portage/.ebuild-dev-configured
    fi
    install -m 644 repos.conf /etc/portage/repos.conf/ebuild-dev.conf
    ensure_profile /etc/portage/make.profile "/var/db/repos/gentoo/profiles/$1"
    install_settings . /etc
    test -n "$(portageq envvar ARCH)"
    printf 'Portage profile: %s\n' "$(readlink -f /etc/portage/make.profile)"
}

install_packages() {
    emerge --select --update --deep --newuse --getbinpkg @ebuild-dev
    command -v clang
    command -v llvm-config
    command -v eselect
    command -v pkgdev
    command -v pkgcheck
    python3 --version
    # TRIM only the guest root filesystem, never the shared host repositories.
    fstrim -v /
}

main() {
    local mode=$1 profile=$2
    configure_portage "$profile"
    # A fresh cloud image may lack Git until emerge installs @ebuild-dev
    if [[ $mode == setup ]]; then
        install_packages
    fi
    configure_git repositories
    install_maintenance . /
    systemctl enable ebuild-dev-clean.service
    systemctl enable --now fstrim.timer
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    main "$@"
fi
