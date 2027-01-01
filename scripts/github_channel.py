"""Stage the Windows index locally from an accepted build feed and immutable releases.

Run via python -m scripts.github_channel. No push, tag, or publication.
"""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

from costflow.services.github_channel import REPOSITORY, validate, verified_parts
from costflow.services.updater import parse_version
from costflow.services.velopack_bridge import VelopackAsset

INDEX = Path("docs/releases/velopack/releases.win.json")


def api(path, *, binary=False):
    cmd = ["gh", "api", f"repos/{REPOSITORY}/releases/{path}"]
    if binary:
        cmd += ["-H", "Accept: application/octet-stream"]
    return subprocess.check_output(cmd, timeout=90, stderr=subprocess.PIPE)


def release(version):
    tag = "v" + version
    row = json.loads(api("tags/" + tag))
    if row["tag_name"] != tag or row["draft"] or row["prerelease"] or not row.get("immutable"):
        raise ValueError("A published immutable stable GitHub release is required")
    files = {a["name"]: a for a in row["assets"] if a["state"] == "uploaded"}
    descriptor = files[f"CostFlow-{version}-github-parts.json"]
    if not 0 < descriptor["size"] < 1048576:
        raise ValueError("Unexpected parts index size")
    raw = api(f"assets/{descriptor['id']}", binary=True)
    if "sha256:" + hashlib.sha256(raw).hexdigest() != descriptor["digest"]:
        raise ValueError("Parts index digest differs from GitHub")
    index = json.loads(raw)
    if index["release"] != version:
        raise ValueError("Mismatched GitHub release")
    stored = {part["name"]: part for part in index["stored_files"]}
    if len(stored) != len(index["stored_files"]):
        raise ValueError("Duplicate GitHub part")
    for key, part in stored.items():
        if (
            files[key]["size"] != part["bytes"]
            or files[key]["digest"] != "sha256:" + part["sha256"]
        ):
            raise ValueError("GitHub file differs from the parts index")
    output = {}
    for item in index["files"]:
        name = item["name"]
        if name in output:
            raise ValueError("Duplicate release file")
        parts = [{k: stored[n][k] for k in ("name", "bytes", "sha256")} for n in item["parts"]]
        output[name] = dict(
            FileName=name,
            Version=version,
            Size=item["bytes"],
            SHA256=item["sha256"],
            Parts=verified_parts(name, item["bytes"], item["sha256"], parts),
        )
    return output


def stage(feed, version, previous):
    items = release(version)
    (setup,) = [
        v
        for k, v in items.items()
        if re.fullmatch(rf"CostFlow-Full-Setup-{re.escape(version)}(?:-r\d+)?\.exe", k)
    ]
    selected = []
    for raw in feed["Assets"]:
        if raw["Version"] != version:
            continue
        asset = VelopackAsset.from_dict(raw)
        public = items[asset.file_name]
        if public["Size"] != asset.size or public["SHA256"] != asset.sha256:
            raise ValueError("The GitHub release differs from the accepted build feed")
        accepted = {
            key: raw[key]
            for key in ("PackageId", "Version", "Type", "FileName", "SHA1", "SHA256", "Size")
            if key in raw
        }
        if asset.asset_type == "Full":
            if not asset.content_digest:
                raise ValueError("Missing accepted package content digest")
            accepted["ContentDigest"] = asset.content_digest
        selected.append({**accepted, "Parts": public["Parts"]})
    if {a["Type"] for a in selected} != {"Full", "Delta"}:
        raise ValueError("Missing full or incremental package")
    existing = previous.get("Assets", [])
    if existing:
        last = existing[0]["Version"]
        if parse_version(version) <= parse_version(last):
            raise ValueError("The channel may only advance")
        if any(
            parse_version(last) < parse_version(a["Version"]) < parse_version(version)
            for a in feed["Assets"]
            if a["Type"] == "Full"
        ):
            raise ValueError("Skipped intermediate release")
        prior = next(a for a in existing if a["Version"] == last and a["Type"] == "Full")
        if not any(
            a["FileName"] == prior["FileName"] and a["SHA256"].lower() == prior["SHA256"].lower()
            for a in feed["Assets"]
        ):
            raise ValueError("Previous release identity missing from build feed")
    selected.sort(key=lambda a: a["Type"] != "Full")
    return validate({"Installer": setup, "Assets": selected + existing})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--feed", type=Path, required=True)
    p.add_argument(
        "--versions", nargs="+", required=True, help="Accepted stable versions, oldest first"
    )
    options = p.parse_args()
    feed = json.loads(options.feed.read_bytes())
    state = json.loads(INDEX.read_bytes()) if INDEX.exists() else {}
    for v in options.versions:
        if not re.fullmatch(r"\d+\.\d+\.\d+", v):
            p.error("Invalid version")
        state = stage(feed, v, state)
        print(f"Verified GitHub release {v}", flush=True)
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, LookupError, TypeError, ValueError):
        raise SystemExit(
            "Cannot stage GitHub channel. Verify the accepted feed and published assets."
        ) from None
