#!/usr/bin/env python3
"""Run every registered typed-mutation scenario against disposable staging."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.authority_mutation_scenarios import mutation_scenarios  # noqa: E402
from scripts.phase9_full_cloud_authority_terminal import (  # noqa: E402
    HttpPort,
    RealHttp,
    RealUiDriver,
    Scenario,
    TerminalExecutionError,
    TerminalInputError,
    _validate_authority_trace,
    load_scenario,
)
from scripts.phase9_terminal_credentials import (  # noqa: E402
    TerminalCredentialError,
    assert_secret_free_command,
    complete_red_evidence,
    safe_error_payload,
    safe_evidence_value,
    safe_subprocess_evidence,
)

SCHEMA = "costflow.authority_mutation_terminal.v1"
PREPARE_RECEIPT_SCHEMA = "costflow.authority_mutation_prepare.v1"
_HEX64 = frozenset("0123456789abcdef")
_PERMISSION_DENIAL_CODES = frozenset(
    {"business_permission_denied", "project_access_denied"}
)


def _setup_driver(raw: dict[str, Any]) -> tuple[str, ...]:
    """Return only the tracked exact-H fixture setup driver."""
    if "mutation_setup_driver" in raw:
        raise TerminalInputError("caller_mutation_setup_driver_forbidden")
    tracked = ROOT / "scripts" / "phase9_authority_mutation_setup.py"
    if not tracked.is_file():
        raise TerminalInputError("mutation_setup_driver_missing")
    return (sys.executable, str(tracked))


def _canonical_sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _error_code(payload: dict[str, Any]) -> str:
    detail = payload.get("detail")
    source = detail if isinstance(detail, dict) else payload
    return str(source.get("code") or "").strip()


class FixturePreparer(Protocol):
    def prepare(self, fixture: dict[str, Any]) -> None: ...


class MutationPostgresPort(Protocol):
    def capture(
        self,
        fixture: dict[str, Any],
        receipt: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]: ...


class RealFixturePreparer:
    """Invoke the staging-owned reset/seed command before each scenario."""

    def __init__(self, command: tuple[str, ...], *, scenario_path: Path, work_dir: Path) -> None:
        if not command:
            raise TerminalInputError("mutation_setup_driver_missing")
        self.command = command
        self.scenario_path = scenario_path
        self.work_dir = work_dir

    def prepare(self, fixture: dict[str, Any]) -> None:
        operation = str(fixture["operation"])
        entity_type = str(fixture["entity_type"])
        output = self.work_dir / f"prepare-{operation}-{entity_type}.json"
        command = [
            *self.command,
            "--operation",
            operation,
            "--entity-type",
            entity_type,
            "--dependencies-json",
            json.dumps(fixture["setup_dependencies"], separators=(",", ":")),
            "--scenario",
            str(self.scenario_path),
            "--output",
            str(output),
        ]
        try:
            assert_secret_free_command(command)
            completed = subprocess.run(
                command,
                cwd=str(self.work_dir),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except TerminalCredentialError as exc:
            raise TerminalExecutionError(exc.code) from None
        except (OSError, subprocess.SubprocessError) as exc:
            child_outcome = safe_subprocess_evidence(
                f"mutation:{operation}:{entity_type}:setup",
                stage="fixture_setup",
                returncode=None,
                stdout=getattr(exc, "stdout", None),
                stderr=getattr(exc, "stderr", None),
                error=exc,
            )
            raise TerminalExecutionError(
                f"mutation_setup_driver_failed:{operation}:{entity_type}",
                item_id=f"mutation:{operation}:{entity_type}",
                original_error_type=type(exc).__name__,
                original_error_message=str(exc),
                child_outcome=child_outcome,
                diagnostic={
                    "item": f"mutation:{operation}:{entity_type}",
                    "field": "fixture_setup_receipt",
                    "expected": {
                        "schema": PREPARE_RECEIPT_SCHEMA,
                        "operation": operation,
                        "entity_type": entity_type,
                        "prepared": True,
                        "setup_dependencies": fixture["setup_dependencies"],
                    },
                    "actual": "setup subprocess did not complete",
                    "provenance": "RealFixturePreparer.prepare",
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_authority_mutation_scenarios.py:"
                    "RealFixturePreparer.prepare"
                ),
            ) from None
        if completed.returncode != 0 or not output.is_file():
            child_outcome = safe_subprocess_evidence(
                f"mutation:{operation}:{entity_type}:setup",
                stage="fixture_setup",
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )
            try:
                child_payload = json.loads(completed.stdout)
            except (TypeError, json.JSONDecodeError):
                child_payload = None
            if isinstance(child_payload, dict):
                child_outcome["child_output"] = safe_evidence_value(child_payload)
            raise TerminalExecutionError(
                f"mutation_setup_driver_failed:{operation}:{entity_type}",
                item_id=f"mutation:{operation}:{entity_type}",
                child_outcome=child_outcome,
                diagnostic={
                    "item": f"mutation:{operation}:{entity_type}",
                    "field": "fixture_setup_receipt",
                    "expected": {
                        "schema": PREPARE_RECEIPT_SCHEMA,
                        "operation": operation,
                        "entity_type": entity_type,
                        "prepared": True,
                        "setup_dependencies": fixture["setup_dependencies"],
                    },
                    "actual": {
                        "returncode": completed.returncode,
                        "output_exists": output.is_file(),
                    },
                    "provenance": "RealFixturePreparer.prepare",
                    "blocked_by": [],
                },
                first_failure_code_location=(
                    "scripts/phase9_authority_mutation_scenarios.py:"
                    "RealFixturePreparer.prepare"
                ),
            )
        try:
            receipt = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise TerminalExecutionError(
                f"mutation_setup_receipt_invalid:{operation}:{entity_type}"
            ) from exc
        if not isinstance(receipt, dict) or receipt != {
            "schema": PREPARE_RECEIPT_SCHEMA,
            "operation": operation,
            "entity_type": entity_type,
            "prepared": True,
            "setup_dependencies": fixture["setup_dependencies"],
        }:
            raise TerminalExecutionError(
                f"mutation_setup_receipt_invalid:{operation}:{entity_type}"
            )


class RealMutationPostgres:
    """Capture immutable mutation, revision, audit, and event evidence from PostgreSQL."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def capture(
        self,
        fixture: dict[str, Any],
        receipt: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover - staging dependency
            raise TerminalExecutionError("psycopg_unavailable") from exc
        query = """
            select
                mutation.audit_id,
                mutation.operation_id,
                mutation.operation,
                mutation.entity_type,
                mutation.entity_key,
                mutation.revision,
                mutation.idempotency_key,
                coalesce(
                    nullif(mutation.authoritative_result,'{}'::jsonb),
                    event.authoritative_result
                ) as authoritative_result,
                event.authoritative_result as event_authoritative_result,
                event.scope_key as event_scope_key,
                event.event_sequence,
                event.revision as event_revision,
                event.content_hash as event_content_hash,
                revision.revision as current_revision,
                (select count(*) from business_mutations where idempotency_key=%s)
                    as mutation_count,
                (select count(*) from business_change_events where audit_id=mutation.audit_id)
                    as event_count
            from business_mutations mutation
            join business_change_events event on event.audit_id=mutation.audit_id
            join business_revisions revision on revision.entity_key=mutation.entity_key
            where mutation.audit_id=%s
        """
        try:
            with (
                psycopg.connect(self.dsn, row_factory=dict_row) as connection,
                connection.cursor() as cursor,
            ):
                cursor.execute("set transaction read only")
                cursor.execute(query, (idempotency_key, str(receipt.get("audit_id") or "")))
                row = cursor.fetchone()
        except Exception:
            raise TerminalExecutionError("staging_postgres_readback_failed") from None
        if row is None:
            raise TerminalExecutionError("mutation_postgres_receipt_missing")
        captured = dict(row)
        expected = {
            "audit_id": receipt.get("audit_id"),
            "operation_id": receipt.get("operation_id"),
            "operation": fixture["operation"],
            "entity_type": fixture["entity_type"],
            "revision": receipt.get("revision"),
            "idempotency_key": idempotency_key,
            "event_sequence": receipt.get("event_sequence"),
            "event_revision": receipt.get("revision"),
        }
        for field, value in expected.items():
            if str(captured.get(field) or "") != str(value or ""):
                raise TerminalExecutionError(f"mutation_postgres_{field}_mismatch")
        # An SSE event can intentionally omit bank details or a moved row's
        # contents. Verify each actual payload against its own hash, and the
        # permitted event projection, rather than equating two different hashes.
        authoritative = captured.get("authoritative_result")
        content_hash = _canonical_sha(authoritative)
        if authoritative != receipt.get("authoritative") or content_hash != receipt.get("content_hash"):
            raise TerminalExecutionError("mutation_postgres_content_hash_mismatch")
        expected_event = dict(authoritative)
        entity_type = fixture["entity_type"]
        if entity_type == "financial_ledger":
            expected_event = {key: authoritative.get(key) for key in
                              ("project_id", "revision", "version_id", "financial_changed")}
        elif entity_type in {"contract_ledger", "contract_ledger_line", "split_row"}:
            expected_event = {
                "row_id" if entity_type == "split_row" else "id": fixture["request"]["entity_id"],
                "revision": receipt["revision"], "is_deleted": bool(authoritative.get("is_deleted")),
            }
        invalidation = authoritative.get("invalidation")
        request = fixture["request"]
        requested = request.get("payload") or {}
        project = requested.get("project_id") or requested.get("project_uid") or (
            request.get("entity_id") if entity_type.startswith("project_") else ""
        )
        scopes = set((invalidation or {}).get("project_ids") or ())
        scopes.add(str(project or "__org__"))
        if entity_type == "financial_ledger":
            scopes = {str(request["entity_id"])}
        if captured.get("event_scope_key") not in scopes:
            raise TerminalExecutionError("mutation_postgres_event_scope_mismatch")
        if invalidation:
            scope = captured.get("event_scope_key")
            expected_event["invalidation"] = (
                {"global": bool(invalidation.get("global")), "project_ids": [scope]}
                if scope and scope != "__org__" else invalidation
            )
        event_payload = captured.get("event_authoritative_result")
        if event_payload != expected_event:
            raise TerminalExecutionError("mutation_postgres_event_payload_mismatch")
        if _canonical_sha(event_payload) != captured.get("event_content_hash"):
            raise TerminalExecutionError("mutation_postgres_event_content_hash_mismatch")
        captured["content_hash"] = content_hash
        if (
            len(content_hash) != 64
            or not set(content_hash) <= _HEX64
            or captured.get("authoritative_result") in (None, {})
            or int(captured.get("mutation_count") or 0) != 1
            or int(captured.get("event_count") or 0) != 1
            or int(captured.get("current_revision") or 0) < int(receipt.get("revision") or 0)
        ):
            raise TerminalExecutionError("mutation_postgres_authority_incomplete")
        return captured


