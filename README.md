This workspace develops Gentoo ebuilds on an Arch Linux host using a Gentoo QEMU
VM. The VM disk is `vm/gentoo.qcow2`;
generated disks, SSH keys, logs and state are excluded from version control.

Install the host tools if needed:

```sh
sudo pacman -S qemu-system-x86 qemu-img edk2-ovmf openssh git curl dosfstools mtools python-yaml snakemake
```

Edit [vm/vm-config.yaml](vm/vm-config.yaml) for memory, CPU count, SSH port, firmware and
checkout paths, then run from this directory:

```sh
git submodule update --init --recursive
snakemake --cores 1 setup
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
The VM workflow requires the checkouts to exist and never clones, pulls, or
resets them. The local `sci` directory has Portage repository name `science`.
Each checkout is exported
through QEMU 9p and mounted read-only at `/var/db/repos/{gentoo,guru,science,mschubert}`.
Host edits are immediately available; build directories, distfiles, binary
packages and the installed package database live on the guest disk. Portage
automatic repository syncing is disabled. Update/switch the host checkouts
yourself; the VM never resets or pulls your working trees. To generate Manifests
from the guest, copy the ebuild to a writable guest overlay first, or generate
them using host tools.

After pulling inside a submodule, use `git add gentoo guru sci mschubert` in
the parent repository to stage the updated commit pointers. Commit those
pointers when you want other clones to use the same revisions. Local edits
remain visible to the VM immediately.

Common operations:

```sh
snakemake --cores 1 start
snakemake --cores 1 update_packages   # update every atom in vm/packages.txt and dependencies
snakemake --cores 1 trim              # return guest free blocks to the host
snakemake --cores 1 stop              # graceful shutdown
snakemake --cores 1 compact           # optional offline sparse rewrite; needs spare host space
snakemake --cores 1 status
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
new additions into an existing VM with `bin/gentoo-vm update` (or the Snakemake
`update_packages` rule). Gentoo's [standard Git workflow](https://wiki.gentoo.org/wiki/Standard_git_workflow)
recommends pkgcheck for QA scanning and pkgdev for development tasks.

When invoked inside a host repository, `pkgdev` and `pkgcheck` run from the
corresponding directory in `/var/db/repos/` (including `sci` → `science`). For
example, run `pkgcheck scan .` from a package directory. These wrappers retain
the read-only repository mounts: writing manifests or commits requires a
writable checkout in the guest. Git-based operations also need a checkout with
its Git metadata available; the host submodules' parent `.git/` is not shared.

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
list does not automatically uninstall it. This rule updates the development
packages and their dependencies; a whole-system update is a separate operation.

QEMU uses `discard=unmap,detect-zeroes=unmap`. Provisioning and package updates
run `fstrim /`, and the guest's weekly `fstrim.timer` is enabled. An OpenRC
image instead gets a weekly cron script. `trim` runs it on demand. Check **allocated** host space with
`du -h vm/gentoo.qcow2`; `ls -lh` reports the file's apparent length, which may
stay large after holes are punched. TRIM keeps the virtual capacity at 80 GiB
while reducing physical host usage. `compact` requires the VM to be stopped and
rewrites the disk to a sparse temporary file before checking and replacing it.
It does not reduce partitions or filesystem capacity. It refuses a running VM.

The image URL, size and SHA256 are pinned in [vm/image.lock.json](vm/image.lock.json).
The checksum was obtained from Gentoo's HTTPS `.sha256` manifest; this workflow
does not independently verify its OpenPGP signature. `refresh_image` explicitly
refreshes that lock from Gentoo's latest-image metadata. Existing disks are never
automatically replaced. To replace one, stop QEMU, archive the disk plus
`vm/OVMF_VARS.fd`, `vm/seed.img`, `vm/ssh/`, and `vm/state/`, remove the archived
state directory from its original location, choose a new image path in
`vm/vm-config.yaml`, and run `setup` again. Keep the old disk until the replacement
passes your ebuild tests.

This reproduces provisioning from a pinned base and a declared package set;
package versions follow the host checkouts and available Gentoo binpackages.
`vm/state/provisioned.json` and `vm/state/last-update.json` record
repository commits and update inventory. Preserve checkout commits and local
diffs as well if you need to reproduce a specific package build. The mutable
disk is deliberately not a Snakemake output, so a failed job cannot delete it.

For offline preparation only:

```sh
snakemake --cores 1 image
```

This creates the verified disk, SSH key and seed without booting or cloning
repositories. QEMU prefers KVM when `/dev/kvm` is accessible, otherwise uses
software emulation. Boot and package installation require an environment that
allows QEMU networking and localhost SSH forwarding. Inspect
`vm/state/console.log` if SSH does not become ready. After a VM configuration
change, stop the running guest before running `setup` again.

Validation commands:

```sh
python -m unittest discover -s vm/tests -v
snakemake --cores 1 --dry-run
```

If running inside a sandbox with a read-only home cache, prefix Snakemake with
`XDG_CACHE_HOME=/tmp/gentoo-snakemake-cache`.
