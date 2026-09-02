"""Verify one signed external restore envelope for the server watchdog."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from production_storage_gate import (
    load_restore_trust_policy_bytes,
    validate_signed_restore_evidence,
)

_SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def verify_files(
    *,
    evidence_path: Path,
    trust_policy_path: Path,
    expected_source: str,
    expected_publisher: str,
    expected_trust_policy_sha256: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read each input once, verify the signature, and return sanitized evidence."""

    evidence = evidence_path.expanduser().resolve()
    policy_path = trust_policy_path.expanduser().resolve()
    try:
        evidence_raw = evidence.read_bytes()
        policy_raw = policy_path.read_bytes()
        envelope = json.loads(evidence_raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("restore evidence or trust policy is unreadable") from exc
    approved_policy_sha256 = str(expected_trust_policy_sha256 or "").strip().lower()
    if not _SHA256.fullmatch(approved_policy_sha256):
        raise ValueError("expected restore trust policy SHA-256 is invalid")
    policy = load_restore_trust_policy_bytes(policy_raw, source_path=str(policy_path))
    if policy["sha256"] != approved_policy_sha256:
        raise ValueError("restore trust policy SHA-256 does not match approval")
    normalized = validate_signed_restore_evidence(
        envelope,
        expected_source=expected_source,
        restore_trust_policy=policy,
        now=now,
    )
    publisher = str(expected_publisher or "").strip()
    if not publisher or normalized["publisher_id"] != publisher:
        raise ValueError("restore evidence publisher does not match approval")
    return {
        "schema": "costflow.verified_restore_watchdog.v1",
        "source": normalized["source"],
        "captured_at": normalized["captured_at"],
        "evidence_ref": normalized["evidence_ref"],
        "evidence_sha256": normalized["evidence_sha256"],
        "envelope_path": str(evidence),
        "envelope_sha256": hashlib.sha256(evidence_raw).hexdigest(),
        "publisher_id": normalized["publisher_id"],
        "signature_sha256": normalized["signature_readback"]["signature_sha256"],
        "trust_policy_sha256": normalized["signature_readback"]["trust_policy_sha256"],
        "backup": normalized["backup"],
        "checks": normalized["checks"],
        "environment_destroyed": normalized["execution"]["environment_destroyed"],
        "ready": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--trust-policy", type=Path, required=True)
    parser.add_argument("--expected-source", choices=("cos", "onedrive"), required=True)
    parser.add_argument("--expected-publisher", required=True)
    parser.add_argument("--expected-trust-policy-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        result = verify_files(
            evidence_path=args.evidence,
            trust_policy_path=args.trust_policy,
            expected_source=args.expected_source,
            expected_publisher=args.expected_publisher,
            expected_trust_policy_sha256=args.expected_trust_policy_sha256,
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
