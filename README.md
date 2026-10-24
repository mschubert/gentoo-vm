This workspace develops Gentoo ebuilds on an Arch Linux host using a Gentoo QEMU
VM. The VM disk is `vm/gentoo.qcow2`;
generated disks, SSH keys, logs and state are excluded from version control.

Install the host tools if needed:

```sh
sudo pacman -S qemu-system-x86 qemu-img edk2-ovmf openssh git curl dosfstools mtools python-yaml
```

Edit [vm/vm-config.yaml](vm/vm-config.yaml) for memory, CPU count, SSH port, firmware and
checkout paths, then run from this directory:

```sh
git submodule update --init --recursive
bin/gentoo-vm setup
ssh -F vm/ssh/config gentoo-dev
```

`setup` downloads and verifies the pinned official cloud-init image, creates a
standalone sparse 80 GiB qcow2 disk and fresh UEFI variables, generates a local
Ed25519 SSH key and a NoCloud seed, boots QEMU, waits
for cloud-init, mounts the repositories, and installs the packages in
[vm/packages.txt](vm/packages.txt). The VM stays running. SSH is forwarded only on
`127.0.0.1:2222`, with key authentication and a dedicated known-hosts file.
The private key is `vm/ssh/id_ed25519`; preserve it alongside the disk.

The `gentoo`, `guru`, `sci`, and `mschubert` checkouts are Git submodules whose
commits are recorded by the parent repository. Clone this workspace with
`git clone --recurse-submodules`, or initialize them using the command above.
The VM workflow requires the checkouts to exist and does not clone them.
The local `sci` directory has Portage repository name `science`.
Each checkout is exported
through QEMU 9p and mounted read-write at `/var/db/repos/{gentoo,guru,sci,mschubert}`.
Submodule Git metadata is shared at `/var/db/repos/.git/modules`, preserving
the host's relative Git paths without sharing the parent repository's index.
Host edits are immediately available; build directories, distfiles, binary
packages and the installed package database live on the guest disk. Portage
repository syncing uses Portage's native Git backend. `emerge --sync` fetches
and fast-forwards the shared checkouts, so updates are also visible on the host.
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

After pulling inside a submodule, use `git add gentoo guru sci mschubert` in
the parent repository to stage the updated commit pointers. Commit those
pointers when you want other clones to use the same revisions. Local edits
remain visible to the VM immediately.

Common operations:

```sh
bin/gentoo-vm start
emerge --sync
emerge --ask --update --deep --newuse --getbinpkg @world
emerge --ask --update --deep --newuse --getbinpkg @ebuild-dev  # baseline packages only
bin/gentoo-vm trim              # return guest free blocks to the host
bin/gentoo-vm stop              # graceful shutdown
bin/gentoo-vm compact           # optional offline sparse rewrite; needs spare host space
bin/gentoo-vm status
```

The executable wrappers in `bin/` also work from other directories:

```sh
./bin/gentoo-vm start
./bin/gentoo-vm configure  # repair mounts/profile in an already-running VM
./bin/gentoo-vm status
./bin/emerge --ask --verbose dev-lang/python
./bin/eselect profile list
./bin/pkgdev --help
./bin/pkgcheck --help
```

`gentoo-vm` passes its arguments to `vm/workflow/vm.py`. The `emerge`, `eselect`,
`pkgdev`, and `pkgcheck` wrappers execute their commands over SSH in the running
VM, preserve arguments and exit status, and support interactive terminal
prompts. They report an error if the VM is stopped. Add this workspace's `bin/`
directory to your `PATH` to invoke the wrappers by name.

`eselect`, `pkgdev`, and `pkgcheck` are included in `vm/packages.txt`. Install
new additions with `emerge --update @world` or `emerge --update @ebuild-dev`.
The wrapper refreshes the package set and its membership in `@world` before
forwarding the original emerge arguments unchanged, including `--sync`.
`--sync` updates repository metadata; package installation remains a separate
`--update` operation.
There is no `gentoo-vm update` action. Gentoo's [standard Git workflow](https://wiki.gentoo.org/wiki/Standard_git_workflow)
recommends pkgcheck for QA scanning and pkgdev for development tasks.

When invoked inside a host repository, `pkgdev` and `pkgcheck` run from the
corresponding directory in `/var/db/repos/` (the Portage name `science` uses the
`sci` directory). For example, run `pkgcheck scan .` from a package directory.
Configure your Git author identity and any signing credentials inside the guest
before creating commits; host credentials are not shared.

