# Gentoo ebuild development VM

Edit ebuilds on an Arch Linux host and build them in a Gentoo systemd guest
using QEMU/KVM. The guest mounts the host's Git checkouts read-write over 9p.
Build directories, distfiles, binary packages and the installed package database
stay on the guest disk.

## First setup

Check that the host supports KVM and x86-64-v3, the CPU baseline for guest
source builds in [make.conf](vm/portage/make.conf). Review CPU, memory, SSH
port and firmware paths in [vm/vm-config.yaml](vm/vm-config.yaml), then run
from the checkout root.

```sh
yay -S qemu-system-x86 qemu-img edk2-ovmf openssh git curl tar dosfstools mtools python-yaml
export PATH="$PWD/bin:$PATH"
git submodule update --init --recursive
gentoo-vm setup
```

Creating a disk requires network access, even with a cached image. `setup`
looks up Gentoo's latest amd64 cloud-init image and reuses a matching file in
`vm/cache/`. If a download stops partway through, rerun `setup` to resume it.
Before creating the standalone sparse disk, `setup` checks the image size and
SHA256 against Gentoo's HTTPS metadata. It skips OpenPGP verification of the
checksum manifest.

`setup` mounts the repositories, configures Portage and installs
[@ebuild-dev](vm/portage/sets/ebuild-dev), including Git. It then configures Git
and leaves the VM running. Connect with `ssh -F vm/ssh/config gentoo-dev`
(`127.0.0.1:2222` by default). Repeating `setup` on an existing disk skips image
discovery and reuses the SSH key, seed and firmware variables.

## Daily use

Keep this checkout's `bin/` on your `PATH`. Use `gentoo-vm start` after a shutdown,
`gentoo-vm status` to check QEMU and `gentoo-vm stop` for a graceful shutdown.

The `ebuild`, `emerge`, `eselect`, `pkgcheck` and `pkgdev` wrappers run over SSH
as guest root. They require a running VM and preserve arguments, interactive
prompts and exit status. Run these examples from a package directory, replacing
`package-1.ebuild` with your ebuild filename.

```sh
ebuild package-1.ebuild manifest
MAKEOPTS=-j4 ebuild package-1.ebuild clean test
pkgcheck scan .
```

All wrappers call `gentoo-vm exec [OPTIONS] COMMAND [ARGS...]`. Inside a shared
checkout, commands run in the corresponding guest directory under `/var/db/repos/`.
Every invocation forwards `USE`, `FEATURES` and `MAKEOPTS` when set on the host.
Numerical thread limits come from the guest's [make.conf](vm/portage/make.conf).

Put VM options before the command. The `ebuild` wrapper adds `--map-ebuilds`
to translate host `.ebuild` paths. The `pkgdev` wrapper adds `--git` for signing.
Other arguments pass through literally. Use `gentoo-vm exec sh -c '...'` for
shell expressions.

```sh
gentoo-vm exec cat /var/lib/portage/world       # selected packages
gentoo-vm exec cat /var/lib/portage/world_sets  # selected sets
gentoo-vm exec tail -f /var/log/emerge.log
gentoo-vm exec bash
```

**Parallel builds** can run in separate terminals. Choose different packages
or versions to avoid sharing a work directory. Use one `emerge --jobs` invocation
for related installs. Finish builds before syncing, reconfiguring or stopping
the VM. Management commands do not wait for guest commands.

## Repositories and updates

**`emerge --sync` changes the host checkouts.** The guest shares `gentoo`, `guru`
and `sci` (Portage name `science`) along with their Git metadata. Avoid
simultaneous Git operations on the same checkout.

```sh
emerge --sync
emerge --ask --update --deep --newuse --getbinpkg @world
```

`setup` selects `@ebuild-dev` in `world_sets`, so `@world` updates include it
and `emerge --depclean` protects its members. To update just the development
baseline, substitute `@ebuild-dev` for `@world`. `--getbinpkg` requests compatible
binaries and falls back to source builds. Local development packages can be
unsigned.

Sync uses fast-forward-only Git merges. Configuration attaches detached
submodules to a `gentoo-vm` tracking branch at the same commit and preserves
existing branches. Portage skips Git commit signature verification when
syncing the shared Gentoo checkout.

`gentoo-vm exec --git` forwards the host's effective Git name, email and signing
settings, including repository-specific overrides, and enables SSH agent
forwarding for that session. For `pkgdev commit` with SSH signing, load the
matching key into your host agent. Only the public signing key is passed to
Git. Private keys stay on the host.

## Configuration changes

| Changed | How to apply |
| --- | --- |
| [Development package set](vm/portage/sets/ebuild-dev) | Run `gentoo-vm configure`, then update `@world`. Removing an atom leaves installed packages in place. |
| [Build settings](vm/portage/make.conf), [profile masks](vm/portage/profile/use.mask) or [Python interpreter order](vm/python-exec/python-exec.conf) | Run `gentoo-vm configure`. |
| CPU, memory, SSH port or firmware code | Stop and start the VM. |
| Repository exports | Stop and start the VM, then run `gentoo-vm configure`. |
| Disk size or firmware variables template | These apply only to new disks. |

`configure` refreshes settings without installing packages. It also repairs
missing mounts and backs up invalid profiles before applying the fallback
profile. Valid profile links are preserved.

## Maintenance and recovery

- **Disk space.** Both `setup` and `configure` enable the guest's weekly
  `fstrim.timer`. Check allocated host space with `du -h vm/gentoo.qcow2`.
  `gentoo-vm trim` starts the VM if needed and trims the root filesystem immediately.
  For an optional sparse rewrite, stop the VM and run `gentoo-vm compact` with
  spare host disk space.
- **Weekly cleanup.** Before scheduled TRIM, `ebuild-dev-clean.service` removes
  unlocked build trees under `/var/tmp/portage` on the first weekly run after
  seven days without modifications. Save any debug files you want to keep
  elsewhere. Gentoolkit's `eclean-pkg` and `eclean-dist` remove obsolete downloads,
  protecting files modified in the last two weeks and skipping VCS sources.
  Cleanup requires all repository mounts. On existing VMs, run
  `gentoo-vm configure` and update `@ebuild-dev` if `app-portage/gentoolkit` is missing.
- **Startup.** Check `vm/state/console.log`. If a mount is missing, the VM stays
  running so you can run `gentoo-vm configure`. For a guest stuck in firmware,
  `gentoo-vm stop --force` sends SIGTERM to QEMU.
- **PID errors.** Retry from the host terminal. Remove `vm/state/qemu.pid` only
  after confirming QEMU has exited. Guest commands and `configure` use SSH
  directly and can work without host process visibility.
- **Replacement.** Stop the VM and move `vm/gentoo.qcow2`, `vm/OVMF_VARS.fd`,
  `vm/seed.img`, `vm/ssh/` and `vm/state/` together into a secure backup before
  running `gentoo-vm setup`. Keep the backup until the new VM passes your tests.

Run `python -m unittest discover -s vm/tests -v` on the host. The tests use
temporary disks and a local image mirror, so they run offline without KVM.
