"""Execute and validate one structured PRODUCT_BEHAVIOR_PARITY UI harness run.

This collector deliberately does not invent the deterministic business fixture
or pretend that an unbound historical package came from a particular commit.
It launches a caller-supplied real-UI harness, passes the exact fixture through
environment variables, and emits runner evidence only after every contract
scenario contains complete structured state and real UI-entry metadata.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

RUNNER_SCHEMA = "costflow.product_behavior_runner.v1"
OBSERVATIONS_SCHEMA = "costflow.product_behavior_observations.v1"
FIXTURE_SCHEMA = "costflow.product_behavior_fixture.v1"
CONTRACT_SCHEMA = "costflow.product_behavior_parity.contract.v1"


class EvidenceError(ValueError):
    """Raised when a harness run cannot become release evidence."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_object(path: Path, *, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{label} is not readable JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise EvidenceError(f"{label} must be a JSON object")
    return payload


def _hex(value: str, length: int, *, label: str) -> str:
    clean = str(value or "").strip().lower()
    if len(clean) != length or any(char not in "0123456789abcdef" for char in clean):
        raise EvidenceError(f"{label} must be {length} hexadecimal characters")
    return clean


def _descriptor(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_file():
        raise EvidenceError(f"artifact is missing: {resolved}")
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256(resolved),
    }


def _fixture_descriptor(path: Path) -> dict[str, Any]:
    payload = _json_object(path, label="deterministic fixture")
    if payload.get("schema") != FIXTURE_SCHEMA:
        raise EvidenceError(f"fixture schema must equal {FIXTURE_SCHEMA}")
    fixture_id = str(payload.get("fixture_id") or "").strip()
    if not fixture_id:
        raise EvidenceError("fixture_id is required")
    if not isinstance(payload.get("seed"), int):
        raise EvidenceError("fixture seed must be an integer")
    if not isinstance(payload.get("data"), dict) or not payload["data"]:
        raise EvidenceError("fixture data must be a non-empty object")
    return {"schema": FIXTURE_SCHEMA, "fixture_id": fixture_id, **_descriptor(path)}


def _expanded_scenarios(contract: Mapping[str, Any]) -> list[dict[str, Any]]:
    expanded: list[dict[str, Any]] = []
    for raw in contract.get("runtime_scenarios", []):
        if not isinstance(raw, Mapping):
            continue
        template = str(raw.get("id") or "")
        expansion = str(raw.get("expand") or "")
        if expansion:
            values = contract.get(expansion, [])
            token = "view" if expansion == "required_views" else "import_type"
            for value in values if isinstance(values, list) else []:
                item = dict(raw)
                item["id"] = template.format(**{token: value})
                expanded.append(item)
        else:
            expanded.append(dict(raw))
    return expanded


def _path_present(payload: Mapping[str, Any], dotted_path: str) -> bool:
    current: Any = payload
    for part in dotted_path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False
        current = current[part]
    return True


