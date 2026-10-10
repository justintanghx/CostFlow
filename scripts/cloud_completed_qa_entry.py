"""Disabled workflow wiring to the existing completed-package QA consumers.

No approval authoring, signing, installer, credential loader or native adapter.
The independent owner materializer must deliver exact external inputs first.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path

from scripts import cloud_dev
from scripts import cloud_release_assets as assets
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_outer_acceptance as outer
from scripts import release_signing_preflight as gate

PUBLIC_FALSE = (
    "complete_installer_chain_qualified",
    "release_qualified",
    "consumer_qualified",
    "native_trust_qualified",
    "formal_trust_acceptance_qualified",
    "product_acceptance_qualified",
    "production_changed",
    "binary_upload",
)
STAGES = {
    "owner_binding",
    "payload_readback",
    "pack_readback",
    "candidate_first_install",
    "baseline_for_setup",
    "ordinary_setup_upgrade",
    "baseline_for_shipping",
    "shipping_update_now",
    "login_update_preflight",
    "updater_progress",
    "automatic_restart",
    "second_cold_gui",
    "profile_preserved",
    "old_version_reinstall",
    "cleanup",
}


def require(condition):
    if not condition:
        raise RuntimeError("Completed QA wiring inputs rejected")


def source():
    value = {
        "commit": os.environ.get("FROZEN_SOURCE_SHA"),
        "tree": os.environ.get("FROZEN_SOURCE_TREE"),
    }
    require(all(gate._hex(v, 40) for v in value.values()))
    cloud_dev.check_source(**value)
    return value


def scratch():
    root = Path(os.environ.get("RUNNER_TEMP", ""))
    require(
        root.is_absolute() and ".." not in root.parts and not root.is_relative_to(cloud_dev.ROOT)
    )
    outer.literal(root)
    return root


def file_input(name, relative):
    path = scratch() / relative
    outer.literal(path)
    sha = os.environ.get(name, "")
    require(
        gate._hex(sha)
        and path.is_file()
        and 0 < path.stat().st_size <= 65536
        and gate._sha256(path) == sha
    )
    return str(path), sha


def arguments(mode):
    controls = source()
    app = {
        "commit": os.environ.get("EXPECTED_APPLICATION_COMMIT"),
        "tree": os.environ.get("EXPECTED_APPLICATION_TREE"),
        "release_version": os.environ.get("EXPECTED_APPLICATION_VERSION"),
    }
    current_path, current_sha = file_input(
        "CURRENT_INPUT_SHA256", "costflow-completed-qa-approval/current-input.json"
    )
    qa.current_source_payload_input(Path(current_path), current_sha, controls, app)
    # Delivery hashes are selected independently; the QA process never creates
    # these bodies, discovers approval identities or fills authority booleans.
    file_input("COSTFLOW_QA_TRUST_APPROVAL_SHA256", "costflow-derived-qa-approval/approval.json")
    assets.payload_qa_host(controls, os.environ, True)
    common = [
        "--source-commit",
        controls["commit"],
        "--source-tree",
        controls["tree"],
        "--expected-application-commit",
        app["commit"],
        "--expected-application-tree",
        app["tree"],
        "--expected-application-version",
        app["release_version"],
        "--batch-started-utc",
        os.environ.get("BATCH_STARTED_UTC", ""),
    ]
    if mode == "acquire":
        return [
            "--current-source",
            "--completed-package-qa",
            "--manifest",
            current_path,
            "--manifest-sha256",
            current_sha,
            *common,
            "--output",
            str(scratch() / "costflow-completed-qa-inputs"),
            "--apply",
        ]
    require(mode == "run")
    profile, profile_sha = file_input(
        "DERIVED_PROFILE_SHA256", "costflow-derived-approval/profile.json"
    )
    approval, approval_sha = file_input(
        "OUTER_APPROVAL_SHA256", "costflow-completed-qa-approval/outer-approval.json"
    )
    owner_run, artifact = (
        os.environ.get("DERIVED_OWNER_RUN_ID", ""),
        os.environ.get("DERIVED_ARTIFACT_ID", ""),
    )
    artifact_sha = os.environ.get("DERIVED_ARTIFACT_SHA256", "")
    require(
        all(re.fullmatch(r"[1-9][0-9]{0,19}", v) for v in (owner_run, artifact))
        and gate._hex(artifact_sha)
    )
    inputs = scratch() / "costflow-completed-qa-inputs"
    return [
        "--profile",
        "current-source",
        "--payload-scope",
        "full",
        "--freeze",
        current_path,
        "--freeze-sha256",
        current_sha,
        *common,
        "--signed-archive",
        str(inputs / "signed-outer.zip"),
        "--baseline-setup",
        str(inputs / "CostFlow-win-Setup-2.4.6.exe"),
        "--baseline-full",
        str(inputs / "CostFlow-2.4.6-1666f93cd34c-full.nupkg"),
        "--completed-package-policy",
        profile,
        "--completed-package-policy-sha256",
        profile_sha,
        "--completed-package-owner-run-id",
        owner_run,
        "--completed-package-artifact-id",
        artifact,
        "--completed-package-artifact-sha256",
        artifact_sha,
        "--outer-approval",
        approval,
        "--outer-approval-sha256",
        approval_sha,
        "--outer-confirmation",
        outer.CONFIRMATION,
        "--output",
        str(scratch() / "costflow-completed-qa"),
        "--confirm",
        qa.PAYLOAD_QA_CONFIRM,
        "--apply",
    ]


def challenge():
    controls = source()
    install_sha = os.environ.get("FROZEN_QA_WORKFLOW_SHA", "")
    ref = os.environ.get("FROZEN_QA_REF", "")
    require(
        gate._hex(install_sha, 40)
        and re.fullmatch(r"refs/tags/[A-Za-z0-9_.-]{1,100}", ref)
        and all(
            os.environ.get(k) == v
            for k, v in {
                "GITHUB_ACTIONS": "true",
                "RUNNER_OS": "Windows",
                "RUNNER_ENVIRONMENT": "github-hosted",
                "GITHUB_REPOSITORY": "justintanghx/CostFlow-Signing",
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_ACTOR": "justintanghx",
                "GITHUB_TRIGGERING_ACTOR": "justintanghx",
                "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_SHA": install_sha,
                "GITHUB_WORKFLOW_SHA": install_sha,
                "GITHUB_REF": ref,
                "GITHUB_WORKFLOW_REF": "justintanghx/CostFlow-Signing/.github/workflows/cloud-signing-prepared.yml@"
                + ref,
            }.items()
        )
    )
    batch = os.environ.get("OWNER_BATCH_SHA256", "")
    run = os.environ.get("GITHUB_RUN_ID", "")
    require(gate._hex(batch) and re.fullmatch(r"[1-9][0-9]{0,19}", run))
    from scripts import cloud_qa_verification_trust as trust

    value = {
        "schema": "costflow.completed_qa_runtime_challenge.v1",
        "approval": False,
        "owner_batch_sha256": batch,
        "controller_source": controls,
        "qa_context": {
            "repository": os.environ["GITHUB_REPOSITORY"],
            "event": "workflow_dispatch",
            "workflow_sha": install_sha,
            "ref": ref,
            "run_id": run,
            "actor": "justintanghx",
            "triggering_actor": "justintanghx",
            "attempt": 1,
            "account_sid": trust.account_sid(),
        },
    }
    path = scratch() / "costflow-completed-qa-challenge.json"
    raw = (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()
    require(len(raw) <= 4096 and not path.exists())
    with path.open("xb") as stream:
        stream.write(raw)
    return path


def public_report():
    controls = source()
    path = scratch() / "costflow-completed-qa/reports/summary.json"
    outer.literal(path)
    require(path.is_file() and 0 < path.stat().st_size <= 65536)
    value = gate._json(path, gate._sha256(path))
    require(
        value.get("schema") == "costflow.completed_package_qa_readback.v1"
        and value.get("source") == controls
        and value.get("qa_pack_calls") == 0
        and type(value["qa_pack_calls"]) is int
        and value.get("retention_days_required") == 1
        and type(value["retention_days_required"]) is int
        and all(value.get(k) is False for k in PUBLIC_FALSE)
    )
    stages, process = value["stages"], value["owned_process_cleanup"]
    require(
        type(stages) is dict
        and set(stages) <= STAGES
        and all(v in {"passed", "failed", "blocked", "not-executed"} for v in stages.values())
        and type(value["passed"]) is bool
        and type(value["outer_terminal_received"]) is bool
        and (
            value["full_setup_installer_executed"] is None
            or type(value["full_setup_installer_executed"]) is bool
        )
        and (
            value["installer_completed_count"] is None
            or type(value["installer_completed_count"]) is int
            and 0 <= value["installer_completed_count"] <= 2
        )
        and type(process) is dict
        and set(process) == set(qa.diagnostic_state())
        and all(
            type(process[k]) is bool
            for k in (
                "expected_window_observed",
                "other_window_guards_passed",
                "owned_cleanup_completed",
            )
        )
        and all(
            type(process[k]) is int and 0 <= process[k] <= 128
            for k in ("cleanup_failures", "forced_owned_stops")
        )
        and type(value["trust_cleanup"]["confirmed"]) is bool
    )
    if value["passed"]:
        required = STAGES - {"updater_progress"}
        require(
            value["outer_terminal_received"] is True
            and value["full_setup_installer_executed"] is True
            and value["installer_completed_count"] == 2
            and value["trust_cleanup"]["confirmed"] is True
            and process["owned_cleanup_completed"] is True
            and process["cleanup_failures"] == 0
            and all(stages.get(k) == "passed" for k in required)
        )
    # Nested raw cleanup details, paths, API bodies, profiles and arbitrary
    # receipt extensions never enter this explicit public projection.
    safe = {
        "schema": "costflow.completed_package_qa_public_summary.v1",
        "source": controls,
        "passed": value["passed"],
        "qa_pack_calls": 0,
        "stages": stages,
        "outer_terminal_received": value["outer_terminal_received"],
        "full_setup_installer_executed": value["full_setup_installer_executed"],
        "installer_completed_count": value["installer_completed_count"],
        "owned_process_cleanup": process,
        "trust_cleanup_confirmed": value["trust_cleanup"]["confirmed"],
        **{k: False for k in PUBLIC_FALSE},
        "retention_days_required": 1,
    }
    target = scratch() / "costflow-completed-qa-public-summary.json"
    outer.literal(target)
    require(not target.exists())
    raw = (json.dumps(safe, sort_keys=True, allow_nan=False) + "\n").encode()
    require(len(raw) <= 65536)
    with target.open("xb") as stream:
        stream.write(raw)
    source()
    return target


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("challenge", "acquire", "run", "report"))
    mode = parser.parse_args(argv).mode
    try:
        if any(
            "PFX" in k.upper() or k.upper().startswith(("SIGNING_", "COSTFLOW_SIGNING_"))
            for k in os.environ
        ):
            raise RuntimeError("Private signing environment refused")
        if mode == "challenge":
            challenge()
            return 0
        if mode == "report":
            public_report()
            return 0
        args = arguments(mode)
        # Existing consumers persist receipts; their raw stdout is not a public
        # upload/log projection. Exceptions retain a fixed sanitized failure.
        with open(os.devnull, "w") as sink, redirect_stdout(sink):
            if mode == "acquire":
                return assets.main(args)
            previous = sys.argv
            try:
                sys.argv = ["cloud_windows_acceptance.py", *args]
                return qa.main()
            finally:
                sys.argv = previous
    except Exception:
        print(json.dumps({"completed_qa_wiring_failed": True, "stage": mode}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
