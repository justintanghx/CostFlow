#!/usr/bin/env python3
"""Produce cloud semantic evidence from real HTTP responses and PG readback."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SEMANTIC_LOOPBACK_SERVER_ENV = "COSTFLOW_SEMANTIC_LOOPBACK_SERVER"
_LOOPBACK_SERVER_IMPORT = os.environ.get(SEMANTIC_LOOPBACK_SERVER_ENV) == "1"

if _LOOPBACK_SERVER_IMPORT:
    from costflow.constants import (  # noqa: E402
        FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS,
    )

    SOURCE_COUNTS = dict(FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS)
    SOURCE_TOTAL = sum(SOURCE_COUNTS.values())

    class ProducerInputError(ValueError):
        """Fail-closed input error for the isolated loopback server process."""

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

else:
    from business_api.currency import BASE_CURRENCY  # noqa: E402
    from business_api.financial_consistency import validate_financial_contract  # noqa: E402
    from business_api.semantic_parity import (  # noqa: E402
        APPROVED_DECIMAL_VENDOR_AMOUNTS,
        DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID,
        REQUIRED_OPERATION_SEQUENCE,
        REQUIRED_RULE_IDS,
        SEMANTIC_COMPARISON_FIELDS,
        approved_money_aggregate,
        complex_financial_golden_fixture,
        oracle_rule_audit_metadata,
    )
    from business_api.semantic_parity_producers import (  # noqa: E402
        CLOUD_FIXTURE_EVIDENCE,
        CLOUD_OPERATION_METHOD,
        CLOUD_OPERATION_PATH,
        CLOUD_RULE_EVIDENCE,
        CLOUD_RUNTIME_SNAPSHOT_MANIFEST_PATH,
        CLOUD_RUNTIME_SNAPSHOT_PATH,
        PROJECT_AREA_PARITY_FIELDS,
        PROJECT_BUDGET_PARITY_PROJECT_ID,
        ProducerInputError,
        build_cloud_operation_requests,
        build_reference_views,
        canonical_hash,
        is_effective_in_dynamic_cost,
        normalize_fixture_semantic_records,
        normalize_project_budget_view,
        project_budget_parity_view_path,
        reject_caller_control,
        resolve_runtime_snapshot_paths,
        resolve_view_paths,
        semantic_record_from_input,
        tracked_execution_contract,
        validate_operation_inputs,
    )
    from business_api.semantic_view_surface import (  # noqa: E402
        SemanticViewSurfaceError,
        build_actual_view_evidence,
        expand_cost_code_sparse_rows,
        normalize_display_decimal_text,
        rebuild_actual_view_surface,
    )
    from business_api.source_identity import record_id_for_key  # noqa: E402
    from costflow.services.cloud_financial_display import (  # noqa: E402
        build_cloud_financial_display,
        validate_cloud_composite_financial_metrics,
    )
    from costflow.services.cloud_runtime import (  # noqa: E402
        CLOUD_UI_SNAPSHOT_SCHEMA,
        COMPOSITE_WIDGET_VIEW_KEYS,
        CloudScope,
        SnapshotEnvelope,
        SnapshotManifest,
        VerifiedSnapshotStore,
        canonical_flow_content_hash,
        canonical_preferences_hash,
        canonical_snapshot_content_hash,
    )
    from costflow.views.grid_columns import ViewMode, visible_columns  # noqa: E402
    from scripts.phase9_semantic_parity_legacy_adapter import (  # noqa: E402
        SOURCE_COUNTS,
        SOURCE_TOTAL,
        _bind_cost_code_display_oracle,
        _bind_widget_oracles,
        _bound_oracle_root,
        _validate_oracle_profile_hash,
        copy_bound_sqlite_triplet,
        load_canonical_input,
    )
    from scripts.phase9_terminal_credentials import (  # noqa: E402
        safe_evidence_value,
        safe_exception_evidence,
        safe_subprocess_evidence,
    )

from costflow import __version__  # noqa: E402

SCHEMA_VERSION = "costflow.semantic_parity_cloud_actual.v1"
SEMANTIC_LOOPBACK_RUNTIME_SCHEMA = "costflow.semantic_loopback_runtime.v1"
SEMANTIC_LOOPBACK_RUNTIME_ENV = "COSTFLOW_SEMANTIC_LOOPBACK_RUNTIME_CONTRACT"
SEMANTIC_CLEANUP_DSN_ENV = "COSTFLOW_SEMANTIC_CLEANUP_DSN"
_FORMAL_RELEASE_IDENTITY_FIELDS = {
    "release_version",
    "commit",
    "tree",
    "source_archive_path",
    "source_archive_sha256",
    "migration_ledger_hash",
    "canonical_snapshot_sha256",
    "canonical_snapshot_row_count",
    "fixture_manifest_sha256",
    "runtime_manifest_sha256",
    "oracle_profile_hash",
    "database_fingerprint",
}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_SEMANTIC_LOOPBACK_CLIENTS = {"127.0.0.1", "::1"}
_RUN_JOB_WAIT_TIMEOUT_SECONDS = 900.0
_RUN_JOB_POLL_SECONDS = 0.25
_RUNTIME_VIEW_HTTP_TIMEOUT_SECONDS = 120.0
_RUN_JOB_ACTIVE_STATES = frozenset({"queued", "leased", "running"})
_RUN_JOB_TERMINAL_FAILURE_STATES = frozenset({"dead", "dead_lettered", "cancelled"})
_BASELINE_JOB_TYPES = (
    "rebuild_project_resolution",
    "rebuild_split_rows",
    "rebuild_vendor_resolution",
    "recalculate_supplier_rollups",
    "recalculate_contract_rollups",
    "recalculate_project_rollups",
    "capture_cost_report_snapshot",
)
_EXCLUDED_STAGING_VENDOR_IDS = ("golden-222-vendor",)
_SEMANTIC_FIXTURE_SOURCE_PREFIX = "phase9.fixture.semantic."
_RAMP_SOURCE_KEY = "ramp"
_SEMANTIC_CLEANUP_TABLES = (
    "public.business_contract_attribution_rows",
    "public.business_flow_projection_leaf_rows",
    "public.business_project_rollup_rows",
    "public.business_revisions",
    "public.cloud_budget_rows",
    "public.cloud_contract_ledger",
    "public.cloud_contract_ledger_lines",
    "public.cloud_contract_row_overrides",
    "public.cloud_cost_code_dict",
    "public.cloud_off_process_cost",
    "public.cloud_off_process_payments",
    "public.cloud_project_budget_tabs",
    "public.cloud_project_budget_versions",
    "public.cloud_project_master",
    "public.cloud_project_profile",
    "public.source_transactions",
)
_MASTER_FIXTURE_VIEW_PATHS = {
    "contract_ledger": "/read-models/contract-ledger",
    "supplier": "/read-models/analysis/supplier",
    "off_process_cost": "/read-models/off-process-costs",
}
_CALCULATION_VIEW_KEYS = frozenset({"flow", "cost_code", "supplier", "fee_category"})
_FINANCE_VIEW_KEYS = frozenset(
    {"cost_summary", "metrics", "payment", "cost_report", "off_process_cost"}
)
_MASTER_VIEW_FIXTURE_IDS = {
    "project_info": "import.project_master.v1",
    "cost_code_dict": "import.cost_code_dict.v1",
    "contract_ledger": "import.contract_ledger.v1",

}


def _producer_failure(
    code: str,
    *,
    outcome: Mapping[str, Any] | None = None,
) -> ProducerInputError:
    error = ProducerInputError(code)
    error.execution_outcome = dict(outcome or {})
    return error


def _write_failure_output(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(dict(payload), stream, ensure_ascii=False, separators=(",", ":"))
        stream.write("\n")


def _loopback_url(value: str, *, schemes: set[str], database_prefix: str = "") -> str:
    parsed = urllib.parse.urlsplit(str(value or "").strip())
    database = urllib.parse.unquote(parsed.path).lstrip("/")
    if (
        parsed.scheme not in schemes
        or str(parsed.hostname or "").lower() not in _LOOPBACK
        or (database_prefix and not database.startswith(database_prefix))
    ):
        raise ProducerInputError("cloud_runtime_not_disposable_loopback")
    return value.rstrip("/")


def _semantic_cleanup_dsn(runtime_dsn: str) -> str:
    """Bind a privileged cleanup channel to the exact disposable runtime database."""

    raw_cleanup_dsn = str(os.environ.get(SEMANTIC_CLEANUP_DSN_ENV) or "").strip()
    if not raw_cleanup_dsn:
        raise ProducerInputError("cloud_cleanup_dsn_missing")
    cleanup_dsn = _loopback_url(
        raw_cleanup_dsn,
        schemes={"postgres", "postgresql"},
        database_prefix="costflow_semantic_",
    )
    runtime_database = urllib.parse.unquote(urllib.parse.urlsplit(runtime_dsn).path).lstrip("/")
    cleanup_database = urllib.parse.unquote(urllib.parse.urlsplit(cleanup_dsn).path).lstrip("/")
    if cleanup_database != runtime_database:
        raise ProducerInputError("cloud_cleanup_database_mismatch")
    try:
        import psycopg

        with psycopg.connect(cleanup_dsn) as connection, connection.cursor() as cur:
            cur.execute(
                """select current_database(),
                bool_and(has_table_privilege(current_user, table_name, 'DELETE'))
                from unnest(%s::text[]) as cleanup_table(table_name)""",
                (list(_SEMANTIC_CLEANUP_TABLES),),
            )
            bound_database, delete_ready = cur.fetchone()
    except Exception:  # noqa: BLE001 - do not expose database or credential details
        raise ProducerInputError("cloud_cleanup_dsn_preflight_failed") from None
    if bound_database != cleanup_database or delete_ready is not True:
        raise ProducerInputError("cloud_cleanup_dsn_privileges_missing")
    return cleanup_dsn


class _SemanticLoopbackAuthBackend:
    """Exact-token auth boundary for the formal disposable semantic runtime."""

    def __init__(self, identities: Mapping[str, Mapping[str, Any]]) -> None:
        self._identities = {
            name: (str(row["token"]), row["context"]) for name, row in identities.items()
        }

    def __repr__(self) -> str:
        return "_SemanticLoopbackAuthBackend(<redacted>)"

    async def sign_in(self, username: str, password: str) -> Any:
        del username, password
        from business_api.auth import AuthError

        raise AuthError("semantic_loopback_password_sign_in_disabled")

    async def user_from_bearer(self, token: str) -> Any:
        from business_api.auth import AuthError

        clean = str(token or "").strip()
        for expected, context in self._identities.values():
            if clean and secrets.compare_digest(clean, expected):
                return context
        raise AuthError("semantic_loopback_bearer_token_rejected")

    async def change_password(self, token: str, new_password: str) -> None:
        del token, new_password
        from business_api.auth import AuthError

        raise AuthError("semantic_loopback_password_change_disabled")


def _semantic_runtime_contract(
    path: Path, *, expected_release_version: str = "2.2.2",
    expected_source: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate the immutable, secret-free formal loopback runtime contract."""

    if expected_release_version not in {"2.2.2", "2.4.6"} or (
        expected_release_version == "2.4.6" and expected_source is None
    ):
        raise ProducerInputError("semantic_loopback_release_selection_invalid")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ProducerInputError("semantic_loopback_contract_unreadable") from exc
    expected = {
        "schema",
        "formal_terminal",
        "release_identity",
        "api_url",
        "dsn_env",
        "database_fingerprint",
        "org_id",
        "project_id",
        "identities",
    }
    if (
        not isinstance(raw, dict)
        or set(raw) != expected
        or raw.get("schema") != SEMANTIC_LOOPBACK_RUNTIME_SCHEMA
        or raw.get("formal_terminal") is not True
    ):
        raise ProducerInputError("semantic_loopback_contract_invalid")
    api_url = _loopback_url(str(raw.get("api_url") or ""), schemes={"http", "https"})
    parsed_api = urllib.parse.urlsplit(api_url)
    if parsed_api.scheme != "http" or parsed_api.port is None:
        raise ProducerInputError("semantic_loopback_contract_invalid")
    dsn_env = str(raw.get("dsn_env") or "").strip()
    if not dsn_env or not dsn_env.replace("_", "A").isalnum() or dsn_env != dsn_env.upper():
        raise ProducerInputError("semantic_loopback_contract_invalid")
    fingerprint = str(raw.get("database_fingerprint") or "").strip().lower()
    if len(fingerprint) != 64 or any(ch not in "0123456789abcdef" for ch in fingerprint):
        raise ProducerInputError("semantic_loopback_contract_invalid")
    release_identity = raw.get("release_identity")
    if (
        not isinstance(release_identity, dict)
        or set(release_identity) != _FORMAL_RELEASE_IDENTITY_FIELDS
        or release_identity.get("release_version") != expected_release_version
        or len(str(release_identity.get("commit") or "")) != 40
        or len(str(release_identity.get("tree") or "")) != 40
        or not str(release_identity.get("source_archive_path") or "").strip()
        or release_identity.get("canonical_snapshot_row_count") != SOURCE_TOTAL
    ):
        raise ProducerInputError("semantic_loopback_contract_invalid")
    if expected_source is not None and dict(expected_source) != {
        field: release_identity[field] for field in ("commit", "tree")
    }:
        raise ProducerInputError("semantic_loopback_source_binding_mismatch")
    for field, length in (("commit", 40), ("tree", 40)):
        value = str(release_identity.get(field) or "").strip().lower()
        if len(value) != length or any(ch not in "0123456789abcdef" for ch in value):
            raise ProducerInputError("semantic_loopback_contract_invalid")
    for field in _FORMAL_RELEASE_IDENTITY_FIELDS - {
        "release_version",
        "commit",
        "tree",
        "source_archive_path",
        "canonical_snapshot_row_count",
    }:
        value = str(release_identity.get(field) or "").strip().lower()
        if len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
            raise ProducerInputError("semantic_loopback_contract_invalid")
    if release_identity["database_fingerprint"] != fingerprint:
        raise ProducerInputError("semantic_loopback_contract_invalid")
    org_id = str(raw.get("org_id") or "").strip()
    project_id = str(raw.get("project_id") or "").strip()
    if org_id != "local" or not project_id:
        raise ProducerInputError("semantic_loopback_contract_invalid")
    identities = raw.get("identities")
    if not isinstance(identities, dict) or set(identities) not in (
        {"account_a", "account_b"},
        {"account_a", "account_b", "denied"},
    ):
        raise ProducerInputError("semantic_loopback_contract_invalid")
    normalized_identities: dict[str, dict[str, str]] = {}
    expected_roles = {"account_a": "super_admin", "account_b": "editor", "denied": "guest"}
    for name, value in identities.items():
        if not isinstance(value, dict) or set(value) != {
            "user_id",
            "role",
            "token_env",
            "session_id",
        }:
            raise ProducerInputError("semantic_loopback_contract_invalid")
        try:
            user_id = str(uuid.UUID(str(value.get("user_id") or "")))
            session_id = str(uuid.UUID(str(value.get("session_id") or "")))
        except ValueError as exc:
            raise ProducerInputError("semantic_loopback_contract_invalid") from exc
        token_env = str(value.get("token_env") or "").strip()
        if (
            str(value.get("role") or "") != expected_roles[name]
            or not token_env
            or not token_env.replace("_", "A").isalnum()
            or token_env != token_env.upper()
        ):
            raise ProducerInputError("semantic_loopback_contract_invalid")
        normalized_identities[name] = {
            "user_id": user_id,
            "role": expected_roles[name],
            "token_env": token_env,
            "session_id": session_id,
        }
    if (
        len({row["user_id"] for row in normalized_identities.values()})
        != len(normalized_identities)
        or len({row["session_id"] for row in normalized_identities.values()})
        != len(normalized_identities)
        or len({row["token_env"] for row in normalized_identities.values()})
        != len(normalized_identities)
    ):
        raise ProducerInputError("semantic_loopback_contract_invalid")
    return {
        **raw,
        "api_url": api_url,
        "dsn_env": dsn_env,
        "database_fingerprint": fingerprint,
        "org_id": org_id,
        "project_id": project_id,
        "identities": normalized_identities,
    }


