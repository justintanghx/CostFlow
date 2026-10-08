"""Read-only evidence binding for the unfinished cloud qualification plan.

This checks local identities and evidence bytes only. It never connects to a
server, provisions a resource, signs an asset, or certifies an operational gate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "costflow.cloud_full_plan_preflight.v1"
HEX40 = re.compile(r"[0-9a-fA-F]{40}\Z")
HEX64 = re.compile(r"[0-9a-fA-F]{64}\Z")

# Every evidence value is {"path": absolute path, "sha256": digest}. Files are
# operator records or assets, never credentials, private keys or database dumps.
FIELDS = {
    "staging": {
        "text": ("provider", "account_ref", "resource_id", "region", "api_url",
                 "tls_hostname", "test_data_kind"),
        "evidence": ("isolation", "tls", "test_data", "credential_binding", "approval"),
    },
    "windows": {
        "text": ("provider", "vm_id", "os_edition", "test_user_ref", "dpapi_policy",
                 "updater_channel"),
        "evidence": ("license", "access", "credential_binding", "baseline_installer",
                     "candidate_installer", "rollback_installer", "approval"),
    },
    "signing": {
        "text": ("subject", "certificate_thumbprint", "service"),
        "evidence": ("subject_eligibility", "key_custody", "approval"),
    },
    "restore": {
        "text": ("production_provider", "production_instance_id", "database_target_ref",
                 "isolated_target_id"),
        "evidence": ("read_only_access", "backup_target", "backup_completion",
                     "target_isolation", "expected_business_manifest", "approval"),
    },
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_identity() -> tuple[str, str, bool]:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    return git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}"), not bool(
        git("status", "--porcelain")
    )


def evaluate(manifest: object, *, identity: tuple[str, str, bool]) -> dict:
    """Return only field names and verdicts; never echo supplied values."""
    blockers: list[str] = []
    if not isinstance(manifest, dict) or set(manifest) != {"schema", "source", "cost_policy", *FIELDS}:
        return {"schema": SCHEMA, "status": "blocked", "blockers": ["manifest.shape"]}
    if manifest["schema"] != SCHEMA:
        blockers.append("manifest.schema")
    source = manifest["source"]
    if not isinstance(source, dict) or set(source) != {"commit", "tree", "lock_sha256"}:
        blockers.append("source.shape")
    else:
        commit, tree, clean = identity
        if not clean or source["commit"] != commit or source["tree"] != tree:
            blockers.append("source.clean_commit_tree")
        lock = source["lock_sha256"]
        if not isinstance(lock, str) or not HEX64.fullmatch(lock) or lock.lower() != _sha256(
            ROOT / "requirements" / "cloud-locks.json"
        ):
            blockers.append("source.lock_sha256")

    cost = manifest["cost_policy"]
    if not isinstance(cost, dict) or set(cost) != {
        "max_incremental_usd", "existing_resources_only", "included_usage", "overage_block",
    }:
        blockers.append("cost_policy.shape")
    else:
        if type(cost["max_incremental_usd"]) is not int or cost["max_incremental_usd"] != 0:
            blockers.append("cost_policy.max_incremental_usd")
        if cost["existing_resources_only"] is not True:
            blockers.append("cost_policy.existing_resources_only")

    sections = {**FIELDS, "cost_policy": {"text": (), "evidence": ("included_usage", "overage_block")}}
    for section, spec in sections.items():
        values = manifest[section]
        expected = (set(spec["text"]) | set(spec["evidence"])
                    | ({"max_incremental_usd", "existing_resources_only"} if section == "cost_policy" else set()))
        if not isinstance(values, dict) or set(values) != expected:
            blockers.append(f"{section}.shape")
            continue
        for field in spec["text"]:
            value = values[field]
            if not isinstance(value, str) or not value.strip() or value.strip().lower() in {
                "tbd", "todo", "pass", "unknown", "placeholder",
            }:
                blockers.append(f"{section}.{field}")
        for field in spec["evidence"]:
            item = values[field]
            if not isinstance(item, dict) or set(item) != {"path", "sha256"}:
                blockers.append(f"{section}.{field}")
                continue
            raw_path, expected = item["path"], item["sha256"]
            if not isinstance(raw_path, str) or not isinstance(expected, str) or not HEX64.fullmatch(expected):
                blockers.append(f"{section}.{field}")
                continue
            path = Path(raw_path)
            if (not path.is_absolute() or not path.is_file() or path.is_symlink()
                    or path.resolve().is_relative_to(ROOT)):
                blockers.append(f"{section}.{field}")
                continue
            try:
                if _sha256(path) != expected.lower():
                    blockers.append(f"{section}.{field}.sha256")
            except OSError:
                blockers.append(f"{section}.{field}.unreadable")

    staging = manifest["staging"]
    if isinstance(staging, dict):
        api_url = staging.get("api_url")
        hostname = staging.get("tls_hostname")
        parsed = urlsplit(api_url) if isinstance(api_url, str) else None
        if (parsed is None or parsed.scheme != "https" or not parsed.hostname
                or parsed.hostname != hostname or parsed.hostname == "api.costflowx.com"):
            blockers.append("staging.https_identity")
        if staging.get("test_data_kind") not in {"synthetic", "deidentified"}:
            blockers.append("staging.test_data_kind")
    windows = manifest["windows"]
    if isinstance(windows, dict) and isinstance(staging, dict):
        if windows.get("vm_id") and windows.get("vm_id") == staging.get("resource_id"):
            blockers.append("windows.distinct_resource")
    signing = manifest["signing"]
    if isinstance(signing, dict) and not HEX40.fullmatch(str(signing.get("certificate_thumbprint", ""))):
        blockers.append("signing.certificate_thumbprint")
    restore = manifest["restore"]
    if isinstance(restore, dict):
        if restore.get("production_provider") != "Tencent Lighthouse" or not str(
            restore.get("production_instance_id") or ""
        ).strip():
            blockers.append("restore.production_identity")
        if restore.get("isolated_target_id") and restore.get("isolated_target_id") == restore.get("production_instance_id"):
            blockers.append("restore.distinct_target")
        if isinstance(staging, dict) and staging.get("resource_id") and staging.get("resource_id") == restore.get("production_instance_id"):
            blockers.append("staging.distinct_from_production")

    return {
        "schema": SCHEMA,
        "status": "blocked" if blockers else "evidence_bound_unverified",
        "blockers": sorted(set(blockers)),
        "operational_gates_verified": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        report = evaluate(manifest, identity=source_identity())
    except (OSError, ValueError, subprocess.CalledProcessError):
        report = {"schema": SCHEMA, "status": "blocked", "blockers": ["manifest_or_source.unreadable"],
                  "operational_gates_verified": False}
    result = json.dumps(report, sort_keys=True, indent=2) + "\n"
    if args.output:
        if args.output.exists() or args.output.is_symlink():
            parser.error("output already exists")
        args.output.write_text(result, encoding="utf-8")
    print(result, end="")
    # Evidence binding is an inventory result, never an execution gate.  A
    # shell chain must not interpret even a complete manifest as permission to
    # start CI, staging, signing, restore, or production work.
    return 3 if report["status"] == "evidence_bound_unverified" else 2


if __name__ == "__main__":
    raise SystemExit(main())
