"""Public disposable CurrentUser Root scope and readback; never import or use keys."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import release_signing_preflight as gate

ROOT_SHA256 = "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9"
MODE = "disposable-current-user-root-v1"


def check_trust_policy(value: object) -> None:
    if value == "existing-native-trusted-chain-no-import":
        return
    fixed = {"mode": MODE, "root_sha256": ROOT_SHA256, "repository": gate.SIGNING_REPOSITORY,
             "runner": "windows-2025", "location": "CurrentUser", "store": "Root",
             "max_jobs": 1, "max_attempts": 1, "remove_only_new_exact_context": True,
             "strict_online_revocation": True}
    gate._require(isinstance(value, dict) and set(value) == set(fixed) | {"native_rehearsal_sha256"}
                  and gate._same({name: value[name] for name in fixed}, fixed)
                  and gate._hex(value["native_rehearsal_sha256"]),
                  "Exact rehearsed disposable CurrentUser Root scope required", "TRUST_SCOPE_REJECTED")


def check_trust_cleanup(approval: dict, approval_sha256: str, result: dict) -> dict:
    trust = approval["signing"]["trust"]
    check_trust_policy(trust)
    gate._require(isinstance(trust, dict) and approval["enabled"] is True,
                  "Explicit temporary-root approval required", "TRUST_APPROVAL_REQUIRED")
    fields = {"schema", "passed", "approval_sha256", "root_sha256", "scope", "mode", "preexisting",
              "created", "mutation_known", "introduced_absent", "baseline_preserved", "store_closed",
              "cleanup_confirmed", "native_codes", "core_exit_code", "abrupt_termination_proved",
              "release_qualified", "promotion_allowed"}
    gate._require(set(result) == fields and result["schema"] == "costflow.current_user_root_result.v1"
                  and result["passed"] is True and result["approval_sha256"] == approval_sha256
                  and gate._hex(approval_sha256) and result["root_sha256"] == ROOT_SHA256
                  and result["scope"] == "CurrentUser/Root" and result["mode"] == "Sign"
                  and type(result["core_exit_code"]) is int and result["core_exit_code"] == 0
                  and all(result[name] is True for name in ("mutation_known", "introduced_absent", "baseline_preserved", "store_closed", "cleanup_confirmed"))
                  and all(result[name] is False for name in ("abrupt_termination_proved", "release_qualified", "promotion_allowed")),
                  "Temporary root cleanup must pass before output", "TRUST_CLEANUP_REJECTED")
    existing = result["preexisting"] is True and result["created"] is False
    introduced = result["preexisting"] is False and result["created"] is True
    expected = {"add": None, "add_error": None, "delete": False, "delete_error": None} if existing else {
        "add": True, "add_error": 0, "delete": True, "delete_error": 0}
    gate._require((existing or introduced) and gate._same(result["native_codes"], expected),
                  "Only confirmed owned additions authorize deletion", "TRUST_OWNERSHIP_REJECTED")
    return {"temporary_root_cleanup_consistent": True, "receipt_authenticated": False, **gate._disabled()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--approval-sha256", required=True)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()
    try:
        approval = gate._json(args.approval, args.approval_sha256)
        gate._ordinary(args.result)
        result = gate._json(args.result, gate._sha256(args.result))
        print(json.dumps(check_trust_cleanup(approval, args.approval_sha256, result)))
    except Exception:
        print('{"temporary_root_cleanup_consistent":false,"promotion_allowed":false}')
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