def _execute_one(
    http: HttpPort,
    postgres: MutationPostgresPort,
    scenario: Scenario,
    fixture: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    operation = str(fixture["operation"])
    entity_type = str(fixture["entity_type"])
    body = dict(fixture["request"])
    if (body.get("operation"), body.get("entity_type")) != (operation, entity_type):
        raise TerminalInputError(f"mutation_request_identity_mismatch:{operation}:{entity_type}")
    idempotency_key = f"{run_id}:mutation:{operation}:{entity_type}"
    body["client_mutation_id"] = idempotency_key
    body["idempotency_key"] = idempotency_key
    body["actor_session_id"] = scenario.session_a

    if entity_type == "financial_ledger":
        status, preview = http.request("POST", "/financial-ledgers/preview", token=scenario.token_a,
                                       session_id=scenario.session_a, body=body["payload"])
        if (status != 200 or preview.get("blocked") or not preview.get("preview_hash")
                or preview.get("revision") != body["expected_revision"]
                or not isinstance(preview.get("request"), dict)
                or preview["request"].get("project_id") != body["entity_id"]):
            raise TerminalExecutionError("mutation_ledger_preview_not_ready")
        body["payload"] = {**preview["request"], "preview_hash": preview["preview_hash"]}

    validate_status, _ = http.request(
        "POST",
        "/mutations/validate",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
    )
    denied_status, denied = http.request(
        "POST",
        "/mutations",
        token=scenario.token_denied,
        session_id=scenario.session_denied,
        body=body,
        idempotency_key=idempotency_key,
    )
    commit_status, committed = http.request(
        "POST",
        "/mutations",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
        idempotency_key=idempotency_key,
    )
    repeat_status, repeated = http.request(
        "POST",
        "/mutations",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
        idempotency_key=idempotency_key,
    )
    stale = dict(body)
    stale_key = idempotency_key + ":stale"
    stale["client_mutation_id"] = stale_key
    stale["idempotency_key"] = stale_key
    stale_status, stale_payload = http.request(
        "POST",
        "/mutations",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=stale,
        idempotency_key=stale_key,
    )
    if (
        validate_status != 200
        or denied_status != 403
        or _error_code(denied) not in _PERMISSION_DENIAL_CODES
        or commit_status != 200
        or repeat_status != 200
        or stale_status != 409
        or _error_code(stale_payload) != "revision_conflict"
    ):
        raise TerminalExecutionError(f"mutation_http_contract_failed:{operation}:{entity_type}")
    for field in (
        "audit_id",
        "operation_id",
        "revision",
        "event_sequence",
        "content_hash",
        "authoritative",
    ):
        if committed.get(field) in (None, "") or committed.get(field) != repeated.get(field):
            raise TerminalExecutionError(
                f"mutation_idempotency_failed:{operation}:{entity_type}:{field}"
            )
    pg = postgres.capture(fixture, committed, idempotency_key=idempotency_key)
    return {
        "operation": operation,
        "entity_type": entity_type,
        "status": "passed",
        "permission": True,
        "occ_revision": True,
        "idempotency": True,
        "audit_event": True,
        "postgres_roundtrip": True,
        "receipt": committed,
        "postgres": pg,
    }


def run_mutation_terminal(
    scenario: Scenario,
    *,
    http: HttpPort,
    postgres: MutationPostgresPort,
    preparer: FixturePreparer,
    authority_trace: list[dict[str, Any]],
    run_id: str,
) -> dict[str, Any]:
    fixtures = mutation_scenarios()
    if any(row.get("classification") != "RESOLVED" for row in fixtures):
        raise TerminalInputError("mutation_scenario_unresolved")
    _, local, _ = _validate_authority_trace(authority_trace)
    rows: list[dict[str, Any]] = []
    for fixture in fixtures:
        operation = str(fixture["operation"])
        entity_type = str(fixture["entity_type"])
        try:
            preparer.prepare(fixture)
            rows.append(_execute_one(http, postgres, scenario, fixture, run_id=run_id))
        except TerminalExecutionError as exc:
            evidence = complete_red_evidence(
                f"mutation:{operation}:{entity_type}",
                exc,
                field="mutation_terminal_execution",
                expected={"status": "passed"},
                actual={"status": "failed", "error_type": type(exc).__name__},
                provenance={
                    "producer": "run_mutation_terminal",
                    "operation": operation,
                    "entity_type": entity_type,
                },
                first_failure_code_location=(
                    "scripts/phase9_authority_mutation_scenarios.py:"
                    "run_mutation_terminal"
                ),
            )
            rows.append(
                {
                    "operation": operation,
                    "entity_type": entity_type,
                    "status": "failed",
                    "classification": "EVIDENCE_METHOD_RED",
                    "error": evidence["stable_error_code"],
                    "error_evidence": evidence,
                }
            )
        except Exception as exc:
            evidence = complete_red_evidence(
                f"mutation:{operation}:{entity_type}",
                exc,
                field="mutation_terminal_execution",
                expected={"status": "passed"},
                actual={"status": "failed", "error_type": type(exc).__name__},
                provenance={
                    "producer": "run_mutation_terminal",
                    "operation": operation,
                    "entity_type": entity_type,
                },
                first_failure_code_location=(
                    "scripts/phase9_authority_mutation_scenarios.py:"
                    "run_mutation_terminal"
                ),
                stable_error_code="mutation_terminal_execution_failed",
            )
            rows.append(
                {
                    "operation": operation,
                    "entity_type": entity_type,
                    "status": "failed",
                    "classification": "EVIDENCE_METHOD_RED",
                    "error": evidence["stable_error_code"],
                    "error_evidence": evidence,
                }
            )
    identities = {(row["operation"], row["entity_type"]) for row in rows}
    passed = sum(row.get("status") == "passed" for row in rows)
    return {
        "schema": SCHEMA,
        "ready": (
            len(rows) == len(fixtures)
            and identities == {(row["operation"], row["entity_type"]) for row in fixtures}
            and passed == len(fixtures)
            and bool(local.get("passed"))
        ),
        "implemented": len(rows),
        "expected": len(fixtures),
        "passed": passed,
        "failed": len(rows) - passed,
        "missing": [],
        "local_authority": local,
        "trace_sha256": _canonical_sha(authority_trace),
        "mutations": rows,
    }


def _scenario_with_source_requests(scenario: Scenario) -> Scenario:
    return replace(
        scenario,
        mutations=[
            {
                "operation": row["operation"],
                "entity_type": row["entity_type"],
                "request": row["request"],
            }
            for row in mutation_scenarios()
        ],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        raw = json.loads(args.scenario.read_text(encoding="utf-8"))
        setup_driver = _setup_driver(raw)
        scenario = _scenario_with_source_requests(
            load_scenario(
                args.scenario,
                database_prefixes=("costflow_staging", "costflow_semantic_"),
            )
        )
        with tempfile.TemporaryDirectory(prefix="costflow-authority-mutations-") as temp:
            work_dir = Path(temp)
            ui = RealUiDriver(
                scenario_path=args.scenario,
                work_dir=work_dir,
                binding=scenario.binding,
            )
            result = run_mutation_terminal(
                scenario,
                http=RealHttp(scenario.api_url),
                postgres=RealMutationPostgres(scenario.dsn),
                preparer=RealFixturePreparer(
                    setup_driver,
                    scenario_path=args.scenario,
                    work_dir=work_dir,
                ),
                authority_trace=ui.authority_trace(),
                run_id=f"authority-mutations-{scenario.binding['commit'][:8]}-{int(time.time())}",
            )
    except Exception as exc:
        print(json.dumps(safe_error_payload(exc), sort_keys=True))
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"ready": result["ready"], "output": str(args.output)}))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
