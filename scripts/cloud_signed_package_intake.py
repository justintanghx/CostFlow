"""Completed derived package intake for secret-free Windows QA; never repacks."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from scripts import cloud_derived_package_owner as owner
from scripts import cloud_qa_verification_trust as qa_trust
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import release_signing_preflight as gate


def consume_signed_package(policy_path, policy_sha256, owner_run_id, artifact_id,
                           artifact_sha256, destination, *, deadline):
    """Acquire original completed artifact via fixed GitHub APIs, verify, return paths.

    No caller-provided API records, authentication booleans, callbacks or saved
    Invocation enter this API. Read-only token access is limited to acquisition;
    the caller clears those credentials before installation QA. This function
    does not build, sign, execute, install, restore a controller, or publish.
    """
    policy_path, destination = Path(policy_path), Path(destination)
    value = owner.policy({"path": str(policy_path), **wrapper.identity(policy_path)})
    owner.require(gate._sha256(policy_path) == policy_sha256, "POLICY_HASH")
    owner.require(not any(key.startswith("COSTFLOW_SIGNING_") or key.startswith("SIGNING_") for key in os.environ), "QA_PRIVATE_ENV")
    owner.require(all(os.environ.get(k) == v for k, v in {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows",
        "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_REPOSITORY": owner.SIGNING_REPOSITORY,
        "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx"}.items()), "QA_HOST")
    wrapper.budget(deadline)
    owner.require(0 < deadline - time.monotonic() <= 1200 and destination.is_absolute()
        and ".." not in destination.parts and not destination.exists()
        and not any(p.is_symlink() or p.is_junction() for p in (destination, *destination.parents)), "INTAKE_ROOT")
    api = owner.GitHub(value, deadline)
    api.fixed(value["stage"])
    run = api.run(value["stage"], owner_run_id, completed=True)
    artifact = api.artifact(value["stage"], run, artifact_id, artifact_sha256,
        f"costflow-derived-package-{owner_run_id}-attempt1", value["limits"]["package_artifact_bytes"])
    destination.mkdir()
    archive = destination / "github-artifact.zip"
    api.download(value["stage"], artifact, archive)
    owner.require(owner.unzip(archive, destination / "outer", value["limits"]["package_artifact_bytes"], deadline=deadline)
        == {"costflow-derived-package.zip"}, "PACKAGE_OUTER_SCOPE")
    package = destination / "outer/costflow-derived-package.zip"
    owner.unzip(package, destination / "verified", value["limits"]["expanded_bytes"], deadline=deadline)
    directory = destination / "verified"
    manifest_path = directory / "package-manifest.json"
    manifest = gate._json(manifest_path, gate._sha256(manifest_path))
    owner.require(manifest.get("schema") == "costflow.derived_package_manifest.v1"
        and manifest.get("source") == value["source"]
        and manifest.get("profile_sha256") == policy_sha256, "COMPLETED_MANIFEST")
    ids = manifest["root"]
    owner.require(ids["stage_run_id"] == str(owner_run_id), "PACKAGE_RUN_SUBSTITUTION")
    root, refreshed = owner.authenticate_root(api, ids["root_run_id"], ids["root_artifact_id"],
        ids["root_artifact_sha256"], owner_run_id, completed=True)
    producer = owner.authenticate_producer(api, ids["request"])
    owner.require(refreshed["ci_run_id"] == ids["ci_run_id"]
        and wrapper.identity(directory / "input/root-artifact.zip") == {
            "bytes": root["size_in_bytes"], "sha256": ids["root_artifact_sha256"]}
        and wrapper.identity(directory / "input/producer-artifact.zip") == {
            "bytes": producer["size_in_bytes"], "sha256": ids["request"]["artifact_sha256"]}, "FINAL_AUTHENTICATED_ROOT")
    # Bind every original root receipt/request before the independent public
    # trust approval is examined. No caller/owner boolean authenticates these.
    receipts, _, _ = owner.verify_root_receipts(value, directory, ids, deadline)
    owner.verify_source(value, directory / "source.zip")
    gate.verify_source_archive(receipts["request-policy.json"], directory / "source.zip")
    owner.verify_original_producer(value, directory, receipts, deadline=deadline)
    # Recheck after API acquisition; a downloaded archive or file may not change
    # under a passing readback. Latest/source/history are observed again as well.
    processes = []
    with qa_trust.verification_envelope(value, ids, deadline, processes) as trust:
        work_deadline = trust.work_deadline
        api.deadline = work_deadline
        result = owner.verify_package(value, directory, work_deadline, process_diagnostics=processes)
        owner.require(result["manifest"] == manifest, "INTAKE_DRIFT")
        trust.guard()
        owner.require(owner.verify_package(value, directory, work_deadline, process_diagnostics=processes)["manifest"]
            == result["manifest"], "INTAKE_DRIFT")
        trust.guard()
        owner.authenticate_root(api, ids["root_run_id"], ids["root_artifact_id"], ids["root_artifact_sha256"],
            owner_run_id, completed=True)
        final_producer = owner.authenticate_producer(api, ids["request"])
        owner.require(all(final_producer[key] == producer[key] for key in ("id", "name", "size_in_bytes", "digest")),
            "FINAL_AUTHENTICATED_PRODUCER")
    wrapper.budget(deadline)
    trust_path = destination / "qa-trust-readback.json"
    wrapper.write_json(trust_path, trust.cleanup_result)
    readback = {"schema": "costflow.signed_package_intake.v1", "source": value["source"],
        "owner_run_id": str(owner_run_id), "artifact_id": artifact_id, "artifact": wrapper.identity(archive),
        "package": wrapper.identity(package), "manifest": wrapper.identity(directory / "package-manifest.json"),
        "original_api_acquisition": True, "completed_package_verified": True, "pack_calls": 0,
        "controller_restored": False, "qa_trust": wrapper.identity(trust_path), **owner.FALSE}
    path = destination / "intake-readback.json"
    wrapper.write_json(path, readback)
    return {"source": json.loads(json.dumps(value["source"])), "version": value["source"]["release_version"],
        "payload_dir": directory / "payload", "packages_dir": directory / "packages",
        "setup_path": directory / "packages" / wrapper.SETUP,
        "full_setup_path": directory / "packages" / owner.target(value, "full_setup"),
        "package_manifest": directory / "package-manifest.json", "intake_readback": path}