After upgrading from read-only shares, restart the VM once to activate the
writable repositories and Git metadata export:

```sh
bin/gentoo-vm stop
bin/gentoo-vm start
emerge --sync
```

`gentoo-vm start` waits for cloud-init, mounts the repositories, and configures
Portage before returning. `configure` repeats those steps in a running VM
without installing packages. If Portage reports a missing Gentoo repository or
invalid profile, run `bin/gentoo-vm configure`, then retry emerge. A valid
profile symlink is retained; a missing or invalid profile is repaired using
`profile` in `vm/vm-config.yaml`. Existing invalid profile files/directories
are backed up beside `make.profile` before replacement.

Package atoms are installed as the Portage set `@ebuild-dev`, recorded in
`@world` so `emerge --depclean` preserves them. Package updates prefer compatible
Gentoo binaries and build from source when necessary. They use the current local
repository contents; they do not sync or change host Git checkouts. Changing the
package list and running `setup` updates the guest. Removing an atom from the
list does not automatically uninstall it. Updating `@ebuild-dev` updates the development
packages and their dependencies; use `@world` for a whole-system update.

QEMU uses `discard=unmap,detect-zeroes=unmap`. Provisioning runs `fstrim /`, and
the guest's weekly `fstrim.timer` is enabled. An OpenRC
image instead gets a weekly cron script. `trim` runs it on demand. Check **allocated** host space with
`du -h vm/gentoo.qcow2`; `ls -lh` reports the file's apparent length, which may
stay large after holes are punched. TRIM keeps the virtual capacity at 80 GiB
while reducing physical host usage. `compact` requires the VM to be stopped and
rewrites the disk to a sparse temporary file before checking and replacing it.
It does not reduce partitions or filesystem capacity. It refuses a running VM.

The image URL, size and SHA256 are pinned in [vm/image.lock.json](vm/image.lock.json).
The checksum was obtained from Gentoo's HTTPS `.sha256` manifest; this workflow
does not independently verify its OpenPGP signature. `bin/gentoo-vm refresh` explicitly
refreshes that lock from Gentoo's latest-image metadata. Existing disks are never
automatically replaced. To replace one, stop QEMU, archive the disk plus
`vm/OVMF_VARS.fd`, `vm/seed.img`, `vm/ssh/`, and `vm/state/`, remove the archived
state directory from its original location, choose a new image path in
`vm/vm-config.yaml`, and run `setup` again. Keep the old disk until the replacement
passes your ebuild tests.

This reproduces provisioning from a pinned base and a declared package set;
package versions follow the host checkouts and available Gentoo binpackages.
`vm/state/provisioned.json` records initial repository commits; Portage logs
package operations in `/var/log/emerge.log` in the guest. Preserve checkout commits and local
diffs as well if you need to reproduce a specific package build. Repeating
`setup` preserves the existing disk and firmware variables; an image provenance
mismatch is rejected rather than replacing the disk.

For offline preparation only:

```sh
bin/gentoo-vm download
bin/gentoo-vm key
bin/gentoo-vm seed
bin/gentoo-vm image
```

This creates the verified disk, SSH key and seed without booting or cloning
repositories. QEMU prefers KVM when `/dev/kvm` is accessible, otherwise uses
software emulation. Boot and package installation require an environment that
allows QEMU networking and localhost SSH forwarding. Inspect
`vm/state/console.log` if SSH does not become ready. After a VM configuration
change, stop the running guest before running `setup` again.

Startup explicitly boots the system disk before other devices. SSH readiness
probes are limited by `ssh_probe_timeout` (10 seconds each) and `ssh_timeout`
(900 seconds overall). `gentoo-vm start` and `gentoo-vm stop` stream the guest's
console output to stdout while waiting, with a copy in `vm/state/console.log`.
Cursor-position queries are filtered from stdout so the host terminal does not
inject replies into your shell; the saved console log is unchanged.
Individual SSH probe errors are shown only if the overall readiness deadline
is reached. For a VM stuck in firmware before Linux
starts, use `bin/gentoo-vm stop --force` and then `bin/gentoo-vm start`.
`stop --force` terminates QEMU with SIGTERM; use normal `stop` for a running OS.

Validation commands:

```sh
python -m unittest discover -s vm/tests -v
```
