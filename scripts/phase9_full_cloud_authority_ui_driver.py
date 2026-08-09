#!/usr/bin/env python3
"""Drive FULL-CLOUD authority receipts through the real Qt desktop boundary.

The terminal executor invokes this script once per import identity and once for
the cross-client authority trace.  The driver never accepts caller-supplied
pass/fail fields.  It constructs the shipping ``MainWindow`` and
``HttpCloudRuntime``, uses disposable SQLite/cache roots, and talks only to a
loopback staging Business API.  Missing runtime inputs fail closed and still
produce a machine-readable RED receipt.
"""

from __future__ import annotations

import argparse
import csv
import functools
import gc
import hashlib
import importlib
import inspect
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import (
    ExitStack,
    contextmanager,
    redirect_stderr,
    redirect_stdout,
)
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from types import MethodType
from typing import Any, NamedTuple
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.phase9_terminal_credentials import (  # noqa: E402
    complete_red_evidence,
    safe_evidence_value,
    sanitize_exception_message,
)

SCENARIO_SCHEMA = "costflow.full_cloud_authority_terminal.v1"
RECEIPT_SCHEMA = "costflow.authority_ui_driver_receipt.v1"
RAMP_FOCUSED_SCENARIO_SCHEMA = "costflow.ramp_focused_staging.scenario.v1"
RAMP_FOCUSED_PREPARE_SCHEMA = "costflow.ramp_focused_staging.prepare.v1"
RAMP_FOCUSED_PREPARED_SCHEMA = "costflow.ramp_focused_staging.prepared.v1"
RAMP_FOCUSED_OBSERVATION_SCHEMA = "costflow.ramp_focused_staging.observation.v1"
RAMP_FOCUSED_CONTINUATION_SCHEMA = (
    "costflow.ramp_focused_staging.import_continuation.v1"
)
RAMP_REPLAY_OBSERVATION_SCHEMA = "costflow.ramp_focused_replay.observation.v1"
RAMP_CONTROLLED_CASE_SCENARIO_SCHEMA = (
    "costflow.ramp_controlled_case.scenario.v1"
)
RAMP_CONTROLLED_CASE_OBSERVATION_SCHEMA = (
    "costflow.ramp_controlled_case.observation.v1"
)
RELEASE_VERSION = "2.2.2"
DRIVER_MODULE = "scripts.phase9_full_cloud_authority_ui_driver"
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_PHASE3_API_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
_PHASE3_API_CLIENT_HOSTS = {"127.0.0.1", "::1"}
_PHASE3_API_CONTRACT_ENV = "COSTFLOW_PHASE3_LOOPBACK_API_CONTRACT"
_PHASE3_DATABASE_NAME_PREFIX_BY_MODE = {
    "disposable_ramp_candidate": "costflow_staging_phase3_candidate_",
    "disposable_ramp_controlled_case": "costflow_staging_phase3_controlled_",
}
_IMPORT_EVENTS = ("preview_ready", "confirm_submitted", "confirmed")
_CALLER_RESULT_FIELDS = {
    "authoritative_readback",
    "dead_letter",
    "dead_letter_verified",
    "idempotency",
    "lease",
    "occ_revision",
    "passed",
    "permission",
    "postgres_roundtrip",
    "retry",
    "retry_verified",
    "same_content_hash",
    "same_revision",
}
_SOURCE_KEYS = {
    "source_speed_lark": "speed_lark",
    "source_payment_lark": "payment_lark",
    "source_ramp": "ramp",
}
_PHASE3_RAMP_PROJECTION_JOB_TYPES = (
    "fingerprint_source_rows",
    "rebuild_split_rows",
    "rebuild_vendor_resolution",
    "recalculate_supplier_rollups",
    "recalculate_project_rollups",
)
_PHASE3_RAMP_FIXED_INPUTS = {
    "other_ramp": {
        "path": Path(r"C:\Users\thuai\Desktop\download1.csv"),
        "sha256": (
            "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"
        ),
        "input_row_count": 3_100,
    },
    "construction_ramp": {
        "path": Path(r"C:\Users\thuai\Desktop\download2.csv"),
        "sha256": (
            "e0c16e200573ae6eaa5e371607c3b90e5184de5ee90c68bb3738ed58c4e095aa"
        ),
        "input_row_count": 520,
    },
}
_BUSINESS_UI_ENTRIES = {
    "contract_ledger": ("_v2_import_contract_ledger", ""),
    "cost_code_dict": ("_v2_import_scope_file", ""),
    "off_process_cost": ("_v2_import_off_process_cost", ""),
    "project_area": ("_v2_import_project_areas", ""),
    "project_budget": ("_v2_import_project_budget", ""),
    "project_master": ("_v2_master_import_excel", "project"),
    "vendor_master": ("_v2_master_import_excel", "vendor"),
    "worker_roster": ("_v2_import_worker_roster", ""),
}
_UI_IMPORT_TYPES = frozenset(_SOURCE_KEYS) | frozenset(_BUSINESS_UI_ENTRIES)


class DriverContractError(RuntimeError):
    """The scenario cannot safely drive a real staging UI run."""

    def __init__(self, code: str) -> None:
        self.code = str(code)
        super().__init__(self.code)


class RuntimeEvidenceError(RuntimeError):
    """The real Qt/runtime path did not produce the required receipt."""

    def __init__(
        self,
        code: str,
        *,
        diagnostic: Mapping[str, Any] | None = None,
        first_failure_code_location: str = "",
    ) -> None:
        self.code = str(code)
        self.diagnostic = dict(diagnostic or {})
        self.first_failure_code_location = str(first_failure_code_location)
        super().__init__(self.code)


class AccountSpec(NamedTuple):
    context: str
    token: str
    session_id: str
    account_id: str


class ImportFixture(NamedTuple):
    import_type: str
    path: Path
    sha256: str
    import_mode: str
    form_key: str = ""


class DriverContract(NamedTuple):
    api_url: str
    org_id: str
    project_id: str
    authority_view_key: str
    offline_probe_view_key: str
    accounts: tuple[AccountSpec, AccountSpec]
    imports: dict[str, ImportFixture]
    sse_probe_mutations: tuple[dict[str, Any], ...]
    timeout_seconds: float


class RampFocusedScenario(NamedTuple):
    """One non-terminal Phase 3 Ramp form observation contract."""

    driver: DriverContract
    staging_contract: dict[str, Any]


class _Phase3LoopbackAuthBackend:
    """Two-token auth boundary for the non-formal Phase 3 loopback app."""

    __slots__ = ("_context_a", "_context_b", "_token_a", "_token_b")

    def __init__(
        self,
        *,
        token_a: str,
        token_b: str,
        context_a: Any,
        context_b: Any,
    ) -> None:
        self._token_a = token_a
        self._token_b = token_b
        self._context_a = context_a
        self._context_b = context_b

    def __repr__(self) -> str:
        return "_Phase3LoopbackAuthBackend(<redacted>)"

    async def sign_in(self, username: str, password: str) -> Any:
        del username, password
        from business_api.auth import AuthError

        raise AuthError("phase3_password_sign_in_disabled")

    async def user_from_bearer(self, token: str) -> Any:
        from business_api.auth import AuthError

        clean = str(token or "").strip()
        if clean and secrets.compare_digest(clean, self._token_a):
            return self._context_a
        if clean and secrets.compare_digest(clean, self._token_b):
            return self._context_b
        raise AuthError("phase3_bearer_token_rejected")

    async def change_password(self, token: str, new_password: str) -> None:
        del token, new_password
        from business_api.auth import AuthError

        raise AuthError("phase3_password_change_disabled")


class RampControlledStepSpec(NamedTuple):
    """One code-owned action and expectation in a controlled Ramp case."""

    step_id: str
    fixture_slot: str
    expected_outcome: str
    expected_counts: tuple[tuple[str, int], ...] = ()
    expected_failure_code: str = ""
    expected_duplicate_minimum: int = 0
    expected_manual_rebase: bool = False
    resolution_mode: str = ""
    prepare_manual_overlay: bool = False


class RampControlledCaseSpec(NamedTuple):
    """Immutable controlled-case registry entry; callers only provide files."""

    case_id: str
    steps: tuple[RampControlledStepSpec, ...]


class RampControlledCaseScenario(NamedTuple):
    """One isolated, raw-only controlled validation case."""

    driver: DriverContract
    validation_scope: dict[str, Any]
    case: RampControlledCaseSpec
    fixtures: dict[str, ImportFixture]


_RAMP_CONTROLLED_CASE_REGISTRY = (
    RampControlledCaseSpec(
        "missing_receipts_link",
        (
            RampControlledStepSpec(
                "target",
                "target",
                "rejected_before_preview",
                expected_failure_code="invalid_import_file",
            ),
        ),
    ),
    RampControlledCaseSpec(
        "transaction_link_mismatch",
        (
            RampControlledStepSpec(
                "target",
                "target",
                "rejected_before_preview",
                expected_failure_code="invalid_import_file",
            ),
        ),
    ),
    RampControlledCaseSpec(
        "same_link_multi_fee",
        (
            RampControlledStepSpec(
                "target",
                "target",
                "confirmed",
                expected_counts=(("new", 2),),
            ),
        ),
    ),
    RampControlledCaseSpec(
        "exact_duplicate_multiset",
        (
            RampControlledStepSpec(
                "target",
                "target",
                "confirmed",
                expected_counts=(("new", 2),),
                expected_duplicate_minimum=1,
            ),
        ),
    ),
    RampControlledCaseSpec(
        "amount_only_update",
        (
            RampControlledStepSpec(
                "baseline",
                "baseline",
                "confirmed",
                expected_counts=(("new", 1),),
            ),
            RampControlledStepSpec(
                "target",
                "target",
                "confirmed",
                expected_counts=(("amount_only_change", 1),),
            ),
        ),
    ),
    RampControlledCaseSpec(
        "duplicate_ambiguity",
        (
            RampControlledStepSpec(
                "baseline",
                "baseline",
                "confirmed",
                expected_counts=(("new", 2),),
            ),
            RampControlledStepSpec(
                "target",
                "target",
                "blocked_preview",
                expected_counts=(("ambiguous", 1),),
            ),
        ),
    ),
    RampControlledCaseSpec(
        "form_scope_omission_retire",
        (
            RampControlledStepSpec(
                "baseline",
                "baseline",
                "confirmed",
                expected_counts=(("new", 2),),
            ),
            RampControlledStepSpec(
                "target",
                "target",
                "confirmed",
                expected_counts=(("exact_existing", 1), ("retire", 1)),
            ),
        ),
    ),
    RampControlledCaseSpec(
        "retired_reactivate",
        (
            RampControlledStepSpec(
                "baseline",
                "baseline",
                "confirmed",
                expected_counts=(("new", 2),),
            ),
            RampControlledStepSpec(
                "omit",
                "omit",
                "confirmed",
                expected_counts=(("exact_existing", 1), ("retire", 1)),
            ),
            RampControlledStepSpec(
                "restore",
                "restore",
                "confirmed",
                expected_counts=(("exact_existing", 1), ("reactivate", 1)),
            ),
        ),
    ),
    RampControlledCaseSpec(
        "manual_amount_proportional_rebase",
        (
            RampControlledStepSpec(
                "baseline",
                "baseline",
                "confirmed",
                expected_counts=(("new", 1),),
            ),
            RampControlledStepSpec(
                "target",
                "target",
                "confirmed",
                expected_counts=(("amount_only_change", 1),),
                expected_manual_rebase=True,
                prepare_manual_overlay=True,
            ),
        ),
    ),
    RampControlledCaseSpec(
        "user_resolution_as_new",
        (
            RampControlledStepSpec(
                "baseline",
                "baseline",
                "confirmed",
                expected_counts=(("new", 2),),
            ),
            RampControlledStepSpec(
                "target",
                "target",
                "confirmed",
                expected_counts=(("new", 1), ("retire", 2)),
                resolution_mode="all_as_new",
            ),
        ),
    ),
)

_CONTROLLED_RAMP_HEADERS = (
    "Transaction Date",
    "Intacct Project",
    "Has Receipt",
    "Receipts Link",
    "Memo",
    "Intacct Category",
    "Cost Code ID",
    "Cost Code",
    "User",
    "Card Last 4",
    "Merchant Name",
    "Amount",
    "Transaction Link",
)


def _controlled_ramp_row(
    *,
    case_id: str,
    identity: str,
    amount: str,
    memo: str = "",
    receipts_link: str | None = None,
    transaction_link: str | None = None,
) -> dict[str, str]:
    """Build one deterministic raw row for the code-owned Phase 3 cases."""

    link = (
        f"https://ramp.invalid/phase3/{case_id}"
        if receipts_link is None
        else receipts_link
    )
    return {
        "Transaction Date": "2026-07-20",
        "Intacct Project": "PHASE3-CONTROLLED",
        "Has Receipt": "Yes",
        "Receipts Link": link,
        "Memo": memo or f"{case_id}:{identity}",
        "Intacct Category": "Phase 3",
        "Cost Code ID": "PHASE3-001",
        "Cost Code": "Phase 3 controlled validation",
        "User": "Phase 3",
        "Card Last 4": "2222",
        "Merchant Name": "CostFlow Controlled Fixture",
        "Amount": amount,
        "Transaction Link": (
            link if transaction_link is None else transaction_link
        ),
    }


def _controlled_ramp_fixture_rows(
    case_id: str,
) -> dict[str, tuple[dict[str, str], ...]]:
    """Return the immutable slot matrix for one controlled-case registry entry."""

    def row(
        identity: str,
        amount: str,
        *,
        memo: str | None = None,
        receipts_link: str | None = None,
        transaction_link: str | None = None,
    ) -> dict[str, str]:
        return _controlled_ramp_row(
            case_id=case_id,
            identity=identity,
            amount=amount,
            memo=(f"{case_id}:{identity}" if memo is None else memo),
            receipts_link=receipts_link,
            transaction_link=transaction_link,
        )

    if case_id == "missing_receipts_link":
        return {
            "target": (
                row(
                    "missing",
                    "10.00",
                    receipts_link="",
                    transaction_link="",
                ),
            )
        }
    if case_id == "transaction_link_mismatch":
        return {
            "target": (
                row(
                    "mismatch",
                    "10.00",
                    transaction_link=(
                        "https://ramp.invalid/phase3/"
                        "transaction_link_mismatch/other"
                    ),
                ),
            )
        }
    if case_id == "same_link_multi_fee":
        return {
            "target": (
                row("fee-a", "10.00"),
                row("fee-b", "20.00"),
            )
        }
    if case_id == "exact_duplicate_multiset":
        duplicate = row("duplicate", "10.00")
        return {"target": (duplicate, dict(duplicate))}
    if case_id == "amount_only_update":
        baseline = row("stable", "100.00")
        target = dict(baseline)
        target["Amount"] = "125.00"
        return {"baseline": (baseline,), "target": (target,)}
    if case_id == "duplicate_ambiguity":
        first = row("shared", "100.00", memo="duplicate-ambiguity")
        second = dict(first)
        second["Amount"] = "200.00"
        target = dict(first)
        target["Amount"] = "150.00"
        return {"baseline": (first, second), "target": (target,)}
    if case_id == "form_scope_omission_retire":
        first = row("keep", "10.00")
        second = row("retire", "20.00")
        return {"baseline": (first, second), "target": (first,)}
    if case_id == "retired_reactivate":
        first = row("keep", "10.00")
        second = row("restore", "20.00")
        return {
            "baseline": (first, second),
            "omit": (first,),
            "restore": (first, second),
        }
    if case_id == "manual_amount_proportional_rebase":
        baseline = row("manual", "100.00")
        target = dict(baseline)
        target["Amount"] = "150.00"
        return {"baseline": (baseline,), "target": (target,)}
    if case_id == "user_resolution_as_new":
        first = row("shared", "100.00", memo="resolution-as-new")
        second = dict(first)
        second["Amount"] = "200.00"
        target = dict(first)
        target["Amount"] = "150.00"
        return {"baseline": (first, second), "target": (target,)}
    raise DriverContractError("ramp_controlled_case_unknown")


class LocalComputeProbeSpec(NamedTuple):
    """A code-owned local business-compute entry point that must stay unused."""

    probe_id: str
    category: str
    module: str
    qualname: str


_LOCAL_COMPUTE_REQUIRED_CATEGORIES = (
    "recognition",
    "splitting",
    "contract_attribution",
    "financial_projection",
)
_LOCAL_COMPUTE_PROBE_REGISTRY = (
    LocalComputeProbeSpec(
        "recognition.flow",
        "recognition",
        "costflow.master_data_sync",
        "FlowRecognitionService.recognize_row",
    ),
    LocalComputeProbeSpec(
        "recognition.project_index",
        "recognition",
        "costflow.project_map",
        "ProjectIndex.resolve",
    ),
    LocalComputeProbeSpec(
        "recognition.project_token",
        "recognition",
        "costflow.project_map",
        "ProjectResolver.resolve_token",
    ),
    LocalComputeProbeSpec(
        "recognition.project_text",
        "recognition",
        "costflow.project_map",
        "ProjectResolver.resolve_text",
    ),
    LocalComputeProbeSpec(
        "recognition.vendor",
        "recognition",
        "costflow.project_map",
        "VendorResolver.resolve",
    ),
    LocalComputeProbeSpec(
        "recognition.budget",
        "recognition",
        "costflow.services.budget_recognition",
        "recognize_budget_row",
    ),
    LocalComputeProbeSpec(
        "recognition.split_cost_code",
        "recognition",
        "costflow.services.budget_recognition",
        "recognize_split_cost_code",
    ),
    LocalComputeProbeSpec(
        "recognition.contract_scope",
        "recognition",
        "costflow.services.budget_recognition",
        "recognize_contract_scope",
    ),
    LocalComputeProbeSpec(
        "recognition.contract_leaf",
        "recognition",
        "costflow.services.budget_recognition",
        "recognize_contract_leaf_code",
    ),
    LocalComputeProbeSpec(
        "splitting.engine_init",
        "splitting",
        "costflow.split_engine",
        "SplitEngine.__init__",
    ),
    LocalComputeProbeSpec(
        "splitting.auto_split",
        "splitting",
        "costflow.split_engine",
        "SplitEngine.auto_split",
    ),
    LocalComputeProbeSpec(
        "splitting.re_recognize",
        "splitting",
        "costflow.split_engine",
        "SplitEngine.re_recognize_flows",
    ),
    LocalComputeProbeSpec(
        "splitting.rebuild_record",
        "splitting",
        "costflow.split_engine",
        "SplitEngine.rebuild_record_structure",
    ),
    LocalComputeProbeSpec(
        "splitting.recompute_aggregate",
        "splitting",
        "costflow.split_engine",
        "SplitEngine._recompute_aggregate",
    ),
    LocalComputeProbeSpec(
        "contract_attribution.match_contracts",
        "contract_attribution",
        "costflow.services.contract_matching",
        "match_contracts",
    ),
    LocalComputeProbeSpec(
        "contract_attribution.aggregate",
        "contract_attribution",
        "costflow.contract_engine",
        "ContractEngine.aggregate",
    ),
    LocalComputeProbeSpec(
        "financial_projection.hierarchy_rollup",
        "financial_projection",
        "costflow.cost_rollup",
        "hierarchy_rollup",
    ),
    LocalComputeProbeSpec(
        "financial_projection.compute_three_cols",
        "financial_projection",
        "costflow.cost_rollup",
        "compute_three_cols",
    ),
    LocalComputeProbeSpec(
        "financial_projection.aggregate_by_l1",
        "financial_projection",
        "costflow.services.cost_report_data",
        "aggregate_by_l1",
    ),
    LocalComputeProbeSpec(
        "financial_projection.aggregate_by_fee_category",
        "financial_projection",
        "costflow.services.cost_report_data",
        "aggregate_by_fee_category",
    ),
    LocalComputeProbeSpec(
        "financial_projection.project_budget_recompute",
        "financial_projection",
        "costflow.services.project_budget_workbook",
        "recompute_recognition",
    ),
    LocalComputeProbeSpec(
        "financial_projection.off_process_synthetics",
        "financial_projection",
        "costflow.services.off_process_cost",
        "build_off_process_synthetics",
    ),
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _driver_descriptor() -> dict[str, Any]:
    path = Path(__file__).resolve()
    return {
        "module": DRIVER_MODULE,
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "cwd": str(ROOT),
    }


def _checkout_identity() -> dict[str, str]:
    """Read the exact checkout identity without trusting scenario text."""

    try:
        return {
            "commit": subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=ROOT,
                text=True,
                stderr=subprocess.STDOUT,
            )
            .strip()
            .lower(),
            "tree": subprocess.check_output(
                ["git", "rev-parse", "HEAD^{tree}"],
                cwd=ROOT,
                text=True,
                stderr=subprocess.STDOUT,
            )
            .strip()
            .lower(),
        }
    except (OSError, subprocess.CalledProcessError) as exc:
        raise DriverContractError("checkout_git_read_failed") from exc