def _candidate_runtime_contract_from_env(path: Path) -> dict[str, Any]:
    """Consume only the collector's explicit candidate release/source selection."""
    version = str(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_RELEASE_VERSION") or "2.2.2")
    if version != "2.2.2" and os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_EVIDENCE_PHASE") != "candidate_behavior":
        raise ProducerInputError("semantic_loopback_release_selection_invalid")
    return _semantic_runtime_contract(
        path, expected_release_version=version,
        expected_source=(
            {"commit": str(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_SOURCE_COMMIT") or ""),
             "tree": str(os.environ.get("COSTFLOW_PRODUCT_BEHAVIOR_SOURCE_TREE") or "")}
            if version != "2.2.2" else None
        ),
    )


def semantic_loopback_api_app_factory() -> Any:
    """Build the exact disposable API used by BUSINESS and FULL-CLOUD terminals."""

    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.models import UserContext

    contract_path = Path(str(os.environ.get(SEMANTIC_LOOPBACK_RUNTIME_ENV) or "").strip())
    contract = _candidate_runtime_contract_from_env(contract_path)
    if str(os.environ.get("BUSINESS_API_ENVIRONMENT") or "").strip().casefold() in {
        "prod",
        "production",
    }:
        raise ProducerInputError("semantic_loopback_production_forbidden")
    if any(
        str(os.environ.get(name) or "").strip() for name in ("SUPABASE_URL", "SUPABASE_ANON_KEY")
    ):
        raise ProducerInputError("semantic_loopback_supabase_forbidden")
    dsn = _loopback_url(
        str(os.environ.get(contract["dsn_env"]) or ""),
        schemes={"postgres", "postgresql"},
        database_prefix="costflow_semantic_",
    )
    tokens: dict[str, str] = {}
    for name, row in contract["identities"].items():
        token = str(os.environ.get(row["token_env"]) or "").strip()
        if not token:
            raise ProducerInputError("semantic_loopback_tokens_missing")
        tokens[name] = token
    if len(set(tokens.values())) != len(tokens):
        raise ProducerInputError("semantic_loopback_tokens_invalid")
    try:
        import psycopg

        with psycopg.connect(dsn) as connection, connection.cursor() as cur:
            cur.execute("select current_database(), version()")
            database, server_version = cur.fetchone()
            expected_database = urllib.parse.unquote(urllib.parse.urlsplit(dsn).path).lstrip("/")
            fingerprint = hashlib.sha256(f"{database}|{server_version}".encode()).hexdigest()
            pairs = [(row["session_id"], row["user_id"]) for row in contract["identities"].values()]
            cur.execute(
                """select session_id::text,user_id::text from cloud_sessions
                where revoked_at is null
                  and login_at >= now() - interval '7 days'
                  and session_id=any(%s::uuid[])""",
                ([session_id for session_id, _user_id in pairs],),
            )
            active_pairs = {(str(row[0]), str(row[1])) for row in cur.fetchall()}
    except Exception as exc:  # noqa: BLE001 - never expose database details
        raise ProducerInputError("semantic_loopback_database_preflight_failed") from exc
    if (
        database != expected_database
        or fingerprint != contract["database_fingerprint"]
        or active_pairs != set(pairs)
    ):
        raise ProducerInputError("semantic_loopback_database_binding_mismatch")
    settings = replace(
        Settings.from_env(),
        service_name="costflow-semantic-loopback-api",
        supabase_url="http://127.0.0.1:1",
        supabase_anon_key="",
        business_db_dsn=dsn,
        business_read_db_path="",
        enable_docs=False,
        active_session_enforcement_enabled=True,
        runtime_environment="semantic_terminal",
        trusted_proxy_ips=(),
    )
    auth_identities: dict[str, dict[str, Any]] = {}
    for name, row in contract["identities"].items():
        project_ids = [] if name == "denied" else [contract["project_id"]]
        auth_identities[name] = {
            "token": tokens[name],
            "context": UserContext(
                user_id=row["user_id"],
                role=row["role"],
                display_name=f"Semantic loopback {name}",
                org_id=contract["org_id"],
                project_ids=project_ids,
                force_password_change=False,
            ),
        }
    app = create_app(
        settings,
        auth_backend=_SemanticLoopbackAuthBackend(auth_identities),
    )

    @app.middleware("http")
    async def semantic_loopback_clients_only(request: Any, call_next: Any) -> Any:
        client = getattr(request, "client", None)
        if str(getattr(client, "host", "") or "") not in _SEMANTIC_LOOPBACK_CLIENTS:
            from fastapi.responses import JSONResponse

            return JSONResponse(
                status_code=403,
                content={
                    "detail": {
                        "code": "semantic_loopback_client_required",
                        "message": "semantic terminal API accepts loopback clients only",
                    }
                },
            )
        return await call_next(request)

    return app


def semantic_loopback_selector_loop_factory() -> asyncio.AbstractEventLoop:
    """Create the selector loop required by psycopg async pools on Windows."""

    return asyncio.SelectorEventLoop()


def _serve_semantic_loopback_runtime() -> int:
    """Serve the exact contract-bound loopback API through the tracked adapter entry."""

    import uvicorn

    contract_path = Path(str(os.environ.get(SEMANTIC_LOOPBACK_RUNTIME_ENV) or "").strip())
    contract = _candidate_runtime_contract_from_env(contract_path)
    parsed = urllib.parse.urlsplit(contract["api_url"])
    try:
        workers = int(os.environ.get("COSTFLOW_SEMANTIC_LOOPBACK_WORKERS") or "1")
    except ValueError as exc:
        raise ProducerInputError("semantic_loopback_worker_count_invalid") from exc
    if workers < 1 or workers > 4:
        raise ProducerInputError("semantic_loopback_worker_count_invalid")
    uvicorn.run(
        "scripts.phase9_semantic_parity_cloud_adapter:semantic_loopback_api_app_factory",
        factory=True,
        host=str(parsed.hostname),
        port=int(parsed.port or 0),
        loop=(
            "scripts.phase9_semantic_parity_cloud_adapter:semantic_loopback_selector_loop_factory"
        ),
        log_level="warning",
        access_log=False,
        workers=workers,
    )
    return 0


def _http_json(
    base_url: str,
    *,
    method: str,
    path: str,
    token: str,
    actor_session_id: str,
    operation_id: str,
    body: Mapping[str, Any] | None = None,
    timeout_seconds: float = 30.0,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    raw = None if body is None else json.dumps(dict(body), ensure_ascii=False).encode()
    request = urllib.request.Request(
        f"{base_url}/{path.lstrip('/')}",
        data=raw,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-CostFlow-Client-Version": __version__,
            "X-CostFlow-Actor-Session-Id": actor_session_id,
            "X-CostFlow-Operation-Id": operation_id,
        },
    )
    try:
        with urllib.request.urlopen(
            request,
            timeout=float(timeout_seconds),
        ) as response:  # noqa: S310 - loopback only
            response_raw = response.read()
            status = int(response.status)
            headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
    except urllib.error.HTTPError as exc:
        response_raw = exc.read()
        try:
            response_payload: Any = json.loads(response_raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            response_payload = {
                "body": response_raw.decode("utf-8", errors="replace"),
            }
        raise _producer_failure(
            f"cloud_api_request_failed_http_{int(exc.code)}",
            outcome={
                "stage": "http_response",
                "id": operation_id,
                "method": method,
                "path": path,
                "status_code": int(exc.code),
                "http_response": safe_evidence_value(response_payload),
                "exception": safe_exception_evidence(operation_id, exc),
            },
        ) from exc
    except OSError as exc:
        raise _producer_failure(
            "cloud_api_request_failed_transport",
            outcome={
                "stage": "http_transport",
                "id": operation_id,
                "method": method,
                "path": path,
                "exception": safe_exception_evidence(operation_id, exc),
            },
        ) from exc
    try:
        payload = json.loads(response_raw.decode())
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise _producer_failure(
            "cloud_api_response_invalid",
            outcome={
                "stage": "http_response_decode",
                "id": operation_id,
                "method": method,
                "path": path,
                "status_code": status,
                "response": safe_subprocess_evidence(
                    operation_id,
                    stage="http_response_decode",
                    returncode=status,
                    stdout=response_raw,
                    stderr=None,
                    error=exc,
                ),
            },
        ) from exc
    if not isinstance(payload, dict) or not 200 <= status < 300:
        raise ProducerInputError("cloud_api_response_invalid")
    returned_operation = headers.get("x-costflow-operation-id", "")
    if returned_operation and returned_operation != operation_id:
        raise ProducerInputError("cloud_api_operation_header_mismatch")
    return status, payload, headers


def _collect_paginated_view_response(
    path: str,
    fetch_page: Any,
) -> dict[str, Any]:
    """Collect one revision-bound cursor chain before publishing view evidence."""
    first = dict(fetch_page(path))
    first_payload = _response_payload(first)
    if not isinstance(first_payload, Mapping):
        return first
    aggregate = dict(first_payload)
    list_keys = {key for key, value in aggregate.items() if isinstance(value, list)}
    for key in list_keys:
        aggregate[key] = list(aggregate[key])
    expected_revision = _response_revision(first)
    cursor = str(aggregate.get("next_cursor") or "").strip()
    seen: set[str] = set()
    while cursor:
        if cursor in seen:
            raise ProducerInputError("cloud_view_cursor_repeated")
        seen.add(cursor)
        page_path = _path_with_cursor(path, cursor)
        page = dict(fetch_page(page_path))
        if _response_revision(page) != expected_revision:
            raise ProducerInputError("cloud_view_revision_changed_during_pagination")
        page_payload = _response_payload(page)
        if not isinstance(page_payload, Mapping):
            raise ProducerInputError("cloud_view_page_payload_invalid")
        for key, value in page_payload.items():
            if isinstance(value, list):
                aggregate.setdefault(key, [])
                if not isinstance(aggregate[key], list):
                    raise ProducerInputError("cloud_view_page_shape_changed")
                aggregate[key].extend(value)
        cursor = str(page_payload.get("next_cursor") or "").strip()
    aggregate["next_cursor"] = ""
    first["payload"] = aggregate
    first["content_hash"] = canonical_hash(aggregate)
    return first


def _response_revision(response: Mapping[str, Any]) -> str:
    payload = _response_payload(response)
    payload_mapping = dict(payload) if isinstance(payload, Mapping) else {}
    revision = str(
        response.get("snapshot_version")
        or payload_mapping.get("projection_revision")
        or payload_mapping.get("revision")
        or ""
    ).strip()
    if not revision:
        raise ProducerInputError("cloud_view_revision_missing")
    return revision


def _cross_account_view_payload(response: Mapping[str, Any]) -> dict[str, Any]:
    """Compare business snapshot identity while excluding user presentation preferences."""
    normalized = {key: value for key, value in response.items() if key != "generated_at"}
    payload = normalized.get("payload")
    if isinstance(payload, Mapping):
        business_payload = dict(payload)
        business_payload.pop("generated_at", None)
        business_payload.pop("preferences", None)
        normalized["payload"] = business_payload
    return normalized


def _path_with_cursor(path: str, cursor: str) -> str:
    parsed = urllib.parse.urlsplit(path)
    query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    query["cursor"] = cursor
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query), parsed.fragment)
    )


def _runtime_snapshot_scope_key(view_key: str, runtime_scope: Mapping[str, Any]) -> str:
    if view_key == "project_budget":
        return PROJECT_BUDGET_PARITY_PROJECT_ID
    scope_key = str(runtime_scope.get("project_id") or "").strip()
    if not scope_key:
        raise ProducerInputError("runtime_scope_project_id_missing")
    return scope_key


def _validate_runtime_snapshot_pair(
    manifest_response: Mapping[str, Any],
    snapshot_response: Mapping[str, Any],
    *,
    view_key: str,
    scope_key: str,
    cursor: str = "",
) -> dict[str, Any]:
    """Mirror the shipping manifest/download verification before evidence use."""
    if str(manifest_response.get("scope_key") or "") != scope_key:
        raise ProducerInputError("cloud_runtime_manifest_scope_mismatch")
    projections = manifest_response.get("projections")
    if not isinstance(projections, list) or len(projections) != 1:
        raise ProducerInputError("cloud_runtime_manifest_projection_invalid")
    projection = projections[0]
    if not isinstance(projection, Mapping) or str(projection.get("view_key") or "") != view_key:
        raise ProducerInputError("cloud_runtime_manifest_view_mismatch")
    expected = {
        "revision": str(projection.get("revision") or ""),
        "content_hash": str(projection.get("content_hash") or ""),
        "event_sequence": int(projection.get("event_sequence") or 0),
    }
    if (
        not expected["revision"]
        or len(expected["content_hash"]) != 64
        or any(
            character not in "0123456789abcdef" for character in expected["content_hash"].lower()
        )
        or expected["event_sequence"] < 0
    ):
        raise ProducerInputError("cloud_runtime_manifest_identity_invalid")
    for field, expected_value in expected.items():
        manifest_value = (
            str(manifest_response.get(field) or "")
            if field != "event_sequence"
            else int(manifest_response.get(field) or 0)
        )
        if manifest_value != expected_value:
            raise ProducerInputError("cloud_runtime_manifest_projection_mismatch")
    if (
        str(snapshot_response.get("view_key") or "") != view_key
        or str(snapshot_response.get("scope_key") or "") != scope_key
    ):
        raise ProducerInputError("cloud_runtime_snapshot_scope_mismatch")
    for field, expected_value in expected.items():
        snapshot_value = (
            str(snapshot_response.get(field) or "")
            if field != "event_sequence"
            else int(snapshot_response.get(field) or 0)
        )
        if snapshot_value != expected_value:
            raise ProducerInputError("cloud_runtime_snapshot_manifest_mismatch")
    payload = snapshot_response.get("payload")
    if (
        not isinstance(payload, Mapping)
        or payload.get("schema_version") != CLOUD_UI_SNAPSHOT_SCHEMA
        or str(payload.get("view_key") or "") != view_key
        or payload.get("complete") is not True
        or not str(payload.get("projection_revision") or "").strip()
        or not isinstance(payload.get("rows"), list)
        or not isinstance(payload.get("presentation"), Mapping)
        or not isinstance(payload.get("preferences"), Mapping)
    ):
        raise ProducerInputError("cloud_runtime_snapshot_payload_invalid")
    rows = payload["rows"]
    if any(
        not isinstance(row, Mapping)
        or not all(
            str(row.get(field) or "").strip() for field in ("row_key", "entity_type", "entity_id")
        )
        or row.get("row_revision") is None
        or not isinstance(row.get("values"), Mapping)
        for row in rows
    ):
        raise ProducerInputError("cloud_runtime_snapshot_row_invalid")
    presentation = dict(payload["presentation"])
    if (
        str(presentation.get("kind") or "") != view_key
        or not str(presentation.get("source_schema_version") or "").strip()
        or not isinstance(presentation.get("metadata"), Mapping)
    ):
        raise ProducerInputError("cloud_runtime_snapshot_presentation_invalid")
    if view_key in COMPOSITE_WIDGET_VIEW_KEYS:
        if not isinstance(presentation.get("widget_payload"), Mapping):
            raise ProducerInputError("cloud_runtime_snapshot_widget_missing")
    elif "widget_payload" in presentation:
        raise ProducerInputError("cloud_runtime_snapshot_widget_unexpected")
    preferences = dict(payload["preferences"])
    preference_revision = preferences.get("revision")
    if (
        str(preferences.get("view_key") or "") != view_key
        or not isinstance(preferences.get("preferences"), Mapping)
        or (
            not (
                isinstance(preference_revision, int)
                and not isinstance(preference_revision, bool)
                and preference_revision >= 0
            )
            and not (isinstance(preference_revision, str) and bool(preference_revision.strip()))
        )
        or str(preferences.get("content_hash") or "") != canonical_preferences_hash(preferences)
    ):
        raise ProducerInputError("cloud_runtime_snapshot_preferences_invalid")
    if canonical_snapshot_content_hash(payload) != expected["content_hash"]:
        raise ProducerInputError("cloud_runtime_snapshot_content_hash_mismatch")
    if view_key == "flow":
        paging = payload.get("paging")
        if not isinstance(paging, Mapping):
            raise ProducerInputError("cloud_runtime_flow_paging_missing")
        raw_missing_requirements = payload.get("missing_requirements")
        if not isinstance(raw_missing_requirements, list) or any(
            not isinstance(requirement, str) or not requirement.strip()
            for requirement in raw_missing_requirements
        ):
            raise ProducerInputError("cloud_runtime_flow_presentation_identity_invalid")
        presentation_identity = (
            str(payload.get("state") or ""),
            str(payload.get("presentation_contract_version") or ""),
            tuple(raw_missing_requirements),
        )
        for source in (manifest_response, projection, snapshot_response):
            source_missing_requirements = source.get("missing_requirements")
            if not isinstance(source_missing_requirements, list):
                raise ProducerInputError(
                    "cloud_runtime_flow_presentation_identity_mismatch"
                )
            source_identity = (
                str(source.get("state") or ""),
                str(source.get("presentation_contract_version") or ""),
                tuple(source_missing_requirements),
            )
            if source_identity != presentation_identity:
                raise ProducerInputError("cloud_runtime_flow_presentation_identity_mismatch")
        metadata = presentation.get("metadata")
        embedded_footer = (
            metadata.get("authoritative_footer")
            if isinstance(metadata, Mapping)
            else None
        )
        if not isinstance(embedded_footer, Mapping) or not embedded_footer:
            raise ProducerInputError("cloud_runtime_flow_authoritative_footer_missing")
        authoritative_footer = dict(embedded_footer)
        if any(
            not isinstance(source.get("authoritative_footer"), Mapping)
            or dict(source["authoritative_footer"]) != authoritative_footer
            for source in (manifest_response, projection, snapshot_response)
        ):
            raise ProducerInputError("cloud_runtime_flow_authoritative_footer_mismatch")
        total_count = int(manifest_response.get("total_count") or 0)
        full_content_hash = str(manifest_response.get("full_content_hash") or "")
        logical_hash = str(manifest_response.get("logical_hash") or "")
        next_cursor = str(manifest_response.get("next_cursor") or "")
        if (
            total_count < 1
            or len(full_content_hash) != 64
            or len(logical_hash) != 64
            or any(
                character not in "0123456789abcdef"
                for value in (full_content_hash, logical_hash)
                for character in value.lower()
            )
        ):
            raise ProducerInputError("cloud_runtime_flow_full_identity_invalid")
        for source in (snapshot_response, paging):
            if (
                int(source.get("total_count") or 0) != total_count
                or str(source.get("full_content_hash") or "") != full_content_hash
                or str(source.get("logical_hash") or "") != logical_hash
                or str(source.get("next_cursor") or "") != next_cursor
            ):
                raise ProducerInputError("cloud_runtime_flow_full_identity_mismatch")
        if str(paging.get("cursor") or "") != str(cursor or ""):
            raise ProducerInputError("cloud_runtime_flow_cursor_mismatch")
    return dict(snapshot_response)


def _runtime_presentation_metadata(response: Mapping[str, Any]) -> dict[str, Any]:
    payload = response.get("payload") if isinstance(response.get("payload"), Mapping) else response
    presentation = payload.get("presentation") if isinstance(payload, Mapping) else None
    metadata = presentation.get("metadata") if isinstance(presentation, Mapping) else None
    if not isinstance(metadata, Mapping):
        raise ProducerInputError("cloud_runtime_presentation_metadata_missing")
    return dict(metadata)


def _runtime_grid_rows(response: Mapping[str, Any]) -> list[SimpleNamespace]:
    payload = response.get("payload") if isinstance(response.get("payload"), Mapping) else response
    rows = payload.get("rows") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        raise ProducerInputError("cloud_runtime_view_rows_invalid")
    wire_shape = str(payload.get("wire_shape") or "") if isinstance(payload, Mapping) else ""
    if wire_shape:
        view_key = str(payload.get("view_key") or "")
        if wire_shape == "cost_code_sparse_display.v1" and view_key == "cost_code":
            if any(not isinstance(row, Mapping) for row in rows):
                raise ProducerInputError("cloud_runtime_view_row_invalid")
            rows = expand_cost_code_sparse_rows([dict(row) for row in rows])
        elif wire_shape != "payment_identity_widget.v1" or view_key != "payment":
            raise ProducerInputError("cloud_runtime_view_wire_shape_unsupported")
    normalized: list[SimpleNamespace] = []
    for index, raw in enumerate(rows):
        if not isinstance(raw, Mapping):
            raise ProducerInputError("cloud_runtime_view_row_invalid")
        values = raw.get("values")
        if not isinstance(values, Mapping):
            raise ProducerInputError("cloud_runtime_view_values_invalid")
        footer_own = dict(raw.get("footer_own") or {})
        normalized.append(
            SimpleNamespace(
                row_id=str(raw.get("row_key") or raw.get("entity_id") or f"row-{index}"),
                source_row_id=str(values.get("row_id") or ""),
                record_id=int(raw.get("record_id") or -1),
                level=int(raw.get("level") or 0),
                is_group=bool(raw.get("is_group")),
                cells=dict(values),
                raw_cells={
                    **dict(values),
                    "__footer_own": footer_own,
                    "lineage": dict(raw.get("lineage") or {}),
                },
                shared_columns={str(key) for key in raw.get("shared_columns", ()) if str(key)},
                merge_group=str(raw.get("merge_group") or ""),
                span_overrides={
                    str(key): str(value)
                    for key, value in dict(raw.get("span_overrides") or {}).items()
                },
                source_key=str(raw.get("source_key") or ""),
                record_key=str(raw.get("record_key") or ""),
                footer_own=footer_own,
            )
        )
    return normalized


def _view_evidence(
    response: Mapping[str, Any],
    *,
    manifest_response: Mapping[str, Any],
    view_key: str,
    scope_key: str,
) -> dict[str, Any]:
    payload = response.get("payload") if isinstance(response.get("payload"), Mapping) else response
    payload = dict(payload)
    details = list(payload.get("rows") or [])
    financial = _financial_contract_from_view(response)
    presentation = dict(payload.get("presentation") or {})
    metadata = _runtime_presentation_metadata(response)
    grid_rows = _runtime_grid_rows(response)
    footer_rows = (
        () if view_key in {"payment", "project_budget", "metrics", "cost_report"} else grid_rows
    )
    display = build_cloud_financial_display(
        rows=footer_rows,
        columns=visible_columns(ViewMode(view_key), set()),
        view_key=view_key,
        scope_key=scope_key,
        snapshot_revision=str(response.get("revision") or ""),
        financial_contract=financial,
    )
    if view_key in COMPOSITE_WIDGET_VIEW_KEYS:
        validate_cloud_composite_financial_metrics(
            display,
            presentation.get("widget_payload"),
        )
    footer = dict(display.footer_raw_cells)
    summary = {
        "record_count": len(details),
        **dict(financial.get("metrics") or {}),
        "financial_revision": display.contract_revision,
        "financial_content_hash": display.contract_hash,
        "visible_detail_count": display.visible_detail_count,
        "detail_amount_key": display.detail_amount_key,
        "detail_amount_total": display.detail_amount_total,
        "native_summary": (
            dict(metadata.get("summary") or {})
            if isinstance(metadata.get("summary"), Mapping)
            else {}
        ),
        "presentation_metadata": {
            key: value for key, value in metadata.items() if key != "financial_contract"
        },
        "widget_payload": (
            dict(presentation.get("widget_payload") or {})
            if isinstance(presentation.get("widget_payload"), Mapping)
            else {}
        ),
    }
    revision = str(response.get("revision") or payload.get("projection_revision") or "")
    if not revision:
        raise ProducerInputError("cloud_view_revision_missing")
    return build_actual_view_evidence(
        view_key=view_key,
        scope_key=scope_key,
        snapshot_response=response,
        manifest_response=manifest_response,
        footer=footer,
        summary=summary,
    )


def _financial_contract_from_view(response: Mapping[str, Any]) -> dict[str, Any]:
    contract = _runtime_presentation_metadata(response).get("financial_contract")
    if not isinstance(contract, Mapping):
        raise ProducerInputError("cloud_view_financial_contract_missing")
    validated = validate_financial_contract(contract)
    if "paid_amount" not in dict(validated.get("metrics") or {}):
        raise ProducerInputError("cloud_view_financial_contract_incomplete")
    return validated


def _financial_records_from_cost_summary(
    response: Mapping[str, Any],
    *,
    revision: int,
) -> list[dict[str, Any]]:
    payload = response.get("payload") if isinstance(response.get("payload"), Mapping) else response
    rows = payload.get("rows") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list) or not rows:
        raise ProducerInputError("cloud_cost_summary_rows_missing")
    records: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, Mapping):
            raise ProducerInputError("cloud_cost_summary_row_invalid")
        values = raw.get("values")
        if not isinstance(values, Mapping):
            raise ProducerInputError("cloud_cost_summary_values_missing")
        identity = str(values.get("summary_project_id") or raw.get("row_key") or "").strip()
        if not identity:
            raise ProducerInputError("cloud_cost_summary_identity_missing")
        dynamic = Decimal(str(values.get("summary_dynamic_cost") or 0))
        paid = Decimal(str(values.get("summary_paid_amount") or 0))
        records.append(
            semantic_record_from_input(
                {
                    "record_identity": f"cost_summary:{identity}",
                    "project": identity,
                    "amount": dynamic,
                    "incurred_cost": values.get("summary_incurred_cost"),
                    "paid_amount": paid,
                    "pending_cost": values.get("summary_pending_cost"),
                    "dynamic_cost": dynamic,
                    "remaining_unpaid": max(dynamic - paid, Decimal("0")),
                    "budget_overrun": values.get("summary_budget_overrun"),
                },
                revision=revision,
            )
        )
    return records


