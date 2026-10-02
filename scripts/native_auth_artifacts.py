"""Verify and extract pinned official native archives locally; no acquisition.

Hash verification precedes parsing/extraction. No links are extracted. Output
must be a new directory outside this repository; no files are replaced/deleted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVES = {
    "gotrue": {"tag": "v2.189.0", "source_commit": "4fa66ba71d8c55b5c95cd5635766ed8bbae6d96a",
        "url": "https://github.com/supabase/auth/releases/download/v2.189.0/auth-v2.189.0-x86.tar.gz",
        "archive_sha256": "5d077774a7e0614d39d17e67b31dc4e39895af9b20fd42a282c97b8f4d4b1db4",
        "archive_bytes": 21931295,
        "binary_sha256": "1771cbeb74f247b614b8aba0f1a5dfb603cfe0877e42c0af806868921954272c"},
    "postgrest": {"tag": "v14.12", "source_commit": "6200fbad58b99568c5124657ff43d4f6774c79fe",
        "url": "https://github.com/PostgREST/postgrest/releases/download/v14.12/postgrest-v14.12-linux-static-x86-64.tar.xz",
        "archive_sha256": "086e1ce85b597cd69d8e0ed0969abdecb4bc63572eaa63b162c6cfda993c0487",
        "archive_bytes": 4328620,
        "binary_sha256": "3b452073d38d5cb9ffb1cace1ef261afe4fa443a447d74062baf041474a1ec02"},
}


def require(ok, code):
    if not ok:
        raise ValueError(code)


def verify_archive(path, service):
    expected = ARCHIVES[service]
    require(path.is_file() and not path.is_symlink(), "archive:regular_file")
    require(path.stat().st_size == expected["archive_bytes"], "archive:size")
    require(hashlib.sha256(path.read_bytes()).hexdigest() == expected["archive_sha256"], "archive:hash")


def members(archive, service):
    result = []
    seen = set()
    for item in archive.getmembers():
        name = item.name
        require(name not in seen, "archive:duplicate_member")
        seen.add(name)
        if service == "gotrue" and name == "migrations" and item.isdir():
            continue
        if service == "gotrue" and name == "gotrue" and item.issym() and item.linkname == "auth":
            continue  # The official compatibility symlink is never materialized.
        allowed = name == ("auth" if service == "gotrue" else "postgrest")
        if service == "gotrue":
            allowed |= bool(re.fullmatch(r"migrations/(?:00_init_auth_schema|[0-9]{14}_[A-Za-z0-9_]+(?:\.postgres)?)\.up\.sql", name))
        require(allowed and item.isfile() and 0 < item.size <= 50 * 1024**2, "archive:member_boundary")
        result.append(item)
    require(len(result) == (70 if service == "gotrue" else 1), "archive:member_count")
    require(sum(row.size for row in result) < 70 * 1024**2, "archive:expanded_size")
    return result


def extract(path, service, output):
    verify_archive(path, service)
    output = output.resolve()
    require(output != ROOT and ROOT not in output.parents, "archive:outside_repository")
    require(not output.exists(), "archive:fresh_output_required")
    with tarfile.open(path) as archive:
        rows = members(archive, service)
        # Validate the complete archive before creating output.
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
        files = []
        for row in rows:
            target = output / row.name
            target.parent.mkdir(mode=0o700, exist_ok=True)
            data = archive.extractfile(row).read(row.size + 1)
            require(len(data) == row.size, "archive:member_size")
            with target.open("xb") as stream:
                stream.write(data)
            target.chmod(0o700 if row.name in {"auth", "postgrest"} else 0o600)
            files.append({"path": row.name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    binary = next(row for row in files if row["path"] in {"auth", "postgrest"})
    require(binary["sha256"] == ARCHIVES[service]["binary_sha256"], "archive:binary_hash")
    (output / "artifact-files.json").write_text(json.dumps(files, indent=2) + "\n")
    receipt = {"service": service, **ARCHIVES[service], "extracted_files": len(files),
        "verifier_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "local_source_build": False, "exact_container_gate_qualified": False,
        "full_auth_stack_accepted": False, "production_parity": False}
    (output / "artifact-provenance.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=ARCHIVES)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(extract(args.archive, args.service, args.output), indent=2))
        return 0
    except Exception:
        print(json.dumps({"status": "blocked", "error_code": "archive:verification_failed"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