def _validated_observations(
    payload: Mapping[str, Any],
    *,
    fixture_sha256: str,
    contract: Mapping[str, Any],
) -> dict[str, Any]:
    if payload.get("schema") != OBSERVATIONS_SCHEMA:
        raise EvidenceError(f"harness schema must equal {OBSERVATIONS_SCHEMA}")
    if str(payload.get("fixture_sha256") or "").lower() != fixture_sha256:
        raise EvidenceError("harness fixture SHA-256 does not match collector fixture")
    isolation = payload.get("isolation")
    if not isinstance(isolation, dict) or any(
        isolation.get(field) is not expected
        for field, expected in (
            ("disposable_profile", True),
            ("host_business_data_access", False),
            ("fixture_reset", True),
        )
    ):
        raise EvidenceError("harness did not prove a disposable isolated fixture profile")

    expected_views = {str(item) for item in contract.get("required_views", [])}
    expected_imports = {str(item) for item in contract.get("required_imports", [])}
    actual_views = {str(item) for item in payload.get("views", [])}
    actual_imports = {str(item) for item in payload.get("imports", [])}
    if actual_views != expected_views:
        raise EvidenceError("harness views do not exactly cover the contract")
    if actual_imports != expected_imports:
        raise EvidenceError("harness imports do not exactly cover the contract")

    raw_scenarios = payload.get("scenarios")
    if not isinstance(raw_scenarios, list):
        raise EvidenceError("harness scenarios must be a list")
    scenarios: dict[str, dict[str, Any]] = {}
    for raw in raw_scenarios:
        if not isinstance(raw, dict):
            raise EvidenceError("every harness scenario must be an object")
        scenario_id = str(raw.get("id") or "")
        if not scenario_id or scenario_id in scenarios:
            raise EvidenceError("harness scenario IDs must be non-empty and unique")
        scenarios[scenario_id] = raw

    expected = {str(item.get("id") or ""): item for item in _expanded_scenarios(contract)}
    if set(scenarios) != set(expected):
        raise EvidenceError("harness scenarios do not exactly cover the contract")
    for scenario_id, required in expected.items():
        scenario = scenarios[scenario_id]
        if scenario.get("status") != "PASS":
            raise EvidenceError(f"scenario {scenario_id} did not PASS")
        execution = scenario.get("execution")
        if not isinstance(execution, dict) or execution.get("driver") != "real_ui":
            raise EvidenceError(f"scenario {scenario_id} lacks real_ui execution proof")
        if not str(execution.get("entrypoint") or "").strip():
            raise EvidenceError(f"scenario {scenario_id} lacks a UI entrypoint")
        for field in ("actions", "observed_control_ids"):
            values = execution.get(field)
            if not isinstance(values, list) or not values or any(
                not str(value or "").strip() for value in values
            ):
                raise EvidenceError(f"scenario {scenario_id} lacks {field}")
        state = scenario.get("state")
        if not isinstance(state, dict):
            raise EvidenceError(f"scenario {scenario_id} lacks structured state")
        for dotted_path in required.get("required_state_paths", []):
            if not _path_present(state, str(dotted_path)):
                raise EvidenceError(f"scenario {scenario_id} lacks state path {dotted_path}")
    return {
        "isolation": isolation,
        "views": sorted(actual_views),
        "imports": sorted(actual_imports),
        "scenarios": [scenarios[key] for key in sorted(scenarios)],
    }


def _old_runtime_asset(path: Path, identity_path: Path) -> tuple[dict[str, Any], dict[str, str]]:
    identity = _json_object(identity_path, label="oracle identity")
    assets = identity.get("assets")
    if not isinstance(assets, list) or len(assets) != 1 or not isinstance(assets[0], dict):
        raise EvidenceError("oracle identity must contain exactly one auxiliary runtime asset")
    expected = assets[0]
    package = _descriptor(path)
    if package["size"] != expected.get("size") or package["sha256"].upper() != str(
        expected.get("sha256") or ""
    ).upper():
        raise EvidenceError("old runtime package does not match the confirmed oracle asset")
    if expected.get("source_commit_binding") != "UNBOUND" or expected.get("usage") != (
        "AUXILIARY_ISOLATED_UI_ONLY"
    ):
        raise EvidenceError("old runtime package provenance must remain explicitly UNBOUND")
    embedded = expected.get("embedded_executable")
    if not isinstance(embedded, dict):
        raise EvidenceError("oracle identity lacks embedded executable identity")
    inner_path = str(embedded.get("path") or "")
    try:
        with zipfile.ZipFile(path) as archive:
            executable = archive.read(inner_path)
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise EvidenceError("old runtime embedded executable is unreadable") from exc
    actual_executable = {
        "path": inner_path,
        "size": len(executable),
        "sha256": hashlib.sha256(executable).hexdigest(),
    }
    if actual_executable["size"] != embedded.get("size") or actual_executable[
        "sha256"
    ].upper() != str(embedded.get("sha256") or "").upper():
        raise EvidenceError("old runtime embedded executable identity mismatch")
    oracle_source = {
        "commit": _hex(identity.get("commit"), 40, label="oracle commit"),
        "tree": _hex(identity.get("tree"), 40, label="oracle tree"),
    }
    return (
        {
            "source_commit_binding": "UNBOUND",
            "usage": "AUXILIARY_ISOLATED_UI_ONLY",
            "package": package,
            "executable": actual_executable,
        },
        oracle_source,
    )


