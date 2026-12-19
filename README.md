This workspace develops Gentoo ebuilds on an Arch Linux host using a Gentoo QEMU
VM. The VM disk is `vm/gentoo.qcow2`;
generated disks, SSH keys, logs and state are excluded from version control.
The host must provide KVM, and the Gentoo guest uses systemd.

Install the host tools if needed:

```sh
sudo pacman -S qemu-system-x86 qemu-img edk2-ovmf openssh git curl dosfstools mtools python-yaml
```

Add this checkout's `bin/` directory to `$PATH`; all commands below assume it is set.

Edit [vm/vm-config.yaml](vm/vm-config.yaml) for memory, CPU count, SSH port, firmware and
checkout paths, then run from this directory:

```sh
git submodule update --init --recursive
gentoo-vm setup
ssh -F vm/ssh/config gentoo-dev
```

`setup` downloads and verifies the pinned official cloud-init image, creates a
standalone sparse qcow2 disk (80 GiB by default) and fresh UEFI variables,
generates a local Ed25519 SSH key and a NoCloud seed, boots QEMU, waits for
cloud-init, mounts the repositories, and installs the packages in
[vm/portage/sets/ebuild-dev](vm/portage/sets/ebuild-dev). The VM stays running. SSH is forwarded only on
`127.0.0.1:2222` by default, with key authentication and a dedicated known-hosts file.
The private key is `vm/ssh/id_ed25519`; preserve it alongside the disk.

`gentoo-vm start` boots the VM, waits for SSH and checks the configured repository
mounts. The guest uses the fstab entries written during setup. If a mount is
missing, the VM stays running for repair. `gentoo-vm configure` waits for
cloud-init, configures mounts and Portage, and refreshes the baseline package set
without installing packages. Use it after changing repository configuration,
`vm/portage/` or `vm/python-exec/`, or to repair missing mounts or an invalid profile. Valid profile
symlinks are retained; invalid entries are backed up before applying the fallback
`profile` from `vm/vm-config.yaml`.

Changes to CPU, memory, SSH port, firmware code or repository exports require a
VM restart. Repository export changes also require `configure` after restarting.
`disk_size` and the `firmware_vars` template are used when creating a new disk;
changing them does not resize an existing disk or replace its firmware variables.

The VM uses the `gentoo`, `guru`, `sci`, and `mschubert` submodules.
The local `sci` directory has Portage repository name `science`.
Each checkout is exported
through QEMU 9p and mounted read-write at `/var/db/repos/{gentoo,guru,sci,mschubert}`.
Submodule Git metadata is shared at `/var/db/repos/.git/modules`, preserving
the host's relative Git paths without sharing the parent repository's index.
Host edits are immediately available; build directories, distfiles, binary
packages and the installed package database live on the guest disk.
`emerge --sync` uses Portage's native Git backend to update the shared checkouts,
so updates are also visible on the host.
Repos are configured with `volatile = yes` and `sync-depth = 0`; Git merges are
fast-forward-only. Sync does not hard-reset or clean development trees and
reports conflicts/diverged history instead. Avoid simultaneous Git operations
or syncing while an emerge build uses the repositories.

The shared Gentoo development checkout sets
`sync-git-verify-commit-signature = false`, overriding Portage's packaged
Gentoo release-key verification policy. Sync therefore does not authenticate
the top Git commit's OpenPGP signature.

Detached submodules get a `gentoo-vm` tracking branch at the same commit, without
checking out or changing files. Existing branches and upstreams are retained.
Public GitHub syncs use HTTPS without changing the host's remote URLs or sharing
host SSH credentials. Writing manifests/commits through pkgdev now uses these
same shared checkouts and metadata.

Common operations:

```sh
gentoo-vm start
emerge --sync
emerge --ask --update --deep --newuse --getbinpkg @world
emerge --ask --update --deep --newuse --getbinpkg @ebuild-dev  # baseline packages only
ebuild sci/sci-biology/bx-python/bx-python-0.15.1.ebuild manifest
eselect profile list
pkgdev --help
pkgcheck scan .             # run from a package directory
gentoo-vm exec cat /var/lib/portage/world       # selected packages
gentoo-vm exec cat /var/lib/portage/world_sets  # selected sets
gentoo-vm exec bash
gentoo-vm status
gentoo-vm trim              # return guest free blocks to the host
gentoo-vm stop              # graceful shutdown
gentoo-vm compact           # optional offline sparse rewrite; needs spare host space
```

The `emerge`, `ebuild`, `eselect`, `pkgdev`, and `pkgcheck` wrappers execute commands over
SSH in the running VM, preserve arguments and exit status, and support
interactive terminal prompts. They report an error if the VM is stopped.
`emerge` and `ebuild` also forward locally set `FEATURES`, `USE`, and `MAKEOPTS`.
Wrappers and `status` run concurrently. Management commands serialize with each
other but do not wait for guest commands. Finish builds before stopping or
reconfiguring the VM. Use separate package versions or packages for concurrent
ebuild tests to avoid sharing a work directory. Prefer a single `emerge --jobs`
invocation for related installs so they share a dependency graph.

Guest commands and `configure` connect directly over SSH and work even when a
sandbox cannot see the host's QEMU process. VM management requires visibility of
the recorded QEMU PID; if it cannot be verified, run management commands from the
host terminal. After an unclean shutdown, remove a stale `vm/state/qemu.pid`
only after confirming that QEMU has exited.

`gentoo-vm exec COMMAND [ARG ...]` runs an arbitrary command as guest root.
It passes arguments literally. Use `gentoo-vm exec sh -c '...'` for shell syntax.
Only the dedicated wrappers forward build variables or the SSH agent.