def _semantic_view_from_actual(
    view_key: str,
    actual_view: Mapping[str, Any],
    *,
    revision: int,
) -> dict[str, Any]:
    """Rebuild one native runtime surface instead of cloning cost-summary rows."""

    try:
        surface = rebuild_actual_view_surface(view_key, actual_view)
    except SemanticViewSurfaceError as exc:
        raise ProducerInputError(
            f"cloud_native_view_surface_invalid:{view_key}:{exc.code}"
        ) from exc
    details = [semantic_record_from_input(row, revision=revision) for row in surface["details"]]
    footer_raw = surface["footer"]
    footer: Mapping[str, Any] | list[Any]
    if isinstance(footer_raw, Mapping):
        footer = dict(footer_raw)
    elif isinstance(footer_raw, list):
        footer = [semantic_record_from_input(row, revision=revision) for row in footer_raw]
    else:
        raise ProducerInputError(f"cloud_native_view_footer_invalid:{view_key}")
    summary = dict(surface["summary"])
    return {
        "details": details,
        "footer": footer,
        "summary": summary,
        "revision": str(revision),
        "content_hash": canonical_hash({"details": details, "footer": footer, "summary": summary}),
    }


def _semantic_records_from_cloud_pg(pg: Mapping[str, Any]) -> list[dict[str, Any]]:
    leaves = pg.get("leaf_rows")
    sources = pg.get("source_rows")
    if not isinstance(leaves, list) or not isinstance(sources, list):
        raise ProducerInputError("cloud_semantic_view_source_missing")
    leaves_by_parent: dict[str, list[dict[str, Any]]] = {}
    for raw in leaves:
        if not isinstance(raw, Mapping):
            raise ProducerInputError("cloud_semantic_view_leaf_invalid")
        parent = str(raw.get("parent_stable_identity") or "")
        if not parent:
            raise ProducerInputError("cloud_semantic_view_parent_missing")
        leaves_by_parent.setdefault(parent, []).append(dict(raw))
    records: list[dict[str, Any]] = []
    for raw in sources:
        if not isinstance(raw, Mapping):
            raise ProducerInputError("cloud_semantic_view_source_invalid")
        source_key = str(raw.get("source_key") or "")
        record_key = str(raw.get("record_key") or "")
        identity = f"{source_key}:{record_key}"
        parent_leaves = sorted(
            leaves_by_parent.pop(identity, []),
            key=lambda row: (int(row.get("occurrence") or 0), str(row.get("record_key") or "")),
        )
        if not source_key or not record_key or not parent_leaves:
            raise ProducerInputError("cloud_semantic_view_parent_incomplete")
        records.append(
            semantic_record_from_input(
                {
                    "record_identity": identity,
                    "amount": raw.get("amount"),
                    "project": sorted({str(row.get("project_id") or "") for row in parent_leaves}),
                    "cost_code": sorted({str(row.get("cost_code") or "") for row in parent_leaves}),
                    "contract_attribution": sorted(
                        {
                            str(contract_id)
                            for row in parent_leaves
                            for contract_id in row.get("contract_attribution") or ()
                        }
                    ),
                    "split_result": parent_leaves,
                },
                revision=int(raw.get("revision") or 0),
            )
        )
    if len(records) != SOURCE_TOTAL or leaves_by_parent:
        raise ProducerInputError("cloud_semantic_view_parent_set_mismatch")
    return records


def _semantic_view_records(
    cells: list[Mapping[str, Any]],
    *,
    revision: int,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for cell in cells:
        if str(cell.get("row_id") or "") == "__totals__":
            continue
        records.append(_semantic_view_record(cell, revision=revision))
    if not records:
        raise ProducerInputError("cloud_semantic_view_snapshot_empty")
    return records


def _semantic_view_record(
    cell: Mapping[str, Any],
    *,
    revision: int,
) -> dict[str, Any]:
    row_id = str(cell.get("row_id") or "").strip()
    metric = str(cell.get("metric") or "").strip()
    if not row_id or not metric:
        raise ProducerInputError("cloud_semantic_view_cell_invalid")
    value = normalize_display_decimal_text(cell.get("value"))
    semantic: dict[str, Any] = {
        "record_identity": f"{row_id}:{metric}",
        "amount": value,
    }
    if "incurred" in metric and "unincurred" not in metric:
        semantic["incurred_cost"] = value
    elif "paid" in metric:
        semantic["paid_amount"] = value
    elif "pending" in metric or "unincurred" in metric:
        semantic["pending_cost"] = value
    elif "dynamic" in metric:
        semantic["dynamic_cost"] = value
    elif "remaining" in metric:
        semantic["remaining_unpaid"] = value
    elif "overrun" in metric:
        semantic["budget_overrun"] = value
    return semantic_record_from_input(semantic, revision=revision)


def _semantic_view_footer(
    cells: list[Mapping[str, Any]],
    *,
    revision: int,
) -> list[dict[str, Any]]:
    footer: list[dict[str, Any]] = []
    metrics: set[str] = set()
    for cell in cells:
        if str(cell.get("row_id") or "") != "__totals__":
            continue
        metric = str(cell.get("metric") or "").strip()
        if not metric or metric in metrics:
            raise ProducerInputError("cloud_semantic_view_footer_invalid")
        metrics.add(metric)
        footer.append(_semantic_view_record(cell, revision=revision))
    if not footer:
        raise ProducerInputError("cloud_semantic_view_footer_missing")
    return footer


def _semantic_master_view(
    view_key: str,
    fixture_records: Mapping[str, list[Mapping[str, Any]]],
    *,
    project_id: str,
    revision: int,
) -> dict[str, Any]:
    fixture_id = _MASTER_VIEW_FIXTURE_IDS[view_key]
    raw_details = fixture_records.get(fixture_id)
    if not isinstance(raw_details, list) or not raw_details:
        raise ProducerInputError(f"cloud_master_view_fixture_missing:{view_key}")
    details = []
    for raw in raw_details:
        if not isinstance(raw, Mapping) or set(raw) != set(SEMANTIC_COMPARISON_FIELDS):
            raise ProducerInputError(f"cloud_master_view_fixture_invalid:{view_key}")
        if view_key == "contract_ledger" and str(raw.get("project") or "").strip() != project_id:
            continue
        details.append(dict(raw))
    if view_key == "contract_ledger" and not details:
        raise ProducerInputError("cloud_contract_view_scope_empty")
    details.sort(key=lambda row: str(row["record_identity"]))
    footer: Mapping[str, Any] | list[Any]
    summary: dict[str, Any] = {"record_count": len(details)}
    if view_key == "contract_ledger":
        amount = format(
            sum(
                (
                    _decimal_value(
                        row.get("amount"),
                        error_code="cloud_contract_ledger_amount_invalid",
                    )
                    for row in details
                ),
                Decimal("0"),
            ),
            "f",
        )
        footer = {"amount": amount}
        summary["amount"] = amount
    else:
        footer = []
    return {
        "details": details,
        "footer": footer,
        "summary": summary,
        "revision": str(revision),
        "content_hash": canonical_hash({"details": details, "footer": footer, "summary": summary}),
    }


def _cloud_view_oracle_cells(
    *,
    producer: Mapping[str, Any],
    projection_rows: list[Mapping[str, Any]],
    project_id: str,
    failure_output_path: Path | None = None,
) -> dict[str, Any]:
    canonical = producer.get("canonical_raw")
    database = producer.get("legacy_oracle_db")
    if not isinstance(canonical, Mapping) or not isinstance(database, Mapping):
        raise ProducerInputError("cloud_view_oracle_binding_missing")
    calculation_root, calculation_identity = _bound_oracle_root(
        producer,
        binding_key="calculation_root",
        profile_id="calculation_2_2_0_p1",
    )
    artifact_path = Path(str(canonical.get("path") or ""))
    load_canonical_input(artifact_path, str(canonical.get("sha256") or ""))
    with tempfile.TemporaryDirectory(prefix="costflow-cloud-view-oracle-") as temp_dir:
        temp = Path(temp_dir)
        db_path = copy_bound_sqlite_triplet(database, temp / "bound-oracle")
        projection_path = temp / "projection.json"
        with projection_path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write('{"rows":[')
            for index, row in enumerate(projection_rows):
                if index:
                    stream.write(",")
                json.dump(
                    dict(row),
                    stream,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    default=str,
                )
            stream.write("]}\n")
        output_path = temp / "view-cells.json"
        completed = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "phase9_semantic_parity_legacy_adapter.py"),
                "--cloud-view-worker",
                "--artifact",
                str(artifact_path),
                "--legacy-db",
                str(db_path),
                "--oracle-root",
                str(calculation_root),
                "--project-id",
                project_id,
                "--projection",
                str(projection_path),
                "--output",
                str(output_path),
            ],
            cwd=calculation_root,
            check=False,
            capture_output=True,
            timeout=7200,
        )
        if completed.returncode != 0 or not output_path.is_file():
            outcome = safe_subprocess_evidence(
                "cloud_view_oracle",
                stage="view_snapshot",
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )
            if failure_output_path is not None:
                _write_failure_output(
                    failure_output_path,
                    {
                        "schema_version": SCHEMA_VERSION,
                        "ready": False,
                        "error_code": "cloud_view_oracle_execution_failed",
                        "execution_failure": outcome,
                    },
                )
            raise _producer_failure(
                "cloud_view_oracle_execution_failed",
                outcome=outcome,
            )
        payload = json.loads(output_path.read_text(encoding="utf-8"))
    cells = payload.get("view_amount_cells") if isinstance(payload, Mapping) else None
    if not isinstance(cells, Mapping) or set(cells) != set(_CALCULATION_VIEW_KEYS):
        raise ProducerInputError("cloud_view_oracle_output_invalid")
    normalized_cells: dict[str, list[dict[str, Any]]] = {}
    for view in _CALCULATION_VIEW_KEYS:
        rows = cells.get(view)
        if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
            raise ProducerInputError("cloud_view_oracle_output_invalid")
        normalized_cells[view] = [dict(row) for row in rows]
    return {
        "view_amount_cells": normalized_cells,
        "widget_oracles": payload.get("widget_oracles"),
        "cost_code_display_oracle": payload.get("cost_code_display_oracle"),
        "calculation_identity": calculation_identity,
        "calculation_root": str(calculation_root),
    }


def _semantic_cloud_views(
    *,
    pg: Mapping[str, Any],
    raw_views: Mapping[str, Mapping[str, Any]],
    runtime_views: Mapping[str, Mapping[str, Any]],
    actual_views: Mapping[str, Mapping[str, Any]],
    oracle_bundle: Mapping[str, Any],
    master_fixture_records: Mapping[str, list[Mapping[str, Any]]],
    project_id: str,
) -> dict[str, dict[str, Any]]:
    source_records = _semantic_records_from_cloud_pg(pg)
    source_revision = max(int(row["revision"]) for row in source_records)
    views = build_reference_views(source_records, revision=source_revision)
    oracle_cells = oracle_bundle.get("view_amount_cells")
    if not isinstance(oracle_cells, Mapping):
        raise ProducerInputError("cloud_view_oracle_cells_missing")
    for view in _CALCULATION_VIEW_KEYS:
        cells = list(oracle_cells.get(view) or ())
        details = _semantic_view_records(
            cells,
            revision=source_revision,
        )
        summary = {"record_count": len(details)}
        footer = _semantic_view_footer(cells, revision=source_revision)
        views[view] = {
            "details": details,
            "footer": footer,
            "summary": summary,
            "revision": str(source_revision),
            "content_hash": canonical_hash(
                {"details": details, "footer": footer, "summary": summary}
            ),
        }
    views["project_budget"] = _project_budget_view_evidence(raw_views["project_budget"])
    for view in _MASTER_VIEW_FIXTURE_IDS:
        views[view] = _semantic_master_view(
            view,
            master_fixture_records,
            project_id=project_id,
            revision=source_revision,
        )
    finance_contracts = {
        view: _financial_contract_from_view(runtime_views[view]) for view in _FINANCE_VIEW_KEYS
    }
    authority_contract = finance_contracts["cost_summary"]
    if any(contract != authority_contract for contract in finance_contracts.values()):
        raise ProducerInputError("cloud_view_financial_contract_mismatch")
    finance_records = _financial_records_from_cost_summary(
        runtime_views["cost_summary"],
        revision=source_revision,
    )
    finance_summary = {
        "record_count": len(finance_records),
        **dict(authority_contract["metrics"]),
    }
    details = [dict(record) for record in finance_records]
    footer = dict(authority_contract["metrics"])
    views["cost_summary"] = {
        "details": details,
        "footer": footer,
        "summary": finance_summary,
        "revision": str(source_revision),
        "content_hash": canonical_hash(
            {
                "details": details,
                "footer": footer,
                "summary": finance_summary,
            }
        ),
    }
    for view in ("supplier", "payment", "metrics", "cost_report", "off_process_cost"):
        actual_view = actual_views.get(view)
        if not isinstance(actual_view, Mapping):
            raise ProducerInputError(f"cloud_native_view_missing:{view}")
        views[view] = _semantic_view_from_actual(
            view,
            actual_view,
            revision=source_revision,
        )
    calculation_identity = oracle_bundle.get("calculation_identity")
    calculation_root = oracle_bundle.get("calculation_root")
    if not isinstance(calculation_identity, Mapping) or not calculation_root:
        raise ProducerInputError("cloud_view_oracle_identity_missing")
    _bind_widget_oracles(
        views,
        oracle_bundle.get("widget_oracles"),
        calculation_identity=calculation_identity,
        calculation_root=str(calculation_root),
    )
    _bind_cost_code_display_oracle(
        views["cost_code"],
        oracle_bundle.get("cost_code_display_oracle"),
        calculation_identity=calculation_identity,
        calculation_root=str(calculation_root),
    )
    return views


def _response_payload(response: Mapping[str, Any]) -> Any:
    return response.get("payload") if "payload" in response else response


def _selected(row: Mapping[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: row.get(field) for field in fields}


def _approved_leaf_vendor_groups(
    leaf_rows: list[Mapping[str, Any]],
    *,
    active_project_ids: list[str],
) -> list[tuple[str, list[Mapping[str, Any]]]]:
    """Group the approved recognition leaf membership before view-only filtering."""

    active_projects = {str(value) for value in active_project_ids if str(value)}
    allowed_project_states = {
        "confirmed",
        "suggested",
        "manual_override",
        "user",
    }
    by_name: dict[str, list[Mapping[str, Any]]] = {}
    for row in sorted(
        leaf_rows,
        key=lambda item: (
            int((item.get("other_attribution") or {}).get("record_id") or 0),
            int(item.get("occurrence") or 0),
            str(item.get("leaf_identity") or ""),
        ),
    ):
        recognition_rule = row.get("recognition_rule")
        project_state = (
            str(recognition_rule.get("project") or "")
            if isinstance(recognition_rule, Mapping)
            else ""
        )
        if (
            str(row.get("project_id") or "") not in active_projects
            or project_state not in allowed_project_states
        ):
            continue
        attribution = row.get("vendor_attribution")
        if not isinstance(attribution, Mapping):
            raise ProducerInputError("cloud_vendor_binding_attribution_invalid")
        vendor_name = str(attribution.get("vendor_name") or "").strip()
        by_name.setdefault(vendor_name or "(空收款单位)", []).append(row)

    grouped: list[tuple[str, list[Mapping[str, Any]]]] = []
    for children in by_name.values():
        attribution = children[0].get("vendor_attribution")
        if not isinstance(attribution, Mapping):
            raise ProducerInputError("cloud_vendor_binding_attribution_invalid")
        vendor_id = str(attribution.get("vendor_id") or "").strip()
        if vendor_id:
            grouped.append((vendor_id, children))
    return grouped


def _cloud_master_fixture_records(
    *,
    view_responses: Mapping[str, Mapping[str, Any]],
    project_response: Mapping[str, Any],
    vendor_response: Mapping[str, Any],
    leaf_rows: list[Mapping[str, Any]],
    active_project_ids: list[str],
    excluded_off_process_ids: tuple[str, ...] = (),
    excluded_vendor_ids: tuple[str, ...] = (),
) -> dict[str, list[dict[str, Any]]]:
    """Normalize actual HTTP readback for the eight master/view fixtures."""
    project_payload = _response_payload(project_response)
    vendor_payload = _response_payload(vendor_response)
    if not isinstance(project_payload, list) or not all(
        isinstance(row, Mapping) for row in project_payload
    ):
        raise ProducerInputError("cloud_project_master_payload_invalid")
    if not isinstance(vendor_payload, list) or not all(
        isinstance(row, Mapping) for row in vendor_payload
    ):
        raise ProducerInputError("cloud_vendor_master_payload_invalid")
    project_master_inputs = []
    for raw in project_payload:
        row = dict(raw)
        project_id = str(row.get("project_uid") or "")
        revision = row.get("revision")
        project_master_inputs.append(
            {
                "record_identity": project_id,
                "project": project_id,
                "split_result": {
                    "project_id": project_id,
                    "project_name": row.get("project_name") or "",
                    "is_sub_row": "" if not row.get("explicit_parent_uid") else "子行",
                },
                "revision": revision,
                "deleted": False,
            }
        )

    vendor_inputs = []
    vendor_revisions: dict[str, Any] = {}
    for raw in vendor_payload:
        row = dict(raw)
        vendor_id = str(row.get("vendor_uid") or "")
        revision = row.get("revision")
        vendor_revisions[vendor_id] = revision
        vendor_inputs.append(
            {
                "record_identity": vendor_id,
                "split_result": {
                    "vendor_id": vendor_id,
                    "vendor_name": row.get("vendor_name") or "",
                    "scope_of_work": row.get("scope_of_work") or "",
                },
                "revision": revision,
                "deleted": False,
            }
        )

    project_info = _response_payload(view_responses["project_info"])
    project_info_rows = project_info.get("rows") if isinstance(project_info, Mapping) else None
    if not isinstance(project_info_rows, list):
        raise ProducerInputError("cloud_project_info_rows_invalid")
    project_area_inputs = []
    for raw in project_info_rows:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("values"), Mapping):
            raise ProducerInputError("cloud_project_info_row_invalid")
        row = dict(raw)
        values = dict(row["values"])
        project_id = str(values.get("project_id") or row.get("row_key") or "")
        project_area_inputs.append(
            {
                "record_identity": project_id,
                "project": project_id,
                "split_result": {
                    "project_id": project_id,
                    **_selected(values, PROJECT_AREA_PARITY_FIELDS),
                },
                "revision": row.get("profile_revision"),
                "deleted": False,
            }
        )
    project_info_by_id = {
        str(row["values"].get("project_id") or row.get("row_key") or ""): dict(row["values"])
        for row in project_info_rows
        if isinstance(row, Mapping) and isinstance(row.get("values"), Mapping)
    }
    for row in project_master_inputs:
        project_id = str(row["record_identity"])
        values = project_info_by_id.get(project_id)
        if values is None:
            raise ProducerInputError("cloud_project_master_info_missing")
        if not row["split_result"]["is_sub_row"]:
            row["split_result"]["is_sub_row"] = values.get("is_sub_row") or ""

    code_payload = _response_payload(view_responses["cost_code_dict"])
    code_rows = code_payload.get("rows") if isinstance(code_payload, Mapping) else None
    if not isinstance(code_rows, list):
        raise ProducerInputError("cloud_cost_code_dict_rows_invalid")
    code_inputs = []
    for raw in code_rows:
        row = dict(raw)
        if str(row.get("source") or "") == "semantic_parity":
            continue
        code = str(row.get("code") or row.get("row_key") or "")
        code_inputs.append(
            {
                "record_identity": code,
                "cost_code": code,
                "split_result": _selected(
                    row,
                    (
                        "code",
                        "description",
                        "desc_zh",
                        "scope_en",
                        "scope_zh",
                        "level",
                        "sort_index",
                        "source",
                    ),
                ),
                "revision": row.get("revision"),
                "deleted": False,
            }
        )

    contract_payload = _response_payload(view_responses["contract_ledger"])
    contracts = contract_payload.get("contracts") if isinstance(contract_payload, Mapping) else None
    lines = contract_payload.get("lines") if isinstance(contract_payload, Mapping) else None
    if not isinstance(contracts, list) or not isinstance(lines, list):
        raise ProducerInputError("cloud_contract_ledger_rows_invalid")
    lines_by_contract: dict[str, list[dict[str, Any]]] = {}
    for raw in lines:
        line = _selected(
            dict(raw),
            (
                "id",
                "contract_id",
                "project_id",
                "scope_cost_code",
                "split_amount",
                "revision",
            ),
        )
        lines_by_contract.setdefault(str(line.get("contract_id") or ""), []).append(line)
    contract_inputs = []
    for raw in contracts:
        contract = dict(raw)
        contract_id = str(contract.get("id") or contract.get("row_key") or "")
        contract_lines = sorted(
            lines_by_contract.get(contract_id, []), key=lambda row: str(row.get("id") or "")
        )
        contract_inputs.append(
            {
                "record_identity": contract_id,
                "project": str(contract.get("project_id") or ""),
                "cost_code": sorted(
                    str(line.get("scope_cost_code") or "") for line in contract_lines
                ),
                "amount": contract.get("contract_amount") or 0,
                "contract_attribution": [contract_id],
                "split_result": {
                    "contract": _selected(
                        contract,
                        (
                            "id",
                            "project_id",
                            "contract_no",
                            "contract_name",
                            "vendor_id",
                            "vendor_name",
                            "contract_amount",
                            "signed_date",
                            "remark",
                            "contract_kind",
                            "contracting_method",
                            "award_status",
                            "attachment_url",
                            "preview_url",
                            "download_url",
                        ),
                    ),
                    "lines": contract_lines,
                },
                "revision": contract.get("revision"),
                "deleted": False,
            }
        )

    off_process_payload = _response_payload(view_responses["off_process_cost"])
    off_process_rows = (
        off_process_payload.get("rows") if isinstance(off_process_payload, Mapping) else None
    )
    if not isinstance(off_process_rows, list):
        raise ProducerInputError("cloud_off_process_cost_rows_invalid")
    off_process_inputs = []
    excluded_off_process = {str(value) for value in excluded_off_process_ids}
    for raw in off_process_rows:
        row = dict(raw)
        raw_json = row.get("raw_json")
        if raw_json is not None:
            metadata = _json_object(
                raw_json,
                error_code="cloud_off_process_cost_raw_json_invalid",
            )
            if str(metadata.get("source_window") or "") == "semantic_parity":
                continue
        identity = str(row.get("off_process_cost_id") or row.get("id") or "")
        if identity in excluded_off_process:
            continue
        off_process_inputs.append(
            {
                "record_identity": identity,
                "project": str(row.get("project_id") or row.get("project_name") or ""),
                "cost_code": str(row.get("cost_code") or ""),
                "amount": row.get("amount") or 0,
                "paid_amount": row.get("op_paid_amount") or 0,
                "split_result": _selected(
                    row,
                    (
                        "project_name",
                        "cost_code",
                        "amount",
                        "cost_item",
                        "cost_desc",
                        "vendor_id",
                        "payee",
                        "pay_date",
                        "include_in_dynamic",
                        "project_id",
                    ),
                ),
                "revision": row.get("revision"),
                "deleted": False,
            }
        )

    recognition_inputs = []
    excluded_vendors = {str(value) for value in excluded_vendor_ids}
    for vendor_id, children in _approved_leaf_vendor_groups(
        leaf_rows,
        active_project_ids=active_project_ids,
    ):
        if vendor_id in excluded_vendors:
            continue
        if vendor_id not in vendor_revisions:
            raise ProducerInputError("cloud_vendor_recognition_master_missing")
        attribution = children[0]["vendor_attribution"]
        exact_amount = approved_money_aggregate(row.get("amount") for row in children)
        display_amount = float(exact_amount)
        recognition_inputs.append(
            {
                "record_identity": vendor_id,
                "amount": format(exact_amount, "f"),
                "split_result": {
                    "vendor_id": vendor_id,
                    "vendor_name": attribution.get("vendor_name") or "",
                    "flow_count": len(children),
                    "split_amount": display_amount,
                },
                "revision": vendor_revisions[vendor_id],
                "deleted": False,
            }
        )

    return {
        "import.contract_ledger.v1": normalize_fixture_semantic_records(
            "import.contract_ledger.v1", contract_inputs
        ),
        "import.cost_code_dict.v1": normalize_fixture_semantic_records(
            "import.cost_code_dict.v1", code_inputs
        ),
        "import.off_process_cost.v1": normalize_fixture_semantic_records(
            "import.off_process_cost.v1", off_process_inputs, allow_empty=True
        ),
        "import.project_area.v1": normalize_fixture_semantic_records(
            "import.project_area.v1", project_area_inputs
        ),
        "import.project_master.v1": normalize_fixture_semantic_records(
            "import.project_master.v1", project_master_inputs
        ),
        "import.vendor_master.v1": normalize_fixture_semantic_records(
            "import.vendor_master.v1", vendor_inputs
        ),

        "recognition.vendor.v1": normalize_fixture_semantic_records(
            "recognition.vendor.v1", recognition_inputs
        ),
    }


