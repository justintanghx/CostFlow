"""Bounded signed-byte handoff after native key/root cleanup; never sign or execute."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import cloud_signing_trust as trust
from scripts import cloud_unsigned_product as transport
from scripts import release_signing_preflight as gate


def write_handoff(policy_path: Path, approval_path: Path, approval_sha256: str,
                  input_root: Path, signed_root: Path, trust_result: Path, output: Path,
                  *, summary_output: Path | None = None) -> dict:
    approval = gate._json(approval_path, approval_sha256)
    policy = gate._json(policy_path, approval["policy_sha256"])
    internal_input = approval.get("schema") == "costflow.internal_test_signing_approval.v1"
    if internal_input:
        from scripts import cloud_internal_signing as validator
        manifest_name, manifest_hash = validator.MANIFEST, approval["internal_manifest_sha256"]
    else:
        validator = gate
        manifest_name, manifest_hash = "unsigned.json", approval["unsigned_manifest_sha256"]
    unsigned_path = input_root / manifest_name
    unsigned = gate._json(unsigned_path, manifest_hash)
    result_path, readback_path = signed_root / "result.json", signed_root / "readback.json"
    result = gate._json(result_path, gate._sha256(result_path))
    readback = gate._json(readback_path, result["readback_sha256"])
    root_result = gate._json(trust_result, gate._sha256(trust_result))
    payload, source = signed_root / "payload", input_root / "source.zip"
    paths = {"policy.json": policy_path, "approval.json": approval_path, manifest_name: unsigned_path,
             "readback.json": readback_path, "result.json": result_path, "trust.json": trust_result}
    for path in paths.values():
        gate._ordinary(path)
    metadata = {name: path.read_bytes() for name, path in paths.items()}
    for name, digest in (("approval.json", approval_sha256), ("policy.json", approval["policy_sha256"]),
                         (manifest_name, manifest_hash),
                         ("readback.json", result["readback_sha256"])):
        gate._require(hashlib.sha256(metadata[name]).hexdigest() == digest,
                      "Public signing evidence binding differs", "SIGNED_HANDOFF_EVIDENCE_CHANGED")
    gate._require(json.loads(metadata["result.json"]) == result and json.loads(metadata["trust.json"]) == root_result,
                  "Public signing result changed", "SIGNED_HANDOFF_EVIDENCE_CHANGED")
    validator.verify_input(policy, unsigned, input_root / "payload", source)
    validator.verify_publication(policy, readback, payload, unsigned, manifest_hash,
                            result, approval_sha256, result["readback_sha256"])
    scope = approval["signing"]["trust"]
    internal = isinstance(scope, dict) and scope.get("mode") == trust.INTERNAL_MODE
    gate._require(internal == (readback.get("schema") == ("costflow.internal_test_signing_readback.v1"
                  if internal_input else "costflow.cloud_signing_readback.v2")),
                  "Signed verification mode differs from owner scope", "SIGNED_VERIFICATION_SCOPE_DIFFER")
    trust.check_trust_cleanup(approval, approval_sha256, root_result)
    rows = gate.inventory_rows(payload)
    gate._require(all(path.read_bytes() == metadata[name] for name, path in paths.items()),
                  "Public signing evidence changed during validation", "SIGNED_HANDOFF_EVIDENCE_CHANGED")
    descriptor = transport.make_transport(output, payload, source, metadata, rows,
                                          kind="internal-signed" if internal_input else "signed")
    # Native reports are public evidence. Freeze/recheck them after full ZIP,
    # source and payload reads, including the caller-selected custody record.
    gate._require(all(path.read_bytes() == metadata[name] for name, path in paths.items()),
                  "Public signed handoff evidence changed", "SIGNED_HANDOFF_EVIDENCE_CHANGED")
    gate._require(output.stat().st_size == descriptor["bytes"] and gate._sha256(output) == descriptor["sha256"],
                  "Signed handoff changed after final readback", "SIGNED_HANDOFF_TRANSPORT_CHANGED")
    proof = {"schema": "costflow.internal_test_signed_transport.v1" if internal_input else "costflow.prepared_signed_transport.v1", "transport": descriptor,
            "approval_sha256": approval_sha256, "source": policy["source"],
            "readback_sha256": result["readback_sha256"], "trust_sha256": hashlib.sha256(metadata["trust.json"]).hexdigest(),
            "release_qualified": False, "promotion_allowed": False, "installer_executed": False}
    if summary_output is not None:
        gate._require(internal_input and os.environ.get("GITHUB_REPOSITORY") == gate.SIGNING_REPOSITORY
                      and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
                      and os.environ.get("GITHUB_WORKFLOW_SHA") == os.environ.get("APPROVED_WORKFLOW_SHA")
                      and gate._hex(os.environ.get("GITHUB_WORKFLOW_SHA"), 40)
                      and os.environ.get("GITHUB_RUN_ID", "").isdigit(), "Exact internal summary context required")
        summary = {"schema": "costflow.internal_test_signing_summary.v1", "passed": True,
                   "repository": gate.SIGNING_REPOSITORY, "run_id": int(os.environ["GITHUB_RUN_ID"]), "attempt": 1,
                   "workflow_sha": os.environ["GITHUB_WORKFLOW_SHA"], "implementation": approval["implementation"],
                   "approval_sha256": approval_sha256, "source": policy["source"],
                   "inspection_receipt_sha256": validator.RECEIPT_SHA256,
                   "internal_manifest_sha256": manifest_hash, "payload_inventory_sha256": approval["payload_inventory_sha256"],
                   "sdk_sha256": approval["signing"]["signtool_sha256"], "signed_payload_files": len(rows),
                   "native_result": result, "root_cleanup": root_result, "signatures": readback["signatures"],
                   "handoff": proof, "prior_inspection_qualification": validator.inspection.FALSE,
                   "key_operations_performed": True, "trust_store_changed": root_result['created'],
                   "machine_trust_allowed": False, "application_executed": False, "installer_executed": False}
        raw = (json.dumps(summary, sort_keys=True, separators=(",", ":")) + "\n").encode()
        gate._require(len(raw) <= 65536, "Bounded public summary required")
        with summary_output.open("xb") as stream:
            stream.write(raw)
    return proof


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("policy", "approval", "input-root", "signed-root", "trust-result", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--approval-sha256", required=True)
    parser.add_argument("--summary-output", type=Path)
    args = parser.parse_args()
    try:
        result = write_handoff(args.policy, args.approval, args.approval_sha256, args.input_root,
                               args.signed_root, args.trust_result, args.output, summary_output=args.summary_output)
        print(json.dumps(result))
    except Exception:
        print('{"signed_handoff_ready":false,"promotion_allowed":false}')
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