When invoked inside a host repository, `ebuild`, `pkgdev`, `pkgcheck` and `gentoo-vm exec` run from
the corresponding directory in `/var/db/repos/`. The `ebuild` wrapper also maps
relative and absolute host ebuild paths into the shared guest repositories.
`configure` copies the host Git name, email and signing settings into a separate
guest Git configuration. For SSH signing it copies only the public key; `pkgdev`
sessions forward your host SSH agent, which must have the matching private key
loaded. Run `gentoo-vm configure` after changing those settings. Private keys
stay on the host; the guest can request signatures while a forwarded session
is active. Other wrappers do not forward the agent.
Gentoo's [standard Git workflow](https://wiki.gentoo.org/wiki/Standard_git_workflow)
describes pkgcheck for QA scanning and pkgdev for development tasks.

`configure` installs `vm/portage/sets/ebuild-dev` as a native Portage set under
`/etc/portage/sets/` and leaves package selections alone. During `setup`,
`emerge --select` records `@ebuild-dev` in `/var/lib/portage/world_sets`.
This includes it in `@world` and protects its members from `emerge --depclean`.
After editing the set, run `gentoo-vm configure`, then update `@world` or just
`@ebuild-dev` to install additions. Removing an atom does not automatically
uninstall it.

The guest's `make.conf` sources a managed copy of [vm/portage/make.conf](vm/portage/make.conf).
If `make.conf` is a directory, the settings go into `90-ebuild-dev` there.
Existing local profile masks are retained in `profile/use.mask/00-local` when
converting a file to a directory. Edit [vm/portage/profile/use.mask](vm/portage/profile/use.mask)
and [vm/python-exec/python-exec.conf](vm/python-exec/python-exec.conf) to change
the managed masks and interpreter order. Run `gentoo-vm configure` to apply edits.
Older VMs retain previous inline settings as local defaults.

Guest configuration enables stable `amd64` and testing `~amd64` keywords, with
Python 3.13, 3.14, and 3.15 targets enabled and 3.14 as the default interpreter
and single target. The example update commands and `setup` use `--getbinpkg` to request
compatible Gentoo binaries, with source builds when necessary. `emerge --sync`
updates repositories; package updates use their current contents.
Local development binpackages can be unsigned; the configured Gentoo binary
repository verifies downloaded package signatures.
Guest builds default `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`,
`NUMEXPR_NUM_THREADS`, and `NUMBA_NUM_THREADS` to one. This limits numerical-library
threads and OpenBLAS's virtual buffer reservations while retaining the kernel's
default memory overcommit policy. Compiler parallelism is controlled separately
by `MAKEOPTS`. The `emerge` and `ebuild` wrappers forward these thread variables
when set locally, for example `OMP_NUM_THREADS=2 ebuild package.ebuild clean test`.

QEMU uses `discard=unmap,detect-zeroes=unmap`. Provisioning runs `fstrim /`, and
the guest's weekly `fstrim.timer` is enabled. `trim` starts the VM if needed and
runs `fstrim /` on demand. Check **allocated** host space with
`du -h vm/gentoo.qcow2`; `ls -lh` reports the file's apparent length, which may
stay large after holes are punched. TRIM preserves the configured virtual capacity
while reducing physical host usage. `compact` requires the VM to be stopped and
rewrites the disk to a sparse temporary file before checking and replacing it.
It does not reduce partitions or filesystem capacity.

The image URL, size and SHA256 are pinned in [vm/image.lock.json](vm/image.lock.json).
The checksum was obtained from Gentoo's HTTPS `.sha256` manifest; this workflow
does not independently verify its OpenPGP signature. `gentoo-vm refresh` explicitly
refreshes that lock from Gentoo's latest-image metadata. Existing disks are never
automatically replaced. To replace the VM, stop it and move the disk plus
`vm/OVMF_VARS.fd`, `vm/seed.img`, `vm/ssh/`, and `vm/state/` into a backup directory,
then run `gentoo-vm setup`. Keep the old disk until the replacement
passes your ebuild tests.

This reproduces provisioning from a pinned base and a declared package set;
package versions follow the host checkouts and available Gentoo binpackages.
Portage logs package operations in `/var/log/emerge.log` in the guest. Repeating
`setup` on an existing disk skips the base image download and reuses the SSH
key, seed and firmware variables. Keep these files together when backing up
the VM. Restore missing files before starting an existing disk.

To prepare the image without booting the VM:

```sh
gentoo-vm download
gentoo-vm key
gentoo-vm seed
gentoo-vm image
```

The download requires network access unless the verified base image is already
cached. Boot and package installation require QEMU networking and localhost
SSH forwarding.

Startup explicitly boots the system disk before other devices. SSH readiness
probes are limited by `ssh_probe_timeout` (10 seconds each) and `ssh_timeout`
(900 seconds overall). `gentoo-vm start` and `gentoo-vm stop` stream the guest's
console output to stdout while waiting, with a copy in `vm/state/console.log`.
Cursor-position queries are filtered from stdout so the host terminal does not
inject replies into your shell; the saved console log is unchanged.
Individual SSH probe errors are shown only if the overall readiness deadline
is reached. For a VM stuck in firmware before Linux
starts, use `gentoo-vm stop --force` and then `gentoo-vm start`.
`stop --force` terminates QEMU with SIGTERM; use normal `stop` for a running OS.

Validation commands:

```sh
python -m unittest discover -s vm/tests -v
```