def _project_budget_view_evidence(response: Mapping[str, Any]) -> dict[str, Any]:
    payload = response.get("payload") if isinstance(response.get("payload"), Mapping) else response
    project_id = str(payload.get("project_id") or "").strip()
    versions = payload.get("versions")
    tabs = payload.get("tabs")
    if not isinstance(versions, list) or not all(isinstance(item, Mapping) for item in versions):
        raise ProducerInputError("cloud_project_budget_versions_invalid")
    if not isinstance(tabs, list) or not all(isinstance(item, Mapping) for item in tabs):
        raise ProducerInputError("cloud_project_budget_tabs_invalid")
    return normalize_project_budget_view(
        project_id=project_id,
        versions=versions,
        tabs=tabs,
    )


def _semantic_records(response: Mapping[str, Any], *, source: str) -> list[dict[str, Any]]:
    records = response.get("semantic_records")
    if records is None:
        authoritative = response.get("authoritative")
        if isinstance(authoritative, Mapping):
            raw = _json_object(
                authoritative.get("raw_json"),
                error_code=f"cloud_semantic_raw_json_invalid:{source}",
            )
            semantic = raw.get("semantic_parity")
            if isinstance(semantic, Mapping):
                records = [
                    semantic_record_from_input(
                        semantic,
                        revision=int(
                            response.get("revision") or authoritative.get("revision") or 0
                        ),
                        deleted=bool(authoritative.get("is_deleted", 0)),
                    )
                ]
            else:
                records = [authoritative]
        else:
            records = authoritative if isinstance(authoritative, list) else [authoritative]
    if (
        not isinstance(records, list)
        or not records
        or not all(isinstance(item, Mapping) for item in records)
    ):
        raise ProducerInputError(f"cloud_semantic_records_missing:{source}")
    normalized = [dict(item) for item in records]
    for record in normalized:
        missing = [field for field in SEMANTIC_COMPARISON_FIELDS if field not in record]
        if missing:
            raise ProducerInputError(f"cloud_semantic_record_fields_missing:{source}:{missing[0]}")
    return normalized


def _resolve_fixed_evidence(selector: tuple[str, ...], runtime: Mapping[str, Any]) -> Any:
    kind = selector[0]
    if kind == "view_details":
        value = runtime["view"][selector[1]]["details"]
    elif kind == "view":
        value = runtime["view"][selector[1]]
    elif kind == "operation":
        value = runtime["operation"][selector[1]]
    elif kind == "operation_pair":
        value = [runtime["operation"][selector[1]], runtime["operation"][selector[2]]]
    elif kind == "postgres":
        value = runtime["postgres"][selector[1]]
        if len(selector) == 3:
            value = value[selector[2]]
    else:  # pragma: no cover - tracked constant corruption
        raise ProducerInputError("tracked_rule_selector_invalid")
    if value in (None, "", [], {}):
        raise ProducerInputError("tracked_rule_evidence_empty")
    return value


def _producer_label(selector: tuple[str, ...]) -> str:
    if selector[0].startswith("view"):
        return (
            f"GET:{CLOUD_RUNTIME_SNAPSHOT_MANIFEST_PATH}"
            f"+GET:{CLOUD_RUNTIME_SNAPSHOT_PATH}"
            f":{selector[1]}"
        )
    if selector[0].startswith("operation"):
        return f"{CLOUD_OPERATION_METHOD}:{CLOUD_OPERATION_PATH}"
    return "postgresql:tracked_readback"


def _select_contract_target(dsn: str, *, project_id: str) -> str:
    clean_project_id = str(project_id or "").strip()
    if not clean_project_id:
        raise ProducerInputError("contract_authoritative_project_missing")
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select leaf.row_id
            from business_flow_projection_leaf_rows leaf
            join source_transactions source
              on source.source_key=leaf.source_key and source.record_key=leaf.record_key
            join business_project_rollup_rows rollup
              on rollup.org_id=leaf.org_id
             and rollup.project_id=leaf.recognized_project_id
            left join cloud_contract_row_overrides override
              on override.org_id=leaf.org_id and override.row_id=leaf.row_id
            left join business_revisions revision
              on revision.entity_key='contract_row_override:' || leaf.row_id
            where leaf.org_id='local' and leaf.is_leaf=true
              and coalesce(source.is_deleted,0)=0
              and leaf.recognized_project_id=%s
              and override.row_id is null
              and revision.entity_key is null
            order by leaf.source_key,leaf.record_key,leaf.sort_order,leaf.row_id
            limit 1""",
            (clean_project_id,),
        )
        row = cur.fetchone()
    row_id = str((row or {}).get("row_id") or "").strip()
    if not row_id:
        raise ProducerInputError("contract_authoritative_row_missing")
    return row_id


def _contract_base_revisions(
    dsn: str, *, contract_row_id: str, contract_ids: list[str]
) -> dict[str, int]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    keys = [
        *(f"contract_ledger:{contract_id}" for contract_id in contract_ids),
        f"contract_row_override:{contract_row_id}",
    ]
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select entity_key,revision from business_revisions
            where entity_key=any(%s::text[])""",
            (keys,),
        )
        revisions = {str(row["entity_key"]): int(row["revision"]) for row in cur.fetchall()}
        cur.execute(
            """select id,revision from cloud_contract_ledger
            where org_id='local' and id=any(%s::text[])
              and coalesce(is_deleted,0)=0""",
            (contract_ids,),
        )
        for row in cur.fetchall():
            key = f"contract_ledger:{row['id']}"
            revisions[key] = max(revisions.get(key, 0), int(row["revision"]))
    return {key: revisions.get(key, 0) for key in keys}


def _read_contract_target(dsn: str, *, contract_row_id: str) -> dict[str, Any]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select leaf.row_id,leaf.source_key,leaf.record_key,
            leaf.recognized_project_id,leaf.recognized_cost_code,leaf.output_revision,
            source.raw_json,source.is_deleted as source_is_deleted,
            coalesce(override.contract_ids_json,attribution.contract_ids_json,'[]')
              as contract_ids_json,
            coalesce(override.revision,0) as contract_revision,
            rollup.values as rollup_values
            from business_flow_projection_leaf_rows leaf
            join source_transactions source
              on source.source_key=leaf.source_key and source.record_key=leaf.record_key
            join cloud_contract_row_overrides override
              on override.org_id=leaf.org_id and override.row_id=leaf.row_id
             and coalesce(override.is_deleted,0)=0
            left join business_contract_attribution_rows attribution
              on attribution.org_id=leaf.org_id and attribution.row_id=leaf.row_id
            join business_project_rollup_rows rollup
              on rollup.org_id=leaf.org_id
             and rollup.project_id=leaf.recognized_project_id
            where leaf.org_id='local' and leaf.is_leaf=true and leaf.row_id=%s
              and coalesce(source.is_deleted,0)=0""",
            (contract_row_id,),
        )
        row = dict(cur.fetchone() or {})
    if not row:
        raise ProducerInputError("contract_authoritative_readback_missing")
    return row


def _cleanup_contract_operation_fixture(
    dsn: str,
    *,
    contract_row_id: str,
    contract_ids: list[str],
) -> dict[str, int]:
    """Remove only the run-created override and synthetic contract rows."""

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """delete from business_contract_attribution_rows attribution
            where attribution.org_id='local' and exists (
              select 1
              from jsonb_array_elements_text(
                coalesce(nullif(attribution.contract_ids_json,''),'[]')::jsonb
              ) as contract_id(value)
              where contract_id.value=any(%s::text[])
            )""",
            (contract_ids,),
        )
        attribution_rows = int(cur.rowcount)
        cur.execute(
            """delete from cloud_contract_row_overrides
            where org_id='local' and row_id=%s
              and coalesce(
                coalesce(nullif(raw_json,''),'{}')::jsonb->>'source_window',''
              )='semantic_parity'""",
            (contract_row_id,),
        )
        override_rows = int(cur.rowcount)
        cur.execute(
            """delete from cloud_contract_ledger_lines
            where org_id='local' and contract_id=any(%s::text[])
              and coalesce(
                coalesce(nullif(raw_json,''),'{}')::jsonb->>'source_window',''
              )='semantic_parity'""",
            (contract_ids,),
        )
        line_rows = int(cur.rowcount)
        cur.execute(
            """delete from cloud_contract_ledger
            where org_id='local' and id=any(%s::text[])
              and contract_name=id
              and coalesce(nullif(raw_json,''),'{}')::jsonb='{}'::jsonb""",
            (contract_ids,),
        )
        contract_rows = int(cur.rowcount)
        cur.execute(
            """delete from business_revisions
            where entity_key=any(%s::text[])
              and (
                entity_key=%s
                or entity_key like 'contract_ledger:semantic-%%'
              )""",
            (
                [
                    f"contract_row_override:{contract_row_id}",
                    *(f"contract_ledger:{contract_id}" for contract_id in contract_ids),
                ],
                f"contract_row_override:{contract_row_id}",
            ),
        )
        revision_rows = int(cur.rowcount)
        cur.execute(
            """select
              (select count(*) from cloud_contract_row_overrides
                where org_id='local' and row_id=%s
                  and coalesce(
                    coalesce(nullif(raw_json,''),'{}')::jsonb->>'source_window',''
                  )='semantic_parity') as override_rows,
              (select count(*) from cloud_contract_ledger_lines
                where org_id='local' and contract_id=any(%s::text[])
                  and coalesce(
                    coalesce(nullif(raw_json,''),'{}')::jsonb->>'source_window',''
                  )='semantic_parity') as contract_line_rows,
              (select count(*) from cloud_contract_ledger
                where org_id='local' and id=any(%s::text[])
                  and contract_name=id
                  and coalesce(nullif(raw_json,''),'{}')::jsonb='{}'::jsonb) as contract_rows,
              (select count(*) from business_revisions
                where entity_key=any(%s::text[])
                  and (entity_key=%s or entity_key like 'contract_ledger:semantic-%%'))
                as revision_rows""",
            (
                contract_row_id,
                contract_ids,
                contract_ids,
                [
                    f"contract_row_override:{contract_row_id}",
                    *(f"contract_ledger:{contract_id}" for contract_id in contract_ids),
                ],
                f"contract_row_override:{contract_row_id}",
            ),
        )
        remaining = dict(cur.fetchone() or {})
        connection.commit()
    remaining_fields = {
        "override_rows",
        "contract_line_rows",
        "contract_rows",
        "revision_rows",
    }
    if set(remaining) != remaining_fields or any(
        int(remaining.get(field) or 0) != 0 for field in remaining_fields
    ):
        raise ProducerInputError("contract_fixture_cleanup_incomplete")
    return {
        "attribution_rows": attribution_rows,
        "override_rows": override_rows,
        "contract_line_rows": line_rows,
        "contract_rows": contract_rows,
        "revision_rows": revision_rows,
    }


def _source_partition_evidence(rows: list[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[tuple[str, int]]] = {}
    for row in rows:
        source_key = str(row.get("source_key") or "").strip()
        record_key = str(row.get("record_key") or "").strip()
        if not source_key or not record_key:
            raise ProducerInputError("cloud_source_identity_missing")
        grouped.setdefault(source_key, []).append((record_key, int(row.get("revision") or 0)))
    evidence: dict[str, dict[str, Any]] = {}
    for source_key, records in sorted(grouped.items()):
        ordered = sorted(records)
        payload = "\x1e".join(f"{record_key}\x1f{revision}" for record_key, revision in ordered)
        evidence[source_key] = {
            "row_count": len(ordered),
            "content_hash": hashlib.sha256(payload.encode()).hexdigest(),
        }
    return evidence


def _pg_evidence_row(row: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    for key, value in normalized.items():
        if not isinstance(value, datetime):
            continue
        if value.tzinfo is not None:
            value = value.astimezone(UTC)
        normalized[key] = value.isoformat(timespec="microseconds").replace("+00:00", "Z")
    return normalized


def _read_run_jobs(cur: Any, *, run_id: str) -> list[dict[str, Any]]:
    cur.execute(
        """select job_id,operation_id,job_type,status,output_revision,
        attempts,max_attempts,not_before,cancel_requested_at
        from business_compute_jobs
        where operation_id=%s or operation_id like %s
        order by created_at,job_id""",
        (run_id, f"{run_id}:%"),
    )
    return [_pg_evidence_row(row) for row in cur.fetchall()]


def _run_job_identities(jobs: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    identities: dict[tuple[str, str], str] = {}
    for row in jobs:
        logical_key = (
            str(row.get("operation_id") or ""),
            str(row.get("job_type") or ""),
        )
        job_id = str(row.get("job_id") or "")
        if not all((*logical_key, job_id)):
            raise ProducerInputError("cloud_postgres_job_identity_invalid")
        existing = identities.setdefault(logical_key, job_id)
        if existing != job_id:
            raise ProducerInputError("cloud_postgres_duplicate_job")
    return identities


def _merge_run_job_identities(
    known: dict[tuple[str, str], str],
    jobs: list[dict[str, Any]],
) -> None:
    for logical_key, job_id in _run_job_identities(jobs).items():
        existing = known.setdefault(logical_key, job_id)
        if existing != job_id:
            raise ProducerInputError("cloud_postgres_duplicate_job")


def _wait_for_run_jobs(
    cur: Any,
    *,
    run_id: str,
    timeout_seconds: float | None = None,
    poll_seconds: float = _RUN_JOB_POLL_SECONDS,
) -> list[dict[str, Any]]:
    """Wait only for this semantic run's jobs and preserve strict terminal checks."""
    jobs = _read_run_jobs(cur, run_id=run_id)
    if not jobs:
        return []
    known_job_ids = _run_job_identities(jobs)
    wait_budget = (
        _RUN_JOB_WAIT_TIMEOUT_SECONDS if timeout_seconds is None else max(0.0, timeout_seconds)
    )
    deadline = time.monotonic() + wait_budget
    while True:
        waiting = False
        for row in jobs:
            state = str(row.get("status") or "")
            if state == "succeeded":
                if int(row.get("output_revision") or 0) < 1:
                    raise ProducerInputError("cloud_postgres_jobs_not_terminal")
                continue
            if state in _RUN_JOB_ACTIVE_STATES:
                waiting = True
                continue
            if state == "failed":
                attempts = int(row.get("attempts") or 0)
                max_attempts = int(row.get("max_attempts") or 0)
                if attempts < max_attempts and row.get("cancel_requested_at") in {None, ""}:
                    waiting = True
                    continue
                raise ProducerInputError("cloud_postgres_jobs_not_terminal")
            if state in _RUN_JOB_TERMINAL_FAILURE_STATES:
                raise ProducerInputError("cloud_postgres_jobs_not_terminal")
            raise ProducerInputError("cloud_postgres_jobs_not_terminal")
        if not waiting:
            return jobs
        remaining_seconds = deadline - time.monotonic()
        if remaining_seconds <= 0:
            raise ProducerInputError("cloud_postgres_jobs_timeout")
        time.sleep(min(max(0.0, poll_seconds), remaining_seconds))
        jobs = _read_run_jobs(cur, run_id=run_id)
        if not jobs:
            raise ProducerInputError("cloud_postgres_execution_incomplete")
        _merge_run_job_identities(known_job_ids, jobs)


def _wait_for_operation_jobs(dsn: str, *, run_id: str) -> list[dict[str, Any]]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        return _wait_for_run_jobs(cur, run_id=run_id)


def _read_operation_jobs(dsn: str, *, run_id: str) -> list[dict[str, Any]]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        return _read_run_jobs(cur, run_id=run_id)


def _assert_clean_fixture_scope(dsn: str) -> None:
    """Fail closed when a prior semantic run leaked into the production-parity scope."""
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select
              (select count(*) from source_transactions
               where source_key like %s) as source_rows,
              (select count(*) from cloud_contract_row_overrides
               where org_id='local'
                 and coalesce(nullif(raw_json,''),'{}')::jsonb->>'source_window'
                     ='semantic_parity') as contract_overrides,
              (select count(*) from cloud_contract_ledger
               where org_id='local' and id like 'semantic-%%') as contracts,
              (select count(*) from cloud_off_process_cost
               where org_id='local'
                 and coalesce(nullif(raw_json,''),'{}')::jsonb->>'source_window'
                     ='semantic_parity') as off_process_rows,
              (select count(*) from cloud_cost_code_dict
               where org_id='local'
                 and source in ('semantic_parity','golden_scenario'))
                as cost_code_rows,
              (select count(*) from cloud_cost_snapshots snapshot
               where snapshot.org_id='local' and exists (
                 select 1 from business_compute_jobs job
                 where job.job_id=coalesce(
                   coalesce(nullif(snapshot.snapshot_json,''),'{}')::jsonb
                     ->>'captured_by_job_id',''
                 )
                   and job.operation_id like 'semantic-%%:baseline:%%'
               )) as cost_report_rows""",
            (f"{_SEMANTIC_FIXTURE_SOURCE_PREFIX}%",),
        )
        counts = dict(cur.fetchone() or {})
    if any(
        int(counts.get(field) or 0)
        for field in (
            "source_rows",
            "contract_overrides",
            "contracts",
            "off_process_rows",
            "cost_code_rows",
            "cost_report_rows",
        )
    ):
        raise ProducerInputError("stale_semantic_fixture_contamination")


def _cleanup_off_process_operation_fixtures(
    dsn: str,
    *,
    parent_ids: list[str],
) -> dict[str, int]:
    """Remove only off-process rows created by this semantic producer run."""
    clean_ids = sorted({str(value).strip() for value in parent_ids if str(value).strip()})
    if not clean_ids:
        return {"payment_rows": 0, "parent_rows": 0}
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select off_process_cost_id from cloud_off_process_cost
            where org_id='local' and off_process_cost_id=any(%s::uuid[])
              and coalesce(nullif(raw_json,''),'{}')::jsonb->>'source_window'
                  ='semantic_parity'
            order by off_process_cost_id""",
            (clean_ids,),
        )
        observed = [str(row["off_process_cost_id"]) for row in cur.fetchall()]
        if observed != clean_ids:
            raise ProducerInputError("cloud_off_process_fixture_cleanup_identity_invalid")
        cur.execute(
            """delete from cloud_off_process_payments
            where org_id='local' and off_process_cost_id=any(%s::uuid[])""",
            (clean_ids,),
        )
        payment_rows = int(cur.rowcount)
        cur.execute(
            """delete from cloud_off_process_cost
            where org_id='local' and off_process_cost_id=any(%s::uuid[])
              and coalesce(nullif(raw_json,''),'{}')::jsonb->>'source_window'
                  ='semantic_parity'""",
            (clean_ids,),
        )
        parent_rows = int(cur.rowcount)
        connection.commit()
    if parent_rows != len(clean_ids):
        raise ProducerInputError("cloud_off_process_fixture_cleanup_failed")
    return {"payment_rows": payment_rows, "parent_rows": parent_rows}


