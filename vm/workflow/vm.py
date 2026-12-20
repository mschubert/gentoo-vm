#!/usr/bin/env python3
"""Unprivileged QEMU lifecycle and provisioning for the local ebuild workspace."""
import argparse
import codecs
import configparser
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

import yaml

ROOT = Path(__file__).resolve().parents[2]
VM = ROOT / "vm"
STATE = VM / "state"
KEY = VM / "ssh/id_ed25519"
AUTOBUILDS = "https://distfiles.gentoo.org/releases/amd64/autobuilds/"
GUEST_COMMANDS = ("emerge", "ebuild", "eselect", "pkgdev", "pkgcheck", "exec")


def run(args, **kwargs):
    return subprocess.run([str(a) for a in args], check=True, **kwargs)


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _latest_image():
    def fetch(url):
        return run(["curl", "-fsSL", "--retry", "3", url], stdout=subprocess.PIPE, text=True).stdout

    latest = fetch(AUTOBUILDS + "latest-di-amd64-cloudinit.txt")
    match = re.search(r"^(\d{8}T\d{6}Z)/(di-amd64-cloudinit-\1\.qcow2) ([1-9]\d*)$", latest, re.M)
    if not match:
        raise RuntimeError("Could not parse Gentoo latest image metadata")
    stamp, filename, size = match.groups()
    url = f"{AUTOBUILDS}{stamp}/{filename}"
    sums = fetch(url + ".sha256")
    checksum = re.search(r"^([0-9a-f]{64})  " + re.escape(filename) + r"$", sums, re.M)
    if not checksum:
        raise RuntimeError(f"Could not find SHA256 for {filename}")
    return url, int(size), checksum[1]


def _base_image():
    url, size, checksum = _latest_image()
    base = VM / "cache" / url.rsplit("/", 1)[1]
    partial = base.with_suffix(".qcow2.part")
    print(f"Preparing Gentoo cloud image: {base.name}", flush=True)
    if base.is_file() and base.stat().st_size == size and digest(base) == checksum:
        source = base
    else:
        base.parent.mkdir(parents=True, exist_ok=True)
        if partial.exists() and partial.stat().st_size > size:
            partial.unlink()
        if not partial.exists() or partial.stat().st_size < size:
            progress = "--progress-bar" if sys.stderr.isatty() else "--silent"
            run(["curl", "-fSL", progress, "--retry", "3", "--continue-at", "-", "--output", partial, url])
        if partial.stat().st_size != size or digest(partial) != checksum:
            partial.unlink()
            raise RuntimeError("Image checksum/size mismatch; discarded incomplete download")
        source = partial
    info = json.loads(run(["qemu-img", "info", "--output=json", source], capture_output=True).stdout)
    if info["format"] != "qcow2" or info.get("backing-filename"):
        raise RuntimeError("Expected a standalone qcow2 image")
    if source == partial:
        partial.replace(base)
    return base


def guest_repository(repo):
    # Mirror paths so submodule gitdir/core.worktree references resolve in both
    # the host and guest, including Portage's science repo in the sci directory.
    relative = repo["resolved"].relative_to(ROOT)
    return Path("/var/db/repos") / relative


@contextmanager
def console_output(from_start=False):
    console = STATE / "console.log"
    position = 0 if from_start or not console.exists() else console.stat().st_size
    finished = threading.Event()
    output = sys.stdout

    def follow():
        nonlocal position
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        # A log viewer cannot route terminal replies back to the guest. Avoid
        # triggering cursor reports that would instead land in the host's stdin.
        cursor_query = "\x1b[6n"
        while True:
            final = finished.is_set()
            try:
                with console.open("rb") as log:
                    if log.seek(0, os.SEEK_END) < position:
                        position = 0
                    log.seek(position)
                    data = log.read()
                    position = log.tell()
            except FileNotFoundError:
                data = b""
            text = (pending + decoder.decode(data, final=final)).replace(cursor_query, "")
            end = len(text)
            if not final:
                for length in range(len(cursor_query) - 1, 0, -1):
                    if text.endswith(cursor_query[:length]):
                        end -= length
                        break
            pending = text[end:]
            text = text[:end]
            if text:
                output.write(text)
                output.flush()
            if final:
                return
            finished.wait(0.1)

    follower = threading.Thread(target=follow, daemon=True)
    follower.start()
    try:
        yield
    finally:
        finished.set()
        follower.join()


