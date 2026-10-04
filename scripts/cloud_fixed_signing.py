"""Pure fixed-input request and archive checks; native execution is separately gated."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from costflow.services.package_content import package_content_digest  # noqa: E402
from scripts import release_signing_preflight as gate  # noqa: E402

SOURCE = "justintanghx/CostFlow"
DESTINATION = "justintanghx/CostFlow-Signing"
WORKFLOW = "cloud-signing-fixed.yml"
REF = "costflow-signing-fixed-v1"
FIELDS = {
    "build_run_id",
    "artifact_id",
    "source_commit",
    "artifact_sha256",
    "manifest_sha256",
    "inventory_sha256",
}
CODE = {
    "commit": "04618b7ea79dd23f7d7e8602a3bd9e17c3187325",
    "tree": "6abc194937b65be8def157292f5686665e6c8a33",
}
INTAKE = {
    "commit": "d32fc2f3047186a798e19dd55917cd991d84b211",
    "tree": "5fab76fd24a9e5c7946c7515a20f1f27735dfb8a",
}
LIMITS = {
    "max_jobs": 1,
    "max_attempts": 1,
    "job_minutes": 30,
    "transport_bytes": 249561088,
    "unpacked_bytes": 1073741824,
    "max_files": 10007,
    "history_runs": 1000,
    "retention_days": 1,
    "max_incremental_usd": 0,
}
AUTHORIZATIONS = {
    "workflow_installation",
    "controller_pat_custody",
    "source_read_pat_custody",
    "persistent_pfx_custody",
    "standing_signing_scope",
    "native_standing_adapter",
    "history_integrity_boundary",
    "resource_budget",
}


def require(value: bool, code: str) -> None:
    gate._require(value, code, code)


def rejection_code(error: Exception) -> str:
    """Report fixed adapter codes only, never exception text or input values."""
    code = getattr(error, "code", None)
    return (
        code
        if isinstance(code, str) and re.fullmatch(r"FIXED_[A-Z0-9_]{1,80}", code)
        else "FIXED_ADAPTER_REJECTED"
    )


def encoded(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def check_request(value: dict) -> dict:
    require(isinstance(value, dict) and set(value) == FIELDS, "FIXED_INPUT_FIELDS")
    for name in ("build_run_id", "artifact_id"):
        require(
            isinstance(value[name], str)
            and re.fullmatch(r"[1-9][0-9]{0,18}", value[name]) is not None
            and int(value[name]) <= 2**63 - 1,
            "FIXED_INPUT_ID",
        )
    require(gate._hex(value["source_commit"], 40), "FIXED_INPUT_COMMIT")
    require(
        all(gate._hex(value[name]) for name in FIELDS if name.endswith("sha256")),
        "FIXED_INPUT_HASH",
    )
    return dict(value)


def check_policy(policy: dict) -> None:
    require(
        set(policy)
        == {
            "schema",
            "execution_enabled",
            "source_repository",
            "signing_repository",
            "workflow",
            "ref",
            "signer",
            "intake",
            "approved_producers",
            "approved_sources",
            "retired_artifacts",
            "limits",
            "authorizations",
        },
        "FIXED_POLICY_FIELDS",
    )
    require(
        policy["schema"] == "costflow.fixed_signing_preparation.v1"
        and type(policy["execution_enabled"]) is bool
        and policy["source_repository"] == SOURCE
        and policy["signing_repository"] == DESTINATION
        and policy["workflow"] == WORKFLOW
        and policy["ref"] == REF
        and gate._same(policy["signer"], CODE)
        and gate._same(policy["intake"], INTAKE)
        and gate._same(policy["limits"], LIMITS),
        "FIXED_POLICY_SCOPE",
    )
    require(
        isinstance(policy["authorizations"], dict)
        and set(policy["authorizations"]) == AUTHORIZATIONS
        and all(v is policy["execution_enabled"] for v in policy["authorizations"].values()),
        "FIXED_AUTHORIZATION_INCOMPLETE",
    )
    require(
        isinstance(policy["approved_producers"], list)
        and isinstance(policy["approved_sources"], list)
        and isinstance(policy["retired_artifacts"], list)
        and len(policy["retired_artifacts"]) <= LIMITS["history_runs"]
        and all(
            isinstance(value, str)
            and re.fullmatch(r"[1-9][0-9]{0,18}", value)
            and int(value) <= 2**63 - 1
            for value in policy["retired_artifacts"]
        )
        and len(set(policy["retired_artifacts"])) == len(policy["retired_artifacts"]),
        "FIXED_POLICY_ALLOWLIST",
    )
    for producer in policy["approved_producers"]:
        require(
            isinstance(producer, dict)
            and set(producer) == {"workflow_path", "commit", "branch", "artifact_name"}
            and producer["workflow_path"] == ".github/workflows/cloud-unsigned-product.yml"
            and gate._hex(producer["commit"], 40)
            and isinstance(producer["branch"], str)
            and re.fullmatch(
                r"cloud/unsigned-product-activation-[A-Za-z0-9-]{1,80}", producer["branch"]
            )
            is not None
            and producer["artifact_name"] == "costflow-unsigned-product",
            "FIXED_PRODUCER_ALLOWLIST",
        )
    for source in policy["approved_sources"]:
        require(
            isinstance(source, dict)
            and set(source) == {"commit", "tree"}
            and gate._hex(source["commit"], 40)
            and gate._hex(source["tree"], 40),
            "FIXED_SOURCE_ALLOWLIST",
        )


def dispatch_plan(request: dict, policy: dict) -> dict:
    request = check_request(request)
    check_policy(policy)
    require(
        request["artifact_id"] not in policy["retired_artifacts"], "FIXED_LEGACY_ARTIFACT_CONSUMED"
    )
    return {
        "schema": "costflow.fixed_signing_dispatch_plan.v1",
        "method": "POST",
        "url": f"https://api.github.com/repos/{DESTINATION}/actions/workflows/{WORKFLOW}/dispatches",
        "body": {"ref": REF, "inputs": request},
        "request_sent": False,
        "api_version": "2026-03-10",
        "execution_allowed": False,
        "signing_allowed": False,
        "release_allowed": False,
        "deploy_allowed": False,
        "missing_authorizations": sorted(
            k for k, v in policy["authorizations"].items() if v is False
        ),
        "request_fingerprint": hashlib.sha256(encoded(request)).hexdigest(),
        "display_title": f"CostFlow fixed signing artifact {request['artifact_id']}",
    }


def verify_producer(request: dict, policy: dict, run: dict, artifact: dict) -> None:
    require(
        request["artifact_id"] not in policy["retired_artifacts"], "FIXED_LEGACY_ARTIFACT_CONSUMED"
    )
    require(
        type(run.get("id")) is int
        and run["id"] == int(request["build_run_id"])
        and type(run.get("run_attempt")) is int
        and run["run_attempt"] == 1
        and run.get("event") == "push"
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and run["repository"]["full_name"] == run["head_repository"]["full_name"] == SOURCE
        and run["actor"]["login"] == run["triggering_actor"]["login"] == "justintanghx",
        "FIXED_PRODUCER_IDENTITY",
    )
    matches = [
        p
        for p in policy["approved_producers"]
        if p["commit"] == run.get("head_sha")
        and p["branch"] == run.get("head_branch")
        and p["workflow_path"] == run.get("path")
    ]
    require(len(matches) == 1, "FIXED_PRODUCER_NOT_APPROVED")
    require(
        type(artifact.get("id")) is int
        and artifact["id"] == int(request["artifact_id"])
        and artifact.get("expired") is False
        and artifact.get("name") == matches[0]["artifact_name"]
        and type(artifact.get("size_in_bytes")) is int
        and 0 < artifact["size_in_bytes"] <= LIMITS["transport_bytes"]
        and artifact.get("digest") == "sha256:" + request["artifact_sha256"]
        and type(artifact["workflow_run"].get("id")) is int
        and artifact["workflow_run"]["id"] == run["id"]
        and artifact["workflow_run"]["head_sha"] == run["head_sha"]
        and artifact["workflow_run"]["head_branch"] == run["head_branch"],
        "FIXED_ARTIFACT_PROVENANCE",
    )


def verify_history(request: dict, history: dict, current_id: str) -> None:
    require(
        isinstance(current_id, str) and re.fullmatch(r"[1-9][0-9]{0,18}", current_id) is not None,
        "FIXED_CURRENT_RUN_ID",
    )
    require(
        set(history) == {"pages_complete", "total_count", "workflow_runs"}
        and history["pages_complete"] is True
        and type(history["total_count"]) is int
        and isinstance(history["workflow_runs"], list)
        and 0 < history["total_count"] == len(history["workflow_runs"]) <= LIMITS["history_runs"],
        "FIXED_HISTORY_INCOMPLETE",
    )
    rows = history["workflow_runs"]
    require(
        all(type(r.get("id")) is int for r in rows) and len({r["id"] for r in rows}) == len(rows),
        "FIXED_HISTORY_IDS",
    )
    matches = [
        r
        for r in rows
        if r.get("display_title") == f"CostFlow fixed signing artifact {request['artifact_id']}"
    ]
    require(
        len(matches) == 1
        and matches[0]["id"] == int(current_id)
        and type(matches[0].get("run_attempt")) is int
        and matches[0]["run_attempt"] == 1,
        "FIXED_ARTIFACT_ALREADY_CONSUMED",
    )
    # All earlier failure/cancel states consume the artifact. This is not durable
    # against an Actions:write principal deleting the underlying run history.


def verify_bytes(
    request: dict, policy: dict, artifact: dict, manifest_path: Path, outer: Path, transport: Path
) -> None:
    manifest = gate._json(manifest_path, request["manifest_sha256"])
    require(
        set(manifest) == {"schema", "source", "files", "sign_targets", "transport_metadata"}
        and manifest["schema"] == "costflow.fixed_signing_inventory.v1"
        and manifest["source"] in policy["approved_sources"]
        and manifest["source"]["commit"] == request["source_commit"]
        and manifest["sign_targets"] == ["CostFlow.exe"],
        "FIXED_MANIFEST_SCOPE",
    )
    declared = gate._declared_inventory(manifest["files"])
    require(
        hashlib.sha256(encoded(manifest["files"])).hexdigest() == request["inventory_sha256"],
        "FIXED_INVENTORY_HASH",
    )
    require(
        [p for p in declared if PurePosixPath(p).name.casefold() == "costflow.exe"]
        == ["CostFlow.exe"],
        "FIXED_UNIQUE_COSTFLOW_TARGET",
    )
    metadata = gate._declared_inventory(manifest["transport_metadata"], generated=True)
    require(
        set(metadata)
        == {
            "source.zip",
            "experiment.json",
            "policy.json",
            "evidence/identity.json",
            "evidence/unsigned-build.json",
            "evidence/self-test.txt",
            "package-metadata/[Content_Types].xml",
        },
        "FIXED_TRANSPORT_METADATA",
    )
    expected = {"payload/" + name: row for name, row in declared.items()} | metadata
    require(
        len(expected) <= LIMITS["max_files"]
        and sum(r["bytes"] for r in expected.values()) <= LIMITS["unpacked_bytes"],
        "FIXED_UNPACKED_CAP",
    )
    for path in (outer, transport):
        gate._ordinary(path)
        require(0 < path.stat().st_size <= LIMITS["transport_bytes"], "FIXED_ARCHIVE_CAP")
    outer_sha, transport_sha = gate._sha256(outer), gate._sha256(transport)
    require(
        outer_sha == request["artifact_sha256"]
        and outer.stat().st_size == artifact["size_in_bytes"],
        "FIXED_OUTER_BYTES",
    )
    with zipfile.ZipFile(outer) as z:
        require(
            len(z.infolist()) == 1
            and z.infolist()[0].filename == "unsigned-product.zip"
            and z.infolist()[0].file_size == transport.stat().st_size,
            "FIXED_OUTER_MEMBER",
        )
        package_content_digest(outer)
        with z.open("unsigned-product.zip") as stream:
            require(
                hashlib.file_digest(stream, "sha256").hexdigest() == transport_sha,
                "FIXED_TRANSPORT_BYTES",
            )
    # Reuse retained ZIP path/type/collision/CRC validation; never extract/run a file.
    with zipfile.ZipFile(transport) as z:
        members = z.infolist()
        require(
            len(members) == len(expected)
            and {r.filename for r in members} == set(expected)
            and all(not r.is_dir() for r in members),
            "FIXED_MEMBER_COVERAGE",
        )
        require(
            all(info.file_size == expected[info.filename]["bytes"] for info in members),
            "FIXED_MEMBER_SIZE",
        )
        package_content_digest(transport)
        for info in members:
            row = expected[info.filename]
            require(info.file_size == row["bytes"], "FIXED_MEMBER_SIZE")
            with z.open(info) as stream:
                require(
                    hashlib.file_digest(stream, "sha256").hexdigest() == row["sha256"],
                    "FIXED_MEMBER_HASH",
                )
        with z.open("source.zip") as stream, zipfile.ZipFile(stream) as source:
            require(
                source.comment == request["source_commit"].encode("ascii"),
                "FIXED_SOURCE_ARCHIVE_COMMIT",
            )
    require(
        gate._sha256(outer) == outer_sha
        and gate._sha256(transport) == transport_sha
        and gate._sha256(manifest_path) == request["manifest_sha256"],
        "FIXED_FINAL_READBACK",
    )


def preflight(
    request: dict,
    policy: dict,
    run: dict,
    artifact: dict,
    history: dict,
    current_id: str,
    manifest: Path,
    outer: Path,
    transport: Path,
) -> dict:
    plan = dispatch_plan(request, policy)
    verify_producer(request, policy, run, artifact)
    verify_history(request, history, current_id)
    verify_bytes(request, policy, artifact, manifest, outer, transport)
    return {
        **plan,
        "input_consistent": True,
        "metadata_authenticated_by_offline_checker": False,
        "retained_history_duplicate_check_passed": True,
        "durable_idempotency_qualified": False,
        "native_intake_and_standing_adapter_required": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["dispatch-plan", "preflight"])
    for name in (
        "request",
        "policy",
        "run",
        "artifact",
        "history",
        "manifest",
        "outer",
        "transport",
    ):
        parser.add_argument("--" + name, type=Path, required=name in {"request", "policy"})
    parser.add_argument("--current-run-id")
    args = parser.parse_args()
    try:

        def load(p):
            return gate._json(p, gate._sha256(p))

        request, policy = load(args.request), load(args.policy)
        if args.mode == "dispatch-plan":
            result = dispatch_plan(request, policy)
        else:
            require(
                all(
                    getattr(args, name) is not None
                    for name in (
                        "run",
                        "artifact",
                        "history",
                        "manifest",
                        "outer",
                        "transport",
                        "current_run_id",
                    )
                ),
                "FIXED_PREFLIGHT_ARGUMENTS",
            )
            result = preflight(
                request,
                policy,
                load(args.run),
                load(args.artifact),
                load(args.history),
                args.current_run_id,
                args.manifest,
                args.outer,
                args.transport,
            )
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except Exception as error:
        print(
            json.dumps(
                {
                    "input_consistent": False,
                    "execution_allowed": False,
                    "signing_allowed": False,
                    "release_allowed": False,
                    "reason_code": rejection_code(error),
                }
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
