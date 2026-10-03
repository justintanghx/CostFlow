"""Bounded signed-byte handoff after native key/root cleanup; never sign or execute."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import cloud_signing_trust as trust
from scripts import cloud_unsigned_product as transport
from scripts import release_signing_preflight as gate


def write_handoff(policy_path: Path, approval_path: Path, approval_sha256: str,
                  input_root: Path, signed_root: Path, trust_result: Path, output: Path) -> dict:
    approval = gate._json(approval_path, approval_sha256)
    policy = gate._json(policy_path, approval["policy_sha256"])
    unsigned_path = input_root / "unsigned.json"
    unsigned = gate._json(unsigned_path, approval["unsigned_manifest_sha256"])
    result_path, readback_path = signed_root / "result.json", signed_root / "readback.json"
    result = gate._json(result_path, gate._sha256(result_path))
    readback = gate._json(readback_path, result["readback_sha256"])
    root_result = gate._json(trust_result, gate._sha256(trust_result))
    payload, source = signed_root / "payload", input_root / "source.zip"
    paths = {"policy.json": policy_path, "approval.json": approval_path, "unsigned.json": unsigned_path,
             "readback.json": readback_path, "result.json": result_path, "trust.json": trust_result}
    for path in paths.values():
        gate._ordinary(path)
    metadata = {name: path.read_bytes() for name, path in paths.items()}
    for name, digest in (("approval.json", approval_sha256), ("policy.json", approval["policy_sha256"]),
                         ("unsigned.json", approval["unsigned_manifest_sha256"]),
                         ("readback.json", result["readback_sha256"])):
        gate._require(hashlib.sha256(metadata[name]).hexdigest() == digest,
                      "Public signing evidence binding differs", "SIGNED_HANDOFF_EVIDENCE_CHANGED")
    gate._require(json.loads(metadata["result.json"]) == result and json.loads(metadata["trust.json"]) == root_result,
                  "Public signing result changed", "SIGNED_HANDOFF_EVIDENCE_CHANGED")
    gate.verify_input(policy, unsigned, input_root / "payload", source)
    gate.verify_publication(policy, readback, payload, unsigned, approval["unsigned_manifest_sha256"],
                            result, approval_sha256, result["readback_sha256"])
    scope = approval["signing"]["trust"]
    internal = isinstance(scope, dict) and scope.get("mode") == trust.INTERNAL_MODE
    gate._require(internal == (readback.get("schema") == "costflow.cloud_signing_readback.v2"),
                  "Signed verification mode differs from owner scope", "SIGNED_VERIFICATION_SCOPE_DIFFER")
    trust.check_trust_cleanup(approval, approval_sha256, root_result)
    rows = gate.inventory_rows(payload)
    gate._require(all(path.read_bytes() == metadata[name] for name, path in paths.items()),
                  "Public signing evidence changed during validation", "SIGNED_HANDOFF_EVIDENCE_CHANGED")
    descriptor = transport.make_transport(output, payload, source, metadata, rows, kind="signed")
    # Native reports are public evidence. Freeze/recheck them after full ZIP,
    # source and payload reads, including the caller-selected custody record.
    gate._require(all(path.read_bytes() == metadata[name] for name, path in paths.items()),
                  "Public signed handoff evidence changed", "SIGNED_HANDOFF_EVIDENCE_CHANGED")
    gate._require(output.stat().st_size == descriptor["bytes"] and gate._sha256(output) == descriptor["sha256"],
                  "Signed handoff changed after final readback", "SIGNED_HANDOFF_TRANSPORT_CHANGED")
    return {"schema": "costflow.prepared_signed_transport.v1", "transport": descriptor,
            "approval_sha256": approval_sha256, "source": policy["source"],
            "readback_sha256": result["readback_sha256"], "trust_sha256": hashlib.sha256(metadata["trust.json"]).hexdigest(),
            "release_qualified": False, "promotion_allowed": False, "installer_executed": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("policy", "approval", "input-root", "signed-root", "trust-result", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--approval-sha256", required=True)
    args = parser.parse_args()
    try:
        result = write_handoff(args.policy, args.approval, args.approval_sha256, args.input_root,
                               args.signed_root, args.trust_result, args.output)
        print(json.dumps(result))
    except Exception:
        print('{"signed_handoff_ready":false,"promotion_allowed":false}')
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