def _cleanup_cost_code_operation_fixtures(
    dsn: str,
    *,
    codes: list[str],
) -> dict[str, int]:
    """Remove only cost-code rows created by this semantic producer run."""

    clean_codes = sorted({str(value).strip() for value in codes if str(value).strip()})
    if not clean_codes:
        return {"cost_code_rows": 0, "revision_rows": 0}
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select code from cloud_cost_code_dict
            where org_id='local' and code=any(%s::text[])
              and source='semantic_parity'
            order by code""",
            (clean_codes,),
        )
        observed = [str(row["code"]) for row in cur.fetchall()]
        if observed != clean_codes:
            raise ProducerInputError("cloud_cost_code_fixture_cleanup_identity_invalid")
        cur.execute(
            """delete from cloud_cost_code_dict
            where org_id='local' and code=any(%s::text[])
              and source='semantic_parity'""",
            (clean_codes,),
        )
        cost_code_rows = int(cur.rowcount)
        cur.execute(
            """delete from business_revisions
            where entity_key=any(%s::text[])""",
            ([f"cost_code_dict:{code}" for code in clean_codes],),
        )
        revision_rows = int(cur.rowcount)
        connection.commit()
    if cost_code_rows != len(clean_codes) or revision_rows != len(clean_codes):
        raise ProducerInputError("cloud_cost_code_fixture_cleanup_failed")
    return {
        "cost_code_rows": cost_code_rows,
        "revision_rows": revision_rows,
    }


def _authoritative_rollup_project_ids(dsn: str) -> list[str]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select distinct project_id from business_project_rollup_rows
            where org_id='local' and project_id<>''
              and coalesce(values->>'budget_version_id','')<>''
            order by project_id"""
        )
        project_ids = [str(row["project_id"]).strip() for row in cur.fetchall()]
    if not project_ids or any(not project_id for project_id in project_ids):
        raise ProducerInputError("cloud_project_master_unavailable")
    return project_ids


def _execute_target_jobs(
    *,
    api_url: str,
    token: str,
    actor_session_id: str,
    operation_id: str,
    job_ids: list[str],
    abstract_operation: str,
    phase: str,
    api_trace: list[dict[str, Any]],
    timeout_seconds: float = _RUN_JOB_WAIT_TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """Run one exact response-bound job set before terminal readback."""

    clean_job_ids = [str(job_id or "").strip() for job_id in job_ids]
    if not clean_job_ids:
        return []
    if (
        any(not job_id for job_id in clean_job_ids)
        or len(set(clean_job_ids)) != len(clean_job_ids)
        or len(clean_job_ids) > 200
    ):
        raise ProducerInputError("cloud_target_job_set_invalid")
    execute_path = "/jobs/run-once?" + urllib.parse.urlencode(
        [("max_jobs", str(len(clean_job_ids)))] + [("job_ids", job_id) for job_id in clean_job_ids]
    )
    execute_operation_id = f"{operation_id}:run"
    execute_started = time.perf_counter()
    execute_status, execute_response, _execute_headers = _http_json(
        api_url,
        method="POST",
        path=execute_path,
        token=token,
        actor_session_id=actor_session_id,
        operation_id=execute_operation_id,
        timeout_seconds=timeout_seconds,
    )
    execute_items = execute_response.get("items")
    item_by_id = (
        {
            str(item.get("job_id") or "").strip(): dict(item)
            for item in execute_items
            if isinstance(item, Mapping)
        }
        if isinstance(execute_items, list)
        else {}
    )
    if (
        execute_status != 200
        or execute_response.get("attempted") != len(clean_job_ids)
        or execute_response.get("completed") != len(clean_job_ids)
        or execute_response.get("failed") != 0
        or not isinstance(execute_items, list)
        or len(execute_items) != len(clean_job_ids)
        or set(item_by_id) != set(clean_job_ids)
        or any(str(item.get("status") or "") != "succeeded" for item in item_by_id.values())
    ):
        failed_trace = {
            "method": "POST",
            "path": execute_path,
            "status_code": execute_status,
            "operation_id": execute_operation_id,
            "abstract_operation": abstract_operation,
            "phase": phase,
            "job_ids": clean_job_ids,
            "job_outcomes": [
                safe_evidence_value(item_by_id.get(job_id) or {"job_id": job_id})
                for job_id in clean_job_ids
            ],
            "http_response": safe_evidence_value(execute_response),
            "response_hash": canonical_hash(execute_response),
            "elapsed_ms": round((time.perf_counter() - execute_started) * 1000, 3),
            "ready": False,
        }
        api_trace.append(failed_trace)
        failed_ids = [
            job_id
            for job_id in clean_job_ids
            if str((item_by_id.get(job_id) or {}).get("status") or "") != "succeeded"
        ]
        raise _producer_failure(
            "cloud_target_job_execution_invalid",
            outcome={
                "stage": "job_execution",
                "id": execute_operation_id,
                "http_response": safe_evidence_value(execute_response),
                "job_identity": {
                    "expected_ids": clean_job_ids,
                    "attempted_ids": [
                        str(item.get("job_id") or "")
                        for item in execute_items
                        if isinstance(item, Mapping)
                    ]
                    if isinstance(execute_items, list)
                    else [],
                    "failed_ids": failed_ids,
                },
            },
        )
    api_trace.append(
        {
            "method": "POST",
            "path": execute_path,
            "status_code": execute_status,
            "operation_id": execute_operation_id,
            "abstract_operation": abstract_operation,
            "phase": phase,
            "job_ids": clean_job_ids,
            "response_hash": canonical_hash(execute_response),
            "elapsed_ms": round((time.perf_counter() - execute_started) * 1000, 3),
        }
    )
    return [item_by_id[job_id] for job_id in clean_job_ids]


def _drain_operation_jobs(
    *,
    dsn: str,
    api_url: str,
    token: str,
    actor_session_id: str,
    run_id: str,
    phase: str,
    api_trace: list[dict[str, Any]],
    require_jobs: bool = False,
) -> list[dict[str, Any]]:
    """Execute the complete transitive job closure for one semantic run."""

    deadline = time.monotonic() + _RUN_JOB_WAIT_TIMEOUT_SECONDS
    known_job_ids: dict[tuple[str, str], str] = {}
    round_number = 0
    while True:
        jobs = _read_operation_jobs(dsn, run_id=run_id)
        if not jobs:
            if require_jobs:
                raise ProducerInputError(
                    f"cloud_postgres_operation_jobs_missing:{run_id}"
                )
            return []
        _merge_run_job_identities(known_job_ids, jobs)
        queued_job_ids: list[str] = []
        for row in jobs:
            state = str(row.get("status") or "")
            if state == "succeeded":
                if int(row.get("output_revision") or 0) < 1:
                    raise ProducerInputError("cloud_postgres_jobs_not_terminal")
                continue
            if state == "queued":
                queued_job_ids.append(str(row.get("job_id") or "").strip())
                continue
            raise ProducerInputError("cloud_postgres_jobs_not_terminal")
        if not queued_job_ids:
            return jobs
        remaining_seconds = deadline - time.monotonic()
        if remaining_seconds <= 0:
            raise ProducerInputError("cloud_postgres_jobs_timeout")
        round_number += 1
        _execute_target_jobs(
            api_url=api_url,
            token=token,
            actor_session_id=actor_session_id,
            operation_id=f"{run_id}:drain:{round_number}",
            job_ids=queued_job_ids,
            abstract_operation="transitive_projection_execution",
            phase=phase,
            api_trace=api_trace,
            timeout_seconds=remaining_seconds,
        )


def _response_queued_job_ids(response: Mapping[str, Any]) -> list[str]:
    queued_jobs = response.get("queued_jobs")
    if not isinstance(queued_jobs, list) or any(
        not isinstance(job, Mapping) for job in queued_jobs
    ):
        raise ProducerInputError("cloud_mutation_queued_jobs_invalid")
    job_ids = [str(job.get("job_id") or "").strip() for job in queued_jobs]
    if (
        any(not job_id for job_id in job_ids)
        or len(set(job_ids)) != len(job_ids)
        or len(job_ids) > 200
    ):
        raise ProducerInputError("cloud_mutation_queued_jobs_invalid")
    return job_ids


def _run_baseline_projection_jobs(
    *,
    dsn: str,
    api_url: str,
    token: str,
    actor_session_id: str,
    run_id: str,
    api_trace: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Refresh the complete authoritative projection once, in dependency order."""
    receipts: list[dict[str, Any]] = []
    seen_job_ids: set[str] = set()
    project_ids: list[str] | None = None
    for index, job_type in enumerate(_BASELINE_JOB_TYPES, start=1):
        job_identity = f"{run_id}:baseline:{index}:{job_type}"
        operation_scope = (
            "vendor_supplier"
            if job_type in {"rebuild_vendor_resolution", "recalculate_supplier_rollups"}
            else f"{index}:{job_type}"
        )
        operation_id = f"{run_id}:baseline:{operation_scope}"
        if job_type == "capture_cost_report_snapshot" and project_ids is None:
            project_ids = _authoritative_rollup_project_ids(dsn)
        started = time.perf_counter()
        status, response, _headers = _http_json(
            api_url,
            method="POST",
            path="/jobs",
            token=token,
            actor_session_id=actor_session_id,
            operation_id=operation_id,
            body={
                "job_type": job_type,
                "scope": {},
                "payload": {},
                "client_job_id": job_identity,
                "project_ids": project_ids or [],
                "source_key": "",
                "source_batch_id": "",
                "idempotency_key": job_identity,
            },
        )
        job_id = str(response.get("job_id") or "").strip()
        if status not in {200, 201, 202} or not job_id or job_id in seen_job_ids:
            raise ProducerInputError("cloud_baseline_job_submission_invalid")
        seen_job_ids.add(job_id)
        api_trace.append(
            {
                "method": "POST",
                "path": "/jobs",
                "status_code": status,
                "operation_id": operation_id,
                "abstract_operation": "baseline_projection",
                "phase": "baseline",
                "job_type": job_type,
                "response_hash": canonical_hash(response),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            }
        )
        _execute_target_jobs(
            api_url=api_url,
            token=token,
            actor_session_id=actor_session_id,
            operation_id=job_identity,
            job_ids=[job_id],
            abstract_operation="baseline_projection_execution",
            phase="baseline",
            api_trace=api_trace,
        )
        jobs = _drain_operation_jobs(
            dsn=dsn,
            api_url=api_url,
            token=token,
            actor_session_id=actor_session_id,
            run_id=run_id,
            phase="baseline",
            api_trace=api_trace,
        )
        matching = [row for row in jobs if str(row.get("job_id") or "") == job_id]
        if len(matching) != 1 or str(matching[0].get("status") or "") != "succeeded":
            raise ProducerInputError("cloud_baseline_job_not_terminal")
        receipts.append(dict(matching[0]))
    return receipts


def _commit_finance_fixture_mutation(
    *,
    api_url: str,
    token: str,
    actor_session_id: str,
    operation_id: str,
    operation: str,
    entity_type: str,
    entity_id: str,
    payload: Mapping[str, Any],
    api_trace: list[dict[str, Any]],
) -> dict[str, Any]:
    body = {
        "operation": operation,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "base_revision": 0,
        "payload": dict(payload),
        "client_mutation_id": operation_id,
        "idempotency_key": operation_id,
        "actor_session_id": actor_session_id,
    }
    started = time.perf_counter()
    status, response, _headers = _http_json(
        api_url,
        method=CLOUD_OPERATION_METHOD,
        path=CLOUD_OPERATION_PATH,
        token=token,
        actor_session_id=actor_session_id,
        operation_id=operation_id,
        body=body,
    )
    api_trace.append(
        {
            "method": CLOUD_OPERATION_METHOD,
            "path": CLOUD_OPERATION_PATH,
            "status_code": status,
            "operation_id": operation_id,
            "abstract_operation": "finance_complex_fixture",
            "phase": "fixture",
            "typed_operation": operation,
            "entity_type": entity_type,
            "response_hash": canonical_hash(response),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        }
    )
    _execute_target_jobs(
        api_url=api_url,
        token=token,
        actor_session_id=actor_session_id,
        operation_id=operation_id,
        job_ids=_response_queued_job_ids(response),
        abstract_operation="finance_complex_fixture_execution",
        phase="fixture",
        api_trace=api_trace,
    )
    return response


def _seed_finance_fixture_payment_leaves(
    dsn: str,
    *,
    source_key: str,
    project_id: str,
    contract_payments: list[tuple[str, str, str, Decimal]],
    noncontract_payments: list[tuple[str, Decimal]],
) -> tuple[list[tuple[str, str]], list[str]]:
    """Seed only the source facts that the real import terminal proves separately."""

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    attributed: list[tuple[str, str]] = []
    row_ids: list[str] = []
    payments = list(contract_payments) + [
        ("", "", cost_code, amount) for cost_code, amount in noncontract_payments
    ]
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            "select count(*) as count from source_transactions where source_key=%s",
            (source_key,),
        )
        if int(cur.fetchone()["count"]) != 0:
            raise ProducerInputError("cloud_finance_fixture_not_isolated")
        for index, (role, contract_id, cost_code, amount) in enumerate(payments, start=1):
            record_key = f"payment-{index}"
            row_id = f"{source_key}:leaf:{index}"
            record_id = -9_700_000 - index
            raw_json = {
                "fixture_role": role or "non-contract",
                "amount": str(amount),
                "currency": BASE_CURRENCY,
            }
            cur.execute(
                """insert into source_transactions(
                  source_key,record_key,flow_type,status,amount,source_record_id,
                  source_batch_id,org_id,revision,is_deleted,imported_at,updated_at,raw_json
                ) values(%s,%s,'Payment - Project Expense (Hard Cost)','Approved',%s,%s,%s,
                         'local',1,0,extract(epoch from now()),extract(epoch from now()),%s::jsonb)""",
                (
                    source_key,
                    record_key,
                    str(amount),
                    str(record_id),
                    f"{source_key}:batch",
                    json.dumps(raw_json, sort_keys=True, separators=(",", ":")),
                ),
            )
            cur.execute(
                """insert into business_flow_projection_leaf_rows(
                  org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                  project_name,cost_code,recognized_project_id,recognized_project_state,
                  recognized_project_name,recognized_cost_code,recognized_cost_code_state,
                  recognized_cost_code_desc,split_amount,source_batch_id,output_revision,
                  split_basis,warning_flags
                ) values('local',%s,%s,%s,%s,3,%s,true,'Golden Project',%s,
                         %s,'confirmed','Golden Project',%s,'confirmed',
                         'Golden Cost',%s,%s,1,'semantic-finance-fixture','[]'::jsonb)""",
                (
                    source_key,
                    record_key,
                    record_id,
                    row_id,
                    index,
                    cost_code,
                    project_id,
                    cost_code,
                    amount,
                    f"{source_key}:batch",
                ),
            )
            row_ids.append(row_id)
            if contract_id:
                attributed.append((row_id, contract_id))
        connection.commit()
    return attributed, row_ids


def _finance_fixture_cost_codes(dsn: str) -> tuple[str, str, str]:
    """Select three real leaf cost codes so P1 evaluates each fixture bucket."""

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select code from cloud_cost_code_dict
            where org_id='local' and level=3 and coalesce(is_deleted,0)=0
              and nullif(btrim(code),'') is not null
            order by sort_index,code
            limit 3"""
        )
        codes = tuple(str(row["code"]).strip() for row in cur.fetchall())
    if len(codes) != 3 or len(set(codes)) != 3 or any(not code for code in codes):
        raise ProducerInputError("cloud_finance_fixture_cost_codes_missing")
    return codes


def _setup_complex_financial_fixture(
    *,
    dsn: str,
    cleanup_dsn: str,
    api_url: str,
    token: str,
    actor_session_id: str,
    run_id: str,
    api_trace: list[dict[str, Any]],
) -> dict[str, Any]:
    fixture_input = dict(complex_financial_golden_fixture()["input"])
    project_id = f"{run_id}-finance-project"
    source_key = f"{_SEMANTIC_FIXTURE_SOURCE_PREFIX}{run_id}"
    contracts = [dict(row) for row in fixture_input["contracts"]]
    off_process = [dict(row) for row in fixture_input["off_process_costs"]]
    if len(contracts) != 2 or len(off_process) != 1:
        raise ProducerInputError("cloud_finance_fixture_input_invalid")
    project_name = f"Golden Project {run_id}"
    contract_ids = [f"{run_id}-{row['contract_id']}" for row in contracts]
    fixture_cost_codes = _finance_fixture_cost_codes(dsn)
    parent = off_process[0]
    parent_row_id = f"{run_id}-{parent['off_process_cost_id']}"
    fixture: dict[str, Any] = {
        "project_id": project_id,
        "source_key": source_key,
        "contract_ids": contract_ids,
        "row_ids": [],
        "off_process_row_id": parent_row_id,
        "off_process_cost_id": "",
        "payment_ids": [],
    }

    def commit(
        suffix: str,
        operation: str,
        entity_type: str,
        entity_id: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        return _commit_finance_fixture_mutation(
            api_url=api_url,
            token=token,
            actor_session_id=actor_session_id,
            operation_id=f"{run_id}:finance:{suffix}",
            operation=operation,
            entity_type=entity_type,
            entity_id=entity_id,
            payload=payload,
            api_trace=api_trace,
        )

    try:
        commit(
            "project",
            "upsert",
            "project_master",
            project_id,
            {
                "field_key": "project_info_project_name",
                "new_value": project_name,
                "project_number": project_id,
            },
        )
        commit(
            "profile",
            "upsert",
            "project_profile",
            project_id,
            {"field_key": "cost_owner", "new_value": "Semantic Parity"},
        )
        contract_bindings: list[tuple[str, str, str, Decimal]] = []
        for index, (contract, contract_id, cost_code) in enumerate(
            zip(contracts, contract_ids, fixture_cost_codes[:2], strict=True), start=1
        ):
            role = str(contract["contract_id"])
            commit(
                f"contract-{index}",
                "upsert",
                "contract_ledger",
                contract_id,
                {
                    "id": contract_id,
                    "project_id": project_id,
                    "contract_name": role,
                    "contract_amount": str(contract["contract_amount"]),
                    "award_status": "中标",
                    "raw_json": {"fixture_role": role},
                },
            )
            line_id = f"{contract_id}-line"
            commit(
                f"contract-line-{index}",
                "upsert",
                "contract_ledger_line",
                line_id,
                {
                    "id": line_id,
                    "contract_id": contract_id,
                    "project_id": project_id,
                    "scope_cost_code": cost_code,
                    "split_amount": str(contract["contract_amount"]),
                    "raw_json": {
                        "fixture_role": role,
                        "source_window": "semantic_parity",
                    },
                },
            )
            payments = [Decimal(str(value)) for value in contract.get("payments") or ()]
            contract_bindings.extend((role, contract_id, cost_code, amount) for amount in payments)
        attributed, row_ids = _seed_finance_fixture_payment_leaves(
            dsn,
            source_key=source_key,
            project_id=project_id,
            contract_payments=contract_bindings,
            noncontract_payments=[
                (fixture_cost_codes[2], Decimal(str(value)))
                for value in fixture_input["non_contract_payments"]
            ],
        )
        fixture["row_ids"] = row_ids
        for index, (row_id, contract_id) in enumerate(attributed, start=1):
            commit(
                f"attribution-{index}",
                "upsert",
                "contract_row_override",
                row_id,
                {
                    "row_id": row_id,
                    "project_id": project_id,
                    "contract_ids": [contract_id],
                    "source_window": "semantic_parity_finance_fixture",
                },
            )
        commit(
            "budget",
            "upsert",
            "project_budget_version",
            project_id,
            {
                "project_id": project_id,
                "version": {
                    "version_id": f"{run_id}-budget-v1",
                    "budget_amount": str(fixture_input["budget_amount"]),
                    "tab_alias": "Semantic parity",
                    "snapshot": [],
                },
            },
        )
        parent_response = commit(
            "off-process-parent",
            "upsert",
            "off_process_cost",
            parent_row_id,
            {
                "row_id": parent_row_id,
                "project_id": project_id,
                "project_name": project_name,
                "cost_code": "golden-cost-code",
                "amount": str(parent["amount"]),
                "cost_item": "Semantic parity fixture",
                "include_in_dynamic": "yes",
                "source_window": "semantic_parity_finance_fixture",
            },
        )
        authoritative_parent = parent_response.get("authoritative")
        if not isinstance(authoritative_parent, Mapping):
            raise ProducerInputError("cloud_finance_fixture_parent_missing")
        parent_id = str(authoritative_parent.get("off_process_cost_id") or "").strip()
        if not parent_id:
            raise ProducerInputError("cloud_finance_fixture_parent_missing")
        fixture["off_process_cost_id"] = parent_id
        from costflow.services.off_process_cost import payment_id_for

        payment_ids: list[str] = []
        for index, amount in enumerate(parent.get("payments") or (), start=1):
            payment_key = f"{run_id}:finance:off-process-payment-{index}"
            payment_id = payment_id_for(parent_id, payment_key)
            payment_ids.append(payment_id)
            commit(
                f"off-process-payment-{index}",
                "upsert",
                "off_process_payment",
                payment_id,
                {
                    "off_process_cost_id": parent_id,
                    "amount": str(amount),
                    "paid_at": f"2026-07-{14 + index:02d}",
                    "payee": "Semantic parity fixture",
                    "idempotency_key": payment_key,
                },
            )
        fixture["payment_ids"] = payment_ids
        return fixture
    except Exception:
        _cleanup_complex_financial_fixture(cleanup_dsn, fixture=fixture)
        raise


def _number(value: Any) -> int | float:
    parsed = _decimal_value(value, error_code="cloud_finance_fixture_value_invalid")
    return int(parsed) if parsed == parsed.to_integral_value() else float(parsed)


def _read_complex_financial_fixture(
    dsn: str,
    *,
    fixture: Mapping[str, Any],
    record_identity: str,
    revision: int,
) -> list[dict[str, Any]]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    project_id = str(fixture["project_id"])
    source_key = str(fixture["source_key"])
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            "select values from business_project_rollup_rows where org_id='local' and project_id=%s",
            (project_id,),
        )
        rollup_row = cur.fetchone()
        if not rollup_row:
            raise ProducerInputError("cloud_finance_fixture_rollup_missing")
        values = _json_object(
            rollup_row["values"], error_code="cloud_finance_fixture_rollup_invalid"
        )
        cur.execute(
            """select budget_amount from cloud_project_budget_versions
               where org_id='local' and project_id=%s and is_current=1
                 and coalesce(is_deleted,0)=0""",
            (project_id,),
        )
        budget = cur.fetchone()
        cur.execute(
            """select id,contract_name,contract_amount,raw_json
               from cloud_contract_ledger where org_id='local' and project_id=%s
                 and coalesce(is_deleted,0)=0 order by contract_name""",
            (project_id,),
        )
        contracts = [dict(row) for row in cur.fetchall()]
        contract_inputs = []
        for contract in contracts:
            raw = _json_object(
                contract.get("raw_json"), error_code="cloud_finance_fixture_contract_invalid"
            )
            role = str(raw.get("fixture_role") or contract.get("contract_name") or "")
            cur.execute(
                """select leaf.split_amount from business_flow_projection_leaf_rows leaf
                   join cloud_contract_row_overrides override
                     on override.org_id=leaf.org_id and override.row_id=leaf.row_id
                    and coalesce(override.is_deleted,0)=0
                   where leaf.org_id='local' and leaf.source_key=%s and leaf.is_leaf=true
                     and override.contract_ids_json::jsonb ? %s
                   order by leaf.sort_order,leaf.row_id""",
                (source_key, str(contract["id"])),
            )
            contract_inputs.append(
                {
                    "contract_id": role,
                    "contract_amount": _number(contract["contract_amount"]),
                    "payments": [_number(row["split_amount"]) for row in cur.fetchall()],
                }
            )
        cur.execute(
            """select leaf.split_amount from business_flow_projection_leaf_rows leaf
               left join cloud_contract_row_overrides override
                 on override.org_id=leaf.org_id and override.row_id=leaf.row_id
                and coalesce(override.is_deleted,0)=0
               where leaf.org_id='local' and leaf.source_key=%s and leaf.is_leaf=true
                 and jsonb_array_length(coalesce(override.contract_ids_json,'[]')::jsonb)=0
               order by leaf.sort_order,leaf.row_id""",
            (source_key,),
        )
        noncontract = [_number(row["split_amount"]) for row in cur.fetchall()]
        cur.execute(
            """select parent.amount,payment.amount as payment_amount
               from cloud_off_process_cost parent
               left join cloud_off_process_payments payment
                 on payment.off_process_cost_id=parent.off_process_cost_id
                and coalesce(payment.is_deleted,0)=0
               where parent.org_id='local' and parent.id=%s
                 and coalesce(parent.is_deleted,0)=0
               order by payment.paid_at,payment.payment_id""",
            (str(fixture["off_process_row_id"]),),
        )
        off_rows = [dict(row) for row in cur.fetchall()]
    if not budget or not contracts or not off_rows:
        raise ProducerInputError("cloud_finance_fixture_readback_incomplete")
    split_result = {
        "budget_amount": _number(budget["budget_amount"]),
        "contracts": contract_inputs,
        "non_contract_payments": noncontract,
        "off_process_costs": [
            {
                "off_process_cost_id": "off-process-1",
                "amount": _number(off_rows[0]["amount"]),
                "payments": [
                    _number(row["payment_amount"])
                    for row in off_rows
                    if row.get("payment_amount") is not None
                ],
            }
        ],
    }
    incurred = values.get("summary_incurred_cost")
    return [
        semantic_record_from_input(
            {
                "record_identity": record_identity,
                "project": "golden-project",
                "cost_code": "golden-cost-code",
                "amount": incurred,
                "contract_attribution": [row["contract_id"] for row in contract_inputs],
                "split_result": split_result,
                "incurred_cost": incurred,
                "paid_amount": values.get("summary_paid_amount"),
                "pending_cost": values.get("summary_pending_cost"),
                "dynamic_cost": values.get("summary_dynamic_cost"),
                "remaining_unpaid": values.get("summary_remaining_payment"),
                "budget_overrun": values.get("summary_budget_overrun"),
            },
            revision=revision,
        )
    ]


def _cleanup_complex_financial_fixture(dsn: str, *, fixture: Mapping[str, Any]) -> dict[str, int]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    project_id = str(fixture.get("project_id") or "")
    source_key = str(fixture.get("source_key") or "")
    row_ids = [str(value) for value in fixture.get("row_ids") or ()]
    contract_ids = [str(value) for value in fixture.get("contract_ids") or ()]
    off_process_row_id = str(fixture.get("off_process_row_id") or "")
    off_process_cost_id = str(fixture.get("off_process_cost_id") or "")
    if not project_id or not source_key or not off_process_row_id:
        raise ProducerInputError("cloud_finance_fixture_cleanup_identity_invalid")
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            "delete from business_contract_attribution_rows where org_id='local' and row_id=any(%s::text[])",
            (row_ids,),
        )
        cur.execute(
            "delete from cloud_contract_row_overrides where org_id='local' and row_id=any(%s::text[])",
            (row_ids,),
        )
        cur.execute(
            "delete from business_flow_projection_leaf_rows where org_id='local' and source_key=%s",
            (source_key,),
        )
        cur.execute("delete from source_transactions where source_key=%s", (source_key,))
        cur.execute(
            """delete from cloud_off_process_payments
               where org_id='local' and (
                 off_process_cost_id in (
                   select parent.off_process_cost_id from cloud_off_process_cost parent
                   where parent.org_id='local' and parent.id=%s
                 ) or (%s<>'' and off_process_cost_id::text=%s)
               )""",
            (off_process_row_id, off_process_cost_id, off_process_cost_id),
        )
        cur.execute(
            "delete from cloud_off_process_cost where org_id='local' and id=%s",
            (off_process_row_id,),
        )
        cur.execute(
            "delete from cloud_contract_ledger_lines where org_id='local' and contract_id=any(%s::text[])",
            (contract_ids,),
        )
        cur.execute(
            "delete from cloud_contract_ledger where org_id='local' and id=any(%s::text[])",
            (contract_ids,),
        )
        cur.execute(
            "delete from cloud_budget_rows where org_id='local' and project_id=%s", (project_id,)
        )
        cur.execute(
            "delete from cloud_project_budget_versions where org_id='local' and project_id=%s",
            (project_id,),
        )
        cur.execute(
            "delete from cloud_project_budget_tabs where org_id='local' and project_id=%s",
            (project_id,),
        )
        cur.execute(
            "delete from business_project_rollup_rows where org_id='local' and project_id=%s",
            (project_id,),
        )
        cur.execute(
            "delete from cloud_project_profile where org_id='local' and project_id=%s",
            (project_id,),
        )
        cur.execute(
            "delete from cloud_project_master where org_id='local' and project_id=%s", (project_id,)
        )
        cur.execute(
            """select
                 (select count(*) from source_transactions where source_key=%s) as source_rows,
                 (select count(*) from business_flow_projection_leaf_rows
                    where org_id='local' and source_key=%s) as leaf_rows,
                 (select count(*) from cloud_project_master
                    where org_id='local' and project_id=%s) as project_rows""",
            (source_key, source_key, project_id),
        )
        counts = {key: int(value) for key, value in dict(cur.fetchone()).items()}
        connection.commit()
    if any(counts.values()):
        raise ProducerInputError("cloud_finance_fixture_cleanup_failed")
    return counts