def _authenticode(path: Path) -> dict[str, str]:
    quoted = str(path.resolve()).replace("'", "''")
    command = (
        "$s=Get-AuthenticodeSignature -LiteralPath '"
        + quoted
        + "'; [ordered]@{status=[string]$s.Status; thumbprint=[string]$s.SignerCertificate.Thumbprint}"
        " | ConvertTo-Json -Compress"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if completed.returncode != 0:
        return {"status": "", "thumbprint": ""}
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {"status": "", "thumbprint": ""}
    return {
        "status": str(payload.get("status") or ""),
        "thumbprint": str(payload.get("thumbprint") or "").upper(),
    }


def _current_runtime_asset(
    path: Path, *, commit: str, tree: str, signer_thumbprint: str
) -> tuple[dict[str, Any], dict[str, str]]:
    source = {
        "commit": _hex(commit, 40, label="source commit"),
        "tree": _hex(tree, 40, label="source tree"),
    }
    signer = _hex(signer_thumbprint, 40, label="signer thumbprint").upper()
    signature = _authenticode(path)
    if signature != {"status": "Valid", "thumbprint": signer}:
        raise EvidenceError("current runtime asset Authenticode identity mismatch")
    return (
        {
            "source_commit_binding": "BOUND",
            "usage": "FINAL_SIGNED_UI",
            **source,
            "executable": _descriptor(path),
            "signature": signature,
        },
        source,
    )


def collect(args: argparse.Namespace) -> dict[str, Any]:
    contract = _json_object(args.contract, label="product behavior contract")
    if contract.get("schema") != CONTRACT_SCHEMA:
        raise EvidenceError(f"contract schema must equal {CONTRACT_SCHEMA}")
    fixture = _fixture_descriptor(args.fixture)
    if args.kind == "old":
        if args.oracle_identity is None:
            raise EvidenceError("old collection requires --oracle-identity")
        runtime_asset, source = _old_runtime_asset(args.runtime_asset, args.oracle_identity)
        source_key = "oracle_source"
    else:
        runtime_asset, source = _current_runtime_asset(
            args.runtime_asset,
            commit=args.source_commit,
            tree=args.source_tree,
            signer_thumbprint=args.signer_thumbprint,
        )
        source_key = "binding"

    try:
        command = json.loads(args.harness_command_json)
    except json.JSONDecodeError as exc:
        raise EvidenceError("harness command must be a JSON string array") from exc
    if not isinstance(command, list) or not command or any(
        not isinstance(item, str) or not item for item in command
    ):
        raise EvidenceError("harness command must be a non-empty JSON string array")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="costflow-product-behavior-") as temp_dir:
        raw_path = Path(temp_dir) / "observations.json"
        env = os.environ.copy()
        env.update(
            {
                "COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE": str(args.fixture.resolve()),
                "COSTFLOW_PRODUCT_BEHAVIOR_FIXTURE_SHA256": str(fixture["sha256"]),
                "COSTFLOW_PRODUCT_BEHAVIOR_RAW_OUTPUT": str(raw_path),
            }
        )
        completed = subprocess.run(
            command,
            cwd=args.harness_cwd,
            env=env,
            check=False,
            capture_output=True,
            timeout=args.timeout_seconds,
        )
        if completed.returncode != 0 or not raw_path.is_file():
            raise EvidenceError("real-UI harness failed or produced no observation file")
        observations = _validated_observations(
            _json_object(raw_path, label="harness observations"),
            fixture_sha256=str(fixture["sha256"]),
            contract=contract,
        )

    command_sha256 = hashlib.sha256(
        json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "schema": RUNNER_SCHEMA,
        "runner_kind": args.kind,
        source_key: source,
        "runtime_asset": runtime_asset,
        "fixture": fixture,
        "harness": {
            "command_sha256": command_sha256,
            "exit_code": 0,
            "structured_real_ui": True,
        },
        **observations,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    collect_parser = subparsers.add_parser("collect")
    collect_parser.add_argument("--kind", choices=("old", "current"), required=True)
    collect_parser.add_argument("--contract", type=Path, required=True)
    collect_parser.add_argument("--fixture", type=Path, required=True)
    collect_parser.add_argument("--runtime-asset", type=Path, required=True)
    collect_parser.add_argument("--oracle-identity", type=Path)
    collect_parser.add_argument("--source-commit", default="")
    collect_parser.add_argument("--source-tree", default="")
    collect_parser.add_argument("--signer-thumbprint", default="")
    collect_parser.add_argument("--harness-command-json", required=True)
    collect_parser.add_argument("--harness-cwd", type=Path)
    collect_parser.add_argument("--timeout-seconds", type=int, default=3600)
    collect_parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = collect(args)
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    except (EvidenceError, OSError, subprocess.TimeoutExpired):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