def _verify_checkout_binding(
    binding: Mapping[str, Any],
    *,
    require_clean: bool = False,
) -> dict[str, str]:
    """Fail closed unless a release binding names the running checkout."""

    expected = {
        "commit": str(binding.get("commit") or "").strip().lower(),
        "tree": str(binding.get("tree") or "").strip().lower(),
    }
    if any(
        len(value) != 40 or any(char not in "0123456789abcdef" for char in value)
        for value in expected.values()
    ):
        raise DriverContractError("release_binding_invalid")
    actual = _checkout_identity()
    if actual != expected:
        raise DriverContractError("ui_driver_runtime_binding_mismatch")
    if require_clean:
        try:
            status = subprocess.check_output(
                ["git", "status", "--porcelain=v1", "--untracked-files=all"],
                cwd=ROOT,
                text=True,
                stderr=subprocess.STDOUT,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise DriverContractError("checkout_git_read_failed") from exc
        if status:
            raise DriverContractError("ramp_focused_bind_checkout_not_clean")
    return actual


def _runtime_binding(scenario_path: Path) -> dict[str, str]:
    raw = _json_object(scenario_path)
    binding = raw.get("binding")
    if not isinstance(binding, dict):
        raise DriverContractError("release_binding_invalid")
    return _verify_checkout_binding(binding)


def validate_import_fixture(fixture: ImportFixture) -> None:
    """Prove that a hash-bound fixture is valid for its declared import identity."""

    from business_api.file_imports import (
        BUSINESS_IMPORT_ENTITY_TYPES,
        SOURCE_IMPORT_TYPES,
        parse_import_file,
    )

    try:
        with (
            fixture.path.open("rb") as stream,
            redirect_stdout(StringIO()),
            redirect_stderr(StringIO()),
        ):
            parsed = parse_import_file(
                import_type=fixture.import_type,
                filename=fixture.path.name,
                stream=stream,
                import_mode=fixture.import_mode,
                form_key=fixture.form_key,
                snapshot_mode=(
                    "complete_form" if fixture.import_type == "source_ramp" else ""
                ),
                identity_version=(
                    "ramp.identity.v2" if fixture.import_type == "source_ramp" else ""
                ),
            )
    except Exception as exc:  # noqa: BLE001 - parser families expose different errors
        raise DriverContractError(
            f"import_fixture_content_invalid:{fixture.import_type}"
        ) from exc

    if not parsed.rows:
        raise DriverContractError(f"import_fixture_content_invalid:{fixture.import_type}")
    expected_source = SOURCE_IMPORT_TYPES.get(fixture.import_type)
    expected_entity = BUSINESS_IMPORT_ENTITY_TYPES.get(fixture.import_type)
    if expected_source is not None:
        valid_identity = parsed.source_key == expected_source and parsed.entity_type == "source_rows"
    else:
        valid_identity = expected_entity is not None and parsed.entity_type == expected_entity
    if not valid_identity:
        raise DriverContractError(f"import_fixture_identity_mismatch:{fixture.import_type}")


def _canonical_sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _namespaced_sha(namespace: str, value: Any) -> str:
    return _canonical_sha([str(namespace), value])


def ramp_controlled_case_registry() -> dict[str, Any]:
    """Return the code-owned ten-case contract used by raw focused staging."""

    cases = [
        {
            "case_id": case.case_id,
            "steps": [
                {
                    "step_id": step.step_id,
                        "fixture_slot": step.fixture_slot,
                        "expected_outcome": step.expected_outcome,
                        "expected_counts": dict(step.expected_counts),
                        "expected_failure_code": step.expected_failure_code,
                        "expected_duplicate_minimum": step.expected_duplicate_minimum,
                    "expected_manual_rebase": step.expected_manual_rebase,
                    "resolution_mode": step.resolution_mode,
                    "prepare_manual_overlay": step.prepare_manual_overlay,
                }
                for step in case.steps
            ],
        }
        for case in _RAMP_CONTROLLED_CASE_REGISTRY
    ]
    case_ids = [row["case_id"] for row in cases]
    if (
        len(cases) != 10
        or len(case_ids) != len(set(case_ids))
        or any(not row["steps"] for row in cases)
    ):
        raise RuntimeEvidenceError("ramp_controlled_case_registry_invalid")
    return {
        "schema": "costflow.ramp_controlled_case.registry.v1",
        "cases": cases,
        "case_ids": case_ids,
        "registry_sha256": _namespaced_sha(
            "ramp.controlled-case-registry.v1",
            cases,
        ),
    }


def _ramp_controlled_case(case_id: str) -> RampControlledCaseSpec:
    clean_id = str(case_id or "").strip()
    registry = {case.case_id: case for case in _RAMP_CONTROLLED_CASE_REGISTRY}
    try:
        return registry[clean_id]
    except KeyError as exc:
        raise DriverContractError("ramp_controlled_case_unknown") from exc


def _local_compute_probe_contract(
    registry: Sequence[LocalComputeProbeSpec],
) -> dict[str, Any]:
    rows = [
        {
            "probe_id": spec.probe_id,
            "category": spec.category,
            "module": spec.module,
            "qualname": spec.qualname,
        }
        for spec in registry
    ]
    probe_ids = [row["probe_id"] for row in rows]
    categories = [row["category"] for row in rows]
    if (
        not rows
        or len(probe_ids) != len(set(probe_ids))
        or any(not value for row in rows for value in row.values())
    ):
        raise RuntimeEvidenceError("local_compute_probe_registry_invalid")
    return {
        "schema": "costflow.local_compute_probe_contract.v1",
        "registry": rows,
        "registry_sha256": _canonical_sha(rows),
        "expected_ids": probe_ids,
        "required_categories": list(_LOCAL_COMPUTE_REQUIRED_CATEGORIES),
        "declared_categories": sorted(set(categories)),
    }


def local_compute_probe_contract() -> dict[str, Any]:
    """Return the immutable shipping registry used by the authority trace."""
    contract = _local_compute_probe_contract(_LOCAL_COMPUTE_PROBE_REGISTRY)
    if contract["declared_categories"] != sorted(_LOCAL_COMPUTE_REQUIRED_CATEGORIES):
        raise RuntimeEvidenceError("local_compute_probe_category_contract_invalid")
    return contract


def _read_json_object_snapshot(
    path: Path,
) -> tuple[dict[str, Any], str]:
    try:
        payload = path.read_bytes()
        raw = json.loads(payload.decode("utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DriverContractError("scenario_unreadable") from exc
    if not isinstance(raw, dict):
        raise DriverContractError("scenario_schema_invalid")
    return raw, hashlib.sha256(payload).hexdigest()


def _read_json_object(path: Path) -> dict[str, Any]:
    raw, _sha256 = _read_json_object_snapshot(path)
    return raw


def _reject_caller_result_fields(value: Any) -> None:
    """Reject caller-authored outcome facts in controlled-case scenarios."""

    if isinstance(value, dict):
        if set(value) & _CALLER_RESULT_FIELDS:
            raise DriverContractError("caller_result_field_forbidden")
        for nested in value.values():
            _reject_caller_result_fields(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_caller_result_fields(nested)


def _json_object(path: Path) -> dict[str, Any]:
    raw = _read_json_object(path)
    if raw.get("schema") != SCENARIO_SCHEMA:
        raise DriverContractError("scenario_schema_invalid")
    return raw


def _loopback_url(value: Any) -> str:
    text = str(value or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in {"http", "https"} or str(parsed.hostname or "").lower() not in (
        _LOOPBACK
    ):
        raise DriverContractError("authority_target_not_loopback")
    return text


def _required_env(name: Any, *, code: str) -> str:
    env_name = str(name or "").strip()
    value = str(os.environ.get(env_name) or "").strip() if env_name else ""
    if not value:
        raise DriverContractError(code)
    return value


def _environment_name(value: Any, *, code: str) -> str:
    name = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise DriverContractError(code)
    return name


def _sha256_text(value: Any, *, code: str) -> str:
    clean = str(value or "").strip().lower()
    if (
        len(clean) != 64
        or any(character not in "0123456789abcdef" for character in clean)
    ):
        raise DriverContractError(code)
    return clean


def _canonical_uuid_text(value: Any, *, code: str) -> str:
    clean = str(value or "").strip().lower()
    try:
        parsed = uuid.UUID(clean)
    except (AttributeError, TypeError, ValueError) as exc:
        raise DriverContractError(code) from exc
    canonical = str(parsed)
    if parsed.int == 0 or clean != canonical:
        raise DriverContractError(code)
    return canonical


def _prepare_runtime(raw: Any) -> dict[str, Any]:
    expected = {
        "api_url",
        "token_a_env",
        "token_b_env",
        "sessions",
        "project_id",
    }
    if not isinstance(raw, dict) or set(raw) != expected:
        raise DriverContractError("ramp_focused_prepare_runtime_invalid")
    sessions = raw.get("sessions")
    if not isinstance(sessions, dict) or set(sessions) != {"a", "b"}:
        raise DriverContractError("ramp_focused_prepare_sessions_invalid")
    normalized_sessions = {
        key: str(sessions.get(key) or "").strip() for key in ("a", "b")
    }
    if (
        not all(normalized_sessions.values())
        or len(set(normalized_sessions.values())) != 2
    ):
        raise DriverContractError("ramp_focused_prepare_sessions_invalid")
    project_id = str(raw.get("project_id") or "").strip()
    if not project_id:
        raise DriverContractError("ramp_focused_prepare_project_missing")
    normalized = {
        "api_url": _loopback_url(raw.get("api_url")),
        "token_a_env": _environment_name(
            raw.get("token_a_env"),
            code="ramp_focused_prepare_token_env_invalid",
        ),
        "token_b_env": _environment_name(
            raw.get("token_b_env"),
            code="ramp_focused_prepare_token_env_invalid",
        ),
        "sessions": normalized_sessions,
        "project_id": project_id,
    }
    if (
        normalized["token_a_env"].casefold()
        == normalized["token_b_env"].casefold()
    ):
        raise DriverContractError("ramp_focused_prepare_token_env_invalid")
    return normalized


def _prepare_ui_runtime(raw: Any) -> dict[str, Any]:
    allowed = {
        "org_id",
        "account_a_env",
        "account_b_env",
        "timeout_seconds",
    }
    if not isinstance(raw, dict) or set(raw) != allowed:
        raise DriverContractError("ramp_focused_prepare_ui_runtime_invalid")
    org_id = str(raw.get("org_id") or "").strip()
    try:
        timeout = float(raw.get("timeout_seconds"))
    except (TypeError, ValueError) as exc:
        raise DriverContractError(
            "ramp_focused_prepare_timeout_invalid"
        ) from exc
    if not org_id:
        raise DriverContractError("ramp_focused_prepare_org_missing")
    if timeout != timeout or timeout < 1.0 or timeout > 300.0:
        raise DriverContractError("ramp_focused_prepare_timeout_invalid")
    normalized = {
        "org_id": org_id,
        "account_a_env": _environment_name(
            raw.get("account_a_env"),
            code="ramp_focused_prepare_account_env_invalid",
        ),
        "account_b_env": _environment_name(
            raw.get("account_b_env"),
            code="ramp_focused_prepare_account_env_invalid",
        ),
        "timeout_seconds": timeout,
    }
    if (
        normalized["account_a_env"].casefold()
        == normalized["account_b_env"].casefold()
    ):
        raise DriverContractError("ramp_focused_prepare_account_env_invalid")
    return normalized


def _prepare_database_scopes(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict) or set(raw) != {"candidate", "controlled"}:
        raise DriverContractError("ramp_focused_prepare_database_scope_invalid")
    normalized: dict[str, dict[str, Any]] = {}
    expected_modes = {
        "candidate": "disposable_ramp_candidate",
        "controlled": "disposable_ramp_controlled_case",
    }
    for name, expected_mode in expected_modes.items():
        scope = raw.get(name)
        if (
            not isinstance(scope, dict)
            or set(scope)
            != {
                "mode",
                "database_fingerprint",
                "database_fingerprint_env",
            }
            or scope.get("mode") != expected_mode
        ):
            raise DriverContractError(
                "ramp_focused_prepare_database_scope_invalid"
            )
        normalized[name] = {
            "mode": expected_mode,
            "database_fingerprint": _sha256_text(
                scope.get("database_fingerprint"),
                code="ramp_focused_prepare_database_scope_invalid",
            ),
            "database_fingerprint_env": _environment_name(
                scope.get("database_fingerprint_env"),
                code="ramp_focused_prepare_database_scope_invalid",
            ),
        }
    if (
        normalized["candidate"]["database_fingerprint"]
        == normalized["controlled"]["database_fingerprint"]
        or normalized["candidate"]["database_fingerprint_env"].casefold()
        == normalized["controlled"]["database_fingerprint_env"].casefold()
    ):
        raise DriverContractError("ramp_focused_prepare_database_scope_invalid")
    return normalized


def _phase3_staging_contract(raw: Any) -> dict[str, str]:
    from business_api.ramp_legacy_migration import PHASE3_RAMP_STAGING_CONTRACT_ID

    if (
        not isinstance(raw, dict)
        or set(raw) != {"contract_id", "legacy_snapshot_sha256"}
        or str(raw.get("contract_id") or "").strip()
        != PHASE3_RAMP_STAGING_CONTRACT_ID
    ):
        raise DriverContractError("ramp_focused_staging_contract_invalid")
    return {
        "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
        "legacy_snapshot_sha256": _sha256_text(
            raw.get("legacy_snapshot_sha256"),
            code="ramp_focused_staging_contract_invalid",
        ),
    }


def _validate_phase3_ramp_real_input(
    raw: Any,
    *,
    expected_form_key: str,
) -> dict[str, Any]:
    if (
        not isinstance(raw, dict)
        or set(raw) != {"form_key", "file", "sha256", "input_row_count"}
        or str(raw.get("form_key") or "").strip().casefold()
        != expected_form_key
    ):
        raise DriverContractError("ramp_focused_prepare_real_input_invalid")
    expected = _PHASE3_RAMP_FIXED_INPUTS[expected_form_key]
    path = Path(str(raw.get("file") or "")).resolve()
    declared_hash = str(raw.get("sha256") or "").strip().lower()
    try:
        declared_rows = int(raw.get("input_row_count"))
    except (TypeError, ValueError) as exc:
        raise DriverContractError(
            "ramp_focused_prepare_real_input_invalid"
        ) from exc
    if (
        not path.is_file()
        or path != Path(expected["path"]).resolve()
        or declared_hash != expected["sha256"]
        or declared_rows != expected["input_row_count"]
        or _sha256(path) != declared_hash
    ):
        raise DriverContractError("ramp_focused_prepare_real_input_invalid")
    try:
        from costflow.integrations.ramp_canonical import parse_ramp_artifact

        with tempfile.TemporaryDirectory(
            prefix="costflow-ramp-prepare-parse-"
        ) as temporary:
            rows, report = parse_ramp_artifact(
                str(path),
                extract_dir=temporary,
                form_key=expected_form_key,
            )
    except Exception as exc:  # noqa: BLE001 - parser errors are input failures
        raise DriverContractError(
            "ramp_focused_prepare_real_input_invalid"
        ) from exc
    if (
        len(rows) != expected["input_row_count"]
        or report.form_key != expected_form_key
    ):
        raise DriverContractError("ramp_focused_prepare_real_input_invalid")
    return {
        "form_key": expected_form_key,
        "file": str(path),
        "sha256": declared_hash,
        "input_row_count": declared_rows,
    }


def _load_ramp_focused_prepare_contract(
    path: Path,
    *,
    raw: dict[str, Any] | None = None,
    contract_sha256: str | None = None,
) -> dict[str, Any]:
    if raw is None:
        raw, contract_sha256 = _read_json_object_snapshot(path)
    elif contract_sha256 is None:
        raise DriverContractError("ramp_focused_prepare_binding_invalid")
    _reject_caller_result_fields(raw)
    if (
        set(raw)
        != {
            "schema",
            "formal_terminal",
            "runtime",
            "ui_runtime",
            "database_scopes",
            "phase3_staging_contract",
            "real_inputs",
        }
        or raw.get("schema") != RAMP_FOCUSED_PREPARE_SCHEMA
        or raw.get("formal_terminal") is not False
    ):
        raise DriverContractError("ramp_focused_prepare_schema_invalid")
    real_inputs = raw.get("real_inputs")
    if not isinstance(real_inputs, list) or len(real_inputs) != 2:
        raise DriverContractError("ramp_focused_prepare_real_input_invalid")
    by_form: dict[str, Any] = {}
    for row in real_inputs:
        if not isinstance(row, dict):
            raise DriverContractError("ramp_focused_prepare_real_input_invalid")
        form_key = str(row.get("form_key") or "").strip().casefold()
        if form_key in by_form:
            raise DriverContractError("ramp_focused_prepare_real_input_invalid")
        by_form[form_key] = row
    if set(by_form) != set(_PHASE3_RAMP_FIXED_INPUTS):
        raise DriverContractError("ramp_focused_prepare_real_input_invalid")
    return {
        "schema": RAMP_FOCUSED_PREPARE_SCHEMA,
        "formal_terminal": False,
        "runtime": _prepare_runtime(raw.get("runtime")),
        "ui_runtime": _prepare_ui_runtime(raw.get("ui_runtime")),
        "database_scopes": _prepare_database_scopes(
            raw.get("database_scopes")
        ),
        "phase3_staging_contract": _phase3_staging_contract(
            raw.get("phase3_staging_contract")
        ),
        "real_inputs": {
            form_key: _validate_phase3_ramp_real_input(
                by_form[form_key],
                expected_form_key=form_key,
            )
            for form_key in _PHASE3_RAMP_FIXED_INPUTS
        },
        "prepare_input_path": str(path.resolve()),
        "prepare_input_sha256": contract_sha256,
    }


def _controlled_csv_bytes(
    rows: Sequence[Mapping[str, Any]],
) -> bytes:
    """Serialize one code-owned controlled fixture deterministically."""

    if not rows:
        raise DriverContractError("ramp_controlled_fixture_matrix_invalid")
    stream = StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=list(_CONTROLLED_RAMP_HEADERS),
        extrasaction="raise",
        lineterminator="\n",
    )
    writer.writeheader()
    for row in rows:
        if set(row) != set(_CONTROLLED_RAMP_HEADERS):
            raise DriverContractError(
                "ramp_controlled_fixture_matrix_invalid"
            )
        writer.writerow(dict(row))
    return stream.getvalue().encode("utf-8")


def _write_controlled_csv(
    path: Path,
    rows: Sequence[Mapping[str, Any]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_controlled_csv_bytes(rows))


def _prepare_ramp_focused_inputs_claimed(
    prepare_contract_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Generate all Phase 3 inputs while the caller owns the output claim."""

    output = output_dir.resolve()
    if (
        output.exists()
        or not output.parent.is_dir()
        or not output.name
        or output == ROOT
        or ROOT in output.parents
    ):
        raise DriverContractError("ramp_focused_prepare_output_invalid")
    contract = _load_ramp_focused_prepare_contract(prepare_contract_path)
    runtime = dict(contract["runtime"])
    ui_runtime = dict(contract["ui_runtime"])
    database_scopes = contract["database_scopes"]
    staging_contract = dict(contract["phase3_staging_contract"])
    focused_rows: list[dict[str, Any]] = []
    controlled_rows: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(
        prefix=f".{output.name}-prepare-",
        dir=output.parent,
    ) as temporary:
        staging = Path(temporary)
        for form_key in ("other_ramp", "construction_ramp"):
            real_input = contract["real_inputs"][form_key]
            relative = Path("focused") / f"{form_key}.json"
            staged_scenario = staging / relative
            final_scenario = output / relative
            scenario = {
                "schema": RAMP_FOCUSED_SCENARIO_SCHEMA,
                "formal_terminal": False,
                "runtime": runtime,
                "imports": [
                    {
                        "import_type": "source_ramp",
                        "file": real_input["file"],
                        "sha256": real_input["sha256"],
                        "import_mode": "snapshot",
                        "form_key": form_key,
                        "snapshot_mode": "complete_form",
                        "identity_version": "ramp.identity.v2",
                    }
                ],
                "ui_runtime": ui_runtime,
                "database_scope": dict(database_scopes["candidate"]),
                "phase3_staging_contract": staging_contract,
            }
            _atomic_write(staged_scenario, scenario)
            focused_rows.append(
                {
                    "form_key": form_key,
                    "scenario_path": str(final_scenario),
                    "scenario_sha256": _sha256(staged_scenario),
                    "input_file": real_input["file"],
                    "input_sha256": real_input["sha256"],
                    "input_row_count": real_input["input_row_count"],
                }
            )

        registry = ramp_controlled_case_registry()
        registry_by_id = {
            row["case_id"]: row for row in registry["cases"]
        }
        for case_id in registry["case_ids"]:
            case = _ramp_controlled_case(case_id)
            fixture_rows = _controlled_ramp_fixture_rows(case_id)
            required_slots = {
                step.fixture_slot for step in case.steps
            }
            if (
                set(fixture_rows) != required_slots
                or not registry_by_id[case_id]["steps"]
            ):
                raise DriverContractError(
                    "ramp_controlled_fixture_matrix_invalid"
                )
            case_inputs: list[dict[str, Any]] = []
            manifest_inputs: list[dict[str, Any]] = []
            for slot in sorted(required_slots):
                relative_fixture = (
                    Path("controlled") / case_id / f"{slot}.csv"
                )
                staged_fixture = staging / relative_fixture
                final_fixture = output / relative_fixture
                rows = fixture_rows[slot]
                _write_controlled_csv(staged_fixture, rows)
                fixture_hash = _sha256(staged_fixture)
                case_inputs.append(
                    {
                        "slot": slot,
                        "import_type": "source_ramp",
                        "file": str(final_fixture),
                        "sha256": fixture_hash,
                        "import_mode": "snapshot",
                        "form_key": "other_ramp",
                        "snapshot_mode": "complete_form",
                        "identity_version": "ramp.identity.v2",
                    }
                )
                manifest_inputs.append(
                    {
                        "slot": slot,
                        "path": str(final_fixture),
                        "sha256": fixture_hash,
                        "input_row_count": len(rows),
                    }
                )
            relative_scenario = (
                Path("controlled") / case_id / "scenario.json"
            )
            staged_scenario = staging / relative_scenario
            final_scenario = output / relative_scenario
            scenario = {
                "schema": RAMP_CONTROLLED_CASE_SCENARIO_SCHEMA,
                "formal_terminal": False,
                "case_id": case_id,
                "runtime": runtime,
                "ui_runtime": ui_runtime,
                "validation_scope": {
                    "mode": "disposable_ramp_controlled_case",
                    "scope_id": f"phase3-controlled-{case_id}",
                    "database_fingerprint": database_scopes["controlled"][
                        "database_fingerprint"
                    ],
                    "database_fingerprint_env": database_scopes["controlled"][
                        "database_fingerprint_env"
                    ],
                    "candidate_database_fingerprint": database_scopes[
                        "candidate"
                    ]["database_fingerprint"],
                    "candidate_source_access": False,
                    "require_empty_ramp": True,
                },
                "case_inputs": case_inputs,
            }
            _atomic_write(staged_scenario, scenario)
            controlled_rows.append(
                {
                    "case_id": case_id,
                    "scenario_path": str(final_scenario),
                    "scenario_sha256": _sha256(staged_scenario),
                    "case_inputs": manifest_inputs,
                }
            )

        manifest = {
            "schema": RAMP_FOCUSED_PREPARED_SCHEMA,
            "formal_terminal": False,
            "evidence_role": "phase3_ramp_focused_prepared_inputs",
            "prepare_input_path": contract["prepare_input_path"],
            "prepare_input_sha256": contract["prepare_input_sha256"],
            "phase3_staging_contract": staging_contract,
            "database_scopes": database_scopes,
            "focused_scenarios": focused_rows,
            "controlled_case_registry": registry,
            "controlled_case_scenarios": controlled_rows,
        }
        manifest["manifest_sha256"] = _namespaced_sha(
            "ramp.phase3.prepared-inputs.v1",
            manifest,
        )
        _atomic_write(staging / "prepare-manifest.json", manifest)
        if output.exists():
            raise DriverContractError("ramp_focused_prepare_output_raced")
        try:
            os.rename(staging, output)
        except OSError as exc:
            raise DriverContractError(
                "ramp_focused_prepare_publish_failed"
            ) from exc
    return manifest


def prepare_ramp_focused_inputs(
    prepare_contract_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    """Atomically prepare Phase 3 inputs without replacing any prior path."""

    output = output_dir.resolve()
    if (
        output.exists()
        or not output.parent.is_dir()
        or not output.name
        or output == ROOT
        or ROOT in output.parents
    ):
        raise DriverContractError("ramp_focused_prepare_output_invalid")
    claim = output.parent / f".{output.name}.ramp-focused-prepare.claim"
    try:
        descriptor = os.open(
            claim,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
    except OSError as exc:
        raise DriverContractError(
            "ramp_focused_prepare_output_claimed"
        ) from exc
    os.close(descriptor)
    try:
        if output.exists():
            raise DriverContractError("ramp_focused_prepare_output_raced")
        return _prepare_ramp_focused_inputs_claimed(
            prepare_contract_path,
            output,
        )
    finally:
        try:
            claim.unlink()
        except FileNotFoundError:
            pass


def _clean_mutation(raw: Any, *, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise DriverContractError(f"sse_probe_mutation_invalid:{index}")
    forbidden = sorted(set(raw) & _CALLER_RESULT_FIELDS)
    if forbidden:
        raise DriverContractError("caller_result_field_forbidden")
    required = {
        "operation",
        "entity_type",
        "entity_id",
        "expected_revision",
        "payload",
        "idempotency_key",
        "client_mutation_id",
    }
    if set(raw) - (required | {"field_key"}) or not required <= set(raw):
        raise DriverContractError(f"sse_probe_mutation_schema_invalid:{index}")
    if not isinstance(raw.get("payload"), dict):
        raise DriverContractError(f"sse_probe_mutation_payload_invalid:{index}")
    clean = dict(raw)
    for key in required - {"payload"}:
        if not str(clean.get(key) or "").strip():
            raise DriverContractError(f"sse_probe_mutation_identity_invalid:{index}")
    return clean


def _ramp_focused_fixture(raw: Any) -> ImportFixture:
    """Load the one immutable Ramp form fixture accepted by focused staging."""

    from business_api.ramp_legacy_migration import (
        PHASE3_RAMP_CONSTRUCTION_SHA256,
        PHASE3_RAMP_OTHER_SHA256,
    )

    if (
        not isinstance(raw, dict)
        or set(raw)
        != {
            "import_type",
            "file",
            "sha256",
            "import_mode",
            "form_key",
            "snapshot_mode",
            "identity_version",
        }
        or str(raw.get("import_type") or "") != "source_ramp"
    ):
        raise DriverContractError("ramp_focused_fixture_invalid")
    fixture = Path(str(raw.get("file") or ""))
    declared = str(raw.get("sha256") or "").strip().lower()
    form_key = str(raw.get("form_key") or "").strip().casefold()
    expected_input = _PHASE3_RAMP_FIXED_INPUTS.get(form_key)
    expected_hash = {
        "other_ramp": PHASE3_RAMP_OTHER_SHA256,
        "construction_ramp": PHASE3_RAMP_CONSTRUCTION_SHA256,
    }.get(form_key)
    if (
        expected_input is None
        or expected_hash is None
        or expected_hash != expected_input["sha256"]
        or declared != expected_hash
        or str(raw.get("import_mode") or "").strip().casefold() != "snapshot"
        or str(raw.get("snapshot_mode") or "").strip().casefold() != "complete_form"
        or str(raw.get("identity_version") or "").strip() != "ramp.identity.v2"
    ):
        raise DriverContractError("ramp_focused_fixture_invalid")
    try:
        validated = _validate_phase3_ramp_real_input(
            {
                "form_key": form_key,
                "file": str(fixture),
                "sha256": declared,
                "input_row_count": expected_input["input_row_count"],
            },
            expected_form_key=form_key,
        )
    except DriverContractError as exc:
        raise DriverContractError("ramp_focused_fixture_invalid") from exc
    if validated["input_row_count"] != expected_input["input_row_count"]:
        raise DriverContractError("ramp_focused_fixture_invalid")
    return ImportFixture(
        "source_ramp",
        Path(validated["file"]),
        declared,
        "snapshot",
        form_key,
    )


def _load_ramp_focused_staging_contract(
    path: Path,
    *,
    raw: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    raw = _read_json_object(path) if raw is None else raw
    _reject_caller_result_fields(raw)
    if (
        set(raw)
        != {
            "schema",
            "formal_terminal",
            "runtime",
            "imports",
            "ui_runtime",
            "database_scope",
            "phase3_staging_contract",
        }
        or raw.get("schema") != RAMP_FOCUSED_SCENARIO_SCHEMA
    ):
        raise DriverContractError("ramp_focused_scenario_schema_invalid")
    if raw.get("formal_terminal") is not False:
        raise DriverContractError("ramp_focused_terminal_claim_forbidden")
    return raw, _phase3_staging_contract(
        raw.get("phase3_staging_contract")
    )


def _candidate_database_scope(raw: Any) -> dict[str, Any]:
    if (
        not isinstance(raw, dict)
        or set(raw)
        != {
            "mode",
            "database_fingerprint",
            "database_fingerprint_env",
        }
        or raw.get("mode") != "disposable_ramp_candidate"
    ):
        raise DriverContractError("ramp_focused_database_scope_invalid")
    fingerprint = _sha256_text(
        raw.get("database_fingerprint"),
        code="ramp_focused_database_scope_invalid",
    )
    fingerprint_env = _environment_name(
        raw.get("database_fingerprint_env"),
        code="ramp_focused_database_scope_invalid",
    )
    environment_fingerprint = _required_env(
        fingerprint_env,
        code="ramp_focused_database_fingerprint_missing",
    ).lower()
    if environment_fingerprint != fingerprint:
        raise DriverContractError("ramp_focused_database_scope_invalid")
    return {
        "mode": "disposable_ramp_candidate",
        "database_fingerprint": fingerprint,
        "database_fingerprint_env": fingerprint_env,
    }


def load_ramp_focused_scenario(path: Path) -> RampFocusedScenario:
    """Load a one-form, loopback-only scenario without FULL-CLOUD requirements."""

    raw, normalized_staging_contract = _load_ramp_focused_staging_contract(path)
    runtime = raw.get("runtime")
    ui = raw.get("ui_runtime")
    rows = raw.get("imports")
    if (
        not isinstance(runtime, dict)
        or not isinstance(ui, dict)
        or not isinstance(rows, list)
        or len(rows) != 1
        or set(runtime)
        != {
            "api_url",
            "token_a_env",
            "token_b_env",
            "sessions",
            "project_id",
        }
        or set(ui)
        != {
            "org_id",
            "account_a_env",
            "account_b_env",
            "timeout_seconds",
        }
    ):
        raise DriverContractError("ramp_focused_scenario_incomplete")
    _candidate_database_scope(raw.get("database_scope"))
    api_url = _loopback_url(runtime.get("api_url"))
    sessions = runtime.get("sessions")
    if not isinstance(sessions, dict):
        raise DriverContractError("ui_runtime_sessions_missing")
    accounts = (
        AccountSpec(
            "host",
            _required_env(runtime.get("token_a_env"), code="token_a_missing"),
            str(sessions.get("a") or "").strip(),
            _required_env(ui.get("account_a_env"), code="account_a_missing"),
        ),
        AccountSpec(
            "windows_sandbox",
            _required_env(runtime.get("token_b_env"), code="token_b_missing"),
            str(sessions.get("b") or "").strip(),
            _required_env(ui.get("account_b_env"), code="account_b_missing"),
        ),
    )
    if any(not account.session_id for account in accounts):
        raise DriverContractError("ui_runtime_sessions_missing")
    if accounts[0].account_id == accounts[1].account_id:
        raise DriverContractError("ui_runtime_accounts_not_distinct")
    org_id = str(ui.get("org_id") or "").strip()
    project_id = str(runtime.get("project_id") or "").strip()
    if not org_id or not project_id:
        raise DriverContractError("ui_runtime_scope_incomplete")
    timeout = float(ui.get("timeout_seconds") or 30.0)
    if timeout < 1.0 or timeout > 300.0:
        raise DriverContractError("ui_runtime_timeout_invalid")
    fixture = _ramp_focused_fixture(rows[0])
    return RampFocusedScenario(
        driver=DriverContract(
            api_url=api_url,
            org_id=org_id,
            project_id=project_id,
            authority_view_key="",
            offline_probe_view_key="",
            accounts=accounts,
            imports={"source_ramp": fixture},
            sse_probe_mutations=(),
            timeout_seconds=timeout,
        ),
        staging_contract=normalized_staging_contract,
    )


def load_ramp_focused_continuation(
    path: Path,
    *,
    fixture: ImportFixture,
    staging_contract: Mapping[str, Any],
) -> dict[str, Any]:
    """Load one read-only persisted-run recovery without replaying upload."""

    raw = _read_json_object(path)
    expected_fields = {
        "schema",
        "run_id",
        "status",
        "import_type",
        "file_hash",
        "base_revision",
        "apply_attempt_count",
        "preview_report",
        "result",
        "source_batch",
        "queued_job_readback",
    }
    if set(raw) != expected_fields:
        raise DriverContractError(
            "ramp_focused_continuation_schema_invalid"
        )
    run_id = str(raw.get("run_id") or "").strip()
    try:
        uuid.UUID(run_id)
    except (AttributeError, ValueError) as exc:
        raise DriverContractError(
            "ramp_focused_continuation_run_invalid"
        ) from exc
    file_hash = str(raw.get("file_hash") or "").strip().lower()
    base_revision = int(raw.get("base_revision") or 0)
    preview_report = raw.get("preview_report")
    result = raw.get("result")
    source_batch = raw.get("source_batch")
    job_readback = raw.get("queued_job_readback")
    if (
        raw.get("schema") != RAMP_FOCUSED_CONTINUATION_SCHEMA
        or raw.get("status") != "succeeded"
        or raw.get("import_type") != "source_ramp"
        or file_hash != fixture.sha256
        or int(raw.get("apply_attempt_count") or 0) != 1
        or not isinstance(preview_report, dict)
        or not isinstance(result, dict)
        or not isinstance(source_batch, dict)
        or not isinstance(job_readback, list)
    ):
        raise DriverContractError(
            "ramp_focused_continuation_binding_invalid"
        )
    reconciliation = preview_report.get("identity_reconciliation")
    confirm_reconciliation = result.get("ramp_reconciliation")
    preview_binding = preview_report.get("phase3_staging_binding")
    nested_preview_binding = (
        reconciliation.get("phase3_staging_binding")
        if isinstance(reconciliation, dict)
        else None
    )
    confirm_binding = result.get("phase3_staging_binding")
    nested_confirm_binding = (
        confirm_reconciliation.get("phase3_staging_binding")
        if isinstance(confirm_reconciliation, dict)
        else None
    )
    fixed_input = _PHASE3_RAMP_FIXED_INPUTS.get(fixture.form_key)
    legacy_snapshot_binding_key = (
        "legacy_snapshot_sha256"
        if fixture.form_key == "other_ramp"
        else "expected_legacy_snapshot_sha256"
    )
    if (
        not isinstance(reconciliation, dict)
        or not isinstance(confirm_reconciliation, dict)
        or not isinstance(preview_binding, dict)
        or preview_binding
        != nested_preview_binding
        or preview_binding != confirm_binding
        or preview_binding != nested_confirm_binding
        or not isinstance(fixed_input, dict)
        or preview_binding.get("contract_id")
        != staging_contract.get("contract_id")
        or preview_binding.get(legacy_snapshot_binding_key)
        != staging_contract.get("legacy_snapshot_sha256")
        or preview_binding.get("form_key") != fixture.form_key
        or preview_binding.get("file_sha256") != fixture.sha256
        or int(preview_binding.get("input_row_count") or 0)
        != int(fixed_input["input_row_count"])
        or preview_report.get("confirm_allowed") is not True
        or reconciliation.get("confirm_allowed") is not True
        or int(reconciliation.get("source_revision") or 0)
        != base_revision
        or int(confirm_reconciliation.get("base_revision") or 0)
        != base_revision
    ):
        raise DriverContractError(
            "ramp_focused_continuation_preview_invalid"
        )
    source_batch_id = str(
        confirm_reconciliation.get("source_batch_id")
        or result.get("source_batch_id")
        or ""
    ).strip()
    if (
        not source_batch_id
        or str(result.get("source_batch_id") or "").strip()
        != source_batch_id
        or str(result.get("source_key") or "").strip() != "ramp"
        or result.get("business_changed") is not True
        or result.get("receipt_status") != "applied"
        or str(source_batch.get("source_batch_id") or "").strip()
        != source_batch_id
        or source_batch.get("source_key") != "ramp"
        or source_batch.get("source_form_key") != fixture.form_key
        or str(source_batch.get("file_sha256") or "").lower()
        != fixture.sha256
        or int(source_batch.get("rows_imported") or 0)
        != int(fixed_input["input_row_count"])
        or source_batch.get("business_changed") is not True
        or source_batch.get("receipt_status") != "applied"
    ):
        raise DriverContractError(
            "ramp_focused_continuation_result_invalid"
        )

    def job_identity(row: Any) -> tuple[str, str, str, str]:
        if not isinstance(row, dict):
            raise DriverContractError(
                "ramp_focused_continuation_jobs_invalid"
            )
        return (
            str(row.get("job_id") or "").strip(),
            str(row.get("job_type") or "").strip(),
            str(row.get("status") or "").strip(),
            str(row.get("source_batch_id") or "").strip(),
        )

    result_jobs = result.get("queued_jobs")
    if not isinstance(result_jobs, list):
        raise DriverContractError(
            "ramp_focused_continuation_jobs_invalid"
        )
    result_identities = [job_identity(row) for row in result_jobs]
    readback_identities = [job_identity(row) for row in job_readback]
    if (
        len(result_identities) != len(_PHASE3_RAMP_PROJECTION_JOB_TYPES)
        or len({row[0] for row in result_identities})
        != len(result_identities)
        or {row[1] for row in result_identities}
        != set(_PHASE3_RAMP_PROJECTION_JOB_TYPES)
        or any(
            not job_id
            or status != "queued"
            or batch_id != source_batch_id
            for job_id, _job_type, status, batch_id in result_identities
        )
        or sorted(result_identities) != sorted(readback_identities)
    ):
        raise DriverContractError(
            "ramp_focused_continuation_jobs_invalid"
        )
    normalized_result = dict(result)
    if normalized_result.get("status") not in {None, "", "succeeded"}:
        raise DriverContractError(
            "ramp_focused_continuation_result_invalid"
        )
    normalized_result["status"] = "succeeded"
    continuation_payload_sha256 = _namespaced_sha(
        "ramp.phase3.import-continuation.v1",
        raw,
    )
    return {
        "events": [
            {
                "event": "preview_ready",
                "payload": {
                    "run_id": run_id,
                    "status": "awaiting_confirmation",
                    "report": dict(preview_report),
                },
            },
            {"event": "confirm_submitted", "run_id": run_id},
            {"event": "confirmed", "payload": normalized_result},
        ],
        "receipt": {
            "schema": RAMP_FOCUSED_CONTINUATION_SCHEMA,
            "reason": "client_timeout_after_server_success",
            "server_status": "succeeded",
            "run_id": run_id,
            "source_batch_id": source_batch_id,
            "file_sha256": fixture.sha256,
            "input_contract_path": str(path.resolve()),
            "input_contract_sha256": _sha256(path),
            "continuation_payload_sha256": (
                continuation_payload_sha256
            ),
            "queued_job_ids": sorted(row[0] for row in result_identities),
            "no_second_upload": True,
        },
    }


def _phase3_api_url(value: Any) -> str:
    text = str(value or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(text)
        port = parsed.port
    except ValueError as exc:
        raise DriverContractError("phase3_loopback_api_url_invalid") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or str(parsed.hostname or "").lower() not in _PHASE3_API_LOOPBACK_HOSTS
        or port is None
        or not 1 <= port <= 65_535
        or parsed.username is not None
        or parsed.password is not None
        or bool(parsed.query)
        or bool(parsed.fragment)
    ):
        raise DriverContractError("phase3_loopback_api_url_invalid")
    return text


def _phase3_database_name(*, mode: Any, fingerprint: Any) -> str:
    prefix = _PHASE3_DATABASE_NAME_PREFIX_BY_MODE.get(str(mode or "").strip())
    if prefix is None:
        raise DriverContractError("phase3_loopback_database_scope_invalid")
    normalized_fingerprint = _sha256_text(
        fingerprint,
        code="phase3_loopback_database_scope_invalid",
    )
    return f"{prefix}{normalized_fingerprint[:16]}"


def _phase3_disposable_postgres_dsn(
    value: Any,
    *,
    mode: Any,
    fingerprint: Any,
) -> tuple[str, str]:
    text = str(value or "").strip()
    expected_database = _phase3_database_name(
        mode=mode,
        fingerprint=fingerprint,
    )
    try:
        parsed = urllib.parse.urlsplit(text)
        port = parsed.port
        database = urllib.parse.unquote(parsed.path).lstrip("/")
        username = urllib.parse.unquote(parsed.username or "")
    except (TypeError, ValueError) as exc:
        raise DriverContractError("phase3_loopback_database_invalid") from exc
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or str(parsed.hostname or "").lower() not in _PHASE3_API_LOOPBACK_HOSTS
        or port is None
        or not 1 <= port <= 65_535
        or username != "costflow_business"
        or parsed.path != f"/{expected_database}"
        or database != expected_database
        or bool(parsed.query)
        or bool(parsed.fragment)
    ):
        raise DriverContractError("phase3_loopback_database_invalid")
    return text, database


def _phase3_api_identity_material(
    *,
    runtime: Mapping[str, Any],
    ui_runtime: Mapping[str, Any],
) -> dict[str, str]:
    env_names = tuple(
        _environment_name(
            value,
            code="phase3_loopback_identity_env_invalid",
        )
        for value in (
            runtime["token_a_env"],
            runtime["token_b_env"],
            ui_runtime["account_a_env"],
            ui_runtime["account_b_env"],
        )
    )
    if len({name.casefold() for name in env_names}) != len(env_names):
        raise DriverContractError("phase3_loopback_identity_env_invalid")
    values = {
        "token_a": _required_env(
            runtime["token_a_env"],
            code="phase3_loopback_token_missing",
        ),
        "token_b": _required_env(
            runtime["token_b_env"],
            code="phase3_loopback_token_missing",
        ),
        "account_a": _required_env(
            ui_runtime["account_a_env"],
            code="phase3_loopback_account_missing",
        ),
        "account_b": _required_env(
            ui_runtime["account_b_env"],
            code="phase3_loopback_account_missing",
        ),
    }
    if values["token_a"] == values["token_b"]:
        raise DriverContractError("phase3_loopback_tokens_not_distinct")
    if values["account_a"] == values["account_b"]:
        raise DriverContractError("phase3_loopback_accounts_not_distinct")
    values["account_a"] = _canonical_uuid_text(
        values["account_a"],
        code="phase3_loopback_account_uuid_invalid",
    )
    values["account_b"] = _canonical_uuid_text(
        values["account_b"],
        code="phase3_loopback_account_uuid_invalid",
    )
    return values


def _load_phase3_loopback_api_contract(path: Path) -> dict[str, Any]:
    raw, contract_sha256 = _read_json_object_snapshot(path)
    schema = raw.get("schema")
    if schema in {
        RAMP_FOCUSED_SCENARIO_SCHEMA,
        RAMP_FOCUSED_PREPARE_SCHEMA,
        RAMP_CONTROLLED_CASE_SCENARIO_SCHEMA,
    }:
        runtime_input = raw.get("runtime")
        if not isinstance(runtime_input, dict):
            raise DriverContractError("phase3_loopback_contract_invalid")
        _phase3_api_url(runtime_input.get("api_url"))
    if schema == RAMP_FOCUSED_SCENARIO_SCHEMA:
        raw, staging_contract = _load_ramp_focused_staging_contract(
            path,
            raw=raw,
        )
        runtime = _prepare_runtime(raw.get("runtime"))
        ui_runtime = _prepare_ui_runtime(raw.get("ui_runtime"))
        database_scope = _candidate_database_scope(raw.get("database_scope"))
        rows = raw.get("imports")
        if not isinstance(rows, list) or len(rows) != 1:
            raise DriverContractError("ramp_focused_scenario_incomplete")
        _ramp_focused_fixture(rows[0])
        protected_database_fingerprints = {
            database_scope["database_fingerprint"]
        }
        protected_database_fingerprint_env_names = {
            database_scope["database_fingerprint_env"].casefold()
        }
        scope = "phase3_focused_only"
    elif schema == RAMP_FOCUSED_PREPARE_SCHEMA:
        normalized = _load_ramp_focused_prepare_contract(
            path,
            raw=raw,
            contract_sha256=contract_sha256,
        )
        runtime = normalized["runtime"]
        ui_runtime = normalized["ui_runtime"]
        staging_contract = normalized["phase3_staging_contract"]
        candidate_scope = normalized["database_scopes"]["candidate"]
        fingerprint = _required_env(
            candidate_scope["database_fingerprint_env"],
            code="ramp_focused_database_fingerprint_missing",
        ).lower()
        if fingerprint != candidate_scope["database_fingerprint"]:
            raise DriverContractError("ramp_focused_database_scope_invalid")
        database_scope = dict(candidate_scope)
        protected_database_fingerprints = {
            row["database_fingerprint"]
            for row in normalized["database_scopes"].values()
        }
        protected_database_fingerprint_env_names = {
            row["database_fingerprint_env"].casefold()
            for row in normalized["database_scopes"].values()
        }
        scope = "phase3_focused_only"
    elif schema == RAMP_CONTROLLED_CASE_SCENARIO_SCHEMA:
        case_id = str(raw.get("case_id") or "").strip()
        controlled = load_ramp_controlled_case_scenario(
            path,
            case_id=case_id,
            _raw=raw,
        )
        runtime = _prepare_runtime(raw["runtime"])
        controlled_ui_runtime = dict(raw["ui_runtime"])
        controlled_ui_runtime.setdefault("timeout_seconds", 30.0)
        ui_runtime = _prepare_ui_runtime(controlled_ui_runtime)
        database_scope = dict(controlled.validation_scope)
        protected_database_fingerprints = {
            database_scope["database_fingerprint"],
            database_scope["candidate_database_fingerprint"],
        }
        protected_database_fingerprint_env_names = {
            database_scope["database_fingerprint_env"].casefold()
        }
        staging_contract = None
        scope = "phase3_controlled_only"
    else:
        raise DriverContractError("phase3_loopback_contract_invalid")
    api_url = _phase3_api_url(runtime["api_url"])
    session_ids = {
        key: _canonical_uuid_text(
            runtime["sessions"][key],
            code="phase3_loopback_session_uuid_invalid",
        )
        for key in ("a", "b")
    }
    if session_ids["a"] == session_ids["b"]:
        raise DriverContractError("phase3_loopback_sessions_not_distinct")
    identities = _phase3_api_identity_material(
        runtime=runtime,
        ui_runtime=ui_runtime,
    )
    identity_env_names = {
        _environment_name(
            value,
            code="phase3_loopback_identity_env_invalid",
        ).casefold()
        for value in (
            runtime["token_a_env"],
            runtime["token_b_env"],
            ui_runtime["account_a_env"],
            ui_runtime["account_b_env"],
        )
    }
    if (
        protected_database_fingerprint_env_names & identity_env_names
        or identity_env_names
        & {
            value.casefold()
            for value in {
                _PHASE3_API_CONTRACT_ENV,
                "BUSINESS_DB_DSN",
                "BUSINESS_READ_DB_PATH",
                "SUPABASE_URL",
                "SUPABASE_ANON_KEY",
                "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT",
                "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256",
            }
        }
    ):
        raise DriverContractError("phase3_loopback_identity_env_invalid")
    identity_values = (
        identities["token_a"],
        identities["token_b"],
        identities["account_a"],
        identities["account_b"],
        session_ids["a"],
        session_ids["b"],
    )
    if len(set(identity_values)) != len(identity_values):
        raise DriverContractError("phase3_loopback_identity_values_not_distinct")
    public_identity_values = {
        identities["account_a"],
        identities["account_b"],
        session_ids["a"],
        session_ids["b"],
    }
    for token in (identities["token_a"], identities["token_b"]):
        try:
            token_uuid = str(uuid.UUID(token.strip()))
        except (AttributeError, TypeError, ValueError):
            token_uuid = None
        if (
            token_uuid in public_identity_values
            or token.casefold() in protected_database_fingerprints
        ):
            raise DriverContractError(
                "phase3_loopback_identity_values_not_distinct"
            )
    return {
        "schema": schema,
        "formal_terminal": False,
        "api_url": api_url,
        "org_id": ui_runtime["org_id"],
        "project_id": runtime["project_id"],
        "session_ids": session_ids,
        "identities": identities,
        "staging_contract": staging_contract,
        "database_scope": database_scope,
        "scope": scope,
        "contract_path": str(path.resolve()),
        "contract_sha256": contract_sha256,
    }


def _phase3_loopback_api_settings(
    database_scope: Mapping[str, Any],
) -> tuple[Any, str]:
    from dataclasses import replace

    from business_api.config import Settings

    environment = str(
        os.environ.get("BUSINESS_API_ENVIRONMENT") or ""
    ).strip().casefold()
    if environment in {"prod", "production"}:
        raise DriverContractError("phase3_production_environment_forbidden")
    if any(
        str(os.environ.get(name) or "").strip()
        for name in ("SUPABASE_URL", "SUPABASE_ANON_KEY")
    ):
        raise DriverContractError("phase3_supabase_target_forbidden")
    settings = Settings.from_env()
    if settings.is_production:
        raise DriverContractError("phase3_production_environment_forbidden")
    if settings.business_read_db_path:
        raise DriverContractError("phase3_shared_sqlite_forbidden")
    if not settings.active_session_enforcement_enabled:
        raise DriverContractError("phase3_postgres_session_checker_required")
    dsn, database = _phase3_disposable_postgres_dsn(
        settings.business_db_dsn,
        mode=database_scope.get("mode"),
        fingerprint=database_scope.get("database_fingerprint"),
    )
    return (
        replace(
            settings,
            service_name="costflow-phase3-loopback-api",
            supabase_url="http://127.0.0.1:1",
            supabase_anon_key="",
            business_db_dsn=dsn,
            business_read_db_path="",
            enable_docs=False,
            active_session_enforcement_enabled=True,
            runtime_environment="phase3_focused",
            trusted_proxy_ips=(),
        ),
        database,
    )


def _validate_phase3_loopback_app(
    app: Any,
    *,
    auth_backend: _Phase3LoopbackAuthBackend,
    settings: Any,
    org_id: str,
) -> None:
    from business_api.account_security import PostgresAccountSecurityStore
    from business_api.change_events import PostgresChangeEventStore
    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.secure_file_imports import SecureImportService
    from business_api.sessions import PostgresSessionChecker

    state = getattr(app, "state", None)
    pool = getattr(state, "async_postgres_pool", None)
    read_model = getattr(state, "read_model_provider", None)
    lifecycle = getattr(state, "import_lifecycle_store", None)
    secure_import = getattr(state, "secure_import_service", None)
    components = (
        (
            getattr(state, "repository", None),
            PostgresBusinessRepository,
        ),
        (
            getattr(state, "session_checker", None),
            PostgresSessionChecker,
        ),
        (
            getattr(state, "account_security", None),
            PostgresAccountSecurityStore,
        ),
        (
            getattr(state, "change_event_store", None),
            PostgresChangeEventStore,
        ),
        (
            lifecycle,
            PostgresImportLifecycleStore,
        ),
    )
    if (
        state is None
        or getattr(state, "auth_backend", None) is not auth_backend
        or pool is None
        or getattr(pool, "_dsn", None) != settings.business_db_dsn
        or getattr(pool, "_pool", None) is not None
        or not isinstance(read_model, PostgresReadModelProvider)
        or getattr(read_model, "_dsn", None) != settings.business_db_dsn
        or getattr(read_model, "_org_id", None) != org_id
        or getattr(read_model, "_pool", None) is not None
        or getattr(read_model, "_pool_min_size", None)
        != settings.postgres_read_pool_min_size
        or getattr(read_model, "_pool_max_size", None)
        != settings.postgres_read_pool_max_size
        or getattr(read_model, "_pool_timeout_seconds", None)
        != settings.postgres_read_pool_timeout_seconds
        or any(
            not isinstance(component, expected)
            or getattr(component, "_pool", None) is not pool
            for component, expected in components
        )
        or not bool(getattr(state.session_checker, "enabled", False))
        or getattr(lifecycle, "dsn", None) != settings.business_db_dsn
        or not isinstance(secure_import, SecureImportService)
        or getattr(secure_import, "_org_id", None) != org_id
        or getattr(secure_import, "_durable_lifecycle", None) is not lifecycle
    ):
        raise DriverContractError("phase3_postgres_app_composition_invalid")


def phase3_selector_loop_factory() -> Any:
    """Create the selector event loop required by Phase 3 Uvicorn.

    Uvicorn defaults to ``ProactorEventLoop`` on Windows, while psycopg's
    asynchronous pool requires a selector loop.  Python 3.14 no longer makes
    the deprecated global event-loop policy a reliable launch boundary, so the
    loopback command binds this factory explicitly through Uvicorn ``--loop``.
    """

    import asyncio

    return asyncio.SelectorEventLoop()


def phase3_loopback_api_app_factory() -> Any:
    """Construct the strict Phase 3 app for ``uvicorn --factory``.

    The factory validates only a non-formal focused/prepare/controlled contract
    and constructs dependencies.  It does not connect, migrate, seed, or import.
    """

    from business_api.app import create_app
    from business_api.file_imports import ORG_ID
    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from business_api.models import UserContext
    from business_api.postgres_pool import AsyncPostgresPool
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.postgres_repository import PostgresBusinessRepository

    contract_path = Path(
        _required_env(
            _PHASE3_API_CONTRACT_ENV,
            code="phase3_loopback_contract_missing",
        )
    )
    contract = _load_phase3_loopback_api_contract(contract_path)
    if contract["org_id"] != ORG_ID:
        raise DriverContractError("phase3_loopback_org_invalid")
    settings, database = _phase3_loopback_api_settings(
        contract["database_scope"]
    )
    identities = contract["identities"]
    context_a = UserContext(
        user_id=identities["account_a"],
        role="super_admin",
        display_name="Phase 3 host",
        org_id=contract["org_id"],
        project_ids=[contract["project_id"]],
        force_password_change=False,
    )
    context_b = UserContext(
        user_id=identities["account_b"],
        role="editor",
        display_name="Phase 3 second client",
        org_id=contract["org_id"],
        project_ids=[contract["project_id"]],
        force_password_change=False,
    )
    auth_backend = _Phase3LoopbackAuthBackend(
        token_a=identities["token_a"],
        token_b=identities["token_b"],
        context_a=context_a,
        context_b=context_b,
    )
    staging_contract = contract["staging_contract"]
    if staging_contract is None:
        staging_environment = {
            "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT": "",
            "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256": "",
        }
        if any(
            str(os.environ.get(name) or "").strip()
            for name in staging_environment
        ):
            raise DriverContractError(
                "phase3_ramp_staging_environment_forbidden"
            )
    else:
        staging_environment = {
            "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT": (
                staging_contract["contract_id"]
            ),
            "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256": (
                staging_contract["legacy_snapshot_sha256"]
            ),
        }
        for name, value in staging_environment.items():
            existing = str(os.environ.get(name) or "").strip().lower()
            if existing and existing != str(value).lower():
                raise DriverContractError(
                    "phase3_ramp_staging_environment_mismatch"
                )
    async_pool = AsyncPostgresPool(
        settings.business_db_dsn,
        min_size=settings.postgres_async_pool_min_size,
        max_size=settings.postgres_async_pool_max_size,
        timeout_seconds=settings.postgres_async_pool_timeout_seconds,
        name="costflow-phase3-loopback-async",
    )
    repository = PostgresBusinessRepository(
        settings.business_db_dsn,
        connection_pool=async_pool,
    )
    read_model_provider = PostgresReadModelProvider(
        settings.business_db_dsn,
        org_id=ORG_ID,
        pool_min_size=settings.postgres_read_pool_min_size,
        pool_max_size=settings.postgres_read_pool_max_size,
        pool_timeout_seconds=settings.postgres_read_pool_timeout_seconds,
    )
    import_lifecycle_store = PostgresImportLifecycleStore(
        settings.business_db_dsn,
        connection_pool=async_pool,
    )
    with patch.dict(os.environ, staging_environment, clear=False):
        app = create_app(
            settings,
            auth_backend=auth_backend,
            repository=repository,
            read_model_provider=read_model_provider,
            import_lifecycle_store=import_lifecycle_store,
        )
    _validate_phase3_loopback_app(
        app,
        auth_backend=auth_backend,
        settings=settings,
        org_id=ORG_ID,
    )

    @app.middleware("http")
    async def phase3_loopback_client_only(request: Any, call_next: Any) -> Any:
        client = getattr(request, "client", None)
        if str(getattr(client, "host", "") or "") not in _PHASE3_API_CLIENT_HOSTS:
            from fastapi.responses import JSONResponse

            return JSONResponse(
                status_code=403,
                content={
                    "detail": {
                        "code": "phase3_loopback_client_required",
                        "message": "Phase 3 API accepts loopback clients only",
                    }
                },
            )
        return await call_next(request)

    app.state.phase3_loopback_contract = {
        "schema": contract["schema"],
        "formal_terminal": False,
        "contract_path": contract["contract_path"],
        "contract_sha256": contract["contract_sha256"],
        "api_url": contract["api_url"],
        "database": database,
        "database_scope": dict(contract["database_scope"]),
        "org_id": contract["org_id"],
        "project_id": contract["project_id"],
        "sessions": dict(contract["session_ids"]),
        "roles": {"a": "super_admin", "b": "editor"},
        "full_cloud_denied_supported": False,
        "scope": contract["scope"],
    }
    return app


def _controlled_ramp_fixture(
    raw: Any,
    *,
    expected_case_id: str,
    expected_slot: str,
) -> ImportFixture:
    """Load a hash-bound controlled input without accepting expectation fields."""

    allowed = {
        "slot",
        "import_type",
        "file",
        "sha256",
        "import_mode",
        "form_key",
        "snapshot_mode",
        "identity_version",
    }
    if (
        not isinstance(raw, dict)
        or set(raw) != allowed
        or str(raw.get("slot") or "").strip() != expected_slot
        or str(raw.get("import_type") or "").strip() != "source_ramp"
    ):
        raise DriverContractError("ramp_controlled_case_input_invalid")
    path = Path(str(raw.get("file") or ""))
    sha256 = str(raw.get("sha256") or "").strip().lower()
    form_key = str(raw.get("form_key") or "").strip().casefold()
    try:
        expected_rows = _controlled_ramp_fixture_rows(expected_case_id)[
            expected_slot
        ]
        expected_bytes = _controlled_csv_bytes(expected_rows)
        actual_bytes = path.read_bytes()
    except (DriverContractError, KeyError, OSError) as exc:
        raise DriverContractError(
            "ramp_controlled_case_input_invalid"
        ) from exc
    expected_sha256 = hashlib.sha256(expected_bytes).hexdigest()
    if (
        not path.is_file()
        or len(sha256) != 64
        or any(character not in "0123456789abcdef" for character in sha256)
        or sha256 != expected_sha256
        or hashlib.sha256(actual_bytes).hexdigest() != expected_sha256
        or actual_bytes != expected_bytes
        or str(raw.get("import_mode") or "").strip().casefold() != "snapshot"
        or form_key != "other_ramp"
        or str(raw.get("snapshot_mode") or "").strip().casefold()
        != "complete_form"
        or str(raw.get("identity_version") or "").strip() != "ramp.identity.v2"
    ):
        raise DriverContractError("ramp_controlled_case_input_invalid")
    return ImportFixture(
        "source_ramp",
        path.resolve(),
        sha256,
        "snapshot",
        form_key,
    )


def _controlled_validation_scope(raw: Any) -> dict[str, Any]:
    """Require an isolated empty validation database, never the candidate scope."""

    expected_fields = {
        "mode",
        "scope_id",
        "database_fingerprint",
        "database_fingerprint_env",
        "candidate_database_fingerprint",
        "candidate_source_access",
        "require_empty_ramp",
    }
    if not isinstance(raw, dict) or set(raw) != expected_fields:
        raise DriverContractError("ramp_controlled_validation_scope_invalid")
    database_fingerprint = str(
        raw.get("database_fingerprint") or ""
    ).strip().lower()
    candidate_fingerprint = str(
        raw.get("candidate_database_fingerprint") or ""
    ).strip().lower()
    database_fingerprint_env = _environment_name(
        raw.get("database_fingerprint_env"),
        code="ramp_controlled_validation_scope_invalid",
    )
    environment_fingerprint = _required_env(
        database_fingerprint_env,
        code="ramp_controlled_database_fingerprint_missing",
    ).lower()
    if (
        raw.get("mode") != "disposable_ramp_controlled_case"
        or not str(raw.get("scope_id") or "").strip()
        or any(
            len(value) != 64
            or any(
                character not in "0123456789abcdef"
                for character in value
            )
            for value in (database_fingerprint, candidate_fingerprint)
        )
        or database_fingerprint == candidate_fingerprint
        or environment_fingerprint != database_fingerprint
        or raw.get("candidate_source_access") is not False
        or raw.get("require_empty_ramp") is not True
    ):
        raise DriverContractError("ramp_controlled_validation_scope_invalid")
    return {
        **dict(raw),
        "database_fingerprint": database_fingerprint,
        "database_fingerprint_env": database_fingerprint_env,
        "candidate_database_fingerprint": candidate_fingerprint,
    }


def load_ramp_controlled_case_scenario(
    path: Path,
    *,
    case_id: str,
    _raw: dict[str, Any] | None = None,
) -> RampControlledCaseScenario:
    """Load inputs for one code-owned case in an isolated empty Ramp scope."""

    raw = _read_json_object(path) if _raw is None else _raw
    _reject_caller_result_fields(raw)
    if (
        set(raw)
        != {
            "schema",
            "formal_terminal",
            "case_id",
            "runtime",
            "ui_runtime",
            "validation_scope",
            "case_inputs",
        }
        or raw.get("schema") != RAMP_CONTROLLED_CASE_SCENARIO_SCHEMA
    ):
        raise DriverContractError("ramp_controlled_case_scenario_schema_invalid")
    if raw.get("formal_terminal") is not False:
        raise DriverContractError("ramp_controlled_terminal_claim_forbidden")
    case = _ramp_controlled_case(case_id)
    if str(raw.get("case_id") or "").strip() != case.case_id:
        raise DriverContractError("ramp_controlled_case_identity_mismatch")
    runtime = raw.get("runtime")
    ui = raw.get("ui_runtime")
    rows = raw.get("case_inputs")
    if (
        not isinstance(runtime, dict)
        or not isinstance(ui, dict)
        or not isinstance(rows, list)
        or set(runtime)
        != {
            "api_url",
            "token_a_env",
            "token_b_env",
            "sessions",
            "project_id",
        }
        or not {
            "org_id",
            "account_a_env",
            "account_b_env",
        }
        <= set(ui)
        or set(ui)
        - {
            "org_id",
            "account_a_env",
            "account_b_env",
            "timeout_seconds",
        }
    ):
        raise DriverContractError("ramp_controlled_case_scenario_incomplete")
    required_slots = tuple(step.fixture_slot for step in case.steps)
    if len(rows) != len(set(required_slots)):
        raise DriverContractError("ramp_controlled_case_input_matrix_invalid")
    by_slot: dict[str, Any] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise DriverContractError("ramp_controlled_case_input_invalid")
        slot = str(row.get("slot") or "").strip()
        if not slot or slot in by_slot:
            raise DriverContractError("ramp_controlled_case_input_matrix_invalid")
        by_slot[slot] = row
    if set(by_slot) != set(required_slots):
        raise DriverContractError("ramp_controlled_case_input_matrix_invalid")
    fixtures = {
        slot: _controlled_ramp_fixture(
            by_slot[slot],
            expected_case_id=case.case_id,
            expected_slot=slot,
        )
        for slot in sorted(by_slot)
    }
    if len({fixture.form_key for fixture in fixtures.values()}) != 1:
        raise DriverContractError("ramp_controlled_case_form_scope_invalid")

    api_url = _loopback_url(runtime.get("api_url"))
    sessions = runtime.get("sessions")
    if not isinstance(sessions, dict):
        raise DriverContractError("ui_runtime_sessions_missing")
    accounts = (
        AccountSpec(
            "host",
            _required_env(runtime.get("token_a_env"), code="token_a_missing"),
            str(sessions.get("a") or "").strip(),
            _required_env(ui.get("account_a_env"), code="account_a_missing"),
        ),
        AccountSpec(
            "windows_sandbox",
            _required_env(runtime.get("token_b_env"), code="token_b_missing"),
            str(sessions.get("b") or "").strip(),
            _required_env(ui.get("account_b_env"), code="account_b_missing"),
        ),
    )
    if any(not account.session_id for account in accounts):
        raise DriverContractError("ui_runtime_sessions_missing")
    if accounts[0].account_id == accounts[1].account_id:
        raise DriverContractError("ui_runtime_accounts_not_distinct")
    org_id = str(ui.get("org_id") or "").strip()
    project_id = str(runtime.get("project_id") or "").strip()
    if not org_id or not project_id:
        raise DriverContractError("ui_runtime_scope_incomplete")
    timeout = float(ui.get("timeout_seconds") or 30.0)
    if timeout < 1.0 or timeout > 300.0:
        raise DriverContractError("ui_runtime_timeout_invalid")
    return RampControlledCaseScenario(
        driver=DriverContract(
            api_url=api_url,
            org_id=org_id,
            project_id=project_id,
            authority_view_key="",
            offline_probe_view_key="",
            accounts=accounts,
            imports={},
            sse_probe_mutations=(),
            timeout_seconds=timeout,
        ),
        validation_scope=_controlled_validation_scope(
            raw.get("validation_scope")
        ),
        case=case,
        fixtures=fixtures,
    )


def load_contract(path: Path) -> DriverContract:
    raw = _json_object(path)
    runtime = raw.get("runtime")
    ui = raw.get("ui_runtime")
    if not isinstance(runtime, dict) or not isinstance(ui, dict):
        raise DriverContractError("ui_runtime_contract_missing")
    api_url = _loopback_url(runtime.get("api_url"))
    sessions = runtime.get("sessions")
    if not isinstance(sessions, dict):
        raise DriverContractError("ui_runtime_sessions_missing")
    accounts = (
        AccountSpec(
            "host",
            _required_env(runtime.get("token_a_env"), code="token_a_missing"),
            str(sessions.get("a") or "").strip(),
            _required_env(ui.get("account_a_env"), code="account_a_missing"),
        ),
        AccountSpec(
            "windows_sandbox",
            _required_env(runtime.get("token_b_env"), code="token_b_missing"),
            str(sessions.get("b") or "").strip(),
            _required_env(ui.get("account_b_env"), code="account_b_missing"),
        ),
    )
    if any(not account.session_id for account in accounts):
        raise DriverContractError("ui_runtime_sessions_missing")
    if accounts[0].account_id == accounts[1].account_id:
        raise DriverContractError("ui_runtime_accounts_not_distinct")
    org_id = str(ui.get("org_id") or "").strip()
    project_id = str(runtime.get("project_id") or "").strip()
    authority_view_key = str(ui.get("authority_view_key") or "").strip()
    offline_view_key = str(ui.get("offline_probe_view_key") or "").strip()
    if not all((org_id, project_id, authority_view_key, offline_view_key)):
        raise DriverContractError("ui_runtime_scope_incomplete")
    if authority_view_key == offline_view_key:
        raise DriverContractError("offline_probe_scope_not_distinct")

    imports: dict[str, ImportFixture] = {}
    rows = raw.get("imports")
    if not isinstance(rows, list):
        raise DriverContractError("import_fixtures_missing")
    for row in rows:
        if not isinstance(row, dict):
            raise DriverContractError("import_fixture_invalid")
        import_type = str(row.get("import_type") or "").strip()
        fixture = Path(str(row.get("file") or ""))
        declared = str(row.get("sha256") or "").strip().lower()
        if (
            not import_type
            or import_type not in _UI_IMPORT_TYPES
            or import_type in imports
            or not fixture.is_file()
            or len(declared) != 64
            or _sha256(fixture) != declared
        ):
            raise DriverContractError(f"import_fixture_invalid:{import_type or 'unknown'}")
        import_mode = str(row.get("import_mode") or "incremental").strip().casefold()
        form_key = str(row.get("form_key") or "").strip().casefold()
        snapshot_mode = str(row.get("snapshot_mode") or "").strip().casefold()
        identity_version = str(row.get("identity_version") or "").strip()
        if import_type == "source_ramp":
            if (
                import_mode != "snapshot"
                or snapshot_mode != "complete_form"
                or identity_version != "ramp.identity.v2"
                or form_key not in {"other_ramp", "construction_ramp"}
            ):
                raise DriverContractError("import_fixture_invalid:source_ramp")
        elif form_key or snapshot_mode or identity_version:
            raise DriverContractError(f"import_fixture_invalid:{import_type}")
        imports[import_type] = ImportFixture(
            import_type,
            fixture.resolve(),
            declared,
            import_mode,
            form_key,
        )
    if set(imports) != _UI_IMPORT_TYPES:
        raise DriverContractError("import_fixture_matrix_incomplete")

    probe_rows = ui.get("sse_probe_mutations")
    if not isinstance(probe_rows, list) or len(probe_rows) != 4:
        raise DriverContractError("sse_probe_matrix_incomplete")
    mutations = tuple(_clean_mutation(row, index=index) for index, row in enumerate(probe_rows))
    timeout = float(ui.get("timeout_seconds") or 30.0)
    if timeout < 1.0 or timeout > 300.0:
        raise DriverContractError("ui_runtime_timeout_invalid")
    return DriverContract(
        api_url=api_url,
        org_id=org_id,
        project_id=project_id,
        authority_view_key=authority_view_key,
        offline_probe_view_key=offline_view_key,
        accounts=accounts,
        imports=imports,
        sse_probe_mutations=mutations,
        timeout_seconds=timeout,
    )


class _CloudFacade:
    """Only the authenticated legacy adapter surface still used by import clients."""

    def __init__(self, account: AccountSpec) -> None:
        self._account = account
        self._logged_in = True

    @property
    def is_configured(self) -> bool:
        return True

    @property
    def is_logged_in(self) -> bool:
        return self._logged_in

    def _access_token(self) -> str:
        return self._account.token

    def session_id(self) -> str:
        return self._account.session_id

    def ensure_active_session(self, *, force: bool = False) -> dict[str, Any]:
        del force
        self._logged_in = True
        return {"active": True, "session_id": self._account.session_id}

    def session_heartbeat(self) -> dict[str, Any]:
        return {
            "active": self._logged_in,
            "session_id": self._account.session_id,
            "others_online": 0,
            "other_devices": [],
        }

    def session_end(self) -> None:
        self._logged_in = False

    def clear_live_session(self, *, revoke_remote: bool = False) -> None:
        del revoke_remote
        self._logged_in = False


class SqliteAuthorityProbe:
    """Observe actual desktop SQLite calls without changing product behavior."""

    _TABLE_RE = re.compile(
        r"\b(?:from|join|update|into|delete\s+from)\s+[`\"\[]?([a-zA-Z0-9_]+)",
        re.IGNORECASE,
    )

    def __init__(self, db) -> None:
        from costflow.constants import CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST

        self.db = db
        self.allowed = set(CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST) | {"sqlite_master"}
        self.shared_reads = 0
        self.shared_writes = 0
        self.outbox_rows = 0
        self._originals: dict[str, Any] = {}
        self._measuring = False

    def _tables(self, sql: Any) -> set[str]:
        return {match.casefold() for match in self._TABLE_RE.findall(str(sql or ""))}

    def _observe(self, name: str, sql: Any) -> None:
        if self._measuring:
            return
        tables = self._tables(sql)
        shared = tables - {table.casefold() for table in self.allowed}
        if not shared:
            return
        if name in {"fetchall", "fetchone", "fetchall_ro", "fetchone_ro"}:
            self.shared_reads += 1
        else:
            self.shared_writes += 1

    def attach(self) -> None:
        for name in (
            "execute",
            "executemany",
            "fetchall",
            "fetchone",
            "fetchall_ro",
            "fetchone_ro",
        ):
            original = getattr(self.db, name)
            self._originals[name] = original

            def wrapper(_db_self, sql, *args, _name=name, _original=original, **kwargs):
                self._observe(_name, sql)
                return _original(sql, *args, **kwargs)

            setattr(self.db, name, MethodType(wrapper, self.db))

    def detach(self) -> None:
        for name, original in self._originals.items():
            setattr(self.db, name, original)
        self._originals.clear()

    def measure_outbox(self) -> int:
        original = self._originals.get("fetchone_ro") or self.db.fetchone_ro
        self._measuring = True
        try:
            row = original("SELECT COUNT(*) AS n FROM sync_queue")
        except Exception:
            return 0
        finally:
            self._measuring = False
        return int(row["n"] if row is not None else 0)


class AuthorityInstrumentation:
    def __init__(
        self,
        *,
        registry: Sequence[LocalComputeProbeSpec] | None = None,
    ) -> None:
        self.fallbacks = 0
        self.sync_engine_calls = 0
        self._registry = tuple(
            _LOCAL_COMPUTE_PROBE_REGISTRY if registry is None else registry
        )
        self._probe_contract = _local_compute_probe_contract(self._registry)
        self._call_counts = {
            probe_id: 0 for probe_id in self._probe_contract["expected_ids"]
        }
        self._instrumented_ids: list[str] = []
        self._uncovered_ids: list[str] = []
        self._stack = ExitStack()

    @property
    def local_compute_calls(self) -> int:
        return sum(self._call_counts.values())

    def _resolve_probe(self, spec: LocalComputeProbeSpec) -> tuple[Any, str, Any]:
        module = importlib.import_module(spec.module)
        parts = spec.qualname.split(".")
        owner: Any = module
        for part in parts[:-1]:
            owner = getattr(owner, part)
        attribute = parts[-1]
        descriptor = inspect.getattr_static(owner, attribute)
        return owner, attribute, descriptor

    def _install_probe(self, spec: LocalComputeProbeSpec) -> None:
        try:
            owner, attribute, descriptor = self._resolve_probe(spec)
        except (AttributeError, ImportError, ModuleNotFoundError):
            self._uncovered_ids.append(spec.probe_id)
            return

        if isinstance(descriptor, staticmethod):
            original = descriptor.__func__
            descriptor_kind = "staticmethod"
        elif isinstance(descriptor, classmethod):
            original = descriptor.__func__
            descriptor_kind = "classmethod"
        else:
            original = descriptor
            descriptor_kind = "function"
        if not callable(original):
            self._uncovered_ids.append(spec.probe_id)
            return

        @functools.wraps(original)
        def observed(*args, __original=original, __probe_id=spec.probe_id, **kwargs):
            self._call_counts[__probe_id] += 1
            return __original(*args, **kwargs)

        replacement = observed
        if descriptor_kind == "staticmethod":
            replacement = staticmethod(observed)
        elif descriptor_kind == "classmethod":
            replacement = classmethod(observed)
        self._stack.enter_context(patch.object(owner, attribute, replacement))
        self._instrumented_ids.append(spec.probe_id)

    def local_compute_probe_receipt(self) -> dict[str, Any]:
        category_counts = {
            category: sum(
                self._call_counts[spec.probe_id]
                for spec in self._registry
                if spec.category == category
            )
            for category in _LOCAL_COMPUTE_REQUIRED_CATEGORIES
        }
        instrumented = set(self._instrumented_ids)
        covered_categories = sorted(
            {
                spec.category
                for spec in self._registry
                if spec.probe_id in instrumented
            }
        )
        return {
            **self._probe_contract,
            "instrumented_ids": list(self._instrumented_ids),
            "uncovered_ids": list(self._uncovered_ids),
            "covered_categories": covered_categories,
            "call_counts": dict(self._call_counts),
            "category_call_counts": category_counts,
        }

    def __enter__(self):
        from costflow.services import business_api_read_models, sync_engine

        original_fallback = business_api_read_models.business_api_local_fallback_allowed

        def fallback(db):
            allowed = bool(original_fallback(db))
            if allowed:
                self.fallbacks += 1
            return allowed

        self._stack.enter_context(
            patch.object(business_api_read_models, "business_api_local_fallback_allowed", fallback)
        )
        for spec in self._registry:
            self._install_probe(spec)
        original_sync = sync_engine.SyncEngine.__init__

        def sync_init(instance, *args, **kwargs):
            self.sync_engine_calls += 1
            return original_sync(instance, *args, **kwargs)

        self._stack.enter_context(patch.object(sync_engine.SyncEngine, "__init__", sync_init))
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self._stack.close()


def _require_sqlite_write_guard(database: Any) -> bool:
    """Prove shared-business writes are denied without reading business data."""

    from costflow.db import CloudAuthorityLocalWriteError

    try:
        database.execute("UPDATE flow_transactions SET source_key='' WHERE 0")
    except CloudAuthorityLocalWriteError:
        return True
    raise RuntimeEvidenceError("sqlite_write_guard_not_enforced")


def _bind_live_desktop_session(window: Any, account: AccountSpec) -> None:
    """Bind the real loopback account before any permission/runtime prefetch."""

    session = getattr(window, "session", None)
    apply_login = getattr(session, "apply_login", None)
    if not callable(apply_login):
        raise RuntimeEvidenceError("desktop_session_context_unavailable")
    apply_login(
        user_id=account.account_id,
        username=account.context,
        display_name=account.context,
        roles=(),
        is_offline=False,
    )
    if (
        str(getattr(session, "user_id", "") or "") != account.account_id
        or bool(getattr(session, "is_offline", True))
    ):
        raise RuntimeEvidenceError("desktop_session_identity_mismatch")


def _authority_publication_failure_code(window: Any, view_key: str) -> str:
    """Return one secret-safe, machine-actionable Qt publication failure code."""

    detail = " ".join(
        str(value or "")
        for value in (
            getattr(window, "_v2_cloud_publication_error", ""),
            getattr(window, "_v2_cloud_fail_closed_reason", ""),
        )
    ).casefold()
    known = {
        "financial contract scope mismatch": "financial_contract_scope_mismatch",
        "financial contract revision mismatch": (
            "financial_contract_revision_mismatch"
        ),
        "cloud snapshot content hash mismatch": "snapshot_content_hash_mismatch",
        "cloud snapshot scope mismatch": "snapshot_scope_mismatch",
        "cloud session": "cloud_session_failure",
    }
    suffix = next(
        (code for marker, code in known.items() if marker in detail),
        "",
    )
    base = f"authority_view_publication_rejected:{view_key}"
    return f"{base}:{suffix}" if suffix else base


def _quiesce_phase3_qt_worker(
    worker: Any,
    *,
    timeout_seconds: float,
    error_code: str,
    app: Any | None = None,
) -> None:
    """Cancel and join one task-owned Qt worker before its successor starts."""

    if worker is None:
        return
    try:
        running = bool(worker.isRunning())
    except RuntimeError:
        return
    if not running:
        return
    cancel = getattr(worker, "cancel", None)
    wait = getattr(worker, "wait", None)
    if not callable(cancel) or not callable(wait):
        raise RuntimeEvidenceError(error_code)
    cancel()
    deadline = time.monotonic() + max(0.001, float(timeout_seconds))
    while True:
        try:
            if not bool(worker.isRunning()):
                break
        except RuntimeError:
            break
        if app is not None:
            from PyQt6.QtCore import QEventLoop

            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
        if bool(wait(10)):
            break
        if time.monotonic() >= deadline:
            raise RuntimeEvidenceError(error_code)


def _quiesce_live_desktop_for_phase3_action(
    desktop: Any,
    *,
    error_code: str,
) -> None:
    """Drain startup snapshot/change workers before an isolated Phase-3 action."""

    window = desktop.window
    worker_entries = [
        ("change", getattr(window, "_v2_cloud_change_worker", None)),
        ("snapshot", getattr(window, "_v2_cloud_snapshot_worker", None)),
        ("permission", window.__dict__.get("_v2_permission_snapshot_worker")),
    ]
    for field in ("_v2_cloud_workers", "_v2_close_pending_workers"):
        collection = window.__dict__.get(field) or ()
        candidates = collection.values() if isinstance(collection, Mapping) else collection
        try:
            worker_entries.extend((field.removeprefix("_v2_"), worker) for worker in candidates)
        except TypeError:
            worker_entries.append((field.removeprefix("_v2_"), collection))
    retained_workers: list[tuple[str, Any]] = []
    retained_ids: set[int] = set()
    for label, worker in worker_entries:
        if worker is None or id(worker) in retained_ids:
            continue
        retained_ids.add(id(worker))
        retained_workers.append((label, worker))
    try:
        window._v2_cancel_cloud_change_listener()
    except Exception:
        pass
    for suffix, worker in retained_workers:
        _quiesce_phase3_qt_worker(
            worker,
            timeout_seconds=desktop.contract.timeout_seconds,
            error_code=f"{error_code}:{suffix}",
            app=desktop.app,
        )
    from PyQt6.QtCore import QEventLoop

    desktop.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)


def _wait_live_desktop_import_ready(
    desktop: Any,
    *,
    progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    quiesce: bool = True,
) -> None:
    """Wait for shipping permission/startup state before entering a modal import."""

    window = desktop.window
    permission_worker = window.__dict__.get("_v2_permission_snapshot_worker")
    from PyQt6.QtCore import QEventLoop

    deadline = time.monotonic() + max(0.001, float(desktop.contract.timeout_seconds))
    last_progress_at = 0.0
    while permission_worker is not None and permission_worker.isRunning():
        now = time.monotonic()
        if progress_callback is not None and (
            last_progress_at == 0.0 or now - last_progress_at >= 1.0
        ):
            progress_callback(
                {
                    "startup_step": "qt_event_dispatch_start",
                    "permission_snapshot_state": str(
                        window.__dict__.get("_v2_permission_snapshot_state") or ""
                    ),
                    "permission_worker_running": True,
                    "pending_session_loss": safe_evidence_value(
                        window.__dict__.get("_v2_pending_session_loss")
                    ),
                }
            )
            last_progress_at = now
        desktop.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
        permission_worker = window.__dict__.get("_v2_permission_snapshot_worker")
        now = time.monotonic()
        if progress_callback is not None and (
            last_progress_at == 0.0 or now - last_progress_at >= 1.0
        ):
            snapshot = window.__dict__.get("_v2_cloud_snapshot")
            scope = getattr(snapshot, "scope", None)
            snapshot_worker = window.__dict__.get("_v2_cloud_snapshot_worker")
            progress_callback(
                {
                    "permission_snapshot_state": str(
                        window.__dict__.get("_v2_permission_snapshot_state") or ""
                    ),
                    "permission_worker_running": bool(
                        permission_worker is not None and permission_worker.isRunning()
                    ),
                    "pending_session_loss": safe_evidence_value(
                        window.__dict__.get("_v2_pending_session_loss")
                    ),
                    "snapshot_scope": str(getattr(scope, "view_key", "") or ""),
                    "snapshot_worker_running": bool(
                        snapshot_worker is not None and snapshot_worker.isRunning()
                    ),
                    "session_lost": bool(
                        window.__dict__.get("_v2_cloud_session_loss_applied")
                    ),
                    "qt_published": snapshot is not None,
                }
            )
            last_progress_at = now
        if now >= deadline:
            raise RuntimeEvidenceError(
                "import_startup_readiness_timeout",
                diagnostic={
                    "item": "import:startup",
                    "field": "permission_snapshot_worker",
                    "expected": "finished",
                    "actual": "running",
                    "provenance": "QApplication.processEvents",
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_full_cloud_authority_ui_driver.py:"
                    "_wait_live_desktop_import_ready"
                ),
            )
        time.sleep(0.002)
    desktop.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
    permission_state = str(
        window.__dict__.get("_v2_permission_snapshot_state") or ""
    )
    if permission_state != "ready":
        raise RuntimeEvidenceError(
            "import_permission_snapshot_unavailable",
            diagnostic={
                "item": "import:startup",
                "field": "permission_snapshot_state",
                "expected": "ready",
                "actual": permission_state,
                "provenance": {
                    "state": "_v2_permission_snapshot_state",
                    "error": safe_evidence_value(
                        window.__dict__.get("_v2_permission_snapshot_error")
                    ),
                },
                "blocked_by": [],
            },
            first_failure_code_location=(
                "scripts/phase9_full_cloud_authority_ui_driver.py:"
                "_wait_live_desktop_import_ready"
            ),
        )
    if quiesce:
        _quiesce_live_desktop_for_phase3_action(
            desktop,
            error_code="import_startup_worker_timeout",
        )


def _quiesce_phase3_diagnostic_threads(*, timeout_seconds: float) -> None:
    """Join task-owned diagnostic uploads before the evidence process exits."""

    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    current = threading.current_thread()
    while True:
        workers = [
            thread
            for thread in threading.enumerate()
            if thread is not current
            and thread.name == "CostFlowCloudDiagnostics"
            and thread.is_alive()
        ]
        if not workers:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeEvidenceError("phase3_diagnostics_shutdown_timeout")
        for worker in workers:
            worker.join(min(remaining, 0.25))


class LiveDesktop:
    def __init__(
        self,
        *,
        app,
        account: AccountSpec,
        contract: DriverContract,
        profile_root: Path,
        cache_path: Path,
        authority_project_id: str | None = None,
        initial_selected_project_ids: tuple[str, ...] = (),
        http_client: Any | None = None,
        business_api_transport: Any | None = None,
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> None:
        import httpx

        from costflow.app.main_window import MainWindow
        from costflow.db import SettingsDAO
        from costflow.services.business_api_client import SETTING_BUSINESS_API_URL
        from costflow.services.cloud_runtime import (
            HttpCloudRuntime,
            HttpxCloudRuntimeAdapter,
            SessionReady,
            VerifiedSnapshotStore,
        )

        self.app = app
        self.account = account
        self.contract = contract
        self.authority_project_id = str(
            authority_project_id
            if authority_project_id is not None
            else contract.project_id
        ).strip()
        if not self.authority_project_id:
            raise DriverContractError("authority_project_scope_missing")
        self.profile_root = profile_root
        self.cache_path = cache_path
        # A supplied client transfers ownership to this desktop.  The desktop
        # closes it before joining Qt workers, exactly like its default client.
        self.http = (
            http_client
            if http_client is not None
            else httpx.Client(
                timeout=contract.timeout_seconds,
                trust_env=False,
            )
        )
        if progress_callback is not None:
            progress_callback({"startup_step": "main_window_start"})
        self.window = MainWindow()
        if progress_callback is not None:
            progress_callback({"startup_step": "main_window_done"})
        _bind_live_desktop_session(self.window, account)
        self.facade = _CloudFacade(account)
        if business_api_transport is not None:
            self.facade._costflow_business_api_transport = business_api_transport
        self.window._costflow_cloud = self.facade
        self.window._authority_driver_profile_root = str(profile_root)
        if progress_callback is not None:
            progress_callback({"startup_step": "local_db_start"})
        self.window.ensure_db_only()
        if progress_callback is not None:
            progress_callback({"startup_step": "local_db_done"})
        self.db = self.window._costflow_db
        if self.db is None:
            raise RuntimeEvidenceError("desktop_sqlite_unavailable")
        SettingsDAO(self.db).set(SETTING_BUSINESS_API_URL, contract.api_url)
        if not getattr(self.db, "_authority_write_guard_active", False):
            self.db.enable_cloud_authority_write_guard()

        def ready() -> SessionReady:
            return SessionReady(account.account_id, account.session_id, True)

        self.adapter = HttpxCloudRuntimeAdapter(
            base_url=contract.api_url,
            token_provider=lambda: account.token,
            session_id_provider=lambda: account.session_id,
            session_registrar=ready,
            session_ready_provider=ready,
            client=self.http,
            timeout_seconds=contract.timeout_seconds,
            sse_read_timeout_seconds=min(2.0, contract.timeout_seconds),
        )
        self.runtime = HttpCloudRuntime(
            self.adapter,
            cache=VerifiedSnapshotStore(cache_path),
            authorized_project_ids=(
                None
                if self.authority_project_id == "__org__"
                else (self.authority_project_id,)
            ),
            max_reconnect_attempts=1,
        )
        if progress_callback is not None:
            permission_loaded = self.window._v2_on_permission_snapshot_loaded
            snapshot_loaded = self.window._v2_on_authoritative_view_loaded
            request_view = self.window._v2_request_authoritative_view

            def tracked_permission_loaded(*args: Any, **kwargs: Any) -> Any:
                progress_callback({"startup_step": "permission_publish_start"})
                try:
                    return permission_loaded(*args, **kwargs)
                finally:
                    progress_callback({"startup_step": "permission_publish_done"})

            def tracked_request_view(*args: Any, **kwargs: Any) -> Any:
                mode = args[0] if args else kwargs.get("mode")
                progress_callback(
                    {
                        "startup_step": "authoritative_request_start",
                        "snapshot_scope": str(getattr(mode, "value", mode) or ""),
                    }
                )
                try:
                    return request_view(*args, **kwargs)
                finally:
                    progress_callback(
                        {
                            "startup_step": "authoritative_request_done",
                            "snapshot_scope": str(getattr(mode, "value", mode) or ""),
                        }
                    )

            def tracked_snapshot_loaded(*args: Any, **kwargs: Any) -> Any:
                scope = args[1] if len(args) > 1 else kwargs.get("scope")
                progress_callback(
                    {
                        "startup_step": "snapshot_publish_start",
                        "snapshot_scope": str(getattr(scope, "view_key", "") or ""),
                    }
                )
                try:
                    return snapshot_loaded(*args, **kwargs)
                finally:
                    progress_callback(
                        {
                            "startup_step": "snapshot_publish_done",
                            "snapshot_scope": str(
                                getattr(scope, "view_key", "") or ""
                            ),
                        }
                    )

            self.window._v2_on_permission_snapshot_loaded = tracked_permission_loaded
            self.window._v2_on_authoritative_view_loaded = tracked_snapshot_loaded
            self.window._v2_request_authoritative_view = tracked_request_view
            progress_callback({"startup_step": "cloud_runtime_configure_start"})
        self.window._v2_configure_cloud_runtime(
            self.runtime,
            account_id=account.account_id,
            org_id=contract.org_id,
            project_id=self.authority_project_id,
            authorized_project_ids=(
                ()
                if self.authority_project_id == "__org__"
                else (self.authority_project_id,)
            ),
        )
        if progress_callback is not None:
            progress_callback({"startup_step": "cloud_runtime_configure_done"})
        self.window._v2_cloud_selected_project_ids = tuple(
            str(project_id or "").strip()
            for project_id in initial_selected_project_ids
            if str(project_id or "").strip()
        )
        self.sqlite_write_guard = _require_sqlite_write_guard(self.db)
        self.sqlite_probe = SqliteAuthorityProbe(self.db)
        self.sqlite_probe.attach()
        if progress_callback is not None:
            progress_callback({"startup_step": "qt_publish_start"})
        self.window.show()
        self.app.processEvents()
        if progress_callback is not None:
            progress_callback({"startup_step": "qt_publish_done"})
        if not self.window.isVisible() or not self.window.isEnabled():
            raise RuntimeEvidenceError("real_mainwindow_not_interactive")

    def close(self) -> None:
        from PyQt6.QtCore import QCoreApplication, QEvent
        from PyQt6.QtWidgets import QMessageBox

        worker_entries = [
            ("change", getattr(self.window, "_v2_cloud_change_worker", None)),
            ("snapshot", getattr(self.window, "_v2_cloud_snapshot_worker", None)),
            ("permission", self.window.__dict__.get("_v2_permission_snapshot_worker")),
        ]
        for field in ("_v2_cloud_workers",):
            collection = self.window.__dict__.get(field) or ()
            candidates = collection.values() if isinstance(collection, Mapping) else collection
            try:
                worker_entries.extend(
                    (field.removeprefix("_v2_"), worker) for worker in candidates
                )
            except TypeError:
                worker_entries.append((field.removeprefix("_v2_"), collection))
        retained_workers: list[tuple[str, Any]] = []
        retained_ids: set[int] = set()
        for label, worker in worker_entries:
            if worker is None or id(worker) in retained_ids:
                continue
            retained_ids.add(id(worker))
            retained_workers.append((label, worker))
        try:
            self.window._v2_cancel_cloud_change_listener()
        except Exception:
            pass
        # ``CloudSnapshotWorker.cancel`` is cooperative and cannot interrupt an
        # HTTP read already in progress.  Close the task-owned transport before
        # joining workers so teardown does not wait forever on that read.
        self.http.close()
        for label, worker in retained_workers:
            _quiesce_phase3_qt_worker(
                worker,
                timeout_seconds=self.contract.timeout_seconds,
                error_code=f"phase3_{label}_worker_shutdown_timeout",
                app=self.app,
            )
        with patch.object(
            QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
        ):
            close_result = self.window.close()
        self.app.processEvents()
        deadline = time.monotonic() + max(0.001, float(self.contract.timeout_seconds))
        while self.window.__dict__.get("_v2_close_pending_workers") or bool(
            self.window.__dict__.get("_v2_close_retry_scheduled", False)
        ):
            self.app.processEvents()
            if time.monotonic() >= deadline:
                code = (
                    "phase3_pending_worker_shutdown_timeout"
                    if self.window.__dict__.get("_v2_close_pending_workers")
                    else "phase3_window_close_retry_timeout"
                )
                raise RuntimeEvidenceError(code)
            time.sleep(0.01)
        if close_result is False:
            is_visible = getattr(self.window, "isVisible", None)
            if callable(is_visible) and not bool(is_visible()):
                close_result = True
            else:
                with patch.object(
                    QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
                ):
                    close_result = self.window.close()
                self.app.processEvents()
        if (
            close_result is False
            or self.window.__dict__.get("_v2_close_pending_workers")
            or self.window.__dict__.get("_v2_close_retry_scheduled", False)
        ):
            raise RuntimeEvidenceError("phase3_window_close_rejected")
        self.window._v2_cloud_runtime = None
        self.sqlite_probe.detach()
        self.db.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def load_view(
        self,
        view_key: str,
        *,
        keep_change_listener: bool = False,
        reuse_inflight: bool = False,
        wait_timeout_seconds: float | None = None,
    ):
        from costflow.views.grid_columns import ViewMode

        try:
            mode = ViewMode(view_key)
        except ValueError as exc:
            raise DriverContractError(f"authority_view_unknown:{view_key}") from exc
        target_scope = self.window._v2_cloud_scope_for_mode(mode)
        worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
        snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
        snapshot_scope = getattr(snapshot, "scope", None) or getattr(
            getattr(snapshot, "manifest", None), "scope", None
        )
        loading_scope = self.window.__dict__.get("_v2_cloud_loading_scope")
        can_reuse = (
            reuse_inflight
            and getattr(self.window, "_v2_view_mode", None) == mode
            and (
                (worker is not None and loading_scope == target_scope)
                or (snapshot is not None and snapshot_scope == target_scope)
            )
        )
        owned_worker = worker if can_reuse and loading_scope == target_scope else None
        if not can_reuse:
            _quiesce_phase3_qt_worker(
                worker,
                timeout_seconds=self.contract.timeout_seconds,
                error_code=f"authority_prior_worker_timeout:{view_key}",
                app=self.app,
            )
            self.app.processEvents()
            self.window._v2_view_mode = mode
            if not self.window._v2_request_authoritative_view(mode):
                raise RuntimeEvidenceError(
                    f"authority_view_request_rejected:{view_key}"
                )
            owned_worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
        wait_timeout = (
            self.contract.timeout_seconds
            if wait_timeout_seconds is None
            else max(0.1, float(wait_timeout_seconds))
        )
        deadline = time.monotonic() + wait_timeout
        worker_stopped_at: float | None = None
        try:
            while True:
                self.app.processEvents()
                worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
                snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
                snapshot_scope = getattr(snapshot, "scope", None) or getattr(
                    getattr(snapshot, "manifest", None), "scope", None
                )
                if snapshot is not None and snapshot_scope == target_scope:
                    _quiesce_phase3_qt_worker(
                        owned_worker,
                        timeout_seconds=self.contract.timeout_seconds,
                        error_code=f"authority_view_worker_timeout:{view_key}",
                        app=self.app,
                    )
                    if not keep_change_listener:
                        self.window._v2_cancel_cloud_change_listener()
                    return snapshot
                if getattr(self.window, "_v2_cloud_fail_closed_reason", ""):
                    raise RuntimeEvidenceError(
                        _authority_publication_failure_code(self.window, view_key)
                    )
                if worker is None or not worker.isRunning():
                    self.app.processEvents()
                    snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
                    snapshot_scope = getattr(snapshot, "scope", None) or getattr(
                        getattr(snapshot, "manifest", None), "scope", None
                    )
                    if snapshot is not None and snapshot_scope == target_scope:
                        if not keep_change_listener:
                            self.window._v2_cancel_cloud_change_listener()
                        return snapshot
                    if (
                        getattr(self.window, "_v2_cloud_publication_error", "")
                        or getattr(self.window, "_v2_cloud_fail_closed_reason", "")
                    ):
                        raise RuntimeEvidenceError(
                            _authority_publication_failure_code(
                                self.window,
                                view_key,
                            )
                        )
                    worker_stopped_at = worker_stopped_at or time.monotonic()
                    if time.monotonic() - worker_stopped_at >= 0.05:
                        raise RuntimeEvidenceError(
                            f"authority_view_not_published:{view_key}"
                        )
                else:
                    worker_stopped_at = None
                if time.monotonic() >= deadline:
                    code = (
                        f"authority_view_not_published:{view_key}"
                        if worker_stopped_at is not None
                        else f"authority_view_timeout:{view_key}"
                    )
                    raise RuntimeEvidenceError(code)
                time.sleep(0.002)
        except BaseException:
            cleanup_worker = owned_worker
            try:
                _quiesce_phase3_qt_worker(
                    cleanup_worker,
                    timeout_seconds=self.contract.timeout_seconds,
                    error_code=f"authority_view_cleanup_timeout:{view_key}",
                    app=self.app,
                )
            except Exception:
                pass
            if (
                cleanup_worker is not None
                and self.window.__dict__.get("_v2_cloud_snapshot_worker")
                is cleanup_worker
                and not cleanup_worker.isRunning()
            ):
                self.window._v2_cloud_snapshot_worker = None
            raise


class Phase3ProjectionObserver:
    """Observe the real second-client SSE→snapshot→grid→paint publication path."""

    def __init__(self, desktop: LiveDesktop) -> None:
        self.desktop = desktop
        self.window = desktop.window
        self.grid = self.window._v2_dyn_grid
        self._ui_thread_id = threading.get_ident()
        self._active = False
        self._closed = False
        self._originals: dict[str, Any] = {}
        self._paint_filter = None
        self._expected_projection_job_ids: frozenset[str] | None = None
        self.reset()
        self._install()

    def _on_ui_thread(self) -> None:
        if threading.get_ident() != self._ui_thread_id:
            self.thread_violations += 1

    def _capture_projection_replay_event(self, event: Any) -> bool:
        """Coalesce one persisted batch replay before Qt revalidates its view."""

        payload = getattr(event, "payload", None)
        is_projection = (
            isinstance(payload, Mapping)
            and str(payload.get("event_kind") or "").strip()
            == "projection_job_completed"
        )
        if not is_projection:
            return self._expected_projection_job_ids is None
        self.projection_events.append(
            {
                "sequence": int(getattr(event, "sequence", 0) or 0),
                "event_id": str(
                    getattr(event, "event_id", "") or ""
                ).strip(),
                "scope_key": str(
                    getattr(event, "scope_key", "") or ""
                ).strip(),
                "event_type": str(
                    getattr(event, "event_type", "") or ""
                ),
                "revision": str(getattr(event, "revision", "") or ""),
                "content_hash": str(
                    getattr(event, "content_hash", "") or ""
                ).strip().lower(),
                "audit_id": str(
                    getattr(event, "audit_id", "") or ""
                ).strip(),
                "operation_id": str(
                    getattr(event, "operation_id", "") or ""
                ).strip(),
                "diagnostics_id": str(
                    getattr(event, "diagnostics_id", "") or ""
                ).strip(),
                "client_mutation_id": str(
                    getattr(event, "client_mutation_id", "") or ""
                ).strip(),
                "operation": str(
                    getattr(event, "operation", "") or ""
                ).strip(),
                "entity_type": str(
                    getattr(event, "entity_type", "") or ""
                ).strip(),
                "entity_id": str(
                    getattr(event, "entity_id", "") or ""
                ).strip(),
                "field_key": str(
                    getattr(event, "field_key", "") or ""
                ).strip(),
                "revision_scope": str(
                    getattr(event, "revision_scope", "") or ""
                ).strip(),
                "actor_id": str(
                    getattr(event, "actor_id", "") or ""
                ).strip(),
                "actor_display_name": str(
                    getattr(event, "actor_display_name", "") or ""
                ).strip(),
                "is_deleted": bool(getattr(event, "is_deleted", False)),
                "payload": dict(payload),
            }
        )
        expected = self._expected_projection_job_ids
        if expected is None:
            return True
        observed = [
            str((row.get("payload") or {}).get("job_id") or "").strip()
            for row in self.projection_events
        ]
        return len(observed) == len(expected) and set(observed) == set(expected)

    def _trace_publication(self, stage: str, revision: str) -> None:
        clean_revision = str(revision or "").strip()
        if not clean_revision:
            return
        self._publication_ordinal += 1
        self.publication_trace.append(
            {
                "ordinal": self._publication_ordinal,
                "stage": stage,
                "revision": clean_revision,
            }
        )

    def _install(self) -> None:
        from PyQt6.QtCore import QEvent, QObject

        observer = self
        window = self.window
        grid = self.grid
        self._originals = {
            "request": window._v2_request_authoritative_view,
            "loaded": window._v2_on_authoritative_view_loaded,
            "changed": window._v2_on_cloud_scope_changed,
            "failed": window._v2_on_cloud_change_listener_failed,
            "grid_apply": grid.apply_authoritative_rows,
        }

        def request(_window, mode=None):
            if observer._active:
                observer._on_ui_thread()
                observer.request_count += 1
            return observer._originals["request"](mode)

        def loaded(_window, generation, scope, snapshot):
            revision = str(getattr(snapshot, "revision", "") or "").strip()
            observer._loading_revision = revision
            if observer._active:
                observer._on_ui_thread()
                observer._trace_publication("loaded", revision)
            try:
                result = observer._originals["loaded"](
                    generation,
                    scope,
                    snapshot,
                )
                if (
                    observer._active
                    and getattr(window, "_v2_cloud_snapshot", None) is snapshot
                ):
                    observer._on_ui_thread()
                    observer.loaded_count += 1
                    observer.loaded_revisions.append(revision)
                    observer._published_revision = revision
                return result
            finally:
                observer._loading_revision = ""

        def changed(_window, generation, scope, event):
            if observer._active:
                observer._on_ui_thread()
                observer.scope_changed_count += 1
                if not observer._capture_projection_replay_event(event):
                    return None
            return observer._originals["changed"](generation, scope, event)

        def failed(_window, generation, scope, error):
            if observer._active:
                observer._on_ui_thread()
                observer.listener_failure_count += 1
                observer.errors.append(
                    f"{type(error).__name__}:{str(error)[:160]}"
                )
            return observer._originals["failed"](generation, scope, error)

        def apply_rows(_grid, *args, **kwargs):
            result = observer._originals["grid_apply"](*args, **kwargs)
            if observer._active:
                observer._on_ui_thread()
                observer.grid_apply_count += 1
                revision = observer._loading_revision
                if revision:
                    observer.grid_apply_revisions.append(revision)
                    observer._trace_publication("grid_apply", revision)
            return result

        class PaintObserver(QObject):
            def eventFilter(self, watched, event):  # noqa: N802 - Qt API
                if observer._active and event.type() == QEvent.Type.Paint:
                    observer._on_ui_thread()
                    observer.paint_count += 1
                    revision = observer._published_revision
                    if revision:
                        observer.paint_revisions.append(revision)
                        observer._trace_publication("paint", revision)
                return super().eventFilter(watched, event)

        window._v2_request_authoritative_view = MethodType(request, window)
        window._v2_on_authoritative_view_loaded = MethodType(loaded, window)
        window._v2_on_cloud_scope_changed = MethodType(changed, window)
        window._v2_on_cloud_change_listener_failed = MethodType(failed, window)
        grid.apply_authoritative_rows = MethodType(apply_rows, grid)
        self._paint_filter = PaintObserver(grid)
        grid.installEventFilter(self._paint_filter)
        viewport = grid.viewport()
        if viewport is not None:
            viewport.installEventFilter(self._paint_filter)

    def reset(self) -> None:
        self.scope_changed_count = 0
        self.request_count = 0
        self.loaded_count = 0
        self.grid_apply_count = 0
        self.paint_count = 0
        self.listener_failure_count = 0
        self.thread_violations = 0
        self.errors: list[str] = []
        self.loaded_revisions: list[str] = []
        self.grid_apply_revisions: list[str] = []
        self.paint_revisions: list[str] = []
        self.publication_trace: list[dict[str, Any]] = []
        self.projection_events: list[dict[str, Any]] = []
        self._loading_revision = ""
        self._published_revision = ""
        self._publication_ordinal = 0

    def begin(self) -> None:
        self.reset()
        self._active = True

    def expect_projection_jobs(self, job_ids: Sequence[str]) -> None:
        """Limit a persisted SSE replay to the confirmed Ramp job identities."""

        normalized = tuple(str(job_id or "").strip() for job_id in job_ids)
        if (
            not normalized
            or any(not job_id for job_id in normalized)
            or len(set(normalized)) != len(normalized)
        ):
            raise RuntimeEvidenceError("ramp_projection_replay_job_set_invalid")
        self._expected_projection_job_ids = frozenset(normalized)

    def receipt(self) -> dict[str, Any]:
        return {
            "ui_thread_only": self.thread_violations == 0,
            "scope_changed_count": self.scope_changed_count,
            "request_count": self.request_count,
            "loaded_count": self.loaded_count,
            "grid_apply_count": self.grid_apply_count,
            "paint_count": self.paint_count,
            "listener_failure_count": self.listener_failure_count,
            "errors": list(self.errors),
            "loaded_revisions": list(self.loaded_revisions),
            "grid_apply_revisions": list(self.grid_apply_revisions),
            "paint_revisions": list(self.paint_revisions),
            "publication_trace": [
                dict(row) for row in self.publication_trace
            ],
        }

    def close(self) -> None:
        if self._closed:
            return
        self._active = False
        self._closed = True
        viewport = self.grid.viewport()
        if self._paint_filter is not None:
            self.grid.removeEventFilter(self._paint_filter)
            if viewport is not None:
                viewport.removeEventFilter(self._paint_filter)
        self.window._v2_request_authoritative_view = self._originals["request"]
        self.window._v2_on_authoritative_view_loaded = self._originals["loaded"]
        self.window._v2_on_cloud_scope_changed = self._originals["changed"]
        self.window._v2_on_cloud_change_listener_failed = self._originals[
            "failed"
        ]
        self.grid.apply_authoritative_rows = self._originals["grid_apply"]


class DesktopFactory:
    def __init__(self, app) -> None:
        from costflow.app.main_window import MainWindow

        self.app = app
        self.main_window = MainWindow
        self.original_script_dir = MainWindow.script_dir
        self.active_root = Path(tempfile.gettempdir())

        def script_dir(instance) -> str:
            return str(
                getattr(instance, "_authority_driver_profile_root", self.active_root)
            )

        MainWindow.script_dir = script_dir

    def build(
        self,
        *,
        account: AccountSpec,
        contract: DriverContract,
        profile_root: Path,
        cache_path: Path,
        authority_project_id: str | None = None,
        initial_selected_project_ids: tuple[str, ...] = (),
        http_client: Any | None = None,
        business_api_transport: Any | None = None,
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
    ) -> LiveDesktop:
        self.active_root = profile_root
        return LiveDesktop(
            app=self.app,
            account=account,
            contract=contract,
            profile_root=profile_root,
            cache_path=cache_path,
            authority_project_id=authority_project_id,
            initial_selected_project_ids=initial_selected_project_ids,
            http_client=http_client,
            business_api_transport=business_api_transport,
            progress_callback=progress_callback,
        )

    def close(self) -> None:
        self.main_window.script_dir = self.original_script_dir


def _qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("PYTEST_CURRENT_TEST", "authority-ui-driver")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def build_import_receipt(import_type: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    names = tuple(str(row.get("event") or "") for row in events)
    if names != _IMPORT_EVENTS:
        raise RuntimeEvidenceError(f"import_ui_lifecycle_incomplete:{import_type}")
    preview = events[0].get("payload")
    confirmed = events[2].get("payload")
    if not isinstance(preview, dict) or not isinstance(confirmed, dict):
        raise RuntimeEvidenceError(f"import_ui_payload_invalid:{import_type}")
    values = {
        "run_id": preview.get("run_id") or confirmed.get("run_id"),
        "operation_id": confirmed.get("operation_id") or preview.get("operation_id"),
        "revision": confirmed.get("revision") or preview.get("revision"),
    }
    if import_type in _SOURCE_KEYS:
        values.update(
            {
                "source_batch_id": confirmed.get("source_batch_id")
                or preview.get("source_batch_id"),
                "source_key": confirmed.get("source_key") or preview.get("source_key"),
            }
        )
    else:
        values.update(
            {
                "audit_id": confirmed.get("audit_id") or preview.get("audit_id"),
                "entity_type": confirmed.get("entity_type") or preview.get("entity_type"),
            }
        )
    missing = [key for key, value in values.items() if value in (None, "")]
    if missing:
        raise RuntimeEvidenceError(
            f"import_ui_receipt_missing:{import_type}:{','.join(sorted(missing))}"
        )
    return {
        "schema": RECEIPT_SCHEMA,
        "ready": True,
        "import_type": import_type,
        "events": [{"event": row["event"]} for row in events],
        **values,
        "evidence_sha256": _canonical_sha(events),
    }


def _second_client_import_revision(
    desktop: LiveDesktop,
    *,
    import_type: str,
    receipt: Mapping[str, Any],
) -> int:
    """Read the confirmed collection revision through account B's product client."""
    from costflow.services.business_api_client import build_business_api_client_from_cloud

    if import_type in _SOURCE_KEYS:
        source_kind = "source_rows"
        source_key = str(receipt.get("source_key") or "").strip()
    else:
        source_kind = "file_import"
        source_key = str(import_type or "").strip()
    revision = build_business_api_client_from_cloud(
        desktop.db,
        desktop.facade,
        timeout=max(1, int(desktop.contract.timeout_seconds)),
    ).source_revision(source_kind=source_kind, source_key=source_key)
    expected = int(receipt.get("revision") or 0)
    if revision != expected:
        raise RuntimeEvidenceError(f"import_second_client_revision_mismatch:{import_type}")
    return revision


def _ramp_row_identity(row: Mapping[str, Any]) -> tuple[str, str, str]:
    raw_json = row.get("raw_json")
    if isinstance(raw_json, str):
        try:
            raw_json = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise RuntimeEvidenceError("ramp_second_client_raw_json_invalid") from exc
    if not isinstance(raw_json, dict):
        raise RuntimeEvidenceError("ramp_second_client_raw_json_invalid")
    record_key = str(row.get("record_key") or raw_json.get("record_key") or "").strip()
    content_hash = str(raw_json.get("canonical_content_hash") or "").strip().lower()
    form_key = str(
        raw_json.get("source_form_key") or raw_json.get("form_key") or ""
    ).strip()
    if (
        not record_key
        or len(content_hash) != 64
        or any(character not in "0123456789abcdef" for character in content_hash)
        or form_key not in {"other_ramp", "construction_ramp"}
    ):
        raise RuntimeEvidenceError("ramp_second_client_identity_invalid")
    return record_key, content_hash, form_key


def _second_client_ramp_readback(
    desktop: LiveDesktop,
    *,
    expected_revision: int,
) -> dict[str, Any]:
    """Read and hash the active Ramp collection through account B's API client."""

    from costflow.services.business_api_client import build_business_api_client_from_cloud

    client = build_business_api_client_from_cloud(
        desktop.db,
        desktop.facade,
        timeout=max(1, int(desktop.contract.timeout_seconds)),
    )
    before_revision = client.source_revision(
        source_kind="source_rows",
        source_key="ramp",
    )
    if before_revision != int(expected_revision):
        raise RuntimeEvidenceError("ramp_second_client_revision_mismatch")

    cursor = ""
    seen_cursors: set[str] = set()
    identities: dict[str, str] = {}
    form_counts: Counter[str] = Counter()
    projection_revision = ""
    aggregate_hash = ""
    while True:
        envelope = client.read_source_transactions(
            source_keys=("ramp",),
            limit=1000,
            cursor=cursor,
        )
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        if not isinstance(payload, dict):
            raise RuntimeEvidenceError("ramp_second_client_page_invalid")
        current_projection = str(payload.get("projection_revision") or "").strip()
        current_aggregate = str(payload.get("aggregate_hash") or "").strip().lower()
        if (
            current_projection != f"source_transactions:{expected_revision}"
            or len(current_aggregate) != 64
            or any(
                character not in "0123456789abcdef"
                for character in current_aggregate
            )
            or (
                projection_revision
                and (
                    current_projection != projection_revision
                    or current_aggregate != aggregate_hash
                )
            )
        ):
            raise RuntimeEvidenceError("ramp_second_client_snapshot_drift")
        projection_revision = current_projection
        aggregate_hash = current_aggregate
        rows = payload.get("rows")
        if not isinstance(rows, list):
            raise RuntimeEvidenceError("ramp_second_client_page_invalid")
        for raw_row in rows:
            if not isinstance(raw_row, dict):
                raise RuntimeEvidenceError("ramp_second_client_page_invalid")
            record_key, content_hash, form_key = _ramp_row_identity(raw_row)
            if record_key in identities:
                raise RuntimeEvidenceError("ramp_second_client_duplicate_record")
            identities[record_key] = content_hash
            form_counts[form_key] += 1
        has_more = payload.get("has_more") is True
        next_cursor = str(payload.get("next_cursor") or "").strip()
        if not has_more:
            if next_cursor:
                raise RuntimeEvidenceError("ramp_second_client_cursor_invalid")
            break
        if not next_cursor or next_cursor in seen_cursors:
            raise RuntimeEvidenceError("ramp_second_client_cursor_invalid")
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    after_revision = client.source_revision(
        source_kind="source_rows",
        source_key="ramp",
    )
    if after_revision != before_revision:
        raise RuntimeEvidenceError("ramp_second_client_snapshot_drift")
    active_identity = sorted(identities.items())
    return {
        "revision": after_revision,
        "collection_snapshot_hash": _namespaced_sha(
            "ramp.authoritative-snapshot.v1",
            active_identity,
        ),
        "form_active_counts": dict(sorted(form_counts.items())),
        "collection_active_count": len(active_identity),
        "projection_revision": projection_revision,
        "aggregate_hash": aggregate_hash,
        "page_count": len(seen_cursors) + 1,
    }


def _business_client_for_desktop(desktop: LiveDesktop):
    from costflow.services.business_api_client import (
        build_business_api_client_from_cloud,
    )

    return build_business_api_client_from_cloud(
        desktop.db,
        desktop.facade,
        timeout=max(1, int(desktop.contract.timeout_seconds)),
    )


def _ramp_revision_for_desktop(desktop: LiveDesktop) -> int:
    return int(
        _business_client_for_desktop(desktop).source_revision(
            source_kind="source_rows",
            source_key="ramp",
        )
    )


def _phase3_snapshot_facts(snapshot, *, view_key: str) -> dict[str, Any]:
    scope = getattr(snapshot, "scope", None)
    revision = str(getattr(snapshot, "revision", "") or "").strip()
    content_hash = str(getattr(snapshot, "content_hash", "") or "").strip().lower()
    event_sequence = int(getattr(snapshot, "event_sequence", 0) or 0)
    rows = tuple(getattr(snapshot, "rows", ()) or ())
    if (
        str(getattr(scope, "view_key", "") or "").strip() != view_key
        or not revision
        or len(content_hash) != 64
        or any(character not in "0123456789abcdef" for character in content_hash)
        or event_sequence < 0
    ):
        raise RuntimeEvidenceError("ramp_projection_snapshot_invalid")
    return {
        "view_key": view_key,
        "scope_key": str(getattr(scope, "project_id", "") or "").strip(),
        "revision": revision,
        "content_hash": content_hash,
        "event_sequence": event_sequence,
        "row_count": len(rows),
    }


def _phase3_projection_jobs(
    confirm_result: Mapping[str, Any],
) -> tuple[str, list[dict[str, Any]]]:
    reconciliation = confirm_result.get("ramp_reconciliation")
    if not isinstance(reconciliation, Mapping):
        raise RuntimeEvidenceError("ramp_projection_confirm_invalid")
    source_batch_id = str(
        confirm_result.get("source_batch_id")
        or reconciliation.get("source_batch_id")
        or ""
    ).strip()
    if (
        not source_batch_id
        or str(confirm_result.get("source_batch_id") or "").strip()
        != source_batch_id
        or str(reconciliation.get("source_batch_id") or "").strip()
        != source_batch_id
    ):
        raise RuntimeEvidenceError("ramp_projection_batch_invalid")
    raw_jobs = confirm_result.get("queued_jobs")
    if not isinstance(raw_jobs, list) or any(
        not isinstance(row, Mapping) for row in raw_jobs
    ):
        raise RuntimeEvidenceError("ramp_projection_job_set_invalid")
    jobs = [dict(row) for row in raw_jobs]
    job_ids: set[str] = set()
    job_types: set[str] = set()
    for job in jobs:
        job_id = str(job.get("job_id") or "").strip()
        job_type = str(job.get("job_type") or "").strip()
        if (
            not job_id
            or job_id in job_ids
            or job_type not in _PHASE3_RAMP_PROJECTION_JOB_TYPES
            or job_type in job_types
            or str(job.get("status") or "").strip() != "queued"
            or str(job.get("source_key") or "").strip() != "ramp"
            or str(job.get("source_batch_id") or "").strip()
            != source_batch_id
            or {
                str(scope or "").strip()
                for scope in job.get("cache_scopes", ())
                if str(scope or "").strip()
            }
            != {"source", "project", "global"}
            or [
                str(project_id or "").strip()
                for project_id in job.get("project_ids", ())
                if str(project_id or "").strip()
            ]
        ):
            raise RuntimeEvidenceError("ramp_projection_job_set_invalid")
        job_ids.add(job_id)
        job_types.add(job_type)
    if job_types != set(_PHASE3_RAMP_PROJECTION_JOB_TYPES):
        raise RuntimeEvidenceError("ramp_projection_job_set_invalid")
    jobs.sort(
        key=lambda row: _PHASE3_RAMP_PROJECTION_JOB_TYPES.index(
            str(row.get("job_type") or "")
        )
    )
    return source_batch_id, jobs


def _job_items(raw: Any, *, error: str) -> list[dict[str, Any]]:
    if not isinstance(raw, Mapping):
        raise RuntimeEvidenceError(error)
    items = raw.get("items")
    if not isinstance(items, list) or any(
        not isinstance(item, Mapping) for item in items
    ):
        raise RuntimeEvidenceError(error)
    return [dict(item) for item in items]


def _phase3_persisted_replay_cursor(
    *,
    observer_desktop: LiveDesktop,
    scope: Any,
    expected_job_ids: Sequence[str],
) -> int:
    """Locate the consecutive durable event boundary through the real SSE adapter."""

    window = observer_desktop.window
    runtime = window._v2_cloud_runtime_instance()
    adapter = getattr(runtime, "_adapter", None)
    stream = getattr(adapter, "stream_scope_changes", None)
    expected = frozenset(str(job_id or "").strip() for job_id in expected_job_ids)
    if (
        scope is None
        or not expected
        or "" in expected
        or len(expected) != len(tuple(expected_job_ids))
        or not callable(stream)
    ):
        raise RuntimeEvidenceError("ramp_projection_replay_cursor_invalid")
    stop_event = threading.Event()
    events = iter(
        stream(
            scope,
            last_event_id=0,
            stop_event=stop_event,
        )
    )
    sequences: dict[str, int] = {}
    try:
        for event in events:
            payload = getattr(event, "payload", None)
            if (
                not isinstance(payload, Mapping)
                or str(payload.get("event_kind") or "").strip()
                != "projection_job_completed"
            ):
                continue
            job_id = str(payload.get("job_id") or "").strip()
            if job_id not in expected:
                continue
            if job_id in sequences:
                raise RuntimeEvidenceError(
                    "ramp_projection_replay_event_duplicate"
                )
            sequences[job_id] = int(getattr(event, "sequence", 0) or 0)
            if set(sequences) == set(expected):
                break
    finally:
        stop_event.set()
        close = getattr(events, "close", None)
        if callable(close):
            close()
    ordered = sorted(sequences.values())
    if (
        set(sequences) != set(expected)
        or not ordered
        or ordered[0] <= 0
        or ordered != list(range(ordered[0], ordered[0] + len(ordered)))
    ):
        raise RuntimeEvidenceError(
            "ramp_projection_replay_event_boundary_invalid"
        )
    return ordered[0] - 1


def _start_phase3_persisted_sse_replay(
    *,
    observer_desktop: LiveDesktop,
    observer: Phase3ProjectionObserver,
    baseline_snapshot: Any,
    expected_project_id: str,
    expected_job_ids: Sequence[str],
    historical_job_ids: Sequence[str],
) -> int:
    """Replay durable Ramp job events through the existing Qt listener."""

    from costflow.workers.cloud_runtime_worker import CloudChangeListenerWorker

    window = observer_desktop.window
    scope = getattr(baseline_snapshot, "scope", None)
    clean_project_id = str(expected_project_id or "").strip()
    scope_project_ids = tuple(
        str(value or "").strip()
        for value in (getattr(scope, "project_ids", ()) or ())
        if str(value or "").strip()
    )
    if (
        scope is None
        or str(getattr(scope, "view_key", "") or "").strip()
        != "cost_summary"
        or str(getattr(scope, "project_id", "") or "").strip() != "__org__"
        or scope_project_ids != (clean_project_id,)
    ):
        raise RuntimeEvidenceError("ramp_projection_replay_scope_invalid")
    runtime = window._v2_cloud_runtime_instance()
    known_hashes = getattr(runtime, "_known_hashes", None)
    if not isinstance(known_hashes, dict):
        raise RuntimeEvidenceError("ramp_projection_replay_runtime_invalid")
    expected = frozenset(str(value or "").strip() for value in expected_job_ids)
    historical = tuple(
        str(value or "").strip()
        for value in historical_job_ids
        if str(value or "").strip()
    )
    if not expected or not set(historical).issubset(expected):
        raise RuntimeEvidenceError("ramp_projection_replay_job_set_invalid")
    generation = window._v2_cancel_cloud_change_listener()
    if historical:
        replay_after_event_id = _phase3_persisted_replay_cursor(
            observer_desktop=observer_desktop,
            scope=scope,
            expected_job_ids=historical,
        )
    else:
        replay_after_event_id = int(
            getattr(baseline_snapshot, "event_sequence", -1)
        )
        if replay_after_event_id < 0:
            raise RuntimeEvidenceError("ramp_projection_replay_cursor_invalid")
    observer.expect_projection_jobs(expected_job_ids)
    observer.begin()
    known_hashes.clear()
    worker = CloudChangeListenerWorker(
        runtime=runtime,
        scope=scope,
        generation=generation,
        last_event_id=replay_after_event_id,
        parent=window,
    )
    worker.changed.connect(window._v2_on_cloud_scope_changed)
    worker.failed.connect(window._v2_on_cloud_change_listener_failed)
    window._v2_retain_cloud_worker(worker)
    window._v2_cloud_change_worker = worker
    window._v2_cloud_change_scope = scope
    worker.start()
    return replay_after_event_id


def _run_phase3_projection_delivery(
    *,
    host: LiveDesktop,
    observer_desktop: LiveDesktop,
    observer: Phase3ProjectionObserver,
    baseline_snapshot: Any,
    confirm_result: Mapping[str, Any],
    continuation_receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run only the five newly confirmed Ramp jobs and observe real Qt delivery."""

    from business_api.ramp_legacy_migration import (
        RampLegacyMigrationError,
        validate_phase3_ramp_projection_delivery,
    )

    source_batch_id, confirmed_jobs = _phase3_projection_jobs(
        confirm_result
    )
    expected_ids = {str(row["job_id"]) for row in confirmed_jobs}
    client = _business_client_for_desktop(host)
    batch_jobs = _job_items(
        client.list_jobs(
            source_key="ramp",
            source_batch_id=source_batch_id,
            limit=50,
            offset=0,
        ),
        error="ramp_projection_batch_readback_invalid",
    )
    if {
        str(row.get("job_id") or "").strip() for row in batch_jobs
    } != expected_ids:
        raise RuntimeEvidenceError("ramp_projection_queue_binding_mismatch")
    authoritative_jobs = {
        str(row.get("job_id") or "").strip(): row for row in batch_jobs
    }
    queued_jobs: list[dict[str, Any]] = []
    eligible_job_ids: list[str] = []
    skipped_succeeded_job_ids: list[str] = []
    for confirmed_job in confirmed_jobs:
        job_id = str(confirmed_job["job_id"])
        authoritative = authoritative_jobs[job_id]
        status = str(authoritative.get("status") or "").strip()
        if (
            str(authoritative.get("job_type") or "").strip()
            != str(confirmed_job.get("job_type") or "").strip()
            or (
                continuation_receipt is None and status != "queued"
            )
            or (
                continuation_receipt is not None
                and status not in {"queued", "failed", "succeeded"}
            )
            or str(authoritative.get("source_key") or "").strip()
            != "ramp"
            or str(
                authoritative.get("source_batch_id") or ""
            ).strip()
            != source_batch_id
            or {
                str(scope or "").strip()
                for scope in authoritative.get("cache_scopes", ())
                if str(scope or "").strip()
            }
            != {"source", "project", "global"}
            or [
                str(project_id or "").strip()
                for project_id in authoritative.get("project_ids", ())
                if str(project_id or "").strip()
            ]
            or not str(authoritative.get("audit_id") or "").strip()
            or not str(
                authoritative.get("operation_id") or ""
            ).strip()
            or not str(
                authoritative.get("diagnostics_id") or ""
            ).strip()
        ):
            raise RuntimeEvidenceError(
                "ramp_projection_queue_binding_mismatch"
            )
        historical_queued = dict(authoritative)
        historical_queued["status"] = "queued"
        queued_jobs.append(historical_queued)
        if status == "succeeded":
            skipped_succeeded_job_ids.append(job_id)
        else:
            eligible_job_ids.append(job_id)

    if continuation_receipt is not None:
        replay_after_event_id = _start_phase3_persisted_sse_replay(
            observer_desktop=observer_desktop,
            observer=observer,
            baseline_snapshot=baseline_snapshot,
            expected_project_id=observer_desktop.contract.project_id,
            expected_job_ids=tuple(sorted(expected_ids)),
            historical_job_ids=tuple(sorted(skipped_succeeded_job_ids)),
        )
        continuation_receipt = {
            **dict(continuation_receipt),
            "replay_after_event_id": replay_after_event_id,
        }

    if continuation_receipt is None or eligible_job_ids:
        run_once = client.run_jobs_once(
            max_jobs=len(eligible_job_ids or queued_jobs),
            target_job_ids=tuple(eligible_job_ids or expected_ids),
        )
    else:
        continuation_hash = str(
            continuation_receipt.get("continuation_payload_sha256") or ""
        ).strip().lower()
        replay_after_event_id = int(
            continuation_receipt.get("replay_after_event_id") or 0
        )
        if (
            continuation_receipt.get("no_second_upload") is not True
            or len(continuation_hash) != 64
            or any(
                character not in "0123456789abcdef"
                for character in continuation_hash
            )
            or replay_after_event_id < 0
        ):
            raise RuntimeEvidenceError("ramp_projection_recovery_binding_invalid")
        run_once = {
            "execution_mode": "persisted_recovery",
            "attempted": 0,
            "completed": 0,
            "failed": 0,
            "items": [],
            "skipped_succeeded_job_ids": sorted(skipped_succeeded_job_ids),
            "continuation_payload_sha256": continuation_hash,
            "no_second_upload": True,
            "replay_after_event_id": replay_after_event_id,
        }
    if not isinstance(run_once, Mapping):
        raise RuntimeEvidenceError("ramp_projection_run_once_invalid")
    run_items = run_once.get("items")
    if (
        not isinstance(run_items, list)
        or any(not isinstance(row, Mapping) for row in run_items)
        or {
            str(row.get("job_id") or "").strip() for row in run_items
        }
        != (
            set(eligible_job_ids)
            if continuation_receipt is not None
            else expected_ids
        )
    ):
        raise RuntimeEvidenceError(
            "ramp_projection_target_job_set_incomplete"
        )
    readbacks = [client.read_job(job_id) for job_id in sorted(expected_ids)]
    if any(not isinstance(row, Mapping) for row in readbacks):
        raise RuntimeEvidenceError("ramp_projection_job_readback_invalid")
    readbacks = [dict(row) for row in readbacks]
    rollup = next(
        (
            row
            for row in readbacks
            if str(row.get("job_type") or "").strip()
            == "recalculate_project_rollups"
        ),
        None,
    )
    if rollup is None or int(rollup.get("output_revision") or 0) <= 0:
        raise RuntimeEvidenceError("ramp_projection_rollup_revision_missing")
    expected_final_revision = (
        f"cost_summary:{int(rollup['output_revision'])}"
    )
    if continuation_receipt is not None:
        baseline_revision = str(
            getattr(baseline_snapshot, "revision", "") or ""
        ).strip()
        prefix, separator, ordinal = baseline_revision.partition(":")
        if (
            prefix != "cost_summary"
            or separator != ":"
            or not ordinal.isdigit()
        ):
            raise RuntimeEvidenceError(
                "ramp_projection_recovery_baseline_invalid"
            )
        if int(ordinal) > int(rollup["output_revision"]):
            raise RuntimeEvidenceError(
                "ramp_projection_recovery_revision_superseded"
            )

    observed_ids: list[str] = []
    candidate = getattr(
        observer_desktop.window,
        "_v2_cloud_snapshot",
        None,
    )
    deadline = time.monotonic() + max(
        120.0,
        float(observer_desktop.contract.timeout_seconds),
    )
    delivered_snapshot = None
    while time.monotonic() < deadline:
        observer_desktop.app.processEvents()
        events = list(observer.projection_events)
        observed_ids = [
            str((event.get("payload") or {}).get("job_id") or "").strip()
            for event in events
        ]
        if len(observed_ids) != len(set(observed_ids)):
            raise RuntimeEvidenceError("ramp_projection_sse_duplicate")
        if any(job_id not in expected_ids for job_id in observed_ids):
            raise RuntimeEvidenceError("ramp_projection_sse_unexpected_job")
        candidate = getattr(
            observer_desktop.window,
            "_v2_cloud_snapshot",
            None,
        )
        if (
            set(observed_ids) == expected_ids
            and candidate is not None
            and str(getattr(candidate, "revision", "") or "").strip()
            == expected_final_revision
            and observer.loaded_count >= 1
            and observer.grid_apply_count >= 1
            and observer.paint_count >= 1
        ):
            delivered_snapshot = candidate
            break
        time.sleep(0.002)
    if delivered_snapshot is None:
        timeout_observed_ids = [
            str((event.get("payload") or {}).get("job_id") or "").strip()
            for event in observer.projection_events
        ]
        timeout_candidate = getattr(
            observer_desktop.window,
            "_v2_cloud_snapshot",
            None,
        )
        raise RuntimeEvidenceError(
            "ramp_projection_qt_delivery_timeout",
            diagnostic={
                "item": "phase3:other_ramp:projection_delivery",
                "field": "qt_projection_delivery_predicates",
                "expected": {
                    "observed_projection_job_ids": sorted(expected_ids),
                    "candidate_revision": expected_final_revision,
                    "loaded_count_minimum": 1,
                    "grid_apply_count_minimum": 1,
                    "paint_count_minimum": 1,
                },
                "actual": {
                    "observed_projection_job_ids": timeout_observed_ids,
                    "candidate_revision": str(
                        getattr(timeout_candidate, "revision", "") or ""
                    ).strip(),
                    "loaded_count": observer.loaded_count,
                    "grid_apply_count": observer.grid_apply_count,
                    "paint_count": observer.paint_count,
                },
                "provenance": {
                    "producer": "_run_phase3_projection_delivery",
                    "source": "Phase3ProjectionObserver",
                    "database_jobs": sorted(expected_ids),
                },
                "blocked_by": [],
            },
            first_failure_code_location=(
                "scripts/phase9_full_cloud_authority_ui_driver.py:"
                "_run_phase3_projection_delivery"
            ),
        )

    # The fixed pre-import database may contain a stale immutable rollup row
    # for a retired project.  The observer therefore starts with one explicit
    # project while retaining the __org__ event scope.  Only the five jobs
    # bound to this confirm may repair that projection.  Their completion must
    # make a fresh, unfiltered organization snapshot publishable.
    observer_desktop.window._v2_cloud_selected_project_ids = ()
    final_snapshot = observer_desktop.load_view(
        "cost_summary",
        wait_timeout_seconds=max(
            120.0,
            float(observer_desktop.contract.timeout_seconds),
        ),
    )
    if (
        str(getattr(final_snapshot, "revision", "") or "").strip()
        != expected_final_revision
    ):
        raise RuntimeEvidenceError("ramp_projection_full_org_revision_mismatch")

    if continuation_receipt is not None:
        continuation_hash = str(
            continuation_receipt.get("continuation_payload_sha256") or ""
        ).strip().lower()
        if eligible_job_ids:
            run_once = {
                **dict(run_once),
                "execution_mode": "persisted_recovery",
                "skipped_succeeded_job_ids": sorted(
                    skipped_succeeded_job_ids
                ),
                "continuation_payload_sha256": continuation_hash,
                "no_second_upload": True,
                "replay_after_event_id": int(
                    continuation_receipt.get("replay_after_event_id") or 0
                ),
            }
        elif set(skipped_succeeded_job_ids) != expected_ids:
            raise RuntimeEvidenceError("ramp_projection_recovery_skip_mismatch")

    delivery = {
        "derived_target": {
            "view_key": "cost_summary",
            "event_scope": "__org__",
            "observer_scope_key": "__org__",
            "target_basis": "queued_jobs_global_scope",
        },
        "queued_jobs": queued_jobs,
        "baseline": _phase3_snapshot_facts(
            baseline_snapshot,
            view_key="cost_summary",
        ),
        "run_once": dict(run_once),
        "job_readbacks": readbacks,
        "sse": {"events": list(observer.projection_events)},
        "publication": observer.receipt(),
        "final": _phase3_snapshot_facts(
            final_snapshot,
            view_key="cost_summary",
        ),
    }
    if continuation_receipt is not None:
        delivery["execution_mode"] = "persisted_recovery"
    try:
        return validate_phase3_ramp_projection_delivery(
            delivery=delivery,
            source_batch_id=source_batch_id,
        )
    except (RampLegacyMigrationError, TypeError, ValueError) as exc:
        raise RuntimeEvidenceError(
            "ramp_projection_delivery_invalid"
        ) from exc


def _active_ramp_rows_for_desktop(desktop: LiveDesktop) -> list[dict[str, Any]]:
    """Read all active Ramp rows through the normal Business API client."""

    client = _business_client_for_desktop(desktop)
    cursor = ""
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    while True:
        envelope = client.read_source_transactions(
            source_keys=("ramp",),
            limit=1000,
            cursor=cursor,
        )
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        page = payload.get("rows") if isinstance(payload, dict) else None
        if not isinstance(page, list):
            raise RuntimeEvidenceError("ramp_controlled_page_invalid")
        if any(not isinstance(row, dict) for row in page):
            raise RuntimeEvidenceError("ramp_controlled_page_invalid")
        rows.extend(dict(row) for row in page)
        has_more = payload.get("has_more") is True
        next_cursor = str(payload.get("next_cursor") or "").strip()
        if not has_more:
            if next_cursor:
                raise RuntimeEvidenceError("ramp_controlled_cursor_invalid")
            return rows
        if not next_cursor or next_cursor in seen:
            raise RuntimeEvidenceError("ramp_controlled_cursor_invalid")
        seen.add(next_cursor)
        cursor = next_cursor


def _record_import_callbacks(window, events: list[dict[str, Any]]) -> None:
    business_preview = window._v2_on_business_import_preview
    business_confirmed = window._v2_on_business_import_confirmed
    source_preview = window._on_manual_source_import_preview
    source_confirmed = window._on_manual_source_import_confirmed

    def on_business_preview(_self, worker, preview):
        events.append({"event": "preview_ready", "payload": dict(preview)})
        return business_preview(worker, preview)

    def on_business_confirmed(_self, worker, response):
        events.append({"event": "confirmed", "payload": dict(response)})
        return business_confirmed(worker, response)

    def on_source_preview(_self, worker, preview):
        events.append({"event": "preview_ready", "payload": dict(preview)})
        return source_preview(worker, preview)

    def on_source_confirmed(_self, worker, response):
        events.append({"event": "confirmed", "payload": dict(response)})
        return source_confirmed(worker, response)

    window._v2_on_business_import_preview = MethodType(on_business_preview, window)
    window._v2_on_business_import_confirmed = MethodType(on_business_confirmed, window)
    window._on_manual_source_import_preview = MethodType(on_source_preview, window)
    window._on_manual_source_import_confirmed = MethodType(on_source_confirmed, window)


def _phase3_qt_entry_receipt(
    fixture: ImportFixture,
    events: Sequence[Mapping[str, Any]],
    *,
    continuation_receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Derive the exact Qt lifecycle receipt without discarding raw payloads."""

    from business_api.ramp_legacy_migration import _PHASE3_QT_IMPORT_ENTRYPOINT

    if (
        fixture.import_type != "source_ramp"
        or tuple(str(row.get("event") or "") for row in events) != _IMPORT_EVENTS
    ):
        raise RuntimeEvidenceError("ramp_focused_qt_lifecycle_invalid")
    preview = events[0].get("payload")
    confirmed = events[2].get("payload")
    if not isinstance(preview, dict) or not isinstance(confirmed, dict):
        raise RuntimeEvidenceError("ramp_focused_qt_payload_invalid")
    report = preview.get("report")
    reconciliation = (
        report.get("identity_reconciliation") if isinstance(report, dict) else None
    )
    confirm_reconciliation = confirmed.get("ramp_reconciliation")
    authoritative = confirmed.get("authoritative_readback")
    if (
        not isinstance(reconciliation, dict)
        or not isinstance(confirm_reconciliation, dict)
        or not isinstance(authoritative, dict)
    ):
        raise RuntimeEvidenceError("ramp_focused_qt_payload_invalid")
    run_id = str(preview.get("run_id") or "").strip()
    submitted_run_id = str(events[1].get("run_id") or "").strip()
    plan_hash = str(reconciliation.get("reconciliation_plan_hash") or "").strip().lower()
    if (
        not run_id
        or submitted_run_id != run_id
        or len(plan_hash) != 64
        or any(character not in "0123456789abcdef" for character in plan_hash)
    ):
        raise RuntimeEvidenceError("ramp_focused_qt_binding_invalid")
    receipt = {
        "entrypoint": _PHASE3_QT_IMPORT_ENTRYPOINT,
        "form_key": fixture.form_key,
        "run_id": run_id,
        "events": [
            {
                "event": "preview_ready",
                "run_id": run_id,
                "form_key": fixture.form_key,
                "reconciliation_plan_hash": plan_hash,
            },
            {
                "event": "confirm_submitted",
                "run_id": run_id,
                "form_key": fixture.form_key,
                "reconciliation_plan_hash": plan_hash,
            },
            {
                "event": "confirmed",
                "run_id": run_id,
                "form_key": fixture.form_key,
                "revision": int(
                    confirm_reconciliation.get("result_revision")
                    or confirmed.get("revision")
                    or 0
                ),
                "source_batch_id": str(
                    confirm_reconciliation.get("source_batch_id")
                    or confirmed.get("source_batch_id")
                    or ""
                ).strip(),
                "collection_snapshot_hash": str(
                    authoritative.get("collection_snapshot_hash") or ""
                ).strip().lower(),
            },
        ],
    }
    if continuation_receipt is not None:
        continuation_hash = str(
            continuation_receipt.get("continuation_payload_sha256")
            or ""
        ).strip().lower()
        if (
            continuation_receipt.get("no_second_upload") is not True
            or len(continuation_hash) != 64
            or any(
                character not in "0123456789abcdef"
                for character in continuation_hash
            )
        ):
            raise RuntimeEvidenceError(
                "ramp_focused_continuation_receipt_invalid"
            )
        for event in receipt["events"]:
            event["lifecycle_evidence_source"] = (
                "persisted_server_run_recovery"
            )
            event["continuation_payload_sha256"] = continuation_hash
    return receipt


def _focused_validation_binding() -> dict[str, Any]:
    """Return a non-release placeholder used only to validate raw observations."""

    return {
        "release_version": RELEASE_VERSION,
        "commit": "0" * 40,
        "tree": "0" * 40,
        "canonical_snapshot_sha256": "0" * 64,
    }


def _validate_focused_cross_layer_payload(
    *,
    staging_contract: Mapping[str, Any],
    qt_preview: Mapping[str, Any],
    confirm_result: Mapping[str, Any],
    qt_entry_receipt: Mapping[str, Any],
    second_client_readback: Mapping[str, Any],
    projection_delivery: Mapping[str, Any],
    release_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from business_api.ramp_legacy_migration import (
        RampLegacyMigrationError,
        build_phase3_ramp_focused_staging_receipt,
    )

    try:
        return build_phase3_ramp_focused_staging_receipt(
            contract=staging_contract,
            release_binding=(
                _focused_validation_binding()
                if release_binding is None
                else release_binding
            ),
            qt_preview=qt_preview,
            confirm_result=confirm_result,
            qt_entry_receipt=qt_entry_receipt,
            second_client_readback=second_client_readback,
            projection_delivery=projection_delivery,
        )
    except (RampLegacyMigrationError, TypeError, ValueError) as exc:
        detail = str(exc or "").strip()
        code = "ramp_focused_cross_layer_invalid"
        if detail:
            code = f"{code}:{detail}"
        raise RuntimeEvidenceError(code) from exc


def build_ramp_focused_observation(
    *,
    fixture: ImportFixture,
    staging_contract: Mapping[str, Any],
    events: Sequence[Mapping[str, Any]],
    second_client_readback: Mapping[str, Any],
    projection_delivery: Mapping[str, Any],
    authority_counters: Mapping[str, Any],
    continuation_receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Seal raw Phase 3 observations without claiming terminal or release status."""

    preview = events[0].get("payload") if events else None
    confirmed = events[2].get("payload") if len(events) > 2 else None
    if not isinstance(preview, dict) or not isinstance(confirmed, dict):
        raise RuntimeEvidenceError("ramp_focused_qt_payload_invalid")
    qt_entry_receipt = _phase3_qt_entry_receipt(
        fixture,
        events,
        continuation_receipt=continuation_receipt,
    )
    _validate_focused_cross_layer_payload(
        staging_contract=staging_contract,
        qt_preview=preview,
        confirm_result=confirmed,
        qt_entry_receipt=qt_entry_receipt,
        second_client_readback=second_client_readback,
        projection_delivery=projection_delivery,
    )
    payload = {
        "schema": RAMP_FOCUSED_OBSERVATION_SCHEMA,
        "formal_terminal": False,
        "evidence_role": "phase3_ramp_focused_raw_observation",
        "release_binding": None,
        "import_type": "source_ramp",
        "form_key": fixture.form_key,
        "input_file": {
            "path": str(fixture.path),
            "sha256": fixture.sha256,
        },
        "phase3_staging_contract": dict(staging_contract),
        "qt_preview": dict(preview),
        "confirm_result": dict(confirmed),
        "qt_entry_receipt": qt_entry_receipt,
        "second_client_readback": dict(second_client_readback),
        "projection_delivery": dict(projection_delivery),
        "authority_counters": dict(authority_counters),
        "driver": _driver_descriptor(),
    }
    if continuation_receipt is not None:
        payload["continuation_receipt"] = dict(
            continuation_receipt
        )
    payload["observation_sha256"] = _namespaced_sha(
        "ramp.phase3.focused-observation.v1",
        payload,
    )
    return validate_ramp_focused_observation(
        payload,
        staging_contract=staging_contract,
    )


def _validate_focused_authority_counters(raw: Any) -> dict[str, Any]:
    counter_names = (
        "shared_business_reads",
        "shared_business_writes",
        "fallbacks",
        "outbox_rows",
        "shared_compute",
        "sync_engine_calls",
        "local_compute_calls",
    )
    if not isinstance(raw, dict) or set(raw) != {
        *counter_names,
        "sqlite_write_guard",
        "local_compute_probe",
    }:
        raise DriverContractError("ramp_focused_authority_counter_schema_invalid")
    if any(
        not isinstance(raw[key], int)
        or isinstance(raw[key], bool)
        or raw[key] != 0
        for key in counter_names
    ):
        raise DriverContractError("ramp_focused_local_authority_nonzero")
    if raw.get("sqlite_write_guard") is not True:
        raise DriverContractError("ramp_focused_sqlite_write_guard_missing")
    probe = raw.get("local_compute_probe")
    expected = local_compute_probe_contract()
    if not isinstance(probe, dict) or set(probe) != {
        *expected,
        "instrumented_ids",
        "uncovered_ids",
        "covered_categories",
        "call_counts",
        "category_call_counts",
    }:
        raise DriverContractError("ramp_focused_compute_probe_schema_invalid")
    if any(probe.get(key) != value for key, value in expected.items()):
        raise DriverContractError("ramp_focused_compute_probe_contract_drift")
    if (
        probe.get("instrumented_ids") != expected["expected_ids"]
        or probe.get("uncovered_ids") != []
        or probe.get("covered_categories")
        != sorted(expected["required_categories"])
    ):
        raise DriverContractError("ramp_focused_compute_probe_incomplete")
    call_counts = probe.get("call_counts")
    category_counts = probe.get("category_call_counts")
    if (
        not isinstance(call_counts, dict)
        or set(call_counts) != set(expected["expected_ids"])
        or not isinstance(category_counts, dict)
        or set(category_counts) != set(expected["required_categories"])
        or any(
            not isinstance(value, int)
            or isinstance(value, bool)
            or value != 0
            for value in (*call_counts.values(), *category_counts.values())
        )
        or raw["local_compute_calls"] != sum(call_counts.values())
    ):
        raise DriverContractError("ramp_focused_compute_probe_nonzero")
    return dict(raw)


def _validate_raw_driver_descriptor(
    raw: Any,
    *,
    allow_historical_driver: bool,
    error: str,
) -> dict[str, Any]:
    """Validate one raw producer identity without rewriting it as current."""

    driver = dict(raw) if isinstance(raw, Mapping) else {}
    current_driver = _driver_descriptor()
    if (
        set(driver) != set(current_driver)
        or driver.get("module") != DRIVER_MODULE
        or Path(str(driver.get("path") or "")).resolve()
        != Path(__file__).resolve()
        or Path(str(driver.get("cwd") or "")).resolve() != ROOT
        or not isinstance(driver.get("bytes"), int)
        or isinstance(driver.get("bytes"), bool)
        or int(driver["bytes"]) <= 0
        or len(str(driver.get("sha256") or "")) != 64
        or any(
            character not in "0123456789abcdef"
            for character in str(driver.get("sha256") or "").lower()
        )
        or (not allow_historical_driver and driver != current_driver)
    ):
        raise DriverContractError(error)
    return driver


def validate_ramp_focused_observation(
    observation: Mapping[str, Any],
    *,
    staging_contract: Mapping[str, Any],
    allow_historical_driver: bool = False,
) -> dict[str, Any]:
    """Verify a raw focused observation before post-exact-H binding."""

    result = dict(observation)
    actual_hash = str(result.pop("observation_sha256", "") or "").strip().lower()
    if (
        len(actual_hash) != 64
        or any(character not in "0123456789abcdef" for character in actual_hash)
        or actual_hash
        != _namespaced_sha("ramp.phase3.focused-observation.v1", result)
    ):
        raise DriverContractError("ramp_focused_observation_hash_mismatch")
    _validate_raw_driver_descriptor(
        result.get("driver"),
        allow_historical_driver=allow_historical_driver,
        error="ramp_focused_observation_contract_mismatch",
    )
    if (
        result.get("schema") != RAMP_FOCUSED_OBSERVATION_SCHEMA
        or result.get("formal_terminal") is not False
        or result.get("evidence_role")
        != "phase3_ramp_focused_raw_observation"
        or result.get("release_binding") is not None
        or result.get("import_type") != "source_ramp"
        or result.get("phase3_staging_contract") != dict(staging_contract)
    ):
        raise DriverContractError("ramp_focused_observation_contract_mismatch")
    input_file = result.get("input_file")
    if (
        not isinstance(input_file, dict)
        or str(input_file.get("sha256") or "").strip().lower()
        not in {
            "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6",
            "e0c16e200573ae6eaa5e371607c3b90e5184de5ee90c68bb3738ed58c4e095aa",
        }
    ):
        raise DriverContractError("ramp_focused_observation_input_invalid")
    _validate_focused_authority_counters(result.get("authority_counters"))
    continuation_receipt = result.get("continuation_receipt")
    if continuation_receipt is not None:
        qt_events = result.get("qt_entry_receipt", {}).get("events")
        if (
            not isinstance(continuation_receipt, dict)
            or continuation_receipt.get("schema")
            != RAMP_FOCUSED_CONTINUATION_SCHEMA
            or continuation_receipt.get("reason")
            != "client_timeout_after_server_success"
            or continuation_receipt.get("server_status") != "succeeded"
            or continuation_receipt.get("no_second_upload") is not True
            or not isinstance(qt_events, list)
            or any(
                event.get("lifecycle_evidence_source")
                != "persisted_server_run_recovery"
                or event.get("continuation_payload_sha256")
                != continuation_receipt.get(
                    "continuation_payload_sha256"
                )
                for event in qt_events
                if isinstance(event, dict)
            )
        ):
            raise DriverContractError(
                "ramp_focused_continuation_receipt_invalid"
            )
    try:
        _validate_focused_cross_layer_payload(
            staging_contract=staging_contract,
            qt_preview=result["qt_preview"],
            confirm_result=result["confirm_result"],
            qt_entry_receipt=result["qt_entry_receipt"],
            second_client_readback=result["second_client_readback"],
            projection_delivery=result["projection_delivery"],
        )
    except (KeyError, TypeError) as exc:
        raise DriverContractError("ramp_focused_observation_contract_mismatch") from exc
    result["observation_sha256"] = actual_hash
    return result


def _validate_ramp_focused_observation_artifact(
    raw: Mapping[str, Any],
    *,
    observation: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind one immutable raw observation file without trusting caller metadata."""

    descriptor = dict(raw)
    if set(descriptor) != {"path", "bytes", "sha256"}:
        raise DriverContractError("ramp_focused_observation_artifact_invalid")
    path = Path(str(descriptor.get("path") or ""))
    expected_sha = str(descriptor.get("sha256") or "").strip().lower()
    expected_bytes = descriptor.get("bytes")
    if (
        not path.is_file()
        or not isinstance(expected_bytes, int)
        or isinstance(expected_bytes, bool)
        or expected_bytes <= 0
        or path.stat().st_size != expected_bytes
        or len(expected_sha) != 64
        or any(
            character not in "0123456789abcdef"
            for character in expected_sha
        )
        or _sha256(path) != expected_sha
        or _read_json_object(path) != dict(observation)
    ):
        raise DriverContractError("ramp_focused_observation_artifact_invalid")
    return {
        "path": str(path.resolve()),
        "bytes": expected_bytes,
        "sha256": expected_sha,
    }


def bind_ramp_focused_observation(
    *,
    observation: Mapping[str, Any],
    observation_artifact: Mapping[str, Any],
    staging_contract: Mapping[str, Any],
    release_binding: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind immutable raw observations after exact H without rerunning import."""

    artifact = _validate_ramp_focused_observation_artifact(
        observation_artifact,
        observation=observation,
    )
    validated = validate_ramp_focused_observation(
        observation,
        staging_contract=staging_contract,
        allow_historical_driver=True,
    )
    receipt = _validate_focused_cross_layer_payload(
        staging_contract=staging_contract,
        release_binding=release_binding,
        qt_preview=validated["qt_preview"],
        confirm_result=validated["confirm_result"],
        qt_entry_receipt=validated["qt_entry_receipt"],
        second_client_readback=validated["second_client_readback"],
        projection_delivery=validated["projection_delivery"],
    )
    receipt.pop("receipt_sha256", None)
    receipt["staging_provenance"] = {
        "schema": "costflow.ramp_focused_staging.provenance.v1",
        "binding_mode": "dirty_phase3_observation_bound_post_exact_h",
        "raw_observation_artifact": artifact,
        "raw_observation_sha256": validated["observation_sha256"],
        "producer_driver": dict(validated["driver"]),
        "binding_driver": _driver_descriptor(),
        "semantic_validation": (
            "current_cross_layer_validator_without_import_replay"
        ),
    }
    receipt["receipt_sha256"] = _namespaced_sha(
        "ramp.phase3.focused-receipt.v1",
        receipt,
    )
    from business_api.ramp_legacy_migration import (
        validate_phase3_ramp_focused_staging_receipt,
    )

    return validate_phase3_ramp_focused_staging_receipt(
        contract=staging_contract,
        receipt=receipt,
        expected_binding=release_binding,
    )


def _ramp_confirm_facts(raw: Any) -> dict[str, Any]:
    """Extract exact audit-only/apply facts without truthiness shortcuts."""

    if not isinstance(raw, dict):
        raise RuntimeEvidenceError("ramp_replay_confirm_payload_invalid")
    reconciliation = raw.get("ramp_reconciliation")
    if not isinstance(reconciliation, dict):
        raise RuntimeEvidenceError("ramp_replay_confirm_payload_invalid")
    if "business_changed" not in raw or "receipt_status" not in raw:
        raise RuntimeEvidenceError("ramp_replay_confirm_payload_invalid")
    queued_jobs = raw.get("queued_jobs")
    if (
        not isinstance(queued_jobs, list)
        or any(not isinstance(job, dict) for job in queued_jobs)
    ):
        raise RuntimeEvidenceError("ramp_replay_confirm_payload_invalid")
    top_business_changed = raw.get("business_changed")
    reconciliation_business_changed = reconciliation.get("business_changed")
    top_receipt_status = str(raw.get("receipt_status") or "").strip()
    reconciliation_receipt_status = str(
        reconciliation.get("receipt_status") or ""
    ).strip()
    if (
        not isinstance(top_business_changed, bool)
        or reconciliation_business_changed is not top_business_changed
        or not top_receipt_status
        or reconciliation_receipt_status != top_receipt_status
    ):
        raise RuntimeEvidenceError("ramp_replay_confirm_payload_invalid")
    return {
        "business_changed": top_business_changed,
        "receipt_status": top_receipt_status,
        "revision": int(raw.get("revision") or 0),
        "queued_jobs": [dict(job) for job in queued_jobs],
        "queued_job_count": len(queued_jobs),
        "source_batch_id": str(raw.get("source_batch_id") or "").strip(),
        "operation_id": str(raw.get("operation_id") or "").strip(),
        "reconciliation_plan_hash": str(
            reconciliation.get("reconciliation_plan_hash") or ""
        ).strip().lower(),
    }


def _ramp_replay_snapshot_facts(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RuntimeEvidenceError("ramp_replay_snapshot_invalid")
    form_counts = raw.get("form_active_counts")
    if (
        not isinstance(form_counts, dict)
        or any(
            str(key) not in {"other_ramp", "construction_ramp"}
            or not isinstance(value, int)
            or isinstance(value, bool)
            or value < 0
            for key, value in form_counts.items()
        )
    ):
        raise RuntimeEvidenceError("ramp_replay_snapshot_invalid")
    collection_hash = str(
        raw.get("collection_snapshot_hash") or ""
    ).strip().lower()
    if (
        len(collection_hash) != 64
        or any(
            character not in "0123456789abcdef"
            for character in collection_hash
        )
    ):
        raise RuntimeEvidenceError("ramp_replay_snapshot_invalid")
    count = raw.get("collection_active_count")
    revision = raw.get("revision")
    if (
        not isinstance(count, int)
        or isinstance(count, bool)
        or count < 0
        or not isinstance(revision, int)
        or isinstance(revision, bool)
        or revision < 0
        or sum(form_counts.values()) != count
    ):
        raise RuntimeEvidenceError("ramp_replay_snapshot_invalid")
    return {
        "revision": revision,
        "collection_active_count": count,
        "collection_snapshot_hash": collection_hash,
        "form_active_counts": dict(sorted(form_counts.items())),
    }


def _ramp_preview_plan_hash(event: Mapping[str, Any]) -> str:
    payload = event.get("payload")
    report = payload.get("report") if isinstance(payload, dict) else None
    reconciliation = (
        report.get("identity_reconciliation")
        if isinstance(report, dict)
        else None
    )
    plan_hash = str(
        reconciliation.get("reconciliation_plan_hash") or ""
    ).strip().lower() if isinstance(reconciliation, dict) else ""
    if (
        len(plan_hash) != 64
        or any(
            character not in "0123456789abcdef"
            for character in plan_hash
        )
    ):
        raise RuntimeEvidenceError("ramp_replay_preview_binding_invalid")
    return plan_hash


def build_ramp_focused_replay_observation(
    *,
    fixture: ImportFixture,
    events: Sequence[Mapping[str, Any]],
    before_readback: Mapping[str, Any],
    after_readback: Mapping[str, Any],
    authority_counters: Mapping[str, Any],
) -> dict[str, Any]:
    """Prove an exact full-form replay is audit-only and authority-neutral."""

    if tuple(str(row.get("event") or "") for row in events) != _IMPORT_EVENTS:
        raise RuntimeEvidenceError("ramp_replay_qt_lifecycle_invalid")
    preview_plan_hash = _ramp_preview_plan_hash(events[0])
    confirmed = events[2].get("payload")
    confirm_facts = _ramp_confirm_facts(confirmed)
    before = _ramp_replay_snapshot_facts(before_readback)
    after = _ramp_replay_snapshot_facts(after_readback)
    if (
        confirm_facts["receipt_status"] != "audit_only"
        or confirm_facts["business_changed"] is not False
        or confirm_facts["queued_job_count"] != 0
        or not confirm_facts["source_batch_id"]
        or not confirm_facts["operation_id"]
        or confirm_facts["reconciliation_plan_hash"] != preview_plan_hash
        or confirm_facts["revision"] != before["revision"]
        or before != after
    ):
        raise RuntimeEvidenceError("ramp_replay_changed_business_state")
    _validate_focused_authority_counters(authority_counters)
    payload = {
        "schema": RAMP_REPLAY_OBSERVATION_SCHEMA,
        "formal_terminal": False,
        "evidence_role": "phase3_ramp_exact_replay_raw_observation",
        "release_binding": None,
        "import_type": "source_ramp",
        "form_key": fixture.form_key,
        "input_file": {
            "path": str(fixture.path),
            "sha256": fixture.sha256,
        },
        "qt_events": [dict(event) for event in events],
        "confirm_facts": confirm_facts,
        "before_readback": dict(before_readback),
        "after_readback": dict(after_readback),
        "authority_counters": dict(authority_counters),
        "driver": _driver_descriptor(),
    }
    payload["observation_sha256"] = _namespaced_sha(
        "ramp.phase3.exact-replay-observation.v1",
        payload,
    )
    return validate_ramp_focused_replay_observation(payload)


def validate_ramp_focused_replay_observation(
    observation: Mapping[str, Any],
    *,
    allow_historical_driver: bool = False,
) -> dict[str, Any]:
    """Validate a raw exact-replay observation; never upgrade it to terminal."""

    result = dict(observation)
    actual_hash = str(result.pop("observation_sha256", "") or "").strip().lower()
    if (
        len(actual_hash) != 64
        or actual_hash
        != _namespaced_sha(
            "ramp.phase3.exact-replay-observation.v1",
            result,
        )
    ):
        raise DriverContractError("ramp_replay_observation_hash_mismatch")
    _validate_raw_driver_descriptor(
        result.get("driver"),
        allow_historical_driver=allow_historical_driver,
        error="ramp_replay_observation_contract_mismatch",
    )
    if (
        result.get("schema") != RAMP_REPLAY_OBSERVATION_SCHEMA
        or result.get("formal_terminal") is not False
        or result.get("evidence_role")
        != "phase3_ramp_exact_replay_raw_observation"
        or result.get("release_binding") is not None
        or result.get("import_type") != "source_ramp"
    ):
        raise DriverContractError("ramp_replay_observation_contract_mismatch")
    events = result.get("qt_events")
    if not isinstance(events, list):
        raise DriverContractError("ramp_replay_observation_contract_mismatch")
    if tuple(str(row.get("event") or "") for row in events) != _IMPORT_EVENTS:
        raise DriverContractError("ramp_replay_observation_contract_mismatch")
    confirm_facts = _ramp_confirm_facts(events[2].get("payload"))
    preview_plan_hash = _ramp_preview_plan_hash(events[0])
    before = _ramp_replay_snapshot_facts(result.get("before_readback"))
    after = _ramp_replay_snapshot_facts(result.get("after_readback"))
    _validate_focused_authority_counters(result.get("authority_counters"))
    input_file = result.get("input_file")
    expected_input_hash = {
        "other_ramp": (
            "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"
        ),
        "construction_ramp": (
            "e0c16e200573ae6eaa5e371607c3b90e5184de5ee90c68bb3738ed58c4e095aa"
        ),
    }.get(str(result.get("form_key") or ""))
    if (
        not isinstance(input_file, dict)
        or not str(input_file.get("path") or "").strip()
        or str(input_file.get("sha256") or "").strip().lower()
        != expected_input_hash
        or result.get("confirm_facts") != confirm_facts
        or confirm_facts["receipt_status"] != "audit_only"
        or confirm_facts["business_changed"] is not False
        or confirm_facts["queued_job_count"] != 0
        or not confirm_facts["source_batch_id"]
        or not confirm_facts["operation_id"]
        or confirm_facts["reconciliation_plan_hash"] != preview_plan_hash
        or confirm_facts["revision"] != before["revision"]
        or before != after
    ):
        raise DriverContractError("ramp_replay_observation_contract_mismatch")
    result["observation_sha256"] = actual_hash
    return result


def _ramp_preview_reconciliations(
    events: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    reconciliations: list[dict[str, Any]] = []
    for event in events:
        if str(event.get("event") or "") != "preview_ready":
            continue
        payload = event.get("payload")
        report = payload.get("report") if isinstance(payload, dict) else None
        reconciliation = (
            report.get("identity_reconciliation")
            if isinstance(report, dict)
            else None
        )
        if not isinstance(reconciliation, dict):
            raise RuntimeEvidenceError("ramp_controlled_preview_invalid")
        reconciliations.append(dict(reconciliation))
    return reconciliations


def _expect_controlled_counts(
    *,
    reconciliation: Mapping[str, Any],
    expected: Sequence[tuple[str, int]],
) -> None:
    from business_api.ramp_legacy_migration import (
        RampLegacyMigrationError,
        _phase3_preview_reconciliation_counts,
    )

    nested_counts = reconciliation.get("counts")
    if isinstance(nested_counts, Mapping):
        counts = {
            str(name): int(value or 0)
            for name, value in nested_counts.items()
        }
    else:
        try:
            counts = _phase3_preview_reconciliation_counts(reconciliation)
        except (RampLegacyMigrationError, TypeError, ValueError) as exc:
            raise RuntimeEvidenceError("ramp_controlled_preview_invalid") from exc
    for name, value in expected:
        actual = counts.get(name)
        if (
            not isinstance(actual, int)
            or isinstance(actual, bool)
            or actual != value
        ):
            raise RuntimeEvidenceError(
                f"ramp_controlled_count_mismatch:{name}"
            )


def evaluate_ramp_controlled_step(
    spec: RampControlledStepSpec,
    observation: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate one raw Qt/API step solely against the code-owned registry."""

    if (
        str(observation.get("step_id") or "") != spec.step_id
        or str(observation.get("fixture_slot") or "") != spec.fixture_slot
    ):
        raise RuntimeEvidenceError("ramp_controlled_step_identity_mismatch")
    events = observation.get("events")
    warnings = observation.get("warnings")
    setup_errors = observation.get("setup_errors")
    if (
        not isinstance(events, list)
        or not isinstance(warnings, list)
        or not isinstance(setup_errors, list)
    ):
        raise RuntimeEvidenceError("ramp_controlled_step_payload_invalid")
    before = _ramp_replay_snapshot_facts(observation.get("before_readback"))
    after = _ramp_replay_snapshot_facts(observation.get("after_readback"))
    names = tuple(str(event.get("event") or "") for event in events)
    previews = _ramp_preview_reconciliations(events)

    if spec.expected_outcome == "rejected_before_preview":
        error = (
            dict(events[0].get("error") or {})
            if names == ("failed",) and isinstance(events[0], dict)
            else {}
        )
        if (
            observation.get("accepted") is not False
            or names != ("failed",)
            or before != after
            or setup_errors
            or str(error.get("code") or "") != spec.expected_failure_code
            or int(error.get("status") or 0) != 400
            or not any(
                spec.expected_failure_code in str(warning)
                for warning in warnings
            )
        ):
            raise RuntimeEvidenceError(
                "ramp_controlled_expected_rejection_missing"
            )
        return {
            "step_id": spec.step_id,
            "outcome": spec.expected_outcome,
            "source_revision_before": before["revision"],
            "source_revision_after": after["revision"],
            "expectations_satisfied": True,
        }

    if not previews:
        raise RuntimeEvidenceError("ramp_controlled_preview_missing")
    if setup_errors:
        raise RuntimeEvidenceError("ramp_controlled_unexpected_setup_error")
    if spec.expected_outcome == "blocked_preview":
        final_preview = previews[-1]
        _expect_controlled_counts(
            reconciliation=final_preview,
            expected=spec.expected_counts,
        )
        if (
            observation.get("accepted") is not False
            or names[-1:] != ("cancelled",)
            or final_preview.get("confirm_allowed") is not False
            or not list(final_preview.get("ambiguous_matches") or [])
            or before != after
        ):
            raise RuntimeEvidenceError(
                "ramp_controlled_expected_block_missing"
            )
        return {
            "step_id": spec.step_id,
            "outcome": spec.expected_outcome,
            "source_revision_before": before["revision"],
            "source_revision_after": after["revision"],
            "expectations_satisfied": True,
        }

    if spec.expected_outcome != "confirmed":
        raise RuntimeEvidenceError("ramp_controlled_registry_outcome_invalid")
    if (
        observation.get("accepted") is not True
        or names[-1:] != ("confirmed",)
        or "confirm_submitted" not in names
    ):
        raise RuntimeEvidenceError("ramp_controlled_confirm_missing")
    final_preview = previews[-1]
    _expect_controlled_counts(
        reconciliation=final_preview,
        expected=spec.expected_counts,
    )
    confirmed = events[-1].get("payload")
    facts = _ramp_confirm_facts(confirmed)
    confirm_reconciliation = (
        confirmed.get("ramp_reconciliation")
        if isinstance(confirmed, dict)
        else None
    )
    authoritative = (
        confirmed.get("authoritative_readback")
        if isinstance(confirmed, dict)
        else None
    )
    preview_plan_hash = str(
        final_preview.get("reconciliation_plan_hash") or ""
    ).strip().lower()
    if (
        not isinstance(confirm_reconciliation, dict)
        or not isinstance(authoritative, dict)
        or facts["receipt_status"] != "applied"
        or facts["business_changed"] is not True
        or facts["queued_job_count"] < 1
        or not facts["source_batch_id"]
        or not facts["operation_id"]
        or len(preview_plan_hash) != 64
        or facts["reconciliation_plan_hash"] != preview_plan_hash
        or facts["revision"] != before["revision"] + 1
        or after["revision"] != facts["revision"]
        or int(authoritative.get("collection_active_count") or -1)
        != after["collection_active_count"]
        or str(authoritative.get("collection_snapshot_hash") or "").lower()
        != after["collection_snapshot_hash"]
        or dict(authoritative.get("form_active_counts") or {})
        != after["form_active_counts"]
    ):
        raise RuntimeEvidenceError(
            "ramp_controlled_authoritative_readback_mismatch"
        )
    _expect_controlled_counts(
        reconciliation=confirm_reconciliation,
        expected=spec.expected_counts,
    )
    if (
        spec.expected_duplicate_minimum
        and len(list(final_preview.get("duplicate_multiset") or []))
        < spec.expected_duplicate_minimum
    ):
        raise RuntimeEvidenceError(
            "ramp_controlled_duplicate_proof_missing"
        )
    if spec.expected_manual_rebase:
        impacts = list(final_preview.get("manual_overlay_impacts") or [])
        if not any(
            isinstance(impact, dict)
            and impact.get("manual_rebase_required") is True
            and isinstance(impact.get("manual_rebase_plan"), dict)
            for impact in impacts
        ):
            raise RuntimeEvidenceError(
                "ramp_controlled_manual_rebase_proof_missing"
            )
    if spec.resolution_mode == "all_as_new":
        if (
            len(previews) < 2
            or previews[0].get("confirm_allowed") is not False
            or final_preview.get("confirm_allowed") is not True
            or not list(final_preview.get("resolved_ambiguities") or [])
        ):
            raise RuntimeEvidenceError(
                "ramp_controlled_resolution_proof_missing"
            )
    return {
        "step_id": spec.step_id,
        "outcome": spec.expected_outcome,
        "source_revision_before": before["revision"],
        "source_revision_after": after["revision"],
        "collection_active_count": after["collection_active_count"],
        "expectations_satisfied": True,
    }


def _validate_controlled_preparation_receipt(raw: Any) -> dict[str, Any]:
    """Verify the real API mutation receipt used by the manual-rebase case."""

    if not isinstance(raw, dict):
        raise RuntimeEvidenceError(
            "ramp_controlled_preparation_receipt_invalid"
        )
    record_key = str(raw.get("record_key") or "").strip()
    mutations = raw.get("mutations")
    try:
        record_id = int(raw.get("record_id"))
        source_revision = int(raw.get("source_revision"))
        leaf_total = Decimal(str(raw.get("leaf_total") or ""))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RuntimeEvidenceError(
            "ramp_controlled_preparation_receipt_invalid"
        ) from exc
    from business_api.source_identity import record_id_for_key

    if (
        raw.get("preparation") != "business_api_manual_split_rows"
        or not record_key
        or record_id != record_id_for_key(record_key)
        or source_revision < 1
        or not isinstance(mutations, list)
        or len(mutations) != 2
    ):
        raise RuntimeEvidenceError(
            "ramp_controlled_preparation_receipt_invalid"
        )
    row_ids: set[str] = set()
    amounts: list[Decimal] = []
    for mutation in mutations:
        if not isinstance(mutation, dict):
            raise RuntimeEvidenceError(
                "ramp_controlled_preparation_receipt_invalid"
            )
        row_id = str(mutation.get("row_id") or "").strip()
        operation_id = str(mutation.get("operation_id") or "").strip()
        try:
            uuid.UUID(row_id)
            amount = Decimal(str(mutation.get("split_amount") or ""))
            revision = int(mutation.get("revision"))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise RuntimeEvidenceError(
                "ramp_controlled_preparation_receipt_invalid"
            ) from exc
        if not operation_id or revision < 1 or row_id in row_ids:
            raise RuntimeEvidenceError(
                "ramp_controlled_preparation_receipt_invalid"
            )
        row_ids.add(row_id)
        amounts.append(amount)
    if sum(amounts, Decimal("0")) != leaf_total:
        raise RuntimeEvidenceError(
            "ramp_controlled_preparation_receipt_invalid"
        )
    return dict(raw)


def build_ramp_controlled_case_observation(
    *,
    scenario: RampControlledCaseScenario,
    step_observations: Sequence[Mapping[str, Any]],
    preparation_receipts: Sequence[Mapping[str, Any]],
    authority_counters: Mapping[str, Any],
) -> dict[str, Any]:
    """Seal one isolated controlled case as raw, non-terminal evidence."""

    if len(step_observations) != len(scenario.case.steps):
        raise RuntimeEvidenceError("ramp_controlled_step_matrix_incomplete")
    for spec, raw in zip(
        scenario.case.steps,
        step_observations,
        strict=True,
    ):
        fixture = scenario.fixtures[spec.fixture_slot]
        if dict(raw.get("input_file") or {}) != {
            "path": str(fixture.path),
            "sha256": fixture.sha256,
            "form_key": fixture.form_key,
        }:
            raise RuntimeEvidenceError(
                "ramp_controlled_step_input_mismatch"
            )
    expects_preparation = any(
        step.prepare_manual_overlay for step in scenario.case.steps
    )
    if expects_preparation:
        if len(preparation_receipts) != 1:
            raise RuntimeEvidenceError(
                "ramp_controlled_preparation_receipt_missing"
            )
        _validate_controlled_preparation_receipt(
            preparation_receipts[0]
        )
    elif preparation_receipts:
        raise RuntimeEvidenceError(
            "ramp_controlled_preparation_receipt_unexpected"
        )
    first_before = _ramp_replay_snapshot_facts(
        step_observations[0].get("before_readback")
    )
    if (
        first_before["revision"] != 0
        or first_before["collection_active_count"] != 0
        or first_before["form_active_counts"]
    ):
        raise RuntimeEvidenceError(
            "ramp_controlled_validation_scope_not_empty"
        )
    evaluations = [
        evaluate_ramp_controlled_step(spec, raw)
        for spec, raw in zip(
            scenario.case.steps,
            step_observations,
            strict=True,
        )
    ]
    _validate_focused_authority_counters(authority_counters)
    registry = ramp_controlled_case_registry()
    payload = {
        "schema": RAMP_CONTROLLED_CASE_OBSERVATION_SCHEMA,
        "formal_terminal": False,
        "evidence_role": "phase3_ramp_controlled_case_raw_observation",
        "release_binding": None,
        "case_id": scenario.case.case_id,
        "validation_scope": dict(scenario.validation_scope),
        "registry": registry,
        "inputs": {
            slot: {
                "path": str(fixture.path),
                "sha256": fixture.sha256,
                "form_key": fixture.form_key,
            }
            for slot, fixture in sorted(scenario.fixtures.items())
        },
        "steps": [dict(row) for row in step_observations],
        "preparation_receipts": [
            dict(row) for row in preparation_receipts
        ],
        "expectation_evaluation": {
            "case_id": scenario.case.case_id,
            "step_count": len(evaluations),
            "steps": evaluations,
            "satisfied": True,
        },
        "authority_counters": dict(authority_counters),
        "driver": _driver_descriptor(),
    }
    payload["observation_sha256"] = _namespaced_sha(
        "ramp.phase3.controlled-case-observation.v1",
        payload,
    )
    return validate_ramp_controlled_case_observation(
        payload,
        scenario=scenario,
    )


def validate_ramp_controlled_case_observation(
    observation: Mapping[str, Any],
    *,
    scenario: RampControlledCaseScenario,
    allow_historical_driver: bool = False,
) -> dict[str, Any]:
    """Re-evaluate a controlled-case observation against shipping code."""

    result = dict(observation)
    actual_hash = str(result.pop("observation_sha256", "") or "").strip().lower()
    if (
        len(actual_hash) != 64
        or actual_hash
        != _namespaced_sha(
            "ramp.phase3.controlled-case-observation.v1",
            result,
        )
    ):
        raise DriverContractError(
            "ramp_controlled_observation_hash_mismatch"
        )
    _validate_raw_driver_descriptor(
        result.get("driver"),
        allow_historical_driver=allow_historical_driver,
        error="ramp_controlled_observation_contract_mismatch",
    )
    expected_registry = ramp_controlled_case_registry()
    if (
        result.get("schema") != RAMP_CONTROLLED_CASE_OBSERVATION_SCHEMA
        or result.get("formal_terminal") is not False
        or result.get("evidence_role")
        != "phase3_ramp_controlled_case_raw_observation"
        or result.get("release_binding") is not None
        or result.get("case_id") != scenario.case.case_id
        or result.get("validation_scope") != scenario.validation_scope
        or result.get("registry") != expected_registry
        or result.get("inputs")
        != {
            slot: {
                "path": str(fixture.path),
                "sha256": fixture.sha256,
                "form_key": fixture.form_key,
            }
            for slot, fixture in sorted(scenario.fixtures.items())
        }
    ):
        raise DriverContractError(
            "ramp_controlled_observation_contract_mismatch"
        )
    steps = result.get("steps")
    if not isinstance(steps, list) or len(steps) != len(
        scenario.case.steps
    ):
        raise DriverContractError(
            "ramp_controlled_observation_contract_mismatch"
        )
    for spec, raw in zip(scenario.case.steps, steps, strict=True):
        fixture = scenario.fixtures[spec.fixture_slot]
        if dict(raw.get("input_file") or {}) != {
            "path": str(fixture.path),
            "sha256": fixture.sha256,
            "form_key": fixture.form_key,
        }:
            raise DriverContractError(
                "ramp_controlled_observation_contract_mismatch"
            )
    preparations = result.get("preparation_receipts")
    expects_preparation = any(
        step.prepare_manual_overlay for step in scenario.case.steps
    )
    if not isinstance(preparations, list) or (
        expects_preparation and len(preparations) != 1
    ) or (not expects_preparation and preparations):
        raise DriverContractError(
            "ramp_controlled_observation_contract_mismatch"
        )
    if expects_preparation:
        try:
            _validate_controlled_preparation_receipt(preparations[0])
        except RuntimeEvidenceError as exc:
            raise DriverContractError(
                "ramp_controlled_observation_contract_mismatch"
            ) from exc
    evaluations = [
        evaluate_ramp_controlled_step(spec, raw)
        for spec, raw in zip(scenario.case.steps, steps, strict=True)
    ]
    if result.get("expectation_evaluation") != {
        "case_id": scenario.case.case_id,
        "step_count": len(evaluations),
        "steps": evaluations,
        "satisfied": True,
    }:
        raise DriverContractError(
            "ramp_controlled_observation_contract_mismatch"
        )
    _validate_focused_authority_counters(result.get("authority_counters"))
    result["observation_sha256"] = actual_hash
    return result


def _schedule_project_master_choice() -> dict[str, Any]:
    """Select the real Project Info import action inside its modal chooser."""
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QAbstractButton, QApplication

    state: dict[str, Any] = {"attempts": 0, "clicked": False, "error": ""}

    def select_project() -> None:
        state["attempts"] += 1
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            if state["attempts"] < 20:
                QTimer.singleShot(10, select_project)
            else:
                state["error"] = "project_import_choice_dialog_missing"
            return
        if dialog.objectName() != "project_info_import_choice_dialog":
            state["error"] = "project_import_choice_dialog_unexpected"
            dialog.reject()
            return
        button = dialog.findChild(QAbstractButton, "project_info_import_project")
        if button is None:
            state["error"] = "project_import_choice_button_missing"
            dialog.reject()
            return
        state["clicked"] = True
        button.click()

    QTimer.singleShot(0, select_project)
    return state


def invoke_import_ui_entry(window, fixture: ImportFixture) -> None:
    """Invoke one shipping Qt import entry without bypassing its UI controller."""
    import_type = fixture.import_type
    source_key = _SOURCE_KEYS.get(import_type)
    if source_key is not None:
        if import_type == "source_ramp":
            accepted = _invoke_ramp_ui_entry_result(window, fixture)
        else:
            accepted = window._import_source_artifact_manual(source_key)
        if accepted is not True:
            raise RuntimeEvidenceError(f"import_ui_entry_rejected:{import_type}")
        return

    entry = _BUSINESS_UI_ENTRIES.get(import_type)
    if entry is None:
        raise DriverContractError(f"import_identity_unknown:{import_type}")
    method_name, view_kind = entry
    method = getattr(window, method_name, None)
    if not callable(method):
        raise RuntimeEvidenceError(f"import_ui_entry_missing:{import_type}")
    project_choice = None
    if import_type == "project_master":
        from costflow.app.controllers.analysis import AnalysisMixin

        if getattr(method, "__func__", None) is AnalysisMixin._v2_master_import_excel:
            project_choice = _schedule_project_master_choice()
    if view_kind:
        with patch.object(window, "_v2_master_view_kind", return_value=view_kind):
            method()
    else:
        method()
    if project_choice is not None and not project_choice["clicked"]:
        code = str(project_choice["error"] or "project_import_choice_not_selected")
        raise RuntimeEvidenceError(code)


@contextmanager
def _phase3_source_import_timeout_contract(timeout_seconds: float):
    from costflow.services import business_api_source_imports

    original = (
        business_api_source_imports.build_raw_file_import_client_from_cloud
    )

    def build_client(*args, **kwargs):
        kwargs.setdefault("timeout_seconds", float(timeout_seconds))
        return original(*args, **kwargs)

    with patch.object(
        business_api_source_imports,
        "build_raw_file_import_client_from_cloud",
        new=build_client,
    ):
        yield


def _invoke_ramp_ui_entry_result(
    window,
    fixture: ImportFixture,
) -> bool:
    """Return the shipping Ramp Qt entry result for controlled negative cases."""

    if fixture.import_type != "source_ramp":
        raise DriverContractError("ramp_controlled_fixture_identity_invalid")
    with patch.object(
        window,
        "_choose_ramp_form",
        return_value=fixture.form_key,
    ):
        accepted = bool(window._import_source_artifact_manual("ramp"))
    if accepted:
        return True
    worker = getattr(window, "_manual_source_import_worker", None)
    failure = getattr(worker, "failure", None)
    failure_code = str(getattr(failure, "code", "") or "").strip().casefold()
    if failure is not None and re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", failure_code):
        raise RuntimeEvidenceError(
            f"ramp_import_worker_failed:{failure_code}"
        ) from failure
    return False


def _authority_runtime_counters(
    instrumentation: AuthorityInstrumentation,
    desktops: Sequence[LiveDesktop],
) -> dict[str, Any]:
    return {
        "shared_business_reads": sum(
            desktop.sqlite_probe.shared_reads for desktop in desktops
        ),
        "shared_business_writes": sum(
            desktop.sqlite_probe.shared_writes for desktop in desktops
        ),
        "fallbacks": instrumentation.fallbacks,
        "outbox_rows": sum(
            desktop.sqlite_probe.measure_outbox() for desktop in desktops
        ),
        "shared_compute": (
            instrumentation.local_compute_calls
            + instrumentation.sync_engine_calls
        ),
        "sync_engine_calls": instrumentation.sync_engine_calls,
        "local_compute_calls": instrumentation.local_compute_calls,
        "sqlite_write_guard": all(
            desktop.sqlite_write_guard for desktop in desktops
        ),
        "local_compute_probe": instrumentation.local_compute_probe_receipt(),
    }


def _write_import_progress(
    path: Path | None,
    *,
    import_type: str,
    stage: str,
    events: Sequence[Mapping[str, Any]] = (),
    warnings: Sequence[str] = (),
    critical_messages: Sequence[str] = (),
) -> None:
    if path is None:
        return
    diagnostic = {
        "item": f"import:{import_type}",
        "field": "ui_driver_stage",
        "expected": "confirmed",
        "actual": stage,
        "provenance": safe_evidence_value(
            {
                "events": [
                    str(event.get("event") or "")
                    for event in events
                    if isinstance(event, Mapping)
                ],
                "warnings": list(warnings),
                "critical_messages": list(critical_messages),
            }
        ),
        "blocked_by": [],
    }
    progress_error = RuntimeEvidenceError(
        "ui_driver_in_progress",
        diagnostic=diagnostic,
        first_failure_code_location=(
            "scripts/phase9_full_cloud_authority_ui_driver.py:_run_import"
        ),
    )
    error_evidence = complete_red_evidence(
        f"import:{import_type}",
        progress_error,
        field="ui_driver_stage",
        expected="confirmed",
        provenance=diagnostic["provenance"],
        first_failure_code_location=(
            "scripts/phase9_full_cloud_authority_ui_driver.py:_run_import"
        ),
    )
    _atomic_write(
        path,
        {
            "schema": RECEIPT_SCHEMA,
            "ready": False,
            "classification": "EVIDENCE_METHOD_RED",
            "action": "import",
            "identity": import_type,
            "error_code": "ui_driver_in_progress",
            "error_type": "RuntimeEvidenceProgress",
            "error_detail": f"ui_driver_in_progress:{stage}",
            "diagnostic": error_evidence["diagnostic"],
            "first_failure_code_location": (
                "scripts/phase9_full_cloud_authority_ui_driver.py:_run_import"
            ),
            "child_outcome": error_evidence["child_outcome"],
            "diagnostic_completeness": error_evidence["diagnostic_completeness"],
        },
    )


def run_import(
    contract: DriverContract,
    import_type: str,
    work_dir: Path,
    *,
    diagnostic_output_path: Path | None = None,
) -> dict[str, Any]:
    fixture = contract.imports.get(import_type)
    if fixture is None:
        raise DriverContractError(f"import_fixture_missing:{import_type}")
    validate_import_fixture(fixture)
    _write_import_progress(
        diagnostic_output_path,
        import_type=import_type,
        stage="starting",
    )
    with AuthorityInstrumentation() as instrumentation:
        return _run_import(
            contract,
            import_type,
            work_dir,
            instrumentation=instrumentation,
            diagnostic_output_path=diagnostic_output_path,
        )


def run_ramp_focused(
    scenario: RampFocusedScenario,
    work_dir: Path,
    *,
    continuation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Collect one non-terminal Ramp form observation through the real Qt entry."""

    fixture = scenario.driver.imports["source_ramp"]
    validate_import_fixture(fixture)
    with AuthorityInstrumentation() as instrumentation:
        return _run_import(
            scenario.driver,
            "source_ramp",
            work_dir,
            instrumentation=instrumentation,
            focused_staging_contract=scenario.staging_contract,
            focused_import_continuation=continuation,
        )


def run_ramp_focused_replay(
    scenario: RampFocusedScenario,
    work_dir: Path,
) -> dict[str, Any]:
    """Replay one fixed form through Qt and prove no business-state change."""

    fixture = scenario.driver.imports["source_ramp"]
    validate_import_fixture(fixture)
    app = _qt_app()
    factory = DesktopFactory(app)
    host: LiveDesktop | None = None
    second: LiveDesktop | None = None
    instrumentation = AuthorityInstrumentation()
    events: list[dict[str, Any]] = []
    warnings: list[str] = []
    instrumentation.__enter__()
    try:
        host = factory.build(
            account=scenario.driver.accounts[0],
            contract=scenario.driver,
            profile_root=work_dir / "replay-profile",
            cache_path=work_dir / "replay-cache.sqlite",
        )
        second = factory.build(
            account=scenario.driver.accounts[1],
            contract=scenario.driver,
            profile_root=work_dir / "replay-profile-second-client",
            cache_path=work_dir / "replay-cache-second-client.sqlite",
        )
        _quiesce_live_desktop_for_phase3_action(
            host,
            error_code="ramp_replay_host_startup_worker_timeout",
        )
        _quiesce_live_desktop_for_phase3_action(
            second,
            error_code="ramp_replay_second_startup_worker_timeout",
        )
        before_revision = _ramp_revision_for_desktop(second)
        before = _second_client_ramp_readback(
            second,
            expected_revision=before_revision,
        )
        _record_import_callbacks(host.window, events)
        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        def confirm(*_args, **_kwargs):
            if not events or events[-1].get("event") != "preview_ready":
                raise RuntimeEvidenceError("ramp_replay_prompt_out_of_order")
            events.append(
                {
                    "event": "confirm_submitted",
                    "run_id": str(
                        (events[-1].get("payload") or {}).get("run_id") or ""
                    ),
                }
            )
            return QMessageBox.StandardButton.Yes

        with (
            patch.object(
                QFileDialog,
                "getOpenFileName",
                return_value=(str(fixture.path), ""),
            ),
            patch.object(
                QFileDialog,
                "getOpenFileNames",
                return_value=([str(fixture.path)], ""),
            ),
            patch.object(QMessageBox, "question", side_effect=confirm),
            patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda _parent, _title, text, *_args, **_kwargs: (
                    warnings.append(str(text))
                ),
            ),
            patch.object(QMessageBox, "information", return_value=None),
            _phase3_source_import_timeout_contract(
                scenario.driver.timeout_seconds
            ),
        ):
            invoke_import_ui_entry(host.window, fixture)
        if warnings:
            raise RuntimeEvidenceError("ramp_replay_ui_warning")
        after_revision = _ramp_revision_for_desktop(second)
        after = _second_client_ramp_readback(
            second,
            expected_revision=after_revision,
        )
        counters = _authority_runtime_counters(
            instrumentation,
            [host, second],
        )
        return build_ramp_focused_replay_observation(
            fixture=fixture,
            events=events,
            before_readback=before,
            after_readback=after,
            authority_counters=counters,
        )
    finally:
        instrumentation.__exit__(None, None, None)
        if second is not None:
            second.close()
        if host is not None:
            host.close()
        factory.close()


def _controlled_source_callback_capture(
    window,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Install raw source-import callback capture and return originals."""

    originals = {
        "preview": window._on_manual_source_import_preview,
        "confirmed": window._on_manual_source_import_confirmed,
        "cancelled": window._on_manual_source_import_cancelled,
        "failed": window._on_manual_source_import_failed,
    }

    def on_preview(_self, worker, preview):
        events.append({"event": "preview_ready", "payload": dict(preview)})
        return originals["preview"](worker, preview)

    def on_confirmed(_self, worker, response):
        events.append({"event": "confirmed", "payload": dict(response)})
        return originals["confirmed"](worker, response)

    def on_cancelled(_self, worker, response):
        events.append({"event": "cancelled", "payload": dict(response or {})})
        return originals["cancelled"](worker, response)

    def on_failed(_self, worker, error):
        events.append(
            {
                "event": "failed",
                "error": {
                    "code": str(
                        getattr(error, "code", type(error).__name__)
                    ),
                    "type": type(error).__name__,
                    "status": int(getattr(error, "status", 0) or 0),
                },
            }
        )
        return originals["failed"](worker, error)

    window._on_manual_source_import_preview = MethodType(on_preview, window)
    window._on_manual_source_import_confirmed = MethodType(
        on_confirmed,
        window,
    )
    window._on_manual_source_import_cancelled = MethodType(
        on_cancelled,
        window,
    )
    window._on_manual_source_import_failed = MethodType(on_failed, window)
    return originals


def _restore_controlled_source_callbacks(window, originals: Mapping[str, Any]) -> None:
    window._on_manual_source_import_preview = originals["preview"]
    window._on_manual_source_import_confirmed = originals["confirmed"]
    window._on_manual_source_import_cancelled = originals["cancelled"]
    window._on_manual_source_import_failed = originals["failed"]


def _all_as_new_resolutions(
    reconciliation: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Code-owned user choice for the one explicit as-new controlled case."""

    resolutions: list[dict[str, Any]] = []
    for raw in list(reconciliation.get("ambiguous_matches") or []):
        ambiguity = dict(raw) if isinstance(raw, dict) else {}
        ambiguity_id = str(ambiguity.get("ambiguity_id") or "").strip()
        incoming = [
            int(value) for value in ambiguity.get("incoming_indexes") or []
        ]
        existing = [
            str(value).strip()
            for value in ambiguity.get("existing_record_keys") or []
            if str(value).strip()
        ]
        if len(ambiguity_id) != 64 or not incoming or not existing:
            raise RuntimeEvidenceError(
                "ramp_controlled_resolution_payload_invalid"
            )
        resolutions.append(
            {
                "ambiguity_id": ambiguity_id,
                "pairs": [],
                "as_new_incoming_indexes": incoming,
                "retire_existing_record_keys": existing,
            }
        )
    if not resolutions:
        raise RuntimeEvidenceError("ramp_controlled_resolution_missing")
    return resolutions


def _prepare_controlled_manual_overlay(
    desktop: LiveDesktop,
    *,
    case_id: str,
) -> dict[str, Any]:
    """Create two real user-modified leaves via Business API for rebase proof."""

    rows = _active_ramp_rows_for_desktop(desktop)
    if len(rows) != 1:
        raise RuntimeEvidenceError(
            "ramp_controlled_manual_overlay_source_invalid"
        )
    row = rows[0]
    raw_json = row.get("raw_json")
    if isinstance(raw_json, str):
        try:
            raw_json = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise RuntimeEvidenceError(
                "ramp_controlled_manual_overlay_source_invalid"
            ) from exc
    raw_json = raw_json if isinstance(raw_json, dict) else {}
    record_key = str(
        row.get("record_key") or raw_json.get("record_key") or ""
    ).strip()
    try:
        amount = Decimal(str(row.get("amount") or raw_json.get("amount") or ""))
    except InvalidOperation as exc:
        raise RuntimeEvidenceError(
            "ramp_controlled_manual_overlay_source_invalid"
        ) from exc
    if not record_key or amount == 0:
        raise RuntimeEvidenceError(
            "ramp_controlled_manual_overlay_source_invalid"
        )
    from business_api.source_identity import record_id_for_key

    record_id = record_id_for_key(record_key)
    first = (amount / Decimal("2")).quantize(Decimal("0.01"))
    leaf_amounts = (first, amount - first)
    client = _business_client_for_desktop(desktop)
    source_before = _ramp_revision_for_desktop(desktop)
    receipts: list[dict[str, Any]] = []
    for index, leaf_amount in enumerate(leaf_amounts, start=1):
        row_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"costflow:{case_id}:{record_key}:manual-leaf:{index}",
            )
        )
        client_mutation_id = (
            f"ramp-controlled-{case_id}-manual-leaf-{index}"
        )
        response = client.commit_mutation(
            {
                "operation": "insert",
                "entity_type": "split_row",
                "entity_id": row_id,
                "expected_revision": 0,
                "payload": {
                    "row_id": row_id,
                    "record_id": record_id,
                    "level": 3,
                    "sort_order": index,
                    "split_amount": str(leaf_amount),
                    "is_user_modified": True,
                },
                "idempotency_key": client_mutation_id,
                "client_mutation_id": client_mutation_id,
            }
        )
        if not isinstance(response, dict):
            raise RuntimeEvidenceError(
                "ramp_controlled_manual_overlay_mutation_invalid"
            )
        receipts.append(
            {
                "row_id": row_id,
                "split_amount": str(leaf_amount),
                "revision": int(response.get("revision") or 0),
                "operation_id": str(response.get("operation_id") or ""),
            }
        )
    source_after = _ramp_revision_for_desktop(desktop)
    if source_after != source_before:
        raise RuntimeEvidenceError(
            "ramp_controlled_manual_overlay_changed_source_revision"
        )
    return {
        "preparation": "business_api_manual_split_rows",
        "record_key": record_key,
        "record_id": record_id,
        "source_revision": source_after,
        "leaf_total": str(sum(leaf_amounts, Decimal("0"))),
        "mutations": receipts,
    }


def _run_controlled_ramp_step(
    *,
    host: LiveDesktop,
    second: LiveDesktop,
    fixture: ImportFixture,
    spec: RampControlledStepSpec,
) -> dict[str, Any]:
    """Execute one controlled step through the shipping Ramp Qt entry."""

    before_revision = _ramp_revision_for_desktop(second)
    before = _second_client_ramp_readback(
        second,
        expected_revision=before_revision,
    )
    events: list[dict[str, Any]] = []
    warnings: list[str] = []
    information: list[str] = []
    critical_messages: list[str] = []
    setup_errors: list[dict[str, Any]] = []
    originals = _controlled_source_callback_capture(host.window, events)
    original_adapter_builder = host.window._build_flow_source_import_adapter
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

    class CapturingImportAdapter:
        def __init__(self, adapter) -> None:
            self._adapter = adapter

        def __getattr__(self, name: str):
            return getattr(self._adapter, name)

        def begin_import(self, **kwargs):
            try:
                return self._adapter.begin_import(**kwargs)
            except Exception as exc:
                setup_errors.append(
                    {
                        "code": str(
                            getattr(exc, "code", type(exc).__name__)
                        ),
                        "type": type(exc).__name__,
                        "status": int(getattr(exc, "status", 0) or 0),
                        "message": _safe_error_detail(exc),
                    }
                )
                raise

    def build_capturing_adapter():
        mode, adapter, error = original_adapter_builder()
        return (
            mode,
            CapturingImportAdapter(adapter) if adapter is not None else None,
            error,
        )

    def confirm(*_args, **_kwargs):
        previews = [
            event
            for event in events
            if event.get("event") == "preview_ready"
        ]
        if not previews:
            raise RuntimeEvidenceError(
                "ramp_controlled_prompt_out_of_order"
            )
        events.append(
            {
                "event": "confirm_submitted",
                "run_id": str(
                    (previews[-1].get("payload") or {}).get("run_id") or ""
                ),
            }
        )
        return QMessageBox.StandardButton.Yes

    def resolution_choice(reconciliation, *, preview_text):
        del preview_text
        if spec.resolution_mode != "all_as_new":
            return None
        events.append(
            {
                "event": "confirm_submitted",
                "run_id": str(
                    (
                        next(
                            event
                            for event in reversed(events)
                            if event.get("event") == "preview_ready"
                        ).get("payload")
                        or {}
                    ).get("run_id")
                    or ""
                ),
                "resolution_mode": spec.resolution_mode,
            }
        )
        return _all_as_new_resolutions(reconciliation)

    try:
        with (
            patch.object(
                QFileDialog,
                "getOpenFileName",
                return_value=(str(fixture.path), ""),
            ),
            patch.object(
                QFileDialog,
                "getOpenFileNames",
                return_value=([str(fixture.path)], ""),
            ),
            patch.object(QMessageBox, "question", side_effect=confirm),
            patch.object(
                QMessageBox,
                "warning",
                side_effect=lambda _parent, _title, text, *_args, **_kwargs: (
                    warnings.append(str(text))
                ),
            ),
            patch.object(
                QMessageBox,
                "information",
                side_effect=lambda _parent, _title, text, *_args, **_kwargs: (
                    information.append(str(text))
                ),
            ),
            patch.object(
                QMessageBox,
                "critical",
                side_effect=lambda _parent, _title, text, *_args, **_kwargs: (
                    critical_messages.append(str(text))
                ),
            ),
            patch.object(
                host.window,
                "_choose_ramp_ambiguity_resolutions",
                side_effect=resolution_choice,
            ),
            patch.object(
                host.window,
                "_build_flow_source_import_adapter",
                side_effect=build_capturing_adapter,
            ),
        ):
            accepted = _invoke_ramp_ui_entry_result(host.window, fixture)
    finally:
        _restore_controlled_source_callbacks(host.window, originals)
    after_revision = _ramp_revision_for_desktop(second)
    after = _second_client_ramp_readback(
        second,
        expected_revision=after_revision,
    )
    return {
        "step_id": spec.step_id,
        "fixture_slot": spec.fixture_slot,
        "input_file": {
            "path": str(fixture.path),
            "sha256": fixture.sha256,
            "form_key": fixture.form_key,
        },
        "accepted": accepted,
        "events": events,
        "warnings": warnings,
        "information": information,
        "critical_messages": critical_messages,
        "setup_errors": setup_errors,
        "before_readback": before,
        "after_readback": after,
    }


def run_ramp_controlled_case(
    scenario: RampControlledCaseScenario,
    work_dir: Path,
) -> dict[str, Any]:
    """Execute one registry case only against an empty disposable Ramp scope."""

    app = _qt_app()
    factory = DesktopFactory(app)
    host: LiveDesktop | None = None
    second: LiveDesktop | None = None
    step_observations: list[dict[str, Any]] = []
    preparation_receipts: list[dict[str, Any]] = []
    try:
        host = factory.build(
            account=scenario.driver.accounts[0],
            contract=scenario.driver,
            profile_root=work_dir / "controlled-profile",
            cache_path=work_dir / "controlled-cache.sqlite",
        )
        second = factory.build(
            account=scenario.driver.accounts[1],
            contract=scenario.driver,
            profile_root=work_dir / "controlled-profile-second-client",
            cache_path=work_dir / "controlled-cache-second-client.sqlite",
        )
        _quiesce_live_desktop_for_phase3_action(
            host,
            error_code="ramp_controlled_host_startup_worker_timeout",
        )
        _quiesce_live_desktop_for_phase3_action(
            second,
            error_code="ramp_controlled_second_startup_worker_timeout",
        )
        initial_revision = _ramp_revision_for_desktop(second)
        initial = _second_client_ramp_readback(
            second,
            expected_revision=initial_revision,
        )
        initial_facts = _ramp_replay_snapshot_facts(initial)
        if (
            initial_facts["revision"] != 0
            or initial_facts["collection_active_count"] != 0
            or initial_facts["form_active_counts"]
        ):
            raise RuntimeEvidenceError(
                "ramp_controlled_validation_scope_not_empty"
            )
        with AuthorityInstrumentation() as instrumentation:
            for spec in scenario.case.steps:
                if spec.prepare_manual_overlay:
                    preparation_receipts.append(
                        _prepare_controlled_manual_overlay(
                            host,
                            case_id=scenario.case.case_id,
                        )
                    )
                step_observations.append(
                    _run_controlled_ramp_step(
                        host=host,
                        second=second,
                        fixture=scenario.fixtures[spec.fixture_slot],
                        spec=spec,
                    )
                )
            counters = _authority_runtime_counters(
                instrumentation,
                [host, second],
            )
        return build_ramp_controlled_case_observation(
            scenario=scenario,
            step_observations=step_observations,
            preparation_receipts=preparation_receipts,
            authority_counters=counters,
        )
    finally:
        if second is not None:
            second.close()
            second = None
        if host is not None:
            host.close()
            host = None
        factory.close()
        _release_ui_runtime_resources()
        _quiesce_phase3_diagnostic_threads(
            timeout_seconds=scenario.driver.timeout_seconds
        )


def _run_import(
    contract: DriverContract,
    import_type: str,
    work_dir: Path,
    *,
    instrumentation: AuthorityInstrumentation,
    focused_staging_contract: Mapping[str, Any] | None = None,
    focused_import_continuation: Mapping[str, Any] | None = None,
    diagnostic_output_path: Path | None = None,
) -> dict[str, Any]:
    fixture = contract.imports.get(import_type)
    if fixture is None:
        raise DriverContractError(f"import_fixture_missing:{import_type}")
    app = _qt_app()
    factory = DesktopFactory(app)
    desktop: LiveDesktop | None = None
    second_desktop: LiveDesktop | None = None
    projection_observer: Phase3ProjectionObserver | None = None
    projection_baseline = None
    warnings: list[str] = []
    information_messages: list[str] = []
    critical_messages: list[str] = []
    events: list[dict[str, Any]] = []
    entry_accepted = True
    try:
        if focused_staging_contract is not None:
            from PyQt6.QtWidgets import QMessageBox

            second_profile = work_dir / "import-profile-second-client"
            second_profile.mkdir(parents=True, exist_ok=True)
            with patch.object(
                QMessageBox,
                "critical",
                side_effect=(
                    lambda _parent, _title, text, *_args, **_kwargs: (
                        critical_messages.append(str(text))
                    )
                ),
            ):
                second_desktop = factory.build(
                    account=contract.accounts[1],
                    contract=contract,
                    profile_root=second_profile,
                    cache_path=work_dir / "import-cache-second-client.sqlite",
                    authority_project_id="__org__",
                    initial_selected_project_ids=(contract.project_id,),
                )
                second_desktop.window._v2_cloud_selected_project_ids = (
                    contract.project_id,
                )
                projection_observer = Phase3ProjectionObserver(second_desktop)
                try:
                    projection_baseline = second_desktop.load_view(
                        "cost_summary",
                        keep_change_listener=focused_import_continuation is None,
                        reuse_inflight=True,
                        wait_timeout_seconds=max(
                            120.0,
                            float(contract.timeout_seconds),
                        ),
                    )
                except RuntimeEvidenceError as exc:
                    if critical_messages:
                        raise RuntimeEvidenceError(
                            "ramp_focused_observer_critical:"
                            f"{critical_messages[-1]}"
                        ) from exc
                    raise
        profile = work_dir / "import-profile"
        profile.mkdir(parents=True, exist_ok=True)
        _write_import_progress(
            diagnostic_output_path,
            import_type=import_type,
            stage="desktop_build_starting",
            events=events,
        )
        desktop = factory.build(
            account=contract.accounts[0],
            contract=contract,
            profile_root=profile,
            cache_path=work_dir / "import-cache.sqlite",
        )
        _write_import_progress(
            diagnostic_output_path,
            import_type=import_type,
            stage="desktop_built",
            events=events,
        )
        window = desktop.window
        _wait_live_desktop_import_ready(desktop)
        _write_import_progress(
            diagnostic_output_path,
            import_type=import_type,
            stage="desktop_ready",
            events=events,
        )
        if focused_staging_contract is not None:
            _quiesce_live_desktop_for_phase3_action(
                desktop,
                error_code="ramp_focused_host_startup_worker_timeout",
            )
            if focused_import_continuation is None:
                projection_observer.begin()
        continuation_receipt = None
        if focused_import_continuation is not None:
            if focused_staging_contract is None:
                raise RuntimeEvidenceError(
                    "ramp_focused_continuation_scope_invalid"
                )
            recovered_events = focused_import_continuation.get("events")
            continuation_receipt = focused_import_continuation.get(
                "receipt"
            )
            if (
                not isinstance(recovered_events, list)
                or not isinstance(continuation_receipt, Mapping)
            ):
                raise RuntimeEvidenceError(
                    "ramp_focused_continuation_invalid"
                )
            events.extend(dict(event) for event in recovered_events)
        else:
            source_state_evidence = import_type in {
                "source_payment_lark",
                "source_speed_lark",
            }
            if not source_state_evidence:
                _record_import_callbacks(window, events)
            from PyQt6.QtWidgets import QFileDialog, QMessageBox

            def confirm(*_args, **_kwargs):
                if source_state_evidence:
                    return QMessageBox.StandardButton.Yes
                if (
                    not events
                    or events[-1].get("event") != "preview_ready"
                ):
                    raise RuntimeEvidenceError(
                        f"import_preview_prompt_out_of_order:{import_type}"
                    )
                events.append(
                    {
                        "event": "confirm_submitted",
                        "run_id": str(
                            (events[-1].get("payload") or {}).get(
                                "run_id"
                            )
                            or ""
                        ),
                    }
                )
                return QMessageBox.StandardButton.Yes

            _write_import_progress(
                diagnostic_output_path,
                import_type=import_type,
                stage="ui_entry_invoking",
                events=events,
            )
            with (
                patch.object(
                    QFileDialog,
                    "getOpenFileName",
                    return_value=(str(fixture.path), ""),
                ),
                patch.object(
                    QFileDialog,
                    "getOpenFileNames",
                    return_value=([str(fixture.path)], ""),
                ),
                patch.object(
                    QMessageBox,
                    "question",
                    side_effect=confirm,
                ),
                patch.object(
                    QMessageBox,
                    "warning",
                    side_effect=(
                        lambda _parent, _title, text, *_args, **_kwargs: (
                            warnings.append(str(text))
                        )
                    ),
                ),
                patch.object(
                    QMessageBox,
                    "information",
                    side_effect=(
                        lambda _parent, _title, text, *_args, **_kwargs: (
                            information_messages.append(str(text))
                        )
                    ),
                ),
                patch.object(
                    QMessageBox,
                    "critical",
                    side_effect=(
                        lambda _parent, _title, text, *_args, **_kwargs: (
                            critical_messages.append(str(text))
                        )
                    ),
                ),
                _phase3_source_import_timeout_contract(
                    contract.timeout_seconds
                ),
            ):
                if focused_staging_contract is not None:
                    entry_accepted = _invoke_ramp_ui_entry_result(
                        window,
                        fixture,
                    )
                else:
                    invoke_import_ui_entry(window, fixture)
                    entry_accepted = True
            if source_state_evidence:
                preview = getattr(
                    window,
                    "_manual_source_import_preview_response",
                    {},
                )
                confirmed = getattr(
                    window,
                    "_manual_source_import_confirmed_response",
                    {},
                )
                if not isinstance(preview, dict) or not preview:
                    raise RuntimeEvidenceError(
                        f"import_preview_state_missing:{import_type}"
                    )
                if not isinstance(confirmed, dict) or not confirmed:
                    raise RuntimeEvidenceError(
                        f"import_confirmed_state_missing:{import_type}"
                    )
                events.extend(
                    [
                        {
                            "event": "preview_ready",
                            "payload": dict(preview),
                        },
                        {
                            "event": "confirm_submitted",
                            "run_id": str(preview.get("run_id") or ""),
                        },
                        {
                            "event": "confirmed",
                            "payload": dict(confirmed),
                        },
                    ]
                )
            _write_import_progress(
                diagnostic_output_path,
                import_type=import_type,
                stage="ui_entry_returned",
                events=events,
                warnings=warnings,
                critical_messages=critical_messages,
            )
        if not entry_accepted:
            detail = (
                critical_messages[-1]
                if critical_messages
                else warnings[-1]
                if warnings
                else information_messages[-1]
                if information_messages
                else "no_ui_diagnostic"
            )
            raise RuntimeEvidenceError(
                f"import_ui_entry_rejected:{import_type}:{detail}"
            )
        if critical_messages:
            raise RuntimeEvidenceError(
                f"import_ui_critical:{import_type}",
                diagnostic={
                    "item": f"import:{import_type}",
                    "field": "QMessageBox.critical",
                    "expected": [],
                    "actual": list(critical_messages),
                    "provenance": "QMessageBox.critical",
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_full_cloud_authority_ui_driver.py:6743"
                ),
            )
        if warnings:
            raise RuntimeEvidenceError(
                f"import_ui_warning:{import_type}",
                diagnostic={
                    "item": f"import:{import_type}",
                    "field": "QMessageBox.warning",
                    "expected": [],
                    "actual": list(warnings),
                    "provenance": "QMessageBox.warning",
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_full_cloud_authority_ui_driver.py:6745"
                ),
            )
        receipt = build_import_receipt(import_type, events)
        if focused_staging_contract is not None:
            if (
                second_desktop is None
                or projection_observer is None
                or projection_baseline is None
            ):
                raise RuntimeEvidenceError(
                    "ramp_projection_observer_not_initialized"
                )
            confirmed = events[2].get("payload")
            if not isinstance(confirmed, Mapping):
                raise RuntimeEvidenceError("ramp_focused_qt_payload_invalid")
            projection_delivery = _run_phase3_projection_delivery(
                host=desktop,
                observer_desktop=second_desktop,
                observer=projection_observer,
                baseline_snapshot=projection_baseline,
                confirm_result=confirmed,
                continuation_receipt=continuation_receipt,
            )
            if continuation_receipt is not None:
                continuation_receipt = {
                    **dict(continuation_receipt),
                    "replay_after_event_id": int(
                        (projection_delivery.get("run_once") or {}).get(
                            "replay_after_event_id"
                        )
                        or 0
                    ),
                }
            second_client_readback = _second_client_ramp_readback(
                second_desktop,
                expected_revision=int(receipt["revision"]),
            )
            authority_counters = _authority_runtime_counters(
                instrumentation,
                [desktop, second_desktop],
            )
            return build_ramp_focused_observation(
                fixture=fixture,
                staging_contract=focused_staging_contract,
                events=events,
                second_client_readback=second_client_readback,
                projection_delivery=projection_delivery,
                authority_counters=authority_counters,
                continuation_receipt=continuation_receipt,
            )
        second_profile = work_dir / "import-profile-second-client"
        second_profile.mkdir(parents=True, exist_ok=True)
        _quiesce_live_desktop_for_phase3_action(
            desktop,
            error_code="import_confirmed_worker_timeout",
        )
        second_desktop = factory.build(
            account=contract.accounts[1],
            contract=contract,
            profile_root=second_profile,
            cache_path=work_dir / "import-cache-second-client.sqlite",
        )
        authority_counters = _authority_runtime_counters(
            instrumentation,
            [desktop, second_desktop],
        )
        receipt["second_client_revision"] = _second_client_import_revision(
            second_desktop,
            import_type=import_type,
            receipt=receipt,
        )
        receipt["authority_counters"] = authority_counters
        return receipt
    finally:
        if projection_observer is not None:
            projection_observer.close()
        if second_desktop is not None:
            second_desktop.close()
        if desktop is not None:
            desktop.close()
        factory.close()
        _release_ui_runtime_resources()
        _quiesce_phase3_diagnostic_threads(
            timeout_seconds=contract.timeout_seconds
        )


class DropFirstEventAdapter:
    """Fault injector that drops one real SSE event and forwards everything else."""

    def __init__(self, adapter) -> None:
        self._adapter = adapter
        self.dropped = None

    def __getattr__(self, name: str):
        return getattr(self._adapter, name)

    def stream_scope_changes(self, scope, *, last_event_id: int, stop_event=None):
        effective_last_event_id = int(last_event_id)
        if self.dropped is not None:
            effective_last_event_id = max(
                effective_last_event_id,
                int(getattr(self.dropped, "sequence", effective_last_event_id)),
            )
        events = self._adapter.stream_scope_changes(
            scope,
            last_event_id=effective_last_event_id,
            stop_event=stop_event,
        )
        for event in events:
            if self.dropped is None:
                self.dropped = event
                continue
            yield event


class OfflineAdapter:
    def __getattr__(self, _name: str):
        raise RuntimeEvidenceError("offline_adapter_access")

    def ensure_session_ready(self):
        from costflow.services.cloud_runtime import CloudRuntimeError

        raise CloudRuntimeError("authority terminal injected offline boundary")


def _expanded_mutation(raw: Mapping[str, Any], run_id: str):
    from costflow.services.cloud_runtime import MutationCommand

    def expand(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace("{run_id}", run_id)
        if isinstance(value, dict):
            return {str(key): expand(item) for key, item in value.items()}
        if isinstance(value, list):
            return [expand(item) for item in value]
        return value

    row = expand(dict(raw))
    return MutationCommand(
        operation=str(row["operation"]),
        entity_type=str(row["entity_type"]),
        entity_id=str(row["entity_id"]),
        field_key=str(row.get("field_key") or ""),
        expected_revision=str(row["expected_revision"]),
        payload=dict(row["payload"]),
        idempotency_key=str(row["idempotency_key"]),
        client_mutation_id=str(row["client_mutation_id"]),
    )


def _next_change(runtime, scope, last_event_id: int, timeout: float):
    stop = threading.Event()

    def consume():
        iterator = runtime.subscribe_scope_changes(
            scope,
            last_event_id=last_event_id,
            stop_event=stop,
        )
        return next(iterator)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="authority-sse") as executor:
        future = executor.submit(consume)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            stop.set()
            raise RuntimeEvidenceError("authority_sse_timeout") from exc
        finally:
            stop.set()


def _wait_snapshot_failure(desktop: LiveDesktop) -> None:
    deadline = time.monotonic() + desktop.contract.timeout_seconds
    while True:
        desktop.app.processEvents()
        worker = getattr(desktop.window, "_v2_cloud_snapshot_worker", None)
        if worker is not None and not worker.isRunning():
            desktop.app.processEvents()
            return
        if time.monotonic() >= deadline:
            raise RuntimeEvidenceError("offline_view_failure_timeout")
        time.sleep(0.002)


def offline_edit_was_enabled(accepted: Any, before: Any, after: Any) -> bool:
    """Report only a real accepted edit or a newly-started mutation worker."""
    return bool(accepted is True or after is not before)


def run_authority_trace(contract: DriverContract, work_dir: Path) -> dict[str, Any]:
    app = _qt_app()
    factory = DesktopFactory(app)
    desktops: list[LiveDesktop] = []
    events: list[dict[str, Any]] = [{"event": "authority_trace_started"}]
    with AuthorityInstrumentation() as instrumentation:
        try:
            for index, account in enumerate(contract.accounts):
                profile = work_dir / f"profile-{index}"
                profile.mkdir(parents=True, exist_ok=True)
                desktops.append(
                    factory.build(
                        account=account,
                        contract=contract,
                        profile_root=profile,
                        cache_path=work_dir / f"cache-{index}.sqlite",
                    )
                )
            baseline = [desktop.load_view(contract.authority_view_key) for desktop in desktops]
            scope = desktops[1].window._v2_cloud_scope_for_mode(contract.authority_view_key)
            run_id = uuid.uuid4().hex
            commands = [
                _expanded_mutation(row, run_id) for row in contract.sse_probe_mutations
            ]

            first_result = desktops[0].runtime.submit_mutation(commands[0])
            delivery = _next_change(
                desktops[1].runtime,
                scope,
                baseline[1].event_sequence,
                contract.timeout_seconds,
            )
            if delivery.sequence != first_result.event_sequence:
                raise RuntimeEvidenceError("authority_sse_delivery_sequence_mismatch")

            second_result = desktops[0].runtime.submit_mutation(commands[1])
            reconnect = _next_change(
                desktops[1].runtime,
                scope,
                delivery.sequence,
                contract.timeout_seconds,
            )
            if reconnect.sequence != second_result.event_sequence:
                raise RuntimeEvidenceError("authority_sse_reconnect_sequence_mismatch")

            third_result = desktops[0].runtime.submit_mutation(commands[2])
            fourth_result = desktops[0].runtime.submit_mutation(commands[3])
            del third_result
            original_adapter = desktops[1].runtime._adapter
            dropper = DropFirstEventAdapter(original_adapter)
            desktops[1].runtime._adapter = dropper
            try:
                recovery = _next_change(
                    desktops[1].runtime,
                    scope,
                    reconnect.sequence,
                    contract.timeout_seconds,
                )
            finally:
                desktops[1].runtime._adapter = original_adapter
            if (
                dropper.dropped is None
                or recovery.event_type != "snapshot_reloaded"
                or recovery.sequence != fourth_result.event_sequence
            ):
                raise RuntimeEvidenceError("authority_missed_event_recovery_not_observed")

            final_snapshots = [
                desktop.load_view(contract.authority_view_key) for desktop in desktops
            ]
            for desktop, snapshot in zip(desktops, final_snapshots, strict=True):
                events.append(
                    {
                        "event": "client_snapshot",
                        "context": desktop.account.context,
                        "account_id": desktop.account.account_id,
                        "cache_id": hashlib.sha256(
                            str(desktop.cache_path.resolve()).encode("utf-8")
                        ).hexdigest(),
                        "scope": (
                            f"{contract.org_id}:{contract.project_id}:"
                            f"{contract.authority_view_key}"
                        ),
                        "revision": snapshot.revision,
                        "content_hash": snapshot.content_hash,
                    }
                )
            events.extend(
                [
                    {
                        "event": "sse_delivery",
                        "event_id": str(delivery.sequence),
                        "source_revision": delivery.revision,
                        "target_revision": delivery.revision,
                        "source_hash": delivery.content_hash,
                        "target_hash": delivery.content_hash,
                    },
                    {
                        "event": "last_event_id_reconnect",
                        "requested_last_event_id": str(delivery.sequence),
                        "first_replayed_event_id": str(reconnect.sequence),
                    },
                    {
                        "event": "missed_event_recovery",
                        "stale_hash": reconnect.content_hash,
                        "authoritative_hash": recovery.content_hash,
                        "recovered_hash": recovery.content_hash,
                    },
                ]
            )

            host = desktops[0]
            original_adapter = host.runtime._adapter
            host.runtime._adapter = OfflineAdapter()
            try:
                from costflow.views.grid_columns import ViewMode

                mode = ViewMode(contract.offline_probe_view_key)
                host.window._v2_view_mode = mode
                if not host.window._v2_request_authoritative_view(mode):
                    raise RuntimeEvidenceError("offline_view_request_rejected")
                _wait_snapshot_failure(host)
                rows = list(host.window._v2_dyn_grid.grid_model().rows())
                offline_old_data_displayed = len(rows)
                before = getattr(host.window, "_v2_cloud_mutation_worker", None)
                accepted = host.window._v2_submit_authoritative_action(
                    operation="upsert",
                    entity_type="ai_cost_analysis",
                    entity_id=f"offline-probe-{run_id}",
                    payload={"project_id": contract.project_id},
                    create=True,
                )
                after = getattr(host.window, "_v2_cloud_mutation_worker", None)
                offline_edit_enabled = offline_edit_was_enabled(accepted, before, after)
            finally:
                host.runtime._adapter = original_adapter

            counters = {
                **_authority_runtime_counters(
                    instrumentation,
                    desktops,
                ),
                "offline_old_data_displayed": offline_old_data_displayed,
                "offline_edit_enabled": offline_edit_enabled,
            }
            events.append({"event": "authority_counter_snapshot", "counters": counters})
            events.append({"event": "authority_trace_finished"})
            return {
                "schema": RECEIPT_SCHEMA,
                "ready": True,
                "events": events,
                "evidence_sha256": _canonical_sha(events),
            }
        finally:
            for desktop in reversed(desktops):
                desktop.close()
            factory.close()


def _safe_error_detail(error: BaseException) -> str:
    detail, _redacted = sanitize_exception_message(error)
    return detail


def _structured_red(*, action: str, identity: str, error: BaseException) -> dict[str, Any]:
    code = str(getattr(error, "code", "runtime_unexpected") or "runtime_unexpected")
    detail = _safe_error_detail(error)
    if action.startswith("ramp-focused-"):
        schema = {
            "ramp-focused-prepare": RAMP_FOCUSED_PREPARED_SCHEMA,
            "ramp-focused-replay-observe": RAMP_REPLAY_OBSERVATION_SCHEMA,
            "ramp-focused-case-observe": (
                RAMP_CONTROLLED_CASE_OBSERVATION_SCHEMA
            ),
        }.get(action, RAMP_FOCUSED_OBSERVATION_SCHEMA)
        payload = {
            "schema": schema,
            "formal_terminal": False,
            "technical_completion": False,
            "classification": "EVIDENCE_METHOD_RED",
            "action": action,
            "identity": identity,
            "error_code": code,
            "error_type": type(error).__name__,
            "error_detail": detail,
            "driver": _driver_descriptor(),
        }
    else:
        payload = {
            "schema": RECEIPT_SCHEMA,
            "ready": False,
            "classification": "EVIDENCE_METHOD_RED",
            "action": action,
            "identity": identity,
            "error_code": code,
            "error_type": type(error).__name__,
            "error_detail": detail,
        }
    error_evidence = complete_red_evidence(
        f"{action}:{identity}",
        error,
        field="ui_driver_execution",
        expected={"ready": True},
        actual={
            "ready": False,
            "error_code": code,
            "error_type": type(error).__name__,
            "sanitized_error_message": detail,
        },
        provenance={
            "producer": "_structured_red",
            "action": action,
            "identity": identity,
        },
        first_failure_code_location=(
            "scripts/phase9_full_cloud_authority_ui_driver.py:_structured_red"
        ),
    )
    payload["diagnostic"] = error_evidence["diagnostic"]
    payload["first_failure_code_location"] = error_evidence[
        "first_failure_code_location"
    ]
    payload["child_outcome"] = error_evidence["child_outcome"]
    payload["diagnostic_completeness"] = error_evidence[
        "diagnostic_completeness"
    ]
    return payload


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        delete=False,
    ) as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
        temporary = Path(stream.name)
    os.replace(temporary, path)


def _release_ui_runtime_resources() -> None:
    """Collect Qt/Python signal cycles before deleting a disposable profile."""
    try:
        from PyQt6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QCoreApplication.processEvents()
    finally:
        gc.collect()


def _load_focused_release_binding(path: Path) -> dict[str, Any]:
    """Validate the exact-H binding used only by the post-staging bind step."""

    raw = _read_json_object(path)
    hash_fields = (
        "source_archive_sha256",
        "migration_ledger_hash",
        "canonical_snapshot_sha256",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
        "database_fingerprint",
    )
    try:
        snapshot_rows = int(raw.get("canonical_snapshot_row_count"))
    except (TypeError, ValueError):
        raise DriverContractError("ramp_focused_release_binding_invalid") from None
    binding = {
        "release_version": str(raw.get("release_version") or "").strip(),
        "commit": str(raw.get("commit") or "").strip().lower(),
        "tree": str(raw.get("tree") or "").strip().lower(),
        "source_archive_path": str(raw.get("source_archive_path") or "").strip(),
        **{
            field: str(raw.get(field) or "").strip().lower()
            for field in hash_fields
        },
        "canonical_snapshot_row_count": snapshot_rows,
    }
    if (
        binding["release_version"] != RELEASE_VERSION
        or snapshot_rows != 30_685
        or any(
            len(binding[field]) != length
            or any(
                character not in "0123456789abcdef"
                for character in binding[field]
            )
            for field, length in (
                ("commit", 40),
                ("tree", 40),
                *((field, 64) for field in hash_fields),
            )
        )
    ):
        raise DriverContractError("ramp_focused_release_binding_invalid")
    archive = Path(binding["source_archive_path"])
    if not archive.is_file() or _sha256(archive) != binding["source_archive_sha256"]:
        raise DriverContractError("ramp_focused_source_archive_invalid")
    binding["source_archive_path"] = str(archive.resolve())
    _verify_checkout_binding(binding, require_clean=True)
    return binding


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--action",
        required=True,
        choices=(
            "startup-canary",
            "import",
            "authority-trace",
            "ramp-focused-prepare",
            "ramp-focused-observe",
            "ramp-focused-replay-observe",
            "ramp-focused-case-observe",
            "ramp-focused-bind",
        ),
    )
    parser.add_argument("--identity", default="")
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--observation", type=Path)
    parser.add_argument("--release-binding", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.action.startswith("ramp-focused-") and args.output.exists():
        return 2
    try:
        if args.action == "ramp-focused-prepare":
            if (
                args.observation is not None
                or args.release_binding is not None
                or str(args.identity or "").strip()
            ):
                raise DriverContractError(
                    "ramp_focused_prepare_arguments_invalid"
                )
            prepare_ramp_focused_inputs(args.scenario, args.output)
            return 0
        if args.action in {
            "ramp-focused-observe",
            "ramp-focused-replay-observe",
        }:
            if (
                args.release_binding is not None
                or (
                    args.action == "ramp-focused-replay-observe"
                    and args.observation is not None
                )
                or str(args.identity or "").strip() not in {"", "source_ramp"}
            ):
                raise DriverContractError("ramp_focused_arguments_invalid")
            focused = load_ramp_focused_scenario(args.scenario)
            continuation = (
                load_ramp_focused_continuation(
                    args.observation,
                    fixture=focused.driver.imports["source_ramp"],
                    staging_contract=focused.staging_contract,
                )
                if args.observation is not None
                else None
            )
            with tempfile.TemporaryDirectory(
                prefix="costflow-ramp-focused-ui-"
            ) as temporary:
                try:
                    try:
                        if args.action == "ramp-focused-replay-observe":
                            payload = run_ramp_focused_replay(
                                focused,
                                Path(temporary),
                            )
                        elif continuation is None:
                            payload = run_ramp_focused(
                                focused,
                                Path(temporary),
                            )
                        else:
                            payload = run_ramp_focused(
                                focused,
                                Path(temporary),
                                continuation=continuation,
                            )
                    except Exception as exc:
                        _atomic_write(
                            args.output,
                            _structured_red(
                                action=args.action,
                                identity=str(args.identity or ""),
                                error=exc,
                            ),
                        )
                        raise
                finally:
                    _release_ui_runtime_resources()
        elif args.action == "ramp-focused-case-observe":
            case_id = str(args.identity or "").strip()
            if (
                args.observation is not None
                or args.release_binding is not None
                or not case_id
            ):
                raise DriverContractError(
                    "ramp_controlled_case_arguments_invalid"
                )
            controlled = load_ramp_controlled_case_scenario(
                args.scenario,
                case_id=case_id,
            )
            with tempfile.TemporaryDirectory(
                prefix="costflow-ramp-controlled-case-ui-"
            ) as temporary:
                try:
                    try:
                        payload = run_ramp_controlled_case(
                            controlled,
                            Path(temporary),
                        )
                    except Exception as exc:
                        _atomic_write(
                            args.output,
                            _structured_red(
                                action=args.action,
                                identity=str(args.identity or ""),
                                error=exc,
                            ),
                        )
                        raise
                finally:
                    _release_ui_runtime_resources()
        elif args.action == "ramp-focused-bind":
            if (
                args.observation is None
                or args.release_binding is None
                or str(args.identity or "").strip() not in {"", "source_ramp"}
            ):
                raise DriverContractError("ramp_focused_arguments_invalid")
            _raw, staging_contract = _load_ramp_focused_staging_contract(
                args.scenario
            )
            observation = _read_json_object(args.observation)
            release_binding = _load_focused_release_binding(args.release_binding)
            payload = bind_ramp_focused_observation(
                observation=observation,
                observation_artifact={
                    "path": str(args.observation.resolve()),
                    "bytes": args.observation.stat().st_size,
                    "sha256": _sha256(args.observation),
                },
                staging_contract=staging_contract,
                release_binding=release_binding,
            )
        else:
            if args.observation is not None or args.release_binding is not None:
                raise DriverContractError("formal_driver_arguments_invalid")
            contract = load_contract(args.scenario)
            runtime_binding = _runtime_binding(args.scenario)
            with tempfile.TemporaryDirectory(
                prefix="costflow-authority-ui-"
            ) as temporary:
                try:
                    try:
                        work_dir = Path(temporary)
                        if args.action == "startup-canary":
                            if str(args.identity or "").strip():
                                raise DriverContractError("startup_canary_identity_invalid")
                            app = _qt_app()
                            from PyQt6.QtWidgets import QMessageBox

                            factory = DesktopFactory(app)
                            desktop = None
                            critical_messages: list[str] = []

                            def canary_progress(details: Mapping[str, Any]) -> None:
                                _atomic_write(
                                    args.output,
                                    {
                                        "schema": RECEIPT_SCHEMA,
                                        "ready": False,
                                        "classification": "EVIDENCE_METHOD_RUNNING",
                                        "action": "startup-canary",
                                        "identity": "",
                                        "diagnostic": {
                                            "item": "startup-canary:",
                                            "field": "ui_driver_stage",
                                            "expected": "permission_ready",
                                            "actual": str(
                                                details.get("startup_step")
                                                or "permission_wait"
                                            ),
                                            "provenance": dict(details),
                                            "blocked_by": [],
                                        },
                                        "first_failure_code_location": (
                                            "scripts/phase9_full_cloud_authority_ui_driver.py:"
                                            "LiveDesktop.__init__"
                                        ),
                                    },
                                )
                            try:
                                profile = work_dir / "startup-canary-profile"
                                profile.mkdir(parents=True, exist_ok=True)
                                with patch.object(
                                    QMessageBox,
                                    "critical",
                                    side_effect=lambda _parent, _title, text: (
                                        critical_messages.append(str(text))
                                    ),
                                ):
                                    desktop = factory.build(
                                        account=contract.accounts[0],
                                        contract=contract,
                                        profile_root=profile,
                                        cache_path=work_dir / "startup-canary-cache.sqlite",
                                        progress_callback=canary_progress,
                                    )
                                    _wait_live_desktop_import_ready(
                                        desktop,
                                        progress_callback=canary_progress,
                                    )
                                if critical_messages:
                                    raise RuntimeEvidenceError(
                                        "startup_canary_session_loss",
                                        diagnostic={
                                            "item": "startup-canary:",
                                            "field": "QMessageBox.critical",
                                            "expected": [],
                                            "actual": [
                                                safe_evidence_value(message)
                                                for message in critical_messages
                                            ],
                                            "provenance": "QMessageBox.critical",
                                            "blocked_by": [],
                                        },
                                        first_failure_code_location=(
                                            "costflow/app/controllers/cloud_authority.py:"
                                            "_v2_flush_presence_warning"
                                        ),
                                    )
                                payload = {
                                    "schema": RECEIPT_SCHEMA,
                                    "ready": True,
                                    "action": "startup-canary",
                                    "permission_snapshot_state": str(
                                        desktop.window.__dict__.get(
                                            "_v2_permission_snapshot_state"
                                        )
                                        or ""
                                    ),
                                }
                            finally:
                                if desktop is not None:
                                    desktop.close()
                                factory.close()
                        elif args.action == "import":
                            if not str(args.identity or "").strip():
                                raise DriverContractError(
                                    "import_identity_missing"
                                )
                            payload = run_import(
                                contract,
                                str(args.identity).strip(),
                                work_dir,
                                diagnostic_output_path=args.output,
                            )
                        else:
                            payload = run_authority_trace(contract, work_dir)
                    except Exception as exc:
                        _atomic_write(
                            args.output,
                            _structured_red(
                                action=args.action,
                                identity=str(args.identity or ""),
                                error=exc,
                            ),
                        )
                        raise
                finally:
                    _release_ui_runtime_resources()
            payload["driver"] = _driver_descriptor()
            payload["runtime_binding"] = runtime_binding
        _atomic_write(args.output, payload)
        return 0
    except Exception as exc:  # fail-closed CLI boundary; safe fields only
        if args.action == "ramp-focused-prepare":
            print(
                json.dumps(
                    _structured_red(
                        action=args.action,
                        identity="",
                        error=exc,
                    ),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            return 2
        if not args.output.exists():
            _atomic_write(
                args.output,
                _structured_red(action=args.action, identity=str(args.identity or ""), error=exc),
            )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