def _pg_readback(
    dsn: str,
    *,
    run_id: str,
    contract_target: Mapping[str, Any],
    parent_amounts: Mapping[str, Any],
) -> dict[str, Any]:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select operation_id,operation,entity_type,entity_id,revision,created_at
            from business_mutations where operation_id like %s order by created_at,operation_id""",
            (f"{run_id}:%",),
        )
        mutations = [_pg_evidence_row(row) for row in cur.fetchall()]
        jobs = _wait_for_run_jobs(cur, run_id=run_id)
        cur.execute(
            """select count(*) as count from source_transactions
            where org_id='local' and coalesce(is_deleted,0)=0
              and source_key not like %s""",
            (f"{_SEMANTIC_FIXTURE_SOURCE_PREFIX}%",),
        )
        source_count = int(cur.fetchone()["count"])
        cur.execute(
            """select project_id from cloud_project_master
            where org_id='local' and coalesce(is_deleted,0)=0
            order by project_id"""
        )
        active_project_ids = [
            str(row["project_id"]) for row in cur.fetchall() if str(row.get("project_id") or "")
        ]
        cur.execute(
            """select leaf.source_key,leaf.record_key,leaf.record_id,leaf.row_id,leaf.parent_row_id,
            leaf.level,leaf.sort_order,leaf.is_leaf,leaf.project_name,leaf.cost_code,
            leaf.recognized_project_id,leaf.recognized_project_state,
            leaf.recognized_project_name,leaf.recognized_cost_code,
            leaf.recognized_cost_code_state,leaf.recognized_cost_code_desc,
            leaf.split_amount,leaf.is_user_modified,leaf.output_revision,
            source.is_deleted as source_is_deleted,source.raw_json,
            coalesce(nullif(leaf.split_basis,''),manual.split_basis,'') as split_basis,
            coalesce(
              leaf.warning_flags,
              nullif(manual.warning_flags,'')::jsonb,
              '[]'::jsonb
            ) as warning_flags,
            coalesce(cell.value,'') as include_in_dynamic,
            coalesce(override.contract_ids_json,attribution.contract_ids_json,'[]')
              as contract_ids_json,
            coalesce(vendor.recognized_vendor_id,'') as vendor_id,
            coalesce(vendor.recognized_vendor_name,'') as vendor_name,
            coalesce(vendor.recognized_vendor_state,'unmatched') as vendor_state
            from business_flow_projection_leaf_rows leaf
            join source_transactions source
              on source.source_key=leaf.source_key and source.record_key=leaf.record_key
            left join split_rows manual
              on manual.org_id=leaf.org_id and manual.row_id=leaf.row_id
             and coalesce(manual.is_deleted,0)=0
            left join cell_state cell
              on cell.record_id=leaf.record_id and cell.column='include_in_dynamic'
             and coalesce(cell.is_deleted,0)=0
            left join cloud_contract_row_overrides override
              on override.org_id=leaf.org_id and override.row_id=leaf.row_id
             and coalesce(override.is_deleted,0)=0
            left join business_contract_attribution_rows attribution
              on attribution.org_id=leaf.org_id and attribution.row_id=leaf.row_id
            left join business_vendor_resolution_rows vendor
              on vendor.org_id=leaf.org_id and vendor.source_key=leaf.source_key
             and vendor.record_key=leaf.record_key
            where leaf.org_id='local'
              and source.source_key not like %s
            order by leaf.source_key,leaf.record_key,leaf.sort_order,leaf.row_id""",
            (f"{_SEMANTIC_FIXTURE_SOURCE_PREFIX}%",),
        )
        raw_projection_rows = _rebind_ramp_projection_identities(
            [_pg_evidence_row(row) for row in cur.fetchall()]
        )
        raw_leaves = [row for row in raw_projection_rows if bool(row.get("is_leaf"))]
        cur.execute(
            """select source_key,record_key,amount,revision,is_deleted
            from source_transactions where coalesce(is_deleted,0)=0
              and source_key not like %s
            order by source_key,record_key""",
            (f"{_SEMANTIC_FIXTURE_SOURCE_PREFIX}%",),
        )
        source_rows = [_pg_evidence_row(row) for row in cur.fetchall()]
        source = _source_partition_evidence(source_rows)
    source_partition_counts = {
        source_key: int(item.get("row_count") or 0) for source_key, item in source.items()
    }
    if (
        source_count != SOURCE_TOTAL
        or source_partition_counts != SOURCE_COUNTS
        or not mutations
        or not jobs
    ):
        raise ProducerInputError("cloud_postgres_execution_incomplete")
    if not contract_target:
        raise ProducerInputError("contract_authoritative_readback_missing")
    if any(
        row.get("status") != "succeeded" or int(row.get("output_revision") or 0) < 1 for row in jobs
    ):
        raise ProducerInputError("cloud_postgres_jobs_not_terminal")
    parent_totals: dict[tuple[str, str], Decimal] = {}
    bound_parent_amounts: dict[tuple[str, str], Any] = {}
    for row in raw_leaves:
        key = (str(row["source_key"]), str(row["record_key"]))
        parent_totals[key] = parent_totals.get(key, Decimal()) + _decimal_value(
            row["split_amount"], error_code="cloud_leaf_amount_invalid"
        )
        bound_parent_amounts[key] = _bound_parent_amount(
            parent_amounts,
            source_key=key[0],
            record_key=key[1],
        )
    leaves = [
        _leaf_evidence(
            row,
            rounding_delta=_decimal_value(
                bound_parent_amounts[(str(row["source_key"]), str(row["record_key"]))],
                error_code="cloud_parent_amount_binding_invalid",
            )
            - parent_totals[(str(row["source_key"]), str(row["record_key"]))],
        )
        for row in raw_leaves
    ]
    ai_writeback = [row for row in mutations if str(row.get("entity_type") or "").startswith("ai_")]
    if not ai_writeback:
        raise ProducerInputError("cloud_ai_writeback_not_observed")
    return {
        "mutations": mutations,
        "jobs": jobs,
        "leaf_rows": leaves,
        "active_project_ids": active_project_ids,
        "projection_rows": raw_projection_rows,
        "source_rows": source_rows,
        "source": source,
        "ai_writeback": ai_writeback,
        "contract_target": dict(contract_target),
    }


def _rebind_ramp_projection_identities(
    rows: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Bind migrated Ramp split-row identities to the canonical record id."""

    rebound: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        if str(row.get("source_key") or "") != _RAMP_SOURCE_KEY:
            rebound.append(row)
            continue
        record_id = row.get("record_id")
        record_key = str(row.get("record_key") or "").strip()
        if isinstance(record_id, bool) or not isinstance(record_id, int) or record_id < 1:
            raise ProducerInputError("cloud_ramp_projection_record_identity_invalid")
        if not record_key:
            raise ProducerInputError("cloud_ramp_projection_record_identity_invalid")
        if record_id != record_id_for_key(record_key):
            raise ProducerInputError("cloud_ramp_projection_record_identity_mismatch")
        for field in ("row_id", "parent_row_id"):
            value = row.get(field)
            if value in (None, "") and field == "parent_row_id":
                row[field] = None
                continue
            prefix, separator, suffix = str(value or "").partition("-")
            if not separator or not prefix.isdecimal() or not suffix.startswith("L"):
                raise ProducerInputError("cloud_ramp_projection_row_identity_invalid")
            row[field] = f"{record_id}-{suffix}"
        rebound.append(row)
    return rebound


def _json_object(value: Any, *, error_code: str) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ProducerInputError(error_code) from exc
        if isinstance(parsed, Mapping):
            return dict(parsed)
    raise ProducerInputError(error_code)


def _bound_parent_amount(
    parent_amounts: Mapping[str, Any], *, source_key: str, record_key: str
) -> Any:
    identity = f"{source_key}:{record_key}"
    if identity not in parent_amounts:
        raise ProducerInputError("cloud_parent_amount_binding_missing")
    value = parent_amounts[identity]
    if isinstance(value, bool):
        raise ProducerInputError("cloud_parent_amount_binding_invalid")
    try:
        amount = float(value)
    except (TypeError, ValueError) as exc:
        raise ProducerInputError("cloud_parent_amount_binding_invalid") from exc
    if not math.isfinite(amount):
        raise ProducerInputError("cloud_parent_amount_binding_invalid")
    return value


def _validate_staging_parent_amounts(
    dsn: str,
    *,
    parent_amounts: Mapping[str, Any],
) -> dict[str, int]:
    """Reject a staging source snapshot whose authoritative amounts drifted."""

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ProducerInputError("psycopg_unavailable") from exc
    with psycopg.connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cur:
        cur.execute(
            """select source_key,record_key,amount
            from source_transactions
            where coalesce(is_deleted,0)=0 and source_key not like %s
            order by source_key,record_key""",
            (f"{_SEMANTIC_FIXTURE_SOURCE_PREFIX}%",),
        )
        rows = [dict(row) for row in cur.fetchall()]
    if len(rows) != len(parent_amounts):
        raise ProducerInputError("cloud_source_amount_binding_count_mismatch")
    for row in rows:
        expected = _decimal_value(
            _bound_parent_amount(
                parent_amounts,
                source_key=str(row["source_key"]),
                record_key=str(row["record_key"]),
            ),
            error_code="cloud_parent_amount_binding_invalid",
        )
        observed = _decimal_value(
            row.get("amount") or 0,
            error_code="cloud_source_amount_invalid",
        )
        if observed != expected:
            raise ProducerInputError("cloud_source_amount_binding_mismatch")
    return {"source_rows": len(rows), "amount_mismatches": 0}


