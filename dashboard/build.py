"""Generate the Science maintainer report without executing any ebuilds."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from functools import cmp_to_key
import json
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from jinja2 import Environment, FileSystemLoader
from packaging.version import InvalidVersion, Version
from portage.versions import pkgsplit, vercmp

MAINTAINER = "mschu.dev@gmail.com"
STATUSES = ("Outdated", "Review", "Current")


def packaged_version(directory):
    versions = []
    for path in directory.glob("*.ebuild"):
        split = pkgsplit(path.stem)
        if split and split[0] == directory.name and not re.fullmatch(r"9{4,}", split[1]):
            versions.append(split[1])  # Ignore Gentoo -rN revisions.
    return max(versions, key=cmp_to_key(vercmp), default=None)


def packages(overlay):
    for path in sorted(overlay.glob("*/*/metadata.xml")):
        root = ET.parse(path).getroot()
        if not any((e.text or "").strip() == MAINTAINER for e in root.findall("maintainer/email")):
            continue
        atom = path.parent.relative_to(overlay).as_posix()
        ids = {e.get("type"): (e.text or "").strip() for e in root.findall("upstream/remote-id")}
        source = project = None
        if re.fullmatch(r"[\w.-]+", ids.get("pypi", "")):
            source, project = "pypi", ids["pypi"]
        elif re.fullmatch(r"[\w.-]+/[\w.-]+", ids.get("github", "")):
            source, project = "github", ids["github"]
        yield dict(atom=atom, packaged=packaged_version(path.parent), source=source, project=project)


def releases(rows):
    # Fresh files ensure that a failed lookup cannot reuse an old release.
    config = ['[__config__]', 'oldver = "old.json"', 'newver = "new.json"']
    for row in rows:
        source = row["source"]
        if not source:
            continue
        config.extend([f'[{json.dumps(row["atom"])}]', f'source = "{source}"',
                       f'{source} = {json.dumps(row["project"])}'])
        if source == "github":
            config.append("use_latest_release = true")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "nvchecker.toml"
        path.write_text("\n".join(config) + "\n")
        subprocess.run(["nvchecker", "-c", path, "--tries", "3"], check=True)
        return json.loads((path.parent / "new.json").read_text())["data"]


def classify(packaged, upstream):
    if not upstream:
        return "Review", "No upstream result"
    if not packaged:
        return "Review", "No numbered ebuild"
    try:
        # Gentoo encodes PyPI post releases as _pN. RDKit tags use Release_YYYY_MM_N.
        local = Version(re.sub(r"_p(\d+)$", r".post\1", packaged))
        remote = Version(upstream.removeprefix("Release_").replace("_", "."))
    except InvalidVersion:
        return "Review", "Unrecognized version"
    if local > remote:
        return "Review", "Overlay ahead"
    return ("Outdated" if local < remote else "Current"), ""


def build(overlay, output):
    rows = list(packages(overlay))
    if not rows:
        raise SystemExit("No maintained packages found. Keeping the last published report.")
    results = releases(rows)
    if not results:
        raise SystemExit("No upstream results. Keeping the last published report.")
    for row in rows:
        result = results.get(row["atom"], {})
        row["upstream"] = result.get("version")
        url = result.get("url", "")
        row["url"] = url if url.startswith(("https://github.com/", "https://pypi.org/")) else None
        row["status"], row["reason"] = classify(row["packaged"], row["upstream"])
        if not row["source"]:
            row["reason"] = "No supported upstream ID"

    rows.sort(key=lambda row: (row["atom"].split("/")[1].casefold(), row["atom"]))
    counts = Counter(row["status"] for row in rows)
    print(f"{len(rows)} packages: {dict(counts)}")
    env = Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=True)
    html = env.get_template("index.html").render(
        rows=rows, counts=counts, statuses=STATUSES, maintainer=MAINTAINER,
        checked=datetime.now(timezone.utc).strftime("%d %b %Y · %H:%M UTC"),
    )
    output.mkdir(parents=True, exist_ok=True)
    (output / "index.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("overlay", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.overlay, args.output)