class Workspace:
    def __init__(self):
        self.config = yaml.safe_load((VM / "vm-config.yaml").read_text())
        self.disk = (ROOT / self.config["image"]).resolve()
        self.repos = self.config["repositories"]
        for name, repo in self.repos.items():
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
                raise ValueError(f"Invalid repository name: {name}")
            repo["resolved"] = (ROOT / repo["path"]).resolve()
            if not repo["resolved"].is_relative_to(ROOT):
                raise RuntimeError(f"Repository {name} must be a submodule inside {ROOT}")

    def _prepare_key(self):
        if self.disk.exists() and not KEY.is_file():
            raise RuntimeError("SSH private key missing; restore vm/ssh/id_ed25519 from your backup")
        KEY.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        KEY.parent.chmod(0o700)
        if not KEY.exists():
            run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "gentoo-ebuild-dev", "-f", KEY])
        KEY.chmod(0o600)
        # Repair a missing public half without replacing an existing private key.
        KEY.with_suffix(".pub").write_bytes(run(["ssh-keygen", "-y", "-f", KEY], capture_output=True).stdout)

    def ssh_config(self):
        (VM / "ssh").mkdir(parents=True, exist_ok=True, mode=0o700)
        config = VM / "ssh/config"
        temporary = config.with_suffix(".tmp")
        temporary.write_text(
            "Host gentoo-dev\n"
            "    HostName 127.0.0.1\n"
            f"    Port {int(self.config['ssh_port'])}\n"
            "    User root\n"
            f"    IdentityFile {json.dumps(str(KEY))}\n"
            f"    UserKnownHostsFile {json.dumps(str(VM / 'ssh/known_hosts'))}\n"
            "    IdentitiesOnly yes\n"
            "    StrictHostKeyChecking accept-new\n"
            "    BatchMode yes\n"
            "    ConnectTimeout 5\n"
            "    ConnectionAttempts 1\n"
            "    ServerAliveInterval 5\n"
            "    ServerAliveCountMax 3\n"
        )
        temporary.replace(config)

    def _create_seed(self):
        directory = VM / "seed"
        directory.mkdir(parents=True, exist_ok=True)
        data = {
            "hostname": "gentoo-dev", "manage_etc_hosts": True,
            "disable_root": False, "ssh_pwauth": False,
            "users": [{"name": "root", "lock_passwd": True,
                       "ssh_authorized_keys": [KEY.with_suffix('.pub').read_text().strip()]}],
            "growpart": {"mode": "auto", "devices": ["/"], "ignore_growroot_disabled": True},
            "resize_rootfs": True,
            "runcmd": [["systemctl", "enable", "--now", "sshd.service"]],
        }
        (directory / "user-data").write_text("#cloud-config\n" + yaml.safe_dump(data))
        metadata = directory / "meta-data"
        # Keep the instance identity stable when selecting a new upstream image.
        if not metadata.exists():
            metadata.write_text(yaml.safe_dump({
                "instance-id": "ebuild-dev", "local-hostname": "gentoo-dev"}))
        temporary = VM / "seed.img.tmp"
        with temporary.open("wb") as handle:
            handle.truncate(4 * 1024 * 1024)
        run(["mkfs.vfat", "-n", "CIDATA", temporary], stdout=subprocess.DEVNULL)
        run(["mcopy", "-i", temporary, directory / "user-data", directory / "meta-data", "::"])
        temporary.replace(VM / "seed.img")

    def _create_disk(self, base):
        if self.disk.exists():
            return
        self.disk.parent.mkdir(parents=True, exist_ok=True)
        temp = self.disk.with_suffix(".qcow2.tmp")
        run(["qemu-img", "convert", "-f", "qcow2", "-O", "qcow2", base, temp])
        run(["qemu-img", "resize", "-f", "qcow2", temp, self.config["disk_size"]])
        shutil.copyfile(self.config["firmware_vars"], VM / "OVMF_VARS.fd")
        temp.replace(self.disk)

    def pid(self):
        pidfile = STATE / "qemu.pid"
        try:
            recorded = pidfile.read_text().strip()
        except FileNotFoundError:
            return None
        try:
            pid = int(recorded)
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            if pid > 0 and b"gentoo-ebuild-dev" in cmdline and any(b"qemu-system" in arg for arg in cmdline[:1]):
                return pid
        except (OSError, ValueError):
            pass
        raise RuntimeError(
            f"Cannot verify recorded QEMU PID {recorded!r}. Run VM management from the host terminal. "
            f"If QEMU has exited, remove the stale PID file: {pidfile}")

    def qemu_args(self):
        args = ["qemu-system-x86_64", "-name", "gentoo-ebuild-dev", "-machine", "q35",
                "-accel", "kvm", "-cpu", "host",
                "-smp", str(self.config["cpus"]), "-m", str(self.config["memory"]),
                "-display", "none", "-monitor", "none", "-serial", f"file:{STATE / 'console.log'}",
                "-daemonize", "-pidfile", str(STATE / "qemu.pid"),
                "-netdev", f"user,id=net0,hostfwd=tcp:127.0.0.1:{int(self.config['ssh_port'])}-:22",
                "-device", "virtio-net-pci,netdev=net0", "-device", "virtio-rng-pci",
                "-drive", f"file={self.escape(self.disk)},if=none,id=systemdisk,format=qcow2,discard=unmap,detect-zeroes=unmap",
                "-device", "virtio-blk-pci,drive=systemdisk,bootindex=1",
                "-drive", f"file={self.escape(VM / 'seed.img')},if=none,id=seed,format=raw,readonly=on",
                "-device", "virtio-blk-pci,drive=seed",
                "-drive", f"file={self.escape(self.config['firmware_code'])},if=pflash,format=raw,unit=0,readonly=on",
                "-drive", f"file={self.escape(VM / 'OVMF_VARS.fd')},if=pflash,format=raw,unit=1"]
        for name, repo in self.repos.items():
            args += ["-fsdev", f"local,id=repo_{name},path={self.escape(repo['resolved'])},security_model=none",
                     "-device", f"virtio-9p-pci,fsdev=repo_{name},mount_tag=repo_{name}"]
        if self.repos:
            args += ["-fsdev", f"local,id=git_metadata,path={self.escape(ROOT / '.git/modules')},security_model=none",
                     "-device", "virtio-9p-pci,fsdev=git_metadata,mount_tag=git_metadata"]
        return args

    @staticmethod
    def escape(value):
        return str(value).replace(",", ",,")

    def start(self, *, check_mounts=True):
        running = self.pid()
        if not self.disk.is_file():
            raise RuntimeError("Disk missing; run bin/gentoo-vm setup")
        for path in (KEY, VM / "OVMF_VARS.fd", VM / "seed.img"):
            if not path.is_file():
                raise RuntimeError(f"Missing {path}; restore it from your VM backup")
        for name, repo in self.repos.items():
            repo_name = repo["resolved"] / "profiles/repo_name"
            if not repo_name.is_file():
                raise RuntimeError(f"Missing checkout {name}; run git submodule update --init --recursive")
            if repo_name.read_text().strip() != name:
                raise RuntimeError(f"Wrong repository at {repo['resolved']}; expected {name}")
        self.ssh_config()
        if not running:
            (STATE / "qemu.pid").unlink(missing_ok=True)
            run(self.qemu_args())
        with console_output(from_start=not running):
            self.wait_for_ssh()
        if check_mounts and self.repos:
            paths = ["/var/db/repos/.git/modules", *(guest_repository(repo) for repo in self.repos.values())]
            self.ssh("if test -f /etc/portage/.ebuild-dev-configured; then "
                     f"for path in {shlex.join(map(str, paths))}; do "
                     'mountpoint -q "$path" || { echo "Missing mount $path; run gentoo-vm configure" >&2; exit 1; }; '
                     "done; fi")

    def wait_for_ssh(self):
        maximum = float(self.config["ssh_timeout"])
        probe_limit = float(self.config.get("ssh_probe_timeout", 10))
        if maximum <= 0 or probe_limit <= 0:
            raise RuntimeError("ssh_timeout and ssh_probe_timeout must be positive")
        deadline = time.monotonic() + maximum
        last_error = "No response from SSH"
        while (remaining := deadline - time.monotonic()) > 0:
            if not self.pid():
                raise RuntimeError(f"QEMU exited; see {STATE / 'console.log'}")
            timeout = min(probe_limit, remaining)
            try:
                result = subprocess.run(self.ssh_args() + ["true"], capture_output=True, text=True, timeout=timeout)
                if result.returncode == 0:
                    return
                last_error = (result.stderr or "SSH probe failed").strip()
            except subprocess.TimeoutExpired:
                last_error = f"SSH probe exceeded {timeout:g}s"
            now = time.monotonic()
            time.sleep(max(0, min(2, deadline - now)))
        raise RuntimeError(f"SSH did not become ready within {maximum:g}s: {last_error}. See {STATE / 'console.log'}")

    def ssh_args(self):
        return ["ssh", "-F", str(VM / "ssh/config"), "gentoo-dev"]

    def ssh(self, command, **kwargs):
        return run(self.ssh_args() + [command], **kwargs)

    def upload(self, source, target):
        self.ssh("cat > " + shlex.quote(target), input=source)

    def guest_path(self, path):
        path = Path(path).resolve()
        for repo in self.repos.values():
            if path.is_relative_to(repo["resolved"]):
                return guest_repository(repo) / path.relative_to(repo["resolved"])
        return None

    def guest_command(self, command, arguments, cwd=None):
        args = self.ssh_args()
        if command == "pkgdev":
            args.insert(1, "-A")
        if sys.stdin.isatty() and sys.stdout.isatty():
            args.insert(1, "-t")
        if command == "ebuild" and cwd is not None:
            arguments = [str(self.guest_path(Path(cwd) / arg) or arg) if arg.endswith(".ebuild") else arg
                         for arg in arguments]
        remote = shlex.join(arguments if command == "exec" else [command, *arguments])
        if command == "pkgdev":
            environment = self.git_environment(cwd or ROOT)
            if environment:
                remote = shlex.join(["env", *environment]) + " " + remote
        if command in ("emerge", "ebuild"):
            variables = ("FEATURES", "USE", "MAKEOPTS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                         "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS")
            environment = [f"{name}={os.environ[name]}" for name in variables
                           if name in os.environ]
            if environment:
                remote = shlex.join(["env", *environment]) + " " + remote
        if cwd is not None and (directory := self.guest_path(cwd)) is not None:
            remote = f"cd -- {shlex.quote(str(directory))} && exec {remote}"
        run(args + [remote])

    def git_environment(self, directory):
        # Command-scope Git settings also reach the git subprocesses of pkgdev.
        # Defaults prevent stale guest settings from changing host signing policy.
        settings = {"user.name": "", "user.email": "", "user.signingkey": "",
                    "gpg.format": "openpgp", "commit.gpgsign": "false", "tag.gpgsign": "false"}
        for key in settings:
            result = subprocess.run(["git", "config", "--get", key], cwd=directory,
                                    capture_output=True, text=True)
            if result.returncode == 1:
                continue
            result.check_returncode()
            settings[key] = result.stdout.removesuffix("\n")
        if settings.get("gpg.format") == "ssh" and settings.get("user.signingkey"):
            key = settings["user.signingkey"]
            if key.startswith("key::"):
                public_key = key.removeprefix("key::")
            elif key.startswith(("ssh-", "ecdsa-", "sk-")) and len(key.split()) >= 2:
                public_key = key
            else:
                public_path = Path(key).expanduser()
                if public_path.suffix != ".pub":
                    public_path = Path(str(public_path) + ".pub")
                if not public_path.is_absolute():
                    public_path = Path(directory) / public_path
                if not public_path.is_file():
                    raise RuntimeError(f"SSH public signing key missing: {public_path}. "
                                       "Set host user.signingkey to a public key loaded in your SSH agent.")
                public_key = public_path.read_text()
            fields = public_key.split()
            if len(fields) < 2 or not fields[0].startswith(("ssh-", "ecdsa-", "sk-")):
                raise RuntimeError("Expected an SSH public signing key")
            settings["user.signingkey"] = "key::" + " ".join(fields[:2])
        environment = [f"GIT_CONFIG_COUNT={len(settings)}"]
        for index, (key, value) in enumerate(settings.items()):
            environment.extend((f"GIT_CONFIG_KEY_{index}={key}", f"GIT_CONFIG_VALUE_{index}={value}"))
        return environment

    def configure_git(self):
        self.ssh("bash /root/ebuild-dev-configure.sh --git")

    def repository_configuration(self):
        modules = configparser.ConfigParser(interpolation=None)
        modules.read(ROOT / ".gitmodules")
        urls = {section["path"]: section["url"] for section in modules.values() if "path" in section}
        result = "[DEFAULT]\nmain-repo = gentoo\n\n"
        # Native Portage Git sync must not reset development trees or create
        # merge commits. Public GitHub fetches don't need host SSH credentials.
        git_env = ("GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=merge.ff GIT_CONFIG_VALUE_0=only "
                   "GIT_CONFIG_KEY_1=url.https://github.com/.insteadOf GIT_CONFIG_VALUE_1=git@github.com:")
        for name, repo in self.repos.items():
            relative = repo["resolved"].relative_to(ROOT).as_posix()
            if relative not in urls:
                raise RuntimeError(f"Repository {name} is not registered in .gitmodules")
            result += (f"[{name}]\nlocation = {guest_repository(repo)}\n"
                       f"sync-type = git\nsync-uri = {urls[relative]}\nauto-sync = yes\n"
                       "sync-user = root\nvolatile = yes\nsync-depth = 0\n"
                       f"sync-git-env = {git_env}\npriority = {0 if name == 'gentoo' else 50}\n")
            if name == "gentoo":
                # Override Portage's packaged Gentoo release-key policy for
                # this shared development checkout and its developer commits.
                result += "sync-git-verify-commit-signature = false\n"
            result += "\n"
        return result

    def _configure_portage(self):
        self.ssh("cloud-init status --wait")
        repos_conf = self.repository_configuration()
        self.upload(repos_conf.encode(), "/root/ebuild-dev-repos.conf")
        mounts = "".join(f"{name}\t{guest_repository(repo)}\n" for name, repo in self.repos.items())
        self.upload(mounts.encode(), "/root/ebuild-dev-repositories")
        self.upload((VM / "portage/sets/ebuild-dev").read_bytes(), "/root/ebuild-dev")
        for path in ("portage/make.conf", "portage/profile/use.mask", "python-exec/python-exec.conf"):
            self.upload((VM / path).read_bytes(), f"/root/ebuild-dev-{Path(path).name}")
        self.upload((VM / "workflow/guest-configure.sh").read_bytes(), "/root/ebuild-dev-configure.sh")
        profile = self.config["profile"]
        self.ssh("bash /root/ebuild-dev-configure.sh " + shlex.quote(profile))

    def configure(self):
        self._configure_portage()
        self.configure_git()

    def setup(self):
        if not self.disk.exists():
            if self.pid():
                raise RuntimeError("Cannot create a disk while the VM is running")
            base = _base_image()
            self._prepare_key()
            self._create_seed()
            self._create_disk(base)
        self.start(check_mounts=False)
        # A fresh cloud image may lack Git until emerge installs @ebuild-dev.
        self._configure_portage()
        self.upload((VM / "workflow/guest-setup.sh").read_bytes(), "/root/ebuild-dev-setup.sh")
        self.ssh("bash /root/ebuild-dev-setup.sh")
        self.configure_git()

    def stop(self, force=False):
        pid = self.pid()
        if not pid:
            return
        with console_output():
            if force:
                # Explicit recovery for a VM stuck before SSH, such as UEFI/PXE.
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    return
            else:
                self.ssh("nohup sh -c 'sleep 1; poweroff' >/dev/null 2>&1 </dev/null &")
            deadline = time.monotonic() + (15 if force else 180)
            while self.pid() and time.monotonic() < deadline:
                time.sleep(1)
            if self.pid():
                raise RuntimeError("QEMU did not exit; inspect the console. No SIGKILL was sent.")

    def trim(self):
        self.start()
        self.ssh("fstrim -v /")

    def compact(self):
        if self.pid():
            raise RuntimeError("Stop the VM first (run trim before stop to discard free blocks)")
        temp = self.disk.with_suffix(".compact.qcow2")
        if temp.exists():
            raise RuntimeError(f"Inspect/remove leftover {temp} before retrying")
        run(["qemu-img", "check", "-f", "qcow2", self.disk])
        run(["qemu-img", "convert", "-f", "qcow2", "-O", "qcow2", "-S", "4k", self.disk, temp])
        run(["qemu-img", "check", "-f", "qcow2", temp])
        temp.replace(self.disk)

    def status(self):
        pid = self.pid()
        print(f"QEMU PID: {pid or 'stopped'}")
        if self.disk.exists() and not pid:
            run(["qemu-img", "info", self.disk])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["setup", "start", "configure", "stop", "trim", "compact", "status", *GUEST_COMMANDS])
    parser.add_argument("arguments", nargs=argparse.REMAINDER, help="arguments passed to the guest command")
    args = parser.parse_args()
    if args.action == "exec" and not args.arguments:
        parser.error("exec requires a guest command")
    if args.action == "stop" and args.arguments not in ([], ["--force"]):
        parser.error("stop accepts only --force")
    if args.action not in (*GUEST_COMMANDS, "stop") and args.arguments:
        parser.error(f"{args.action} does not accept additional arguments")
    invocation_directory = Path.cwd()
    os.chdir(ROOT)
    if args.action in GUEST_COMMANDS:
        directory = invocation_directory if args.action in ("ebuild", "pkgdev", "pkgcheck", "exec") else None
        return Workspace().guest_command(args.action, args.arguments, cwd=directory)
    if args.action == "status":
        return Workspace().status()

    STATE.mkdir(parents=True, exist_ok=True)
    # Only management commands modify the VM's host-side resources.
    with (STATE / "workflow.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        workspace = Workspace()
        if args.action == "stop":
            workspace.stop(force=args.arguments == ["--force"])
        else:
            getattr(workspace, args.action)()


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
    except subprocess.CalledProcessError as error:
        print(error, file=sys.stderr)
        sys.exit(error.returncode)
    except KeyboardInterrupt:
        sys.exit(130)