def _decimal_value(value: Any, *, error_code: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ProducerInputError(error_code) from exc
    if not parsed.is_finite():
        raise ProducerInputError(error_code)
    return parsed


def _include_in_dynamic_is_effective(row: Mapping[str, Any]) -> bool:
    return is_effective_in_dynamic_cost(row.get("include_in_dynamic"))


def _leaf_evidence(
    row: Mapping[str, Any], *, rounding_delta: Decimal | float | int
) -> dict[str, Any]:
    contracts = json.loads(str(row.get("contract_ids_json") or "[]"))
    if not isinstance(contracts, list):
        raise ProducerInputError("cloud_leaf_contract_attribution_invalid")
    source_deleted = bool(row.get("source_is_deleted"))
    effective = _include_in_dynamic_is_effective(row)
    raw_warning_flags = row.get("warning_flags")
    if raw_warning_flags in (None, ""):
        warning_flags: list[Any] = []
    elif isinstance(raw_warning_flags, list):
        warning_flags = list(raw_warning_flags)
    elif isinstance(raw_warning_flags, str):
        try:
            parsed_warning_flags = json.loads(raw_warning_flags)
        except json.JSONDecodeError as exc:
            raise ProducerInputError("cloud_leaf_warning_flags_invalid") from exc
        if not isinstance(parsed_warning_flags, list):
            raise ProducerInputError("cloud_leaf_warning_flags_invalid")
        warning_flags = parsed_warning_flags
    else:
        raise ProducerInputError("cloud_leaf_warning_flags_invalid")
    return {
        "leaf_identity": f"{row['source_key']}:{row['record_key']}:{row['row_id']}",
        "parent_stable_identity": f"{row['source_key']}:{row['record_key']}",
        "record_key": str(row["row_id"]),
        "occurrence": int(row["sort_order"]),
        "project_id": str(row["recognized_project_id"] or ""),
        "project_name": str(row["recognized_project_name"] or row["project_name"] or ""),
        "cost_code": str(row["recognized_cost_code"] or row["cost_code"] or ""),
        "cost_code_description": str(row["recognized_cost_code_desc"] or ""),
        "amount": str(row["split_amount"]),
        "currency": BASE_CURRENCY,
        "recognition_source": (
            "user"
            if str(row["recognized_project_state"] or "") in {"user", "manual_override"}
            or str(row["recognized_cost_code_state"] or "") == "user"
            else "automatic"
        ),
        "recognition_rule": {
            "project": str(row["recognized_project_state"] or ""),
            "cost_code": str(row["recognized_cost_code_state"] or ""),
        },
        "manual_override_state": {
            "is_user_modified": bool(row["is_user_modified"]),
            "split_basis": str(row.get("split_basis") or ""),
            "warning_flags": warning_flags,
        },
        "contract_attribution": contracts,
        "vendor_attribution": {
            "vendor_id": str(row.get("vendor_id") or ""),
            "vendor_name": str(row.get("vendor_name") or ""),
            "vendor_state": str(row.get("vendor_state") or "unmatched"),
        },
        "other_attribution": {
            "record_id": int(row["record_id"]),
            "source_key": str(row["source_key"]),
        },
        "deleted": source_deleted,
        "effective": effective and not source_deleted,
        "is_leaf": bool(row["is_leaf"]),
        "rounding_delta": format(
            _decimal_value(rounding_delta, error_code="cloud_leaf_rounding_delta_invalid"),
            "f",
        ),
    }


def _vendor_matrix_bindings(
    leaf_rows: list[Mapping[str, Any]],
    *,
    active_project_ids: list[str],
    recognition_records: list[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Enumerate canonical leaf-to-vendor tuples before the Gate observes REDs."""

    targets = {
        str(row.get("record_identity") or ""): row
        for row in recognition_records
        if str(row.get("record_identity") or "")
    }
    groups = _approved_leaf_vendor_groups(
        leaf_rows,
        active_project_ids=active_project_ids,
    )

    bindings: list[dict[str, str]] = []
    for vendor_id, children in groups:
        if vendor_id not in targets:
            continue
        for row in children:
            leaf_identity = str(row.get("leaf_identity") or "").strip()
            if not leaf_identity:
                raise ProducerInputError("cloud_vendor_binding_leaf_identity_invalid")
            approval_ids = [
                "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
                "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
            ]
            if vendor_id in APPROVED_DECIMAL_VENDOR_AMOUNTS:
                approval_ids.append(DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID)
            for approval_id in approval_ids:
                for semantic_field in ("amount", "split_result"):
                    bindings.append(
                        {
                            "approval_id": approval_id,
                            "leaf_identity": leaf_identity,
                            "view": "recognition.vendor",
                            "record_identity": vendor_id,
                            "semantic_field": semantic_field,
                        }
                    )
    return bindings


def _contract_operation_records(
    pg: Mapping[str, Any],
    response: Mapping[str, Any],
    *,
    abstract_payload: Mapping[str, Any],
) -> list[dict[str, Any]]:
    target = pg.get("contract_target")
    leaves = pg.get("leaf_rows")
    if not isinstance(target, Mapping) or not isinstance(leaves, list):
        raise ProducerInputError("contract_authoritative_readback_missing")
    source_key = str(target.get("source_key") or "")
    record_key = str(target.get("record_key") or "")
    parent_identity = f"{source_key}:{record_key}"
    split_result = [
        dict(row)
        for row in leaves
        if isinstance(row, Mapping) and row.get("parent_stable_identity") == parent_identity
    ]
    if not source_key or not record_key or not split_result:
        raise ProducerInputError("contract_authoritative_source_missing")
    rollup = _json_object(target.get("rollup_values"), error_code="contract_project_rollup_missing")
    contracts = json.loads(str(target.get("contract_ids_json") or "[]"))
    if not isinstance(contracts, list):
        raise ProducerInputError("contract_authoritative_attribution_invalid")
    revision = int(response.get("revision") or 0)
    if revision < 1:
        raise ProducerInputError("contract_authoritative_revision_missing")
    if int(target.get("contract_revision") or 0) != revision:
        raise ProducerInputError("contract_authoritative_revision_mismatch")
    clean_abstract_identity = str(abstract_payload.get("record_identity") or "").strip()
    if not clean_abstract_identity:
        raise ProducerInputError("contract_abstract_identity_missing")
    required_rollup_aliases = {
        "incurred_cost": ("summary_incurred_cost",),
        "paid_amount": ("summary_paid_amount",),
        "pending_cost": ("summary_pending_cost",),
        "dynamic_cost": ("summary_dynamic_cost",),
        "remaining_unpaid": ("summary_remaining_payment",),
        "budget_overrun": ("summary_budget_overrun",),
    }
    source_field_report = _cloud_leaf_source_field_report(
        [
            {
                "source_key": source_key,
                "record_key": record_key,
                "values": rollup,
            }
        ],
        required_aliases=required_rollup_aliases,
        value_field="values",
    )
    if not source_field_report["ready"]:
        raise ProducerInputError(
            "cloud_leaf_source_field_missing:"
            + json.dumps(source_field_report, ensure_ascii=False, sort_keys=True)
        )
    record = semantic_record_from_input(
        {
            "record_identity": clean_abstract_identity,
            "project": abstract_payload.get("project"),
            "cost_code": abstract_payload.get("cost_code"),
            "amount": abstract_payload.get("amount"),
            "contract_attribution": contracts,
            "split_result": abstract_payload.get("split_result", []),
            "incurred_cost": abstract_payload.get("incurred_cost"),
            "paid_amount": abstract_payload.get("paid_amount"),
            "pending_cost": abstract_payload.get("pending_cost"),
            "dynamic_cost": abstract_payload.get("dynamic_cost"),
            "remaining_unpaid": abstract_payload.get("remaining_unpaid"),
            "budget_overrun": abstract_payload.get("budget_overrun"),
        },
        revision=revision,
        deleted=bool(target.get("source_is_deleted")),
    )
    return [record]


def _cloud_leaf_source_field_report(
    rows: list[Mapping[str, Any]],
    *,
    required_aliases: Mapping[str, tuple[str, ...]],
    value_field: str = "raw_json",
) -> dict[str, Any]:
    """Aggregate every missing canonical source field by source and stable key."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        source_key = str(row.get("source_key") or "").strip() or "<missing-source>"
        record_key = str(row.get("record_key") or "").strip() or "<missing-record>"
        raw = row.get(value_field)
        raw_mapping = dict(raw) if isinstance(raw, Mapping) else {}
        for field, aliases in required_aliases.items():
            if any(alias in raw_mapping and raw_mapping[alias] is not None for alias in aliases):
                continue
            grouped.setdefault((str(field), source_key), []).append(record_key)
    categories = [
        {
            "field": field,
            "source_key": source_key,
            "count": len(record_keys),
            "first_record_keys": record_keys[:10],
        }
        for (field, source_key), record_keys in sorted(grouped.items())
    ]
    return {
        "ready": not categories,
        "missing_total": sum(item["count"] for item in categories),
        "categories": categories,
    }


def _bind_off_process_payment_request(
    requests: list[dict[str, Any]], setup_response: Mapping[str, Any]
) -> None:
    authoritative = setup_response.get("authoritative")
    if not isinstance(authoritative, Mapping):
        raise ProducerInputError("off_process_parent_authoritative_missing")
    parent_id = str(authoritative.get("off_process_cost_id") or "").strip()
    if not parent_id:
        raise ProducerInputError("off_process_parent_stable_id_missing")
    primary = next(
        (request for request in requests if request.get("phase") == "primary"),
        None,
    )
    if not isinstance(primary, dict) or not isinstance(primary.get("body"), dict):
        raise ProducerInputError("off_process_payment_primary_missing")
    body = primary["body"]
    payload = body.get("payload")
    if not isinstance(payload, dict):
        raise ProducerInputError("off_process_payment_payload_missing")
    idempotency_key = str(payload.get("idempotency_key") or "").strip()
    if not idempotency_key:
        raise ProducerInputError("off_process_payment_idempotency_missing")
    from costflow.services.off_process_cost import payment_id_for

    payload["off_process_cost_id"] = parent_id
    body["entity_id"] = payment_id_for(parent_id, idempotency_key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve-loopback", action="store_true")
    parser.add_argument("--scenario", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.serve_loopback:
        if args.scenario is not None or args.output is not None:
            parser.error("--serve-loopback does not accept producer inputs")
        try:
            return _serve_semantic_loopback_runtime()
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(json.dumps({"ready": False, "error_code": str(exc).split(":", 1)[0]}))
            return 2
    if args.scenario is None or args.output is None:
        parser.error("--scenario and --output are required for evidence production")
    failure_stage = "input"
    run_id = ""
    dsn = ""
    cleanup_dsn = ""
    api_trace: list[dict[str, Any]] = []
    cost_report_snapshot_job_ids: list[str] = []
    output_payload: dict[str, Any] = {}
    exit_code = 2
    try:
        scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
        producer = scenario.get("producer_inputs") if isinstance(scenario, dict) else None
        if not isinstance(producer, Mapping):
            raise ProducerInputError("producer_inputs_missing")
        reject_caller_control(producer)
        tracked_execution_contract()
        profile_hash = _validate_oracle_profile_hash(producer, scenario)
        operation_inputs = validate_operation_inputs(producer.get("operation_inputs"))
        view_paths = resolve_view_paths(producer.get("runtime_scope"))
        view_paths["project_budget"] = project_budget_parity_view_path()
        runtime_view_paths = resolve_runtime_snapshot_paths(producer.get("runtime_scope"))
        runtime_manifest_paths = resolve_runtime_snapshot_paths(
            producer.get("runtime_scope"),
            manifest=True,
        )
        api_url = _loopback_url(
            os.environ.get("COSTFLOW_SEMANTIC_API_URL", ""), schemes={"http", "https"}
        )
        dsn = _loopback_url(
            os.environ.get("COSTFLOW_SEMANTIC_CLOUD_DSN", ""),
            schemes={"postgres", "postgresql"},
            database_prefix="costflow_semantic_",
        )
        cleanup_dsn = _semantic_cleanup_dsn(dsn)
        parent_amounts = scenario.get("parent_amounts")
        if not isinstance(parent_amounts, Mapping) or not parent_amounts:
            raise ProducerInputError("parent_amounts_missing")
        source_parent_amounts = scenario.get("source_parent_amounts")
        if not isinstance(source_parent_amounts, Mapping) or not source_parent_amounts:
            raise ProducerInputError("source_parent_amounts_missing")
        source_amount_binding = _validate_staging_parent_amounts(
            dsn,
            parent_amounts=source_parent_amounts,
        )
        tokens = {
            "account_a": os.environ.get("COSTFLOW_SEMANTIC_ACCOUNT_A_TOKEN", ""),
            "account_b": os.environ.get("COSTFLOW_SEMANTIC_ACCOUNT_B_TOKEN", ""),
        }
        if not all(tokens.values()):
            raise ProducerInputError("cloud_account_tokens_missing")
        sessions = {
            "account_a": os.environ.get("COSTFLOW_SEMANTIC_ACCOUNT_A_SESSION_ID", ""),
            "account_b": os.environ.get("COSTFLOW_SEMANTIC_ACCOUNT_B_SESSION_ID", ""),
        }
        if not all(sessions.values()):
            raise ProducerInputError("cloud_account_sessions_missing")
        run_id = f"semantic-{uuid.uuid4().hex}"
        _assert_clean_fixture_scope(dsn)
        failure_stage = "baseline_projection_jobs"
        baseline_jobs = _run_baseline_projection_jobs(
            dsn=dsn,
            api_url=api_url,
            token=tokens["account_a"],
            actor_session_id=sessions["account_a"],
            run_id=run_id,
            api_trace=api_trace,
        )
        cost_report_snapshot_job_ids.extend(
            str(row["job_id"])
            for row in baseline_jobs
            if str(row.get("job_type") or "") == "capture_cost_report_snapshot"
        )
        runtime_scope = dict(producer.get("runtime_scope") or {})
        contract_row_id = _select_contract_target(
            dsn,
            project_id=str(runtime_scope.get("project_id") or ""),
        )
        contract_ids = [
            str(value).strip()
            for value in (
                operation_inputs["contract_attribution"]
                .get("payload", {})
                .get("contract_attribution", [])
            )
            if str(value).strip()
        ]
        contract_revisions = _contract_base_revisions(
            dsn,
            contract_row_id=contract_row_id,
            contract_ids=contract_ids,
        )
        operation_responses: dict[str, Any] = {}
        off_process_parent_ids: list[str] = []
        cost_code_fixture_ids: list[str] = []
        contract_primary_target: dict[str, Any] | None = None
        synthetic_contract_ids: list[str] = []
        contract_fixture_cleanup: dict[str, int] | None = None
        cost_code_fixture_cleanup: dict[str, int] | None = None
        for operation in REQUIRED_OPERATION_SEQUENCE:
            requests = build_cloud_operation_requests(
                operation,
                operation_inputs[operation],
                runtime_scope={
                    **runtime_scope,
                    "actor_session_id": sessions["account_a"],
                },
                run_id=run_id,
                trusted_contract_row_id=contract_row_id,
                trusted_base_revisions=contract_revisions,
            )
            for request in requests:
                if (
                    request["phase"] == "setup"
                    and request["body"]["entity_type"] == "contract_ledger"
                ):
                    synthetic_contract_ids.append(str(request["body"]["entity_id"]))
                started = time.perf_counter()
                status, response, _headers = _http_json(
                    api_url,
                    method=CLOUD_OPERATION_METHOD,
                    path=CLOUD_OPERATION_PATH,
                    token=tokens["account_a"],
                    actor_session_id=sessions["account_a"],
                    operation_id=request["operation_id"],
                    body=request["body"],
                )
                api_trace.append(
                    {
                        "method": CLOUD_OPERATION_METHOD,
                        "path": CLOUD_OPERATION_PATH,
                        "status_code": status,
                        "operation_id": request["operation_id"],
                        "abstract_operation": operation,
                        "phase": request["phase"],
                        "typed_operation": request["body"]["operation"],
                        "entity_type": request["body"]["entity_type"],
                        "response_hash": canonical_hash(response),
                        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
                    }
                )
                _execute_target_jobs(
                    api_url=api_url,
                    token=tokens["account_a"],
                    actor_session_id=sessions["account_a"],
                    operation_id=request["operation_id"],
                    job_ids=_response_queued_job_ids(response),
                    abstract_operation=f"{operation}_execution",
                    phase=request["phase"],
                    api_trace=api_trace,
                )
                if request["phase"] == "primary":
                    operation_responses[operation] = response
                    if request["body"]["entity_type"] == "cost_code_dict":
                        cost_code_fixture_ids.append(str(request["body"]["entity_id"]))
                    if operation == "contract_attribution":
                        contract_primary_target = _read_contract_target(
                            dsn,
                            contract_row_id=contract_row_id,
                        )
                        observed_contracts = json.loads(
                            str(contract_primary_target.get("contract_ids_json") or "[]")
                        )
                        if observed_contracts != contract_ids:
                            raise ProducerInputError("contract_authoritative_attribution_mismatch")
                        if str(contract_primary_target.get("recognized_project_id") or "") != str(
                            runtime_scope.get("project_id") or ""
                        ):
                            raise ProducerInputError("contract_authoritative_project_mismatch")
                        contract_fixture_cleanup = _cleanup_contract_operation_fixture(
                            cleanup_dsn,
                            contract_row_id=contract_row_id,
                            contract_ids=synthetic_contract_ids,
                        )
                elif operation == "offprocess_payments" and request["phase"] == "setup":
                    _bind_off_process_payment_request(requests, response)
                    authoritative = response.get("authoritative")
                    if isinstance(authoritative, Mapping):
                        parent_id = str(authoritative.get("off_process_cost_id") or "").strip()
                        if parent_id:
                            off_process_parent_ids.append(parent_id)
        # A generic operation may enqueue a full split rebuild.  Fence those
        # jobs before installing the run-scoped financial source facts so the
        # fixture is measured by rollup jobs, not overwritten by an older
        # whole-source projection task.
        _drain_operation_jobs(
            dsn=dsn,
            api_url=api_url,
            token=tokens["account_a"],
            actor_session_id=sessions["account_a"],
            run_id=run_id,
            phase="operation_barrier",
            api_trace=api_trace,
        )
        if contract_primary_target is None:
            raise ProducerInputError("contract_authoritative_readback_missing")
        cost_code_fixture_cleanup = _cleanup_cost_code_operation_fixtures(
            cleanup_dsn,
            codes=cost_code_fixture_ids,
        )
        finance_fixture = _setup_complex_financial_fixture(
            dsn=dsn,
            cleanup_dsn=cleanup_dsn,
            api_url=api_url,
            token=tokens["account_a"],
            actor_session_id=sessions["account_a"],
            run_id=run_id,
            api_trace=api_trace,
        )
        try:
            # Mutation responses can precede their projection jobs.  Complete the
            # run-scoped job/readback barrier before any authoritative view read so
            # a clean database behaves identically to a retry after the worker has
            # caught up.
            _drain_operation_jobs(
                dsn=dsn,
                api_url=api_url,
                token=tokens["account_a"],
                actor_session_id=sessions["account_a"],
                run_id=run_id,
                phase="finance_barrier",
                api_trace=api_trace,
            )
            offprocess_operation_records = _semantic_records(
                operation_responses["offprocess_payments"],
                source="operation:offprocess_payments",
            )
            finance_fixture_records = _read_complex_financial_fixture(
                dsn,
                fixture=finance_fixture,
                record_identity=str(offprocess_operation_records[0]["record_identity"]),
                revision=int(offprocess_operation_records[0]["revision"]),
            )
        finally:
            try:
                finance_fixture_cleanup = _cleanup_complex_financial_fixture(
                    cleanup_dsn,
                    fixture=finance_fixture,
                )
            finally:
                off_process_fixture_cleanup = _cleanup_off_process_operation_fixtures(
                    cleanup_dsn,
                    parent_ids=off_process_parent_ids,
                )
        # Mutation and finance probes intentionally exercise projection jobs.
        # Their source fixtures are deleted above, but the materialized
        # projections still describe the transient fixture state.  Rebuild the
        # complete authority only after every fixture cleanup, then take the
        # formal PostgreSQL/read-model evidence from that restored state.
        restored_baseline_jobs = _run_baseline_projection_jobs(
            dsn=dsn,
            api_url=api_url,
            token=tokens["account_a"],
            actor_session_id=sessions["account_a"],
            run_id=f"{run_id}:restored",
            api_trace=api_trace,
        )
        cost_report_snapshot_job_ids.extend(
            str(row["job_id"])
            for row in restored_baseline_jobs
            if str(row.get("job_type") or "") == "capture_cost_report_snapshot"
        )
        pg = _pg_readback(
            dsn,
            run_id=run_id,
            contract_target=contract_primary_target,
            parent_amounts=parent_amounts,
        )
        raw_client_views: dict[str, dict[str, Mapping[str, Any]]] = {}
        for account, token in tokens.items():
            raw_views: dict[str, Mapping[str, Any]] = {}
            for view, path in view_paths.items():

                def fetch_page(
                    page_path: str,
                    *,
                    bound_token: str = token,
                    bound_account: str = account,
                    bound_view: str = view,
                ) -> dict[str, Any]:
                    _status, page, _headers = _http_json(
                        api_url,
                        method="GET",
                        path=page_path,
                        token=bound_token,
                        actor_session_id=sessions[bound_account],
                        operation_id=f"{run_id}:view:{bound_account}:{bound_view}",
                    )
                    return page

                response = _collect_paginated_view_response(str(path), fetch_page)
                raw_views[str(view)] = response
            raw_client_views[account] = raw_views
        runtime_client_views: dict[str, dict[str, Mapping[str, Any]]] = {}
        runtime_client_manifests: dict[str, dict[str, Mapping[str, Any]]] = {}
        with tempfile.TemporaryDirectory(prefix="costflow-runtime-flow-pages-") as cache_dir:
            flow_store = VerifiedSnapshotStore(Path(cache_dir) / "verified-flow.sqlite")
            for account, token in tokens.items():
                account_views: dict[str, Mapping[str, Any]] = {}
                account_manifests: dict[str, Mapping[str, Any]] = {}
                for view in runtime_view_paths:
                    scope_key = _runtime_snapshot_scope_key(view, runtime_scope)
                    cursor = ""
                    seen_cursors: set[str] = set()
                    seen_row_keys: set[str] = set()
                    first_manifest_response: dict[str, Any] | None = None
                    first_page_hash = ""
                    flow_identity: tuple[str, int, int, str, str] | None = None
                    while True:
                        manifest_path = (
                            _path_with_cursor(runtime_manifest_paths[view], cursor)
                            if cursor
                            else runtime_manifest_paths[view]
                        )
                        snapshot_path = (
                            _path_with_cursor(runtime_view_paths[view], cursor)
                            if cursor
                            else runtime_view_paths[view]
                        )
                        _status, manifest_response, _headers = _http_json(
                            api_url,
                            method="GET",
                            path=manifest_path,
                            token=token,
                            actor_session_id=sessions[account],
                            operation_id=(
                                f"{run_id}:runtime-manifest:{account}:{view}:{len(seen_cursors)}"
                            ),
                            timeout_seconds=_RUNTIME_VIEW_HTTP_TIMEOUT_SECONDS,
                        )
                        _status, snapshot_response, _headers = _http_json(
                            api_url,
                            method="GET",
                            path=snapshot_path,
                            token=token,
                            actor_session_id=sessions[account],
                            operation_id=(
                                f"{run_id}:runtime-snapshot:{account}:{view}:{len(seen_cursors)}"
                            ),
                            timeout_seconds=_RUNTIME_VIEW_HTTP_TIMEOUT_SECONDS,
                        )
                        validated = _validate_runtime_snapshot_pair(
                            manifest_response,
                            snapshot_response,
                            view_key=view,
                            scope_key=scope_key,
                            cursor=cursor,
                        )
                        if view != "flow":
                            account_views[view] = validated
                            account_manifests[view] = dict(manifest_response)
                            break

                        payload = dict(validated["payload"])
                        paging = dict(payload["paging"])
                        page_rows = [dict(row) for row in payload["rows"]]
                        page_row_keys = [str(row.get("row_key") or "") for row in page_rows]
                        if (
                            any(not row_key for row_key in page_row_keys)
                            or len(set(page_row_keys)) != len(page_row_keys)
                            or seen_row_keys.intersection(page_row_keys)
                        ):
                            raise ProducerInputError("cloud_runtime_flow_row_identity_duplicate")
                        seen_row_keys.update(page_row_keys)
                        identity = (
                            str(validated.get("revision") or ""),
                            int(validated.get("event_sequence") or 0),
                            int(validated.get("total_count") or 0),
                            str(validated.get("logical_hash") or ""),
                            str(validated.get("full_content_hash") or ""),
                        )
                        if flow_identity is None:
                            flow_identity = identity
                            first_manifest_response = dict(manifest_response)
                            first_page_hash = str(validated.get("content_hash") or "")
                        elif identity != flow_identity:
                            raise ProducerInputError("cloud_runtime_flow_identity_changed")
                        next_cursor = str(paging.get("next_cursor") or "")
                        flow_scope = CloudScope(account, "local", scope_key, "flow")
                        flow_store.activate_page(
                            SnapshotEnvelope(
                                manifest=SnapshotManifest(
                                    scope=flow_scope,
                                    revision=identity[0],
                                    content_hash=str(validated.get("content_hash") or ""),
                                    event_sequence=identity[1],
                                    total_count=identity[2],
                                    full_content_hash=identity[4],
                                    logical_hash=identity[3],
                                    next_cursor=next_cursor,
                                    state=str(
                                        manifest_response.get("state") or "incomplete"
                                    ),
                                    presentation_contract_version=str(
                                        manifest_response.get(
                                            "presentation_contract_version"
                                        )
                                        or ""
                                    ),
                                    missing_requirements=tuple(
                                        str(requirement)
                                        for requirement in (
                                            manifest_response.get(
                                                "missing_requirements"
                                            )
                                            or ()
                                        )
                                    ),
                                    authoritative_footer=dict(
                                        manifest_response.get("authoritative_footer") or {}
                                    ),
                                ),
                                payload=payload,
                            )
                        )
                        if not next_cursor:
                            break
                        if next_cursor in seen_cursors or next_cursor == cursor:
                            raise ProducerInputError("cloud_runtime_flow_cursor_repeated")
                        seen_cursors.add(next_cursor)
                        cursor = next_cursor

                    if view != "flow":
                        continue
                    if flow_identity is None or first_manifest_response is None:
                        raise ProducerInputError("cloud_runtime_flow_page_chain_missing")
                    complete = flow_store.load_complete_flow(
                        SnapshotManifest(
                            scope=CloudScope(account, "local", scope_key, "flow"),
                            revision=flow_identity[0],
                            content_hash=first_page_hash,
                            event_sequence=flow_identity[1],
                            total_count=flow_identity[2],
                            full_content_hash=flow_identity[4],
                            logical_hash=flow_identity[3],
                            state=str(
                                first_manifest_response.get("state") or "incomplete"
                            ),
                            presentation_contract_version=str(
                                first_manifest_response.get(
                                    "presentation_contract_version"
                                )
                                or ""
                            ),
                            missing_requirements=tuple(
                                str(requirement)
                                for requirement in (
                                    first_manifest_response.get("missing_requirements")
                                    or ()
                                )
                            ),
                            authoritative_footer=dict(
                                first_manifest_response.get("authoritative_footer") or {}
                            ),
                        )
                    )
                    if complete is None:
                        raise ProducerInputError("cloud_runtime_flow_complete_cache_invalid")
                    complete_rows = [dict(row) for row in complete.payload.get("rows") or ()]
                    if (
                        len(complete_rows) != 1745
                        or len(seen_row_keys) != len(complete_rows)
                        or str((complete.payload.get("paging") or {}).get("next_cursor") or "")
                        or canonical_flow_content_hash(complete_rows) != flow_identity[4]
                        or canonical_snapshot_content_hash(complete.payload)
                        != complete.manifest.content_hash
                    ):
                        raise ProducerInputError("cloud_runtime_flow_complete_cache_mismatch")
                    merged_response = {
                        **dict(validated),
                        "content_hash": complete.manifest.content_hash,
                        "next_cursor": "",
                        "payload": complete.payload,
                    }
                    merged_projection = dict(first_manifest_response["projections"][0])
                    merged_projection["content_hash"] = complete.manifest.content_hash
                    merged_manifest_response = {
                        **first_manifest_response,
                        "content_hash": complete.manifest.content_hash,
                        "next_cursor": "",
                        "projections": [merged_projection],
                    }
                    account_views[view] = _validate_runtime_snapshot_pair(
                        merged_manifest_response,
                        merged_response,
                        view_key=view,
                        scope_key=scope_key,
                    )
                    account_manifests[view] = merged_manifest_response
                runtime_client_views[account] = account_views
                runtime_client_manifests[account] = account_manifests
        for view in view_paths:
            account_hashes = {
                canonical_hash(_cross_account_view_payload(raw_client_views[account][str(view)]))
                for account in raw_client_views
            }
            if len(account_hashes) != 1:
                raise ProducerInputError("cloud_view_cross_account_mismatch")
        for view in runtime_view_paths:
            account_hashes = {
                canonical_hash(_cross_account_view_payload(runtime_client_views[account][view]))
                for account in runtime_client_views
            }
            if len(account_hashes) != 1:
                raise ProducerInputError("cloud_runtime_view_cross_account_mismatch")
        failure_stage = "view_snapshot"
        oracle_bundle = _cloud_view_oracle_cells(
            producer=producer,
            projection_rows=list(pg["projection_rows"]),
            project_id=str(runtime_scope.get("project_id") or ""),
            failure_output_path=None,
        )
        clients = {}
        for account in raw_client_views:
            runtime_views = runtime_client_views[account]
            actual_views = {
                view: _view_evidence(
                    response,
                    manifest_response=runtime_client_manifests[account][view],
                    view_key=view,
                    scope_key=_runtime_snapshot_scope_key(view, runtime_scope),
                )
                for view, response in runtime_views.items()
            }
            clients[account] = {"actual_views": actual_views}
        raw_account_a_views = raw_client_views["account_a"]
        _status, project_response, _headers = _http_json(
            api_url,
            method="GET",
            path="/read-models/projects",
            token=tokens["account_a"],
            actor_session_id=sessions["account_a"],
            operation_id=f"{run_id}:fixture:projects",
        )
        project_payload = _response_payload(project_response)
        if not isinstance(project_payload, list):
            raise ProducerInputError("cloud_project_master_payload_invalid")
        all_project_ids = sorted(
            {
                str(row.get("project_uid") or "").strip()
                for row in project_payload
                if isinstance(row, Mapping) and str(row.get("project_uid") or "").strip()
            }
        )
        if not all_project_ids:
            raise ProducerInputError("cloud_project_master_payload_empty")
        _status, vendor_response, _headers = _http_json(
            api_url,
            method="GET",
            path="/read-models/vendors",
            token=tokens["account_a"],
            actor_session_id=sessions["account_a"],
            operation_id=f"{run_id}:fixture:vendors",
        )
        fixture_view_responses = dict(raw_account_a_views)
        # An empty project_ids query means the authenticated user's complete
        # authorized scope.  Do not serialize hundreds of repeated project_ids:
        # that crosses common request-line limits before the evidence adapter
        # reaches the actual read model.
        for fixture_view, fixture_path in _MASTER_FIXTURE_VIEW_PATHS.items():

            def fetch_fixture_page(
                page_path: str,
                *,
                bound_fixture_view: str = fixture_view,
            ) -> dict[str, Any]:
                _status, page, _headers = _http_json(
                    api_url,
                    method="GET",
                    path=page_path,
                    token=tokens["account_a"],
                    actor_session_id=sessions["account_a"],
                    operation_id=f"{run_id}:fixture:{bound_fixture_view}",
                    timeout_seconds=_RUNTIME_VIEW_HTTP_TIMEOUT_SECONDS,
                )
                return page

            fixture_view_responses[fixture_view] = _collect_paginated_view_response(
                fixture_path,
                fetch_fixture_page,
            )
        fixture_records = _cloud_master_fixture_records(
            view_responses=fixture_view_responses,
            project_response=project_response,
            vendor_response=vendor_response,
            leaf_rows=list(pg["leaf_rows"]),
            active_project_ids=list(pg["active_project_ids"]),
            excluded_off_process_ids=tuple(off_process_parent_ids),
            excluded_vendor_ids=_EXCLUDED_STAGING_VENDOR_IDS,
        )
        for account, raw_views in raw_client_views.items():
            clients[account]["views"] = _semantic_cloud_views(
                pg=pg,
                raw_views=raw_views,
                runtime_views=runtime_client_views[account],
                actual_views=clients[account]["actual_views"],
                oracle_bundle=oracle_bundle,
                master_fixture_records=fixture_records,
                project_id=str(runtime_scope.get("project_id") or ""),
            )
        supplier_authorities = {
            canonical_hash(
                dict(
                    (
                        response.get("payload")
                        if isinstance(response.get("payload"), Mapping)
                        else response
                    ).get("authority")
                    or {}
                )
            )
            for response in (raw_client_views[account]["supplier"] for account in raw_client_views)
        }
        if len(supplier_authorities) != 1:
            raise ProducerInputError("cloud_supplier_authority_cross_account_mismatch")
        supplier_payload = raw_client_views["account_a"]["supplier"]
        supplier_payload = (
            supplier_payload.get("payload")
            if isinstance(supplier_payload.get("payload"), Mapping)
            else supplier_payload
        )
        supplier_authority = dict(supplier_payload.get("authority") or {})
        if supplier_authority != {
            "scope": "GLOBAL",
            "membership": "costflow.dynamic_cost.record_in_dynamic",
            "unmatched": "INCLUDE",
            "money": "numeric_decimal_round_half_up_after_aggregation",
        }:
            raise ProducerInputError("cloud_supplier_authority_invalid")
        operation_evidence = {
            key: (
                _contract_operation_records(
                    pg,
                    value,
                    abstract_payload=dict(
                        operation_inputs["contract_attribution"].get("payload", {})
                    ),
                )
                if key == "contract_attribution"
                else _semantic_records(value, source=f"operation:{key}")
            )
            for key, value in operation_responses.items()
        }
        pg_evidence = {
            key: value for key, value in pg.items() if key not in {"projection_rows", "source_rows"}
        }
        runtime_evidence = {
            "operation": operation_evidence,
            "view": clients["account_a"]["views"],
            "postgres": pg_evidence,
        }
        fixtures = {
            fixture_id: (
                fixture_records[fixture_id]
                if fixture_id in fixture_records
                else finance_fixture_records
                if fixture_id == "finance.complex_contract_off_process.v1"
                else operation_evidence["offprocess_payments"]
                if fixture_id == "finance.off_process_parent_child.v1"
                else _resolve_fixed_evidence(selector, runtime_evidence)
            )
            for fixture_id, selector in CLOUD_FIXTURE_EVIDENCE.items()
        }
        rule_invocations = []
        for rule_id in sorted(REQUIRED_RULE_IDS):
            selector = CLOUD_RULE_EVIDENCE[rule_id]
            selected = _resolve_fixed_evidence(selector, runtime_evidence)
            rule_invocations.append(
                {
                    "rule_id": rule_id,
                    "status": "passed",
                    "selector": list(selector),
                    "producer": _producer_label(selector),
                    **oracle_rule_audit_metadata(rule_id),
                    "result_hash": canonical_hash(selected),
                }
            )
        binding = {
            "source_content_hash": scenario["active_source_manifest"]["content_hash"],
            "project_master_revision": scenario["project_master_revision"],
            "project_master_manifest": scenario["project_master_manifest"],
            "cost_code_dict_revision": scenario["cost_code_dict_revision"],
            **scenario["release_identity"],
        }
        evidence = {
            "schema_version": SCHEMA_VERSION,
            "execution_path": "cloud_api_job_postgres",
            "input_binding": binding,
            "postgres_binding": {
                "engine": "postgresql",
                "mode": "shadow",
                "source_record_count": len(pg["source_rows"]),
                "database_fingerprint": scenario["release_identity"]["database_fingerprint"],
            },
            "supplier_authority": supplier_authority,
            "oracle_profile_hash": profile_hash,
            "rule_invocations": rule_invocations,
            "differential_fixtures": fixtures,
            "leaf_rows": pg["leaf_rows"],
            "approved_leaf_matrix_project_ids": pg["active_project_ids"],
            "approved_leaf_matrix_bindings": _vendor_matrix_bindings(
                list(pg["leaf_rows"]),
                active_project_ids=list(pg["active_project_ids"]),
                recognition_records=list(fixtures["recognition.vendor.v1"]),
            ),
            # No current canonical projection surface exposes auditable
            # leaf-to-view-record lineage. The explicit empty set preserves the
            # approved 0..N tuple contract without inferring aggregate targets.
            "approved_leaf_view_bindings": [],
            "operations": operation_evidence,
            "views": clients["account_a"]["views"],
            "actual_views": clients["account_a"]["actual_views"],
            "clients": clients,
            "execution_trace": {
                "api_requests": api_trace,
                "jobs": [
                    {
                        "job_id": str(row["job_id"]),
                        "job_type": str(row["job_type"]),
                        "status": str(row["status"]),
                        "output_revision": int(row["output_revision"]),
                    }
                    for row in pg["jobs"]
                ],
                "baseline_jobs": [
                    {
                        "job_id": str(row["job_id"]),
                        "job_type": str(row["job_type"]),
                        "status": str(row["status"]),
                        "output_revision": int(row["output_revision"]),
                    }
                    for row in baseline_jobs
                ],
                "restored_baseline_jobs": [
                    {
                        "job_id": str(row["job_id"]),
                        "job_type": str(row["job_type"]),
                        "status": str(row["status"]),
                        "output_revision": int(row["output_revision"]),
                    }
                    for row in restored_baseline_jobs
                ],
                "finance_fixture_cleanup": finance_fixture_cleanup,
                "off_process_fixture_cleanup": off_process_fixture_cleanup,
                "contract_fixture_cleanup": contract_fixture_cleanup,
                "cost_code_fixture_cleanup": cost_code_fixture_cleanup,
                "source_amount_binding": source_amount_binding,
                "raw_view_receipts": {
                    account: {
                        view: {
                            "revision": _response_revision(response),
                            "content_hash": str(response.get("content_hash") or ""),
                            "response_hash": canonical_hash(response),
                        }
                        for view, response in views.items()
                    }
                    for account, views in runtime_client_views.items()
                },
                "runtime_manifest_receipts": {
                    account: {
                        view: {
                            "revision": str(manifest.get("revision") or ""),
                            "content_hash": str(manifest.get("content_hash") or ""),
                            "manifest_hash": canonical_hash(manifest),
                        }
                        for view, manifest in manifests.items()
                    }
                    for account, manifests in runtime_client_manifests.items()
                },
            },
            "postgres_readback_hash": canonical_hash(pg_evidence),
        }
        output_payload = evidence
        exit_code = 0
    except Exception as exc:  # noqa: BLE001 - every producer exit must clean its run
        error = safe_exception_evidence("cloud_adapter", exc)
        database_readback: list[dict[str, Any]] = []
        if dsn and run_id:
            try:
                database_readback = _read_operation_jobs(dsn, run_id=run_id)
            except Exception as readback_error:
                database_readback = [
                    {
                        "readback_error": safe_exception_evidence(
                            "cloud_adapter_database_readback",
                            readback_error,
                        )
                    }
                ]
        output_payload = {
            "schema_version": SCHEMA_VERSION,
            "ready": False,
            "classification": "EVIDENCE_METHOD_RED",
            "error_code": error["stable_error_code"],
            "execution_failure": {
                "stage": failure_stage,
                "id": run_id or "cloud_adapter",
                "exception": error,
                "child_outcome": safe_evidence_value(getattr(exc, "execution_outcome", {})),
                "api_trace": safe_evidence_value(api_trace),
                "job_identity": {
                    "run_id": run_id,
                    "database_readback": safe_evidence_value(database_readback),
                },
            },
        }
        exit_code = 2

    cost_report_snapshot_cleanup: dict[str, Any] = {
        "status": "not_required",
        "tracked_job_ids": sorted(set(cost_report_snapshot_job_ids)),
        "job_ids": [],
        "selected_snapshot_count": 0,
        "deleted_snapshot_count": 0,
        "remaining_snapshot_count": 0,
    }
    if cleanup_dsn and run_id:
        try:
            import psycopg

            with psycopg.connect(cleanup_dsn) as connection, connection.cursor() as cur:
                cur.execute(
                    """select job_id
                    from business_compute_jobs
                    where job_type='capture_cost_report_snapshot'
                      and (operation_id=%s or operation_id like %s)
                    order by job_id""",
                    (run_id, f"{run_id}:%"),
                )
                actual_job_ids = sorted({str(row[0]) for row in cur.fetchall()})
                tracked_job_ids = sorted(set(cost_report_snapshot_job_ids))
                if not set(tracked_job_ids).issubset(actual_job_ids):
                    raise ProducerInputError("cloud_cost_report_snapshot_job_tracking_mismatch")
                cur.execute(
                    """select id
                    from cloud_cost_snapshots
                    where org_id='local'
                      and coalesce(
                        coalesce(nullif(snapshot_json,''),'{}')::jsonb
                          ->>'captured_by_job_id',''
                      )=any(%s::text[])
                    order by id for update""",
                    (actual_job_ids,),
                )
                selected_snapshot_ids = sorted(str(row[0]) for row in cur.fetchall())
                cur.execute(
                    """delete from cloud_cost_snapshots
                    where org_id='local'
                      and coalesce(
                        coalesce(nullif(snapshot_json,''),'{}')::jsonb
                          ->>'captured_by_job_id',''
                      )=any(%s::text[])
                    returning id""",
                    (actual_job_ids,),
                )
                deleted_snapshot_ids = sorted(str(row[0]) for row in cur.fetchall())
                cur.execute(
                    """select count(*)
                    from cloud_cost_snapshots
                    where org_id='local'
                      and coalesce(
                        coalesce(nullif(snapshot_json,''),'{}')::jsonb
                          ->>'captured_by_job_id',''
                      )=any(%s::text[])""",
                    (actual_job_ids,),
                )
                remaining_snapshot_count = int(cur.fetchone()[0])
                if deleted_snapshot_ids != selected_snapshot_ids or remaining_snapshot_count != 0:
                    raise ProducerInputError("cloud_cost_report_snapshot_cleanup_incomplete")
            cost_report_snapshot_cleanup = {
                "status": "succeeded",
                "tracked_job_ids": tracked_job_ids,
                "job_ids": actual_job_ids,
                "selected_snapshot_count": len(selected_snapshot_ids),
                "deleted_snapshot_count": len(deleted_snapshot_ids),
                "remaining_snapshot_count": remaining_snapshot_count,
            }
        except Exception as cleanup_exc:  # noqa: BLE001 - persist a secret-safe cleanup RED
            cost_report_snapshot_cleanup["status"] = "failed"
            cleanup_error = safe_exception_evidence(
                "cloud_cost_report_snapshot_cleanup",
                cleanup_exc,
            )
            prior_error_code = str(output_payload.get("error_code") or "")
            output_payload = {
                "schema_version": SCHEMA_VERSION,
                "ready": False,
                "classification": "EVIDENCE_METHOD_RED",
                "error_code": "cloud_cost_report_snapshot_cleanup_failed",
                "execution_failure": {
                    "stage": "cost_report_snapshot_cleanup",
                    "id": run_id,
                    "exception": cleanup_error,
                    "prior_error_code": prior_error_code,
                    "cost_report_snapshot_cleanup": cost_report_snapshot_cleanup,
                },
            }
            exit_code = 2

    if exit_code == 0:
        output_payload["execution_trace"]["cost_report_snapshot_cleanup"] = (
            cost_report_snapshot_cleanup
        )
        failure_stage = "output"
        with args.output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(output_payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
    else:
        execution_failure = output_payload.setdefault("execution_failure", {})
        execution_failure["cost_report_snapshot_cleanup"] = cost_report_snapshot_cleanup
        _write_failure_output(args.output, output_payload)
        print(json.dumps(output_payload, ensure_ascii=False, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
