# Configuration is read by vm/workflow/vm.py; it is an explicit rule input below.

import json
from pathlib import Path

LOCK = json.loads(Path("vm/image.lock.json").read_text())
BASE = "vm/cache/" + LOCK["url"].rsplit("/", 1)[1]
HELPER = "python vm/workflow/vm.py"

rule all:
    input: "vm/state/provisioned.json"

rule download:
    input: "vm/image.lock.json"
    output: BASE
    shell: "{HELPER} download"

rule ssh_key:
    # Private key is a side effect so failed jobs cannot remove it.
    output: "vm/ssh/id_ed25519.pub"
    shell: "{HELPER} key"

rule seed:
    input: "vm/ssh/id_ed25519.pub", "vm/workflow/vm.py", "vm/vm-config.yaml", "vm/image.lock.json"
    output: "vm/seed.img"
    shell: "{HELPER} seed"

rule image:
    input: base=ancient(BASE), seed="vm/seed.img"
    # The mutable disk is deliberately not an output: Snakemake must never
    # remove it on a failed provisioning job or recreate it after input edits.
    output: "vm/state/image.ready"
    shell: "{HELPER} image"

rule setup:
    input:
        "vm/state/image.ready", "vm/seed.img", ".gitmodules",
        "vm/packages.txt", "vm/workflow/guest-setup.sh", "vm/workflow/guest-configure.sh",
        "vm/workflow/guest-packages.py", "vm/workflow/vm.py", "vm/vm-config.yaml"
    output: "vm/state/provisioned.json"
    shell: "{HELPER} setup"

# Action rules have no outputs and run whenever explicitly requested.
rule start:
    input: "vm/state/provisioned.json"
    shell: "{HELPER} start"

rule stop:
    shell: "{HELPER} stop"

rule configure:
    shell: "{HELPER} configure"

rule status:
    shell: "{HELPER} status"

rule update_packages:
    input: "vm/state/provisioned.json"
    shell: "./bin/emerge --update --deep --newuse --getbinpkg @ebuild-dev"

rule sync:
    input: "vm/state/provisioned.json"
    shell: "./bin/emerge --sync"

rule trim:
    input: "vm/state/provisioned.json"
    shell: "{HELPER} trim"

rule compact:
    shell: "{HELPER} compact"

rule refresh_image:
    shell: "{HELPER} refresh"
