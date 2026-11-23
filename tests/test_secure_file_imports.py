from __future__ import annotations

import asyncio
import hashlib
import threading
from dataclasses import asdict
from io import BytesIO

import pytest
from openpyxl import Workbook

from business_api.file_imports import (
    BUSINESS_IMPORT_ENTITY_TYPES,
    SOURCE_IMPORT_TYPES,
    ParsedImportFile,
    apply_business_file_import,
)
from business_api.models import (
    ImpactRule,
    SourceImportRequest,
    SourceMetaRecord,
    UserContext,
)
from business_api.repository import (
    InMemoryBusinessRepository,
    StoredSourceImport,
)
from business_api.secure_file_imports import (
    IMPORT_MANIFEST,
    POLICY_REQUIRED_IMPORT_TYPES,
    ImportAuthorizationError,
    ImportConflictError,
    ImportRequest,
    ImportRun,
    SecureImportService,
    _invoke_apply_with_lease,
    _parsed_fingerprint,
    _phase3_ramp_staging_contract_from_environment,
    _validated_ramp_resolutions,
)
from costflow.constants import SOURCE_SPEED_LARK
from costflow.integrations.source_ingestion import SOURCE_TO_EXPECTED_SHEETS


def test_apply_lease_heartbeat_retries_transient_connection_error() -> None:
    class Store:
        lease_seconds = 1

        def __init__(self) -> None:
            self.renew_calls = 0
            self.second_renewed = asyncio.Event()

        async def renew_claim(self, **_kwargs):
            self.renew_calls += 1
            if self.renew_calls == 1:
                raise OSError("temporary name resolution failure")
            self.second_renewed.set()
            return {"status": "applying"}

    async def run_canary():
        store = Store()

        async def apply(*_args):
            await asyncio.wait_for(store.second_renewed.wait(), timeout=2)
            return {"ok": True}

        result = await _invoke_apply_with_lease(
            store=store,
            run_id="run-1",
            org_id="org-1",
            user_id="user-1",
            claim_id="claim-1",
            apply=apply,
            parsed=object(),
            run=ImportRun(run_id="run-1", user_id="user-1", request=_request(), parser_version="test"),
            user=UserContext(user_id="user-1", org_id="org-1", role="editor"),
            idempotency_key="import-1",
        )
        return result, store.renew_calls

    result, renew_calls = asyncio.run(run_canary())

    assert result == {"ok": True}
    assert renew_calls >= 2


def test_apply_lease_heartbeat_does_not_retry_lost_authority() -> None:
    class Store:
        lease_seconds = 1

        def __init__(self) -> None:
            self.renew_calls = 0

        async def renew_claim(self, **_kwargs):
            self.renew_calls += 1
            raise RuntimeError("import apply claim is no longer authoritative")

    async def apply(*_args):
        await asyncio.sleep(2)
        return {"ok": True}

    async def run_canary():
        store = Store()
        with pytest.raises(RuntimeError, match="import apply lease heartbeat failed"):
            await _invoke_apply_with_lease(
                store=store,
                run_id="run-1",
                org_id="org-1",
                user_id="user-1",
                claim_id="claim-1",
                apply=apply,
                parsed=object(),
                run=ImportRun(run_id="run-1", user_id="user-1", request=_request(), parser_version="test"),
                user=UserContext(user_id="user-1", org_id="org-1", role="editor"),
                idempotency_key="import-1",
            )
        return store.renew_calls

    assert asyncio.run(run_canary()) == 1


class _UnreadableStream:
    def read(self, size: int = -1) -> bytes:
        raise AssertionError("unauthorized request must not read upload bytes")


def _speed_upload() -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for index, sheet_name in enumerate(SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK]):
        sheet = workbook.create_sheet(sheet_name)
        sheet.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
        if index == 0:
            sheet.append(["REQ-1", "Approved"] + [""] * 127)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _request(*, key: str = "import-1", revision: int = 0) -> ImportRequest:
    return ImportRequest(
        import_type="source_speed_lark",
        filename="speed.xlsx",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key=key,
        base_revision=revision,
    )


def test_ramp_resolution_payload_is_normalized_and_bounded() -> None:
    value = [
        {
            "ambiguity_id": "A" * 64,
            "pairs": [
                {
                    "existing_record_key": " old-1 ",
                    "incoming_index": 2,
                }
            ],
            "as_new_incoming_indexes": [3],
            "retire_existing_record_keys": [" old-2 "],
        }
    ]

    assert _validated_ramp_resolutions(value) == [
        {
            "ambiguity_id": "a" * 64,
            "pairs": [
                {
                    "existing_record_key": "old-1",
                    "incoming_index": 2,
                }
            ],
            "as_new_incoming_indexes": [3],
            "retire_existing_record_keys": ["old-2"],
        }
    ]


def test_ramp_resolution_payload_rejects_unbound_fields() -> None:
    with pytest.raises(ImportConflictError, match="resolution payload"):
        _validated_ramp_resolutions(
            [
                {
                    "ambiguity_id": "a" * 64,
                    "pairs": [],
                    "as_new_incoming_indexes": [],
                    "retire_existing_record_keys": [],
                    "passed": True,
                }
            ]
        )


def test_phase3_ramp_staging_contract_is_explicitly_opt_in(
    monkeypatch,
) -> None:
    monkeypatch.delenv(
        "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT",
        raising=False,
    )
    monkeypatch.delenv(
        "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256",
        raising=False,
    )
    assert _phase3_ramp_staging_contract_from_environment() == {}

    monkeypatch.setenv(
        "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT",
        "costflow.2.2.2.ramp.phase3.v1",
    )
    monkeypatch.setenv(
        "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256",
        "a" * 64,
    )
    assert _phase3_ramp_staging_contract_from_environment() == {
        "contract_id": "costflow.2.2.2.ramp.phase3.v1",
        "legacy_snapshot_sha256": "a" * 64,
    }


def test_phase3_ramp_staging_contract_uses_existing_preview_seam() -> None:
    captured = {}

    class Repository:
        async def preview_source_import(self, **kwargs):
            captured.update(kwargs)
            return {
                "confirm_allowed": False,
                "counts": {"ambiguous": 1},
                "ambiguous_matches": [{"reason": "fixture"}],
            }

    service = SecureImportService(
        repository=Repository(),
        org_id="org-1",
        ramp_staging_contract={
            "contract_id": "costflow.2.2.2.ramp.phase3.v1",
            "legacy_snapshot_sha256": "a" * 64,
        },
    )
    parsed = ParsedImportFile(
        import_type="source_ramp",
        entity_type="source_rows",
        source_kind="source_rows",
        source_key="ramp",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
        rows=[{"record_key": "ramp:provisional:one"}],
    )
    request = ImportRequest(
        import_type="source_ramp",
        filename="other.csv",
        org_id="org-1",
        import_mode="snapshot",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
    )
    payload = b"phase3-ramp"

    asyncio.run(
        service._preview_report(
            request=request,
            parsed=parsed,
            payload=payload,
        )
    )

    assert captured["file_sha256"] == hashlib.sha256(payload).hexdigest()
    assert captured["staging_contract"] == {
        "contract_id": "costflow.2.2.2.ramp.phase3.v1",
        "legacy_snapshot_sha256": "a" * 64,
    }
    assert captured["source_key"] == "ramp"
    assert captured["form_key"] == "other_ramp"


def _request_for(import_type: str, *, key: str = "import-1", revision: int = 0) -> ImportRequest:
    fields = {}
    if import_type == "source_ramp":
        fields = {
            "import_mode": "snapshot",
            "form_key": "other_ramp",
            "snapshot_mode": "complete_form",
            "identity_version": "ramp.identity.v2",
        }
    return ImportRequest(
        import_type=import_type,
        filename="fixture.xlsx",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key=key,
        base_revision=revision,
        **fields,
    )


async def _apply(parsed, run):
    return {"run_id": run.run_id, "rows": len(parsed.rows), "hash": run.file_hash}


def _source_apply(repository: InMemoryBusinessRepository, user: UserContext):
    async def apply(parsed, run):
        response = await repository.import_source(
            SourceImportRequest(
                source_kind=parsed.source_kind,
                source_key=parsed.source_key,
                base_revision=0,
                client_import_id=run.request.idempotency_key,
                actor_session_id=run.request.actor_session_id,
                idempotency_key=run.request.idempotency_key,
                source_detail=parsed.source_detail,
                source_columns=parsed.source_columns,
                matched_columns=parsed.matched_columns,
                rows=parsed.rows,
                rows_skipped=parsed.rows_skipped,
                import_mode=run.request.import_mode,
                form_key=run.request.form_key,
                snapshot_mode=run.request.snapshot_mode,
                identity_version=run.request.identity_version,
                file_sha256=run.file_hash,
                reconciliation_plan_hash=run.reconciliation_plan_hash,
            ),
            user=user,
            impact=ImpactRule(
                operation="import",
                entity_type="source_rows",
                direct_tables=["source_transactions"],
                read_models=[],
                compute_jobs=[],
                cache_scopes=[],
            ),
            operation_id="op-1",
            diagnostics_id="diag-1",
        )
        return response.model_dump()

    return apply


async def _chunks(payload: bytes):
    yield payload


def test_ramp_contract_is_persisted_in_durable_preview_metadata(monkeypatch) -> None:
    asyncio.run(_ramp_contract_is_persisted_in_durable_preview_metadata(monkeypatch))


def test_durable_preview_resume_rotates_token_without_parse_or_reconcile() -> None:
    async def scenario() -> None:
        calls = []

        class _Lifecycle:
            async def find_idempotent_preview(self, **kwargs):
                calls.append(("find", kwargs))
                return {
                    "run_id": "run-1",
                    "status": "awaiting_confirmation",
                    "base_revision": 4,
                }

            async def resume_preview(self, **kwargs):
                calls.append(("resume", kwargs))
                return {
                    "run_id": "run-1",
                    "status": "awaiting_confirmation",
                    "preview_report": {"rows": 3100},
                }

        service = SecureImportService(
            repository=InMemoryBusinessRepository(),
            org_id="org-1",
            lifecycle_store=_Lifecycle(),
        )
        result = await service.resume_preview(
            user=UserContext(user_id="u1", role="editor"),
            request=ImportRequest(
                import_type="source_speed_lark",
                filename="speed.xlsx",
                org_id="org-1",
                actor_session_id="session-1",
                idempotency_key="stable-key",
                base_revision=4,
            ),
        )

        assert result["run_id"] == "run-1"
        assert result["preview_token"]
        assert [name for name, _kwargs in calls] == ["find", "find", "resume"]

    asyncio.run(scenario())


async def _ramp_contract_is_persisted_in_durable_preview_metadata(monkeypatch) -> None:
    captured = {}

    class _Lifecycle:
        async def find_idempotent_preview(self, **_kwargs):
            return None

        async def reserve_preview(self, **kwargs):
            captured["reservation"] = kwargs
            return {"_created": True, "run_id": "run-ramp", "status": "validating"}

        async def complete_reserved_preview(self, **kwargs):
            captured.update(kwargs)
            return {
                "run_id": "run-ramp",
                "status": "awaiting_confirmation",
                "preview_report": kwargs["preview_report"],
            }

        async def fail_reserved_preview(self, **_kwargs):
            raise AssertionError("valid preview must not fail")

    def parse(**kwargs):
        assert kwargs["form_key"] == "construction_ramp"
        assert kwargs["snapshot_mode"] == "complete_form"
        assert kwargs["identity_version"] == "ramp.identity.v2"
        return ParsedImportFile(
            import_type="source_ramp",
            entity_type="source_rows",
            source_kind="source_rows",
            source_key="ramp",
            form_key="construction_ramp",
            snapshot_mode="complete_form",
            identity_version="ramp.identity.v2",
            rows=[
                {
                    "record_key": "ramp:provisional:one",
                    "record_key_provisional": True,
                    "transaction_parent_hash": "a" * 64,
                    "canonical_fingerprint": "b" * 64,
                    "canonical_content_hash": "c" * 64,
                    "raw_row_hash": "d" * 64,
                    "canonical_fields": {"amount": "1.00", "memo": "fixture"},
                    "amount": "1.00",
                }
            ],
        )

    monkeypatch.setattr("business_api.secure_file_imports.parse_import_path", parse)
    repository = InMemoryBusinessRepository()
    repository.revisions["source_rows:ramp"] = 12
    service = SecureImportService(
        repository=repository,
        org_id="org-1",
        lifecycle_store=_Lifecycle(),
    )
    request = ImportRequest(
        import_type="source_ramp",
        filename="construction.csv",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key="ramp-import-1",
        base_revision=12,
        import_mode="snapshot",
        form_key="construction_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
    )

    preview = await service.preview_async_stream(
        user=UserContext(user_id="u1", role="editor"),
        request=request,
        stream=_chunks(b"ramp"),
        apply=_apply,
    )

    assert preview["status"] == "awaiting_confirmation"
    persisted_request = captured["preview_metadata"]["request"]
    assert persisted_request["form_key"] == "construction_ramp"
    assert persisted_request["snapshot_mode"] == "complete_form"
    assert persisted_request["identity_version"] == "ramp.identity.v2"
    assert persisted_request["base_revision"] == 12
    assert persisted_request["idempotency_key"] == "ramp-import-1"
    assert captured["reservation"]["base_revision"] == 12
    assert captured["parsed_state"]["form_key"] == "construction_ramp"
    reconciliation = captured["preview_report"]["identity_reconciliation"]
    assert reconciliation["source_revision"] == 12
    assert len(reconciliation["reconciliation_plan_hash"]) == 64


@pytest.mark.gate_b
def test_durable_preview_parsing_does_not_block_server_event_loop(
    monkeypatch,
) -> None:
    parse_started = threading.Event()
    release_parse = threading.Event()

    class _Lifecycle:
        async def find_idempotent_preview(self, **_kwargs):
            return None

        async def reserve_preview(self, **_kwargs):
            return {
                "_created": True,
                "run_id": "run-background-parse",
                "status": "validating",
            }

        async def complete_reserved_preview(self, **kwargs):
            return {
                "run_id": "run-background-parse",
                "status": "awaiting_confirmation",
                "preview_report": kwargs["preview_report"],
            }

        async def fail_reserved_preview(self, **_kwargs):
            raise AssertionError("valid preview must not fail")

    def slow_parse(**_kwargs):
        parse_started.set()
        if not release_parse.wait(timeout=5):
            raise AssertionError("server event loop did not release parser thread")
        return ParsedImportFile(
            import_type="source_speed_lark",
            entity_type="source_rows",
            source_kind="source_rows",
            source_key="speed_lark",
            rows=[{"record_key": "speed_lark:one"}],
        )

    async def scenario() -> None:
        monkeypatch.setattr(
            "business_api.secure_file_imports.parse_import_path",
            slow_parse,
        )
        service = SecureImportService(
            repository=InMemoryBusinessRepository(),
            org_id="org-1",
            lifecycle_store=_Lifecycle(),
        )
        payload = _speed_upload()

        async def release_from_server_loop() -> None:
            while not parse_started.is_set():
                await asyncio.sleep(0)
            release_parse.set()

        release_task = asyncio.create_task(release_from_server_loop())

        preview = await service.preview_async_stream(
            user=UserContext(user_id="u1", role="editor"),
            request=_request(key="background-parse"),
            stream=_chunks(payload),
            apply=_apply,
        )
        await release_task

        assert preview["status"] == "awaiting_confirmation"
        assert parse_started.is_set()
        assert release_parse.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("tamper", "error"),
    [
        (
            lambda claimed: claimed.update({"upload_payload": b"payloae"}),
            "durable_import_payload_hash_mismatch",
        ),
        (
            lambda claimed: claimed.update({"file_bytes": 99}),
            "durable_import_payload_size_mismatch",
        ),
        (
            lambda claimed: claimed["parsed_state"]["rows"][0].update({"amount": "999.00"}),
            "durable_import_parsed_fingerprint_mismatch",
        ),
        (
            lambda claimed: claimed["parsed_state"].pop("source_metadata"),
            "durable_import_parsed_fingerprint_mismatch",
        ),
    ],
)
def test_durable_ramp_confirm_revalidates_payload_and_parsed_binding(
    tamper,
    error: str,
) -> None:
    request = ImportRequest(
        import_type="source_ramp",
        filename="other.csv",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key="ramp-durable-binding",
        base_revision=0,
        import_mode="snapshot",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
    )
    parsed = ParsedImportFile(
        import_type="source_ramp",
        entity_type="source_rows",
        source_kind="source_rows",
        source_key="ramp",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
        rows=[
            {
                "record_key": "ramp:provisional:one",
                "transaction_parent_hash": "a" * 64,
                "canonical_fingerprint": "b" * 64,
                "canonical_content_hash": "c" * 64,
                "raw_row_hash": "d" * 64,
                "amount": "1.00",
            }
        ],
    )
    payload = b"payload"
    claimed = {
        "run_id": "run-tampered",
        "org_id": "org-1",
        "user_id": "u1",
        "status": "applying",
        "apply_claim_id": "claim-1",
        "file_hash": hashlib.sha256(payload).hexdigest(),
        "file_bytes": len(payload),
        "parser_version": "parser-v1",
        "created_at": "2026-07-20T00:00:00+00:00",
        "preview_report": {
            "identity_reconciliation": {
                "confirm_allowed": True,
                "ambiguous_matches": [],
                "source_revision": 0,
                "reconciliation_plan_hash": "e" * 64,
            }
        },
        "preview_metadata": {
            "request": asdict(request),
            "parsed_fingerprint": _parsed_fingerprint(parsed),
        },
        "upload_payload": payload,
        "parsed_state": asdict(parsed),
        "result": None,
    }
    tamper(claimed)

    class Lifecycle:
        lease_seconds = 30

        def __init__(self) -> None:
            self.failed = []

        async def load(self, run_id, *, org_id, user_id):
            assert (run_id, org_id, user_id) == ("run-tampered", "org-1", "u1")
            return claimed

        async def find_idempotent_preview(self, **kwargs):
            assert kwargs["org_id"] == "org-1"
            assert kwargs["user_id"] == "u1"
            return claimed

        async def claim_confirmation(self, **_kwargs):
            return claimed

        async def mark_failed(self, **kwargs):
            self.failed.append(kwargs)

    lifecycle = Lifecycle()
    applied = []

    async def apply(*_args):
        applied.append(True)
        return {"ok": True}

    service = SecureImportService(
        repository=InMemoryBusinessRepository(),
        org_id="org-1",
        lifecycle_store=lifecycle,
    )

    with pytest.raises(RuntimeError, match=error):
        asyncio.run(
            service.confirm(
                run_id="run-tampered",
                token="token",
                base_revision=0,
                user=UserContext(user_id="u1", org_id="org-1", role="editor"),
                org_id="org-1",
                apply=apply,
            )
        )

    assert applied == []
    assert lifecycle.failed
    assert error in lifecycle.failed[0]["error"]


def test_ramp_confirm_returns_bound_plan_and_authoritative_readback(
    monkeypatch,
) -> None:
    asyncio.run(_ramp_confirm_returns_bound_plan_and_authoritative_readback(monkeypatch))


async def _ramp_confirm_returns_bound_plan_and_authoritative_readback(
    monkeypatch,
) -> None:
    row = {
        "record_key": "ramp:provisional:one",
        "record_key_provisional": True,
        "transaction_parent_hash": "a" * 64,
        "canonical_fingerprint": "b" * 64,
        "canonical_content_hash": "c" * 64,
        "raw_row_hash": "d" * 64,
        "canonical_fields": {"amount": "1.00", "memo": "fixture"},
        "amount": "1.00",
        "raw_json": {"unknown": "audit"},
    }
    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_kwargs: ParsedImportFile(
            import_type="source_ramp",
            entity_type="source_rows",
            source_kind="source_rows",
            source_key="ramp",
            form_key="other_ramp",
            snapshot_mode="complete_form",
            identity_version="ramp.identity.v2",
            rows=[row],
        ),
    )
    repository = InMemoryBusinessRepository()
    user = UserContext(user_id="u1", org_id="org-1", role="editor")
    service = SecureImportService(repository=repository, org_id="org-1")
    request = ImportRequest(
        import_type="source_ramp",
        filename="other.csv",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key="ramp-bound-confirm",
        base_revision=0,
        import_mode="snapshot",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
    )

    preview = await service.preview_async_stream(
        user=user,
        request=request,
        stream=_chunks(b"ramp"),
        apply=_source_apply(repository, user),
    )
    plan_hash = preview["report"]["identity_reconciliation"]["reconciliation_plan_hash"]
    # Confirmation must still reject missing, foreign-org and foreign-owner identities.
    for invalid_user, expected in (
        (None, ImportAuthorizationError),
        (UserContext(user_id="u1", org_id="other-org", role="editor"), ImportAuthorizationError),
        (UserContext(user_id="other-user", org_id="org-1", role="editor"), KeyError),
    ):
        with pytest.raises(expected):
            await service.confirm(
                user=invalid_user,
                org_id="org-1",
                run_id=preview["run_id"],
                token=preview["preview_token"],
                base_revision=0,
            )
    assert not repository.source_imports
    result = await service.confirm(
        user=user,
        org_id="org-1",
        run_id=preview["run_id"],
        token=preview["preview_token"],
        base_revision=0,
    )

    assert result["ramp_reconciliation"]["preview_reconciliation_plan_hash"] == plan_hash
    assert result["ramp_reconciliation"]["receipt_version"] == ("ramp.import-receipt.v2")
    assert result["ramp_reconciliation"]["source_batch_id"] == (result["source_batch_id"])
    assert result["ramp_reconciliation"]["base_revision"] == 0
    assert result["ramp_reconciliation"]["result_revision"] == 1
    assert len(result["ramp_reconciliation"]["file_sha256"]) == 64
    assert result["ramp_reconciliation"]["reconciliation_plan_hash"]
    assert result["authoritative_readback"]["collection_active_count"] == 1
    assert result["authoritative_readback"]["form_active_counts"] == {"other_ramp": 1}
    assert len(result["authoritative_readback"]["collection_snapshot_hash"]) == 64


def test_ambiguous_ramp_resolution_returns_a_second_bound_preview_before_apply(
    monkeypatch,
) -> None:
    asyncio.run(_ambiguous_ramp_resolution_returns_a_second_bound_preview_before_apply(monkeypatch))


async def _ambiguous_ramp_resolution_returns_a_second_bound_preview_before_apply(
    monkeypatch,
) -> None:
    parent = "a" * 64
    fingerprint = "b" * 64

    def existing(
        ordinal: int,
        *,
        content_hash: str,
        amount: str,
        manual: bool = False,
    ) -> dict[str, object]:
        record_key = f"ramp:txn:{parent}:line:{fingerprint}:occ:{ordinal}"
        return {
            "record_key": record_key,
            "source_form_key": "other_ramp",
            "identity_version": "ramp.identity.v2",
            "transaction_parent_hash": parent,
            "canonical_fingerprint": fingerprint,
            "occurrence_ordinal": ordinal,
            "canonical_content_hash": content_hash,
            "raw_row_hash": content_hash,
            "canonical_fields": {"amount": amount, "memo": "same"},
            "amount": amount,
            "has_manual_overlay": manual,
            "has_manual_amount_tree": manual,
            "manual_overlay_hash": ("e" * 64 if manual else ""),
            "manual_rows": (
                [
                    {
                        "row_id": "leaf-a",
                        "parent_row_id": "",
                        "sort_order": 1,
                        "split_amount": "4.00",
                    },
                    {
                        "row_id": "leaf-b",
                        "parent_row_id": "",
                        "sort_order": 2,
                        "split_amount": "6.00",
                    },
                ]
                if manual
                else []
            ),
        }

    def incoming(
        *,
        content_hash: str,
        amount: str,
    ) -> dict[str, object]:
        return {
            "record_key": "ramp:provisional:untrusted",
            "record_key_provisional": True,
            "transaction_parent_hash": parent,
            "canonical_fingerprint": fingerprint,
            "canonical_content_hash": content_hash,
            "raw_row_hash": content_hash,
            "canonical_fields": {"amount": amount, "memo": "same"},
            "amount": amount,
            "raw_json": {"amount": amount},
        }

    old_manual = existing(
        1,
        content_hash="1" * 64,
        amount="10.00",
        manual=True,
    )
    old_plain = existing(
        2,
        content_hash="2" * 64,
        amount="30.00",
    )
    incoming_rows = [
        incoming(content_hash="3" * 64, amount="20.00"),
        incoming(content_hash="4" * 64, amount="40.00"),
    ]
    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_kwargs: ParsedImportFile(
            import_type="source_ramp",
            entity_type="source_rows",
            source_kind="source_rows",
            source_key="ramp",
            form_key="other_ramp",
            snapshot_mode="complete_form",
            identity_version="ramp.identity.v2",
            rows=incoming_rows,
        ),
    )

    repository = InMemoryBusinessRepository()
    repository.source_imports["ramp"] = StoredSourceImport(
        source_kind="source_rows",
        source_key="ramp",
        source_batch_id="seed",
        rows_by_record_key={
            str(old_manual["record_key"]): old_manual,
            str(old_plain["record_key"]): old_plain,
        },
        source_meta=SourceMetaRecord(source_key="ramp"),
    )
    repository.revisions["source_rows:ramp"] = 7
    user = UserContext(user_id="u1", org_id="org-1", role="editor")
    service = SecureImportService(repository=repository, org_id="org-1")
    request = ImportRequest(
        import_type="source_ramp",
        filename="other.csv",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key="ramp-two-step",
        base_revision=7,
        import_mode="snapshot",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
    )
    apply_calls: list[str] = []

    async def apply(parsed, run, _idempotency_key):
        apply_calls.append(run.reconciliation_plan_hash)
        response = await repository.import_source(
            SourceImportRequest(
                source_kind=parsed.source_kind,
                source_key=parsed.source_key,
                base_revision=run.request.base_revision,
                client_import_id=run.request.idempotency_key,
                actor_session_id=run.request.actor_session_id,
                idempotency_key=run.request.idempotency_key,
                rows=parsed.rows,
                import_mode=run.request.import_mode,
                form_key=run.request.form_key,
                snapshot_mode=run.request.snapshot_mode,
                identity_version=run.request.identity_version,
                file_sha256=run.file_hash,
                reconciliation_plan_hash=run.reconciliation_plan_hash,
                ramp_resolutions=list(run.ramp_resolutions),
            ),
            user=user,
            impact=ImpactRule(
                operation="import",
                entity_type="source_rows",
                direct_tables=["source_transactions"],
                read_models=[],
                compute_jobs=[],
                cache_scopes=[],
            ),
            operation_id="op-two-step",
            diagnostics_id="diag-two-step",
        )
        return response.model_dump()

    preview = await service.preview_async_stream(
        user=user,
        request=request,
        stream=_chunks(b"ramp"),
        apply=apply,
    )
    reconciliation = preview["report"]["identity_reconciliation"]
    assert reconciliation["confirm_allowed"] is False
    ambiguity = reconciliation["ambiguous_matches"][0]
    resolutions = [
        {
            "ambiguity_id": ambiguity["ambiguity_id"],
            "pairs": [
                {
                    "existing_record_key": old_manual["record_key"],
                    "incoming_index": 0,
                },
                {
                    "existing_record_key": old_plain["record_key"],
                    "incoming_index": 1,
                },
            ],
            "as_new_incoming_indexes": [],
            "retire_existing_record_keys": [],
        }
    ]

    with pytest.raises(
        ImportConflictError,
        match="requires a new confirmable preview",
    ):
        await service.confirm(
            user=user,
            org_id="org-1",
            run_id=preview["run_id"],
            token=preview["preview_token"],
            base_revision=7,
        )
    assert apply_calls == []
    assert repository.revisions["source_rows:ramp"] == 7

    resolved_preview = await service.confirm(
        user=user,
        org_id="org-1",
        run_id=preview["run_id"],
        token=preview["preview_token"],
        base_revision=7,
        ramp_resolutions=resolutions,
    )

    assert resolved_preview["status"] == "awaiting_confirmation"
    assert resolved_preview["preview_token"] != preview["preview_token"]
    assert apply_calls == []
    assert repository.revisions["source_rows:ramp"] == 7
    resolved = resolved_preview["report"]["identity_reconciliation"]
    assert resolved["confirm_allowed"] is True
    assert resolved["reconciliation_plan_hash"] != (reconciliation["reconciliation_plan_hash"])
    rebase = resolved["manual_overlay_impacts"][0]["manual_rebase_plan"]
    assert rebase["old_amount"] == "10.00"
    assert rebase["new_amount"] == "20.00"
    assert rebase["ratio"] == "2"
    assert rebase["leaves"] == [
        {
            "row_id": "leaf-a",
            "sort_order": 1,
            "old_amount": "4.00",
            "new_amount": "8.00",
        },
        {
            "row_id": "leaf-b",
            "sort_order": 2,
            "old_amount": "6.00",
            "new_amount": "12.00",
        },
    ]

    result = await service.confirm(
        user=user,
        org_id="org-1",
        run_id=preview["run_id"],
        token=resolved_preview["preview_token"],
        base_revision=7,
    )

    assert result["revision"] == 8
    assert apply_calls == [resolved["reconciliation_plan_hash"]]
    assert (
        result["ramp_reconciliation"]["preview_reconciliation_plan_hash"]
        == resolved["reconciliation_plan_hash"]
    )


def test_secure_import_golden_parse_apply_and_idempotency() -> None:
    asyncio.run(_golden_parse_apply_and_idempotency())


def test_csv_snapshot_preview_reports_identity_reconciliation(monkeypatch) -> None:
    asyncio.run(_csv_snapshot_preview_reports_identity_reconciliation(monkeypatch))


async def _csv_snapshot_preview_reports_identity_reconciliation(monkeypatch) -> None:
    repository = InMemoryBusinessRepository()
    user = UserContext(user_id="u1", role="editor")
    impact = ImpactRule(
        operation="import",
        entity_type="source_rows",
        direct_tables=["source_transactions"],
        read_models=[],
        compute_jobs=[],
        cache_scopes=[],
    )
    await repository.import_source(
        SourceImportRequest(
            source_kind="source_rows",
            source_key=SOURCE_SPEED_LARK,
            base_revision=0,
            actor_session_id="session-1",
            idempotency_key="seed",
            client_import_id="seed",
            rows=[{"record_key": "keep"}, {"record_key": "missing"}],
        ),
        user=user,
        impact=impact,
        operation_id="seed-op",
        diagnostics_id="seed-diag",
    )
    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_: ParsedImportFile(
            import_type="source_speed_lark",
            entity_type="source_rows",
            source_kind="source_rows",
            source_key=SOURCE_SPEED_LARK,
            source_columns=["Request No."],
            matched_columns={"request_no": "Request No."},
            rows=[{"record_key": "keep"}, {"record_key": "new"}],
        ),
    )
    service = SecureImportService(repository=repository, org_id="org-1")
    request = ImportRequest(
        import_type="source_speed_lark",
        filename="speed.csv",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key="preview-snapshot",
        base_revision=1,
        import_mode="snapshot",
    )
    preview = await service.preview_async_stream(
        user=user,
        request=request,
        stream=_chunks(b"Request No.\nREQ-1\n"),
        apply=_source_apply(repository, user),
    )

    report = preview["report"]
    assert report["rows"] == 2
    assert report["import_mode"] == "snapshot"
    assert report["matched_columns"] == {"request_no": "Request No."}
    assert report["identity_reconciliation"] == {
        "existing_rows": 2,
        "reliable_matches": 1,
        "new_rows": 1,
        "missing_rows": 1,
        "missing_record_keys": ["missing"],
        "unsafe_manual_state_migrations": [],
    }


async def _golden_parse_apply_and_idempotency() -> None:
    repository = InMemoryBusinessRepository()
    service = SecureImportService(repository=repository, org_id="org-1")
    user = UserContext(user_id="u1", org_id="org-1", role="editor")

    payload = _speed_upload()
    apply = _source_apply(repository, user)
    first = await service.process_bytes(user=user, request=_request(), data=payload, apply=apply)
    duplicate = await service.process_bytes(
        user=user, request=_request(), data=payload, apply=apply
    )

    assert first["rows_imported"] == 1
    assert duplicate == first
    assert len(repository.source_imports) == 1
    run = next(iter(service._runs.runs.values()))
    assert run.status == "succeeded"
    assert run.parser_version
    assert len(run.file_hash) == 64


def test_secure_import_denies_before_reading_bytes() -> None:
    asyncio.run(_denies_before_reading_bytes())


async def _denies_before_reading_bytes() -> None:
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    user = UserContext(user_id="u1", role="guest")

    with pytest.raises(ImportAuthorizationError):
        await service.process(
            user=user, request=_request(), stream=_UnreadableStream(), apply=_apply
        )


def test_secure_import_rejects_oversize_and_parser_failure_without_success() -> None:
    asyncio.run(_rejects_oversize_and_parser_failure_without_success())


async def _rejects_oversize_and_parser_failure_without_success() -> None:
    service = SecureImportService(
        repository=InMemoryBusinessRepository(), org_id="org-1", max_bytes=4
    )
    user = UserContext(user_id="u1", role="editor")
    with pytest.raises(ValueError, match="exceeds 50 MB"):
        await service.process_bytes(
            user=user, request=_request(key="large"), data=b"12345", apply=_apply
        )
    assert not service._runs.runs

    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    with pytest.raises(RuntimeError):
        await service.process_bytes(
            user=user, request=_request(key="bad"), data=b"not-an-xlsx", apply=_apply
        )
    run = next(iter(service._runs.runs.values()))
    assert run.status == "failed"
    assert run.result is None


@pytest.mark.parametrize("import_type", sorted(IMPORT_MANIFEST))
def test_all_import_types_normal_and_duplicate(monkeypatch, import_type: str) -> None:
    asyncio.run(_all_import_types_normal_and_duplicate(monkeypatch, import_type))


async def _all_import_types_normal_and_duplicate(monkeypatch, import_type: str) -> None:
    spec = IMPORT_MANIFEST[import_type]
    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_: ParsedImportFile(
            import_type=import_type, entity_type=spec.entity_type, rows=[{"id": "1"}]
        ),
    )
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    user = UserContext(user_id="u1", org_id="org-1", role="editor")
    applied: list[str] = []

    async def apply(parsed, run):
        applied.append(run.run_id)
        return {"run_id": run.run_id, "entity_type": parsed.entity_type}

    request = _request_for(import_type)
    first = await service.process_bytes(user=user, request=request, data=b"normal", apply=apply)
    duplicate = await service.process_bytes(user=user, request=request, data=b"normal", apply=apply)

    assert first == duplicate
    assert applied == [first["run_id"]]


@pytest.mark.parametrize("import_type", sorted(IMPORT_MANIFEST))
def test_all_import_types_deny_and_stale_before_read(monkeypatch, import_type: str) -> None:
    asyncio.run(_all_import_types_deny_and_stale_before_read(monkeypatch, import_type))


async def _all_import_types_deny_and_stale_before_read(monkeypatch, import_type: str) -> None:
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    with pytest.raises(ImportAuthorizationError):
        await service.process(
            user=UserContext(user_id="u1", role="guest"),
            request=_request_for(import_type),
            stream=_UnreadableStream(),
            apply=_apply,
        )

    async def current_revision(_request):
        return 1

    stale = SecureImportService(
        repository=InMemoryBusinessRepository(), org_id="org-1", current_revision=current_revision
    )
    with pytest.raises(ImportConflictError):
        await stale.process(
            user=UserContext(user_id="u1", role="editor"),
            request=_request_for(import_type, key="stale", revision=0),
            stream=_UnreadableStream(),
            apply=_apply,
        )


@pytest.mark.parametrize("import_type", sorted(IMPORT_MANIFEST))
@pytest.mark.parametrize("failure", [ValueError("corrupt file"), RuntimeError("parser failed")])
def test_all_import_types_corrupt_or_parser_failure_leave_no_success(
    monkeypatch, import_type: str, failure: Exception
) -> None:
    asyncio.run(
        _all_import_types_corrupt_or_parser_failure_leave_no_success(
            monkeypatch, import_type, failure
        )
    )


async def _all_import_types_corrupt_or_parser_failure_leave_no_success(
    monkeypatch, import_type: str, failure: Exception
) -> None:
    def fail(**_kwargs):
        raise failure

    monkeypatch.setattr("business_api.secure_file_imports.parse_import_path", fail)
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    with pytest.raises(type(failure)):
        await service.process_bytes(
            user=UserContext(user_id="u1", role="editor"),
            request=_request_for(import_type, key=f"failed-{type(failure).__name__}"),
            data=b"broken",
            apply=_apply,
        )
    run = next(iter(service._runs.runs.values()))
    assert run.status == "failed"
    assert run.result is None


def test_import_manifest_covers_current_10_type_registry_without_policy_holes() -> None:
    assert len(IMPORT_MANIFEST) == 10
    assert not POLICY_REQUIRED_IMPORT_TYPES
    assert set(IMPORT_MANIFEST) == set(SOURCE_IMPORT_TYPES) | set(BUSINESS_IMPORT_ENTITY_TYPES)
    assert all(IMPORT_MANIFEST[item].entity_type == "source_rows" for item in SOURCE_IMPORT_TYPES)
    assert all(
        IMPORT_MANIFEST[item].entity_type == entity_type
        for item, entity_type in BUSINESS_IMPORT_ENTITY_TYPES.items()
    )


@pytest.mark.parametrize("import_type,entity_type", sorted(BUSINESS_IMPORT_ENTITY_TYPES.items()))
def test_business_import_apply_records_domain_write_intent(
    import_type: str, entity_type: str
) -> None:
    asyncio.run(_business_import_apply_records_domain_write_intent(import_type, entity_type))


async def _business_import_apply_records_domain_write_intent(
    import_type: str, entity_type: str
) -> None:
    repository = InMemoryBusinessRepository()
    parsed = ParsedImportFile(
        import_type=import_type,
        entity_type=entity_type,
        source_detail="golden.xlsx",
        rows=[{"source": import_type}],
    )
    impact = ImpactRule(
        operation="import",
        entity_type=entity_type,
        direct_tables=[entity_type],
        read_models=[],
        compute_jobs=[],
        cache_scopes=[],
    )
    first = await apply_business_file_import(
        repository,
        parsed,
        user=UserContext(user_id="u1"),
        impact=impact,
        operation_id="op",
        diagnostics_id="diag",
    )
    second = await apply_business_file_import(
        repository,
        parsed,
        user=UserContext(user_id="u1"),
        impact=impact,
        operation_id="op2",
        diagnostics_id="diag2",
    )

    key = f"file_import:{import_type}"
    assert first["rows_imported"] == 1
    assert second["revision"] == 2
    assert repository.file_import_records[key] == [{"source": import_type}]
    assert repository.file_import_audits[-1]["entity_key"] == key


def test_project_budget_import_retires_current_version_with_new_revision(
    monkeypatch,
) -> None:
    from business_api.file_imports import _apply_project_budget

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((str(sql), params))

        async def fetchall(self):
            if self.calls and "from cloud_project_master" in self.calls[-1][0].casefold():
                return [{"project_id": "project-1"}]
            return []

        async def fetchone(self):
            return {"project_id": "project-1"}

    monkeypatch.setattr(
        "costflow.services.project_budget_workbook.build_version_payload",
        lambda *_args, **_kwargs: {
            "budget_amount": 10,
            "snapshot": {},
            "recognized": {},
        },
    )
    cursor = Cursor()

    imported = asyncio.run(
        _apply_project_budget(
            cursor,
            [{"project_hint": "Project One"}],
            user=UserContext(user_id="u1"),
        )
    )

    assert imported == 1
    retire_sql = next(
        " ".join(sql.split()).casefold()
        for sql, _params in cursor.calls
        if "update cloud_project_budget_versions" in sql.casefold()
    )
    assert "set is_current = 0, updated_at = %s, revision = revision + 1" in retire_sql


def test_business_file_import_resolves_projects_by_unique_name_only() -> None:
    from business_api.file_imports import _resolve_project_id

    class Cursor:
        def __init__(self, rows) -> None:
            self.rows = rows
            self.calls: list[tuple[str, object]] = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((str(sql), params))

        async def fetchall(self):
            return list(self.rows)

    cursor = Cursor([{"project_id": "project-1"}])
    assert asyncio.run(_resolve_project_id(cursor, "Project One")) == "project-1"
    sql, params = cursor.calls[0]
    normalized = " ".join(sql.casefold().split())
    assert "lower(trim(project_name)) = lower(trim(%s))" in normalized
    assert "project_number" not in normalized
    assert "project_id = %s" not in normalized
    assert params == ("local", "Project One")


def test_project_master_recompute_scope_matches_source_records_by_name_only() -> None:
    from business_api.file_imports import _project_master_import_job_scope

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((str(sql), params))

        async def fetchall(self):
            sql = " ".join(self.calls[-1][0].casefold().split())
            if "from cloud_project_master" in sql:
                return [
                    {
                        "project_id": "hidden-uid",
                        "project_number": "S0062",
                        "project_name": "560 Madrone Ave, Sunnyvale, CA 94085",
                    }
                ]
            return []

    cursor = Cursor()
    project_ids, scope = asyncio.run(
        _project_master_import_job_scope(
            cursor,
            [
                {
                    "project_id": "hidden-uid",
                    "project_number": "S0062-renumbered",
                    "project_name": "560 Madrone Ave, Sunnyvale, CA 94085",
                }
            ],
        )
    )

    assert project_ids == ["hidden-uid"]
    assert scope == {"source_records": []}
    source_sql, source_params = next(
        (sql, params)
        for sql, params in cursor.calls
        if "from source_transactions source" in sql.casefold()
    )
    assert "project_number" not in source_sql.casefold()
    assert source_params[-1] == ["560 madrone ave, sunnyvale, ca 94085"]


def test_project_import_scopes_changed_ids_and_retains_same_record_siblings() -> None:
    from business_api.file_imports import _project_master_import_job_scope

    class Cursor:
        def __init__(self):
            self.calls = []

        async def execute(self, statement, params=()):
            self.calls.append((statement, params))

        async def fetchall(self):
            statement = self.calls[-1][0]
            if "from cloud_project_master" in statement:
                return [{"project_id": "changed", "project_name": "Changed project"},
                        {"project_id": "unchanged", "project_name": "Unchanged project"}]
            if "from source_transactions source" in statement:
                return [{"source_key": "speed_lark", "record_key": "cross-project-source"}]
            return [{"project_id": "changed"}, {"project_id": "same-record-sibling"}]

    cursor = Cursor()
    projects, scope = asyncio.run(_project_master_import_job_scope(cursor,
        [{"project_name": "Changed project"}, {"project_name": "Unchanged project"}],
        changed_project_ids=["changed"]))
    assert projects == ["changed", "same-record-sibling"]
    assert scope == {"source_records": [{"source_key": "speed_lark", "record_key": "cross-project-source"}]}
    parameters = next(params for statement, params in cursor.calls if "from source_transactions source" in statement)
    assert parameters == ("local", ["changed"], "local", ["changed project"])


@pytest.mark.parametrize(
    ("value", "rows", "error"),
    [
        ("", [], "project_name_required"),
        ("Missing", [], "project_name_not_found"),
        (
            "Duplicate",
            [{"project_id": "project-1"}, {"project_id": "project-2"}],
            "project_name_ambiguous",
        ),
    ],
)
def test_business_file_import_project_name_resolution_fails_closed(
    value, rows, error
) -> None:
    from business_api.file_imports import _resolve_project_id

    class Cursor:
        async def execute(self, _sql, _params=None) -> None:
            return None

        async def fetchall(self):
            return list(rows)

    with pytest.raises(ValueError, match=error):
        asyncio.run(_resolve_project_id(Cursor(), value))


def test_project_master_apply_rejects_missing_name_before_any_write() -> None:
    from business_api.file_imports import _apply_project_master

    class Cursor:
        def __init__(self) -> None:
            self.calls = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((sql, params))

        async def fetchone(self):
            return {"revision": 1}

    cursor = Cursor()
    with pytest.raises(ValueError, match="project_name_required"):
        asyncio.run(
            _apply_project_master(
                cursor,
                [
                    {"project_id": "project-1", "project_name": "Project One"},
                    {"project_id": "project-2", "project_name": ""},
                ],
            )
        )

    assert cursor.calls == []


def test_vendor_master_apply_rejects_identifier_only_row_before_any_write() -> None:
    from business_api.file_imports import _apply_vendor_master

    class Cursor:
        def __init__(self) -> None:
            self.calls = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((sql, params))

    cursor = Cursor()
    with pytest.raises(ValueError, match="vendor_name_required"):
        asyncio.run(
            _apply_vendor_master(
                cursor,
                [
                    {"vendor_id": "vendor-1", "vendor_name": "Vendor One"},
                    {"vendor_id": "VEN-0681"},
                ],
            )
        )

    assert cursor.calls == []


def test_project_master_apply_reuses_name_uid_and_generates_opaque_uid_for_new_name() -> None:
    from business_api.file_imports import _apply_project_master

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((str(sql), params))

        async def fetchall(self):
            return [
                {
                    "project_id": "hidden-uid",
                    "project_number": "S0062",
                    "project_name": "560 Madrone Ave",
                    "raw_json": {"parent_id": "parent-hidden-uid"},
                    "revision": 3,
                }
            ]

        async def fetchone(self):
            return {"revision": 4}

    cursor = Cursor()
    imported = asyncio.run(
        _apply_project_master(
            cursor,
            [
                {
                    "project_id": "S0999",
                    "project_number": "S0999",
                    "project_name": "  560   MADRONE ave ",
                },
                {
                    "project_id": "NEW-17",
                    "project_number": "NEW-17",
                    "project_name": "700 New Project Rd",
                },
            ],
        )
    )

    inserts = [
        params
        for sql, params in cursor.calls
        if "insert into cloud_project_master" in " ".join(sql.casefold().split())
    ]
    assert imported == 2
    assert inserts[0][1] == "hidden-uid"
    assert inserts[0][2] == "S0999"
    assert "parent-hidden-uid" in inserts[0][4]
    assert str(inserts[1][1]).startswith("project-")
    assert inserts[1][1] != "NEW-17"
    assert inserts[1][2] == "NEW-17"


def test_project_master_apply_fails_closed_on_existing_duplicate_names() -> None:
    from business_api.file_imports import _apply_project_master

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((str(sql), params))

        async def fetchall(self):
            return [
                {"project_id": "uid-1", "project_name": "Duplicate Name"},
                {"project_id": "uid-2", "project_name": " duplicate  name "},
            ]

    cursor = Cursor()
    with pytest.raises(ValueError, match="project_name_ambiguous"):
        asyncio.run(
            _apply_project_master(
                cursor,
                [{"project_number": "S1", "project_name": "Duplicate Name"}],
            )
        )
    assert not any("insert into cloud_project_master" in sql.casefold() for sql, _ in cursor.calls)


def test_project_master_apply_revives_unique_deleted_name_and_keeps_missing_number() -> None:
    from business_api.file_imports import _apply_project_master

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((str(sql), params))

        async def fetchall(self):
            return [
                {
                    "project_id": "hidden-uid",
                    "project_number": "S0062",
                    "project_name": "560 Madrone Ave",
                    "raw_json": {},
                    "source": "file_import",
                    "revision": 3,
                    "is_deleted": 1,
                }
            ]

        async def fetchone(self):
            return {"revision": 4}

    cursor = Cursor()
    imported = asyncio.run(
        _apply_project_master(
            cursor,
            [{"project_name": " 560   MADRONE ave ", "project_number": ""}],
        )
    )
    inserts = [
        params
        for sql, params in cursor.calls
        if "insert into cloud_project_master" in " ".join(sql.casefold().split())
    ]
    assert imported == 1
    assert inserts[0][1] == "hidden-uid"
    assert inserts[0][2] == "S0062"


@pytest.mark.parametrize("is_deleted", [0, 1])
def test_project_master_apply_never_overwrites_manual_project(is_deleted: int) -> None:
    from business_api.file_imports import _apply_project_master

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((str(sql), params))

        async def fetchall(self):
            return [
                {
                    "project_id": "manual-uid",
                    "project_number": "MAN-1",
                    "project_name": "Manual Project",
                    "raw_json": {},
                    "source": "manual",
                    "revision": 3,
                    "is_deleted": is_deleted,
                }
            ]

    cursor = Cursor()
    operation = _apply_project_master(
        cursor,
        [{"project_name": "Manual Project", "project_number": "FILE-9"}],
    )
    if is_deleted:
        with pytest.raises(ValueError, match="manual_deleted_requires_restore"):
            asyncio.run(operation)
    else:
        assert asyncio.run(operation) == 0
    assert not any(
        "insert into cloud_project_master" in sql.casefold()
        for sql, _params in cursor.calls
    )


def _budget_scope_import_case(
    monkeypatch, *, mode="eager", projects=("A",), baseline_complete=True,
    legacy_seal=False, global_repair=False, fail_tab=0,
):
    """Run real import/guard/enqueue code with immediate synthetic SQL replies.

    This records SQL intent; it does not emulate PostgreSQL transactions or locks.
    """
    from types import SimpleNamespace

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", mode)
    monkeypatch.setattr(
        "costflow.services.project_budget_workbook.build_version_payload",
        lambda *_args, **_kwargs: {"budget_amount": 10, "snapshot": {}, "recognized": {}},
    )

    class Cursor:
        def __init__(self):
            self.calls, self.result, self.jobs, self.versions, self.tabs = [], [], [], [], []
            self.revisions = {"global": 5, "project:A": 7, "project:B": 9}
            self.inputs = {"global": 3, "project:A": 4, "project:B": 6}
            self.connection = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def execute(self, sql, params=None):
            sql = " ".join(str(sql).split()).casefold()
            self.calls.append((sql, params))
            self.result = []
            if sql.endswith("as required"):
                assert params == ("local", "local")
                self.result = [{"required": global_repair}]
            elif sql.endswith("as supported"):
                assert params == ("local", mode == "deferred_v1", "costflow.project-financial-inputs.v3")
                assert "left join business_project_financial_snapshot_read" in sql
                assert "snapshot.project_id is null" in sql
                self.result = [{"supported": baseline_complete and not (params[1] and legacy_seal)}]
            elif sql == "select txid_current() as transaction_id":
                self.result = [{"transaction_id": 1}]
            elif sql.startswith("select scope_key,revision from business_dependency_revisions"):
                self.result = [{"scope_key": key, "revision": self.revisions[key]}
                               for key in params[1] if key in self.revisions]
            elif sql.startswith("insert into business_dependency_revisions"):
                values = self.inputs if "input_revision" in sql else self.revisions
                for key in params[1]:
                    values[key] = values.get(key, 0) + 1
            elif sql.startswith("select revision from business_revisions"):
                self.result = [{"revision": 4}]
            elif "from cloud_project_master" in sql:
                selected = params[1] if "for update" in sql else [params[1].removeprefix("Project ")]
                self.result = [{"project_id": project} for project in selected if project in {"A", "B"}]
            elif sql.startswith("insert into cloud_project_budget_versions"):
                self.versions.append(params)
            elif sql.startswith("insert into cloud_project_budget_tabs"):
                self.tabs.append(params)
                if fail_tab and len(self.tabs) == fail_tab:
                    raise RuntimeError("synthetic budget tab write failed")
            elif sql.startswith("insert into business_compute_jobs"):
                self.jobs.append({"project_ids": params[6].obj, "request_scope": params[9].obj})
            elif (sql.startswith(("select pg_advisory_xact_lock", "select case when key=any("))
                  or "from cloud_cost_code_dict" in sql
                  or sql.startswith(("insert into business_revisions", "update business_revisions",
                                     "insert into business_mutations", "update cloud_project_budget_versions"))):
                pass
            else:
                raise AssertionError(f"unexpected synthetic budget SQL: {sql}")

        async def fetchall(self):
            return list(self.result)

        async def fetchone(self):
            return self.result[0] if self.result else None

    cursor = Cursor()

    class Connection:
        exit_error = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, _type, error, _traceback):
            self.exit_error = error
            return False

        def cursor(self):
            return cursor

    cursor.connection = Connection()

    class Pool:
        async def acquire(self):
            return cursor.connection

    operation = apply_business_file_import(
        SimpleNamespace(_dsn="synthetic-only", _pool=Pool()),
        ParsedImportFile(import_type="project_budget", entity_type="project_budget",
                         source_detail="synthetic-budget.xlsx",
                         rows=[{"project_hint": f"Project {project}"} for project in projects]),
        user=UserContext(user_id="synthetic-budget-user"),
        impact=ImpactRule(operation="import", entity_type="project_budget",
                          direct_tables=["project_budget"], read_models=[],
                          compute_jobs=["recalculate_project_rollups"], cache_scopes=["project"]),
        operation_id="synthetic-budget-operation", diagnostics_id="synthetic-budget-diagnostics",
        idempotency_key="synthetic-budget-import",
    )
    return cursor, operation


@pytest.mark.parametrize("mode,projects", [
    ("eager", ("A",)),
    ("deferred_v1", ("A", "A")),
    ("eager", ("B", "A")),
    ("deferred_v1", ()),
])
def test_budget_import_enqueues_only_successfully_written_projects(monkeypatch, mode, projects):
    from test_projection_bootstrap_recovery import _run_immediate

    cursor, operation = _budget_scope_import_case(monkeypatch, mode=mode, projects=projects)
    if len(projects) != len(set(projects)):
        with pytest.raises(ValueError, match="budget_duplicate_project_versions"):
            _run_immediate(operation)
        assert cursor.versions == cursor.tabs == cursor.jobs == []
        assert isinstance(cursor.connection.exit_error, ValueError)
        assert cursor.inputs == {"global": 3, "project:A": 4, "project:B": 6}
        return
    result = _run_immediate(operation)
    expected = sorted(set(projects))
    assert result["rows_imported"] == len(projects)
    assert result["revision"] == 4 + bool(projects)
    assert [version[1] for version in cursor.versions] == list(projects)
    assert len({version[2] for version in cursor.versions}) == len(projects)
    assert [tab[1] for tab in cursor.tabs] == list(projects)
    assert len(cursor.jobs) == len(result["queued_jobs"]) == bool(projects)
    if projects:
        job = cursor.jobs[0]
        assert result["queued_jobs"][0]["project_ids"] == job["project_ids"] == expected
        assert job["request_scope"] == {
            "scope_version": 2, "scope_kind": "projects", "write_project_ids": expected,
            "comparison_project_ids": expected,
            **({"publication_mode": "deferred_v1"} if mode == "deferred_v1" else {}),
        }
    assert cursor.revisions["global"] == 5
    assert cursor.inputs["global"] == 3
    assert cursor.revisions["project:A"] == 7 + ("A" in expected)
    assert cursor.revisions["project:B"] == 9 + ("B" in expected)
    assert cursor.inputs["project:A"] == 4 + ("A" in expected)
    assert cursor.inputs["project:B"] == 6 + ("B" in expected)
    assert not any(key.startswith("comparison:") for key in cursor.revisions)
    if expected == ["A"]:
        from business_api.project_publication_inputs import project_input_proofs_are_current

        shared_scope = {"project_ids": ["A", "B"], "source_records": [], "flow_numbers": [], "ramp": False}

        def current_versions(_sql, params):
            return [{"scope_key": key, "revision": cursor.revisions.get(key, 0)} for key in params[1]]

        for rules, versions, remains_current in [
            ("costflow.project-financial-inputs.v3", {"global": 5, "project:B": 9}, True),
            ("costflow.project-publication-inputs.v1",
             {"global": 5, "project:A": 7, "project:B": 9, "comparison:A": 0, "comparison:B": 0}, False),
        ]:
            proof = {"schema_version": 1, "org_id": "local", "project_id": "B",
                     "inputs": {"rules": rules, "scope": shared_scope, "versions": versions}}
            assert project_input_proofs_are_current(
                current_versions, org_id="local", proofs_by_project={"B": proof},
            ) == {"B": remains_current}
    input_writes = [params[1] for sql, params in cursor.calls
                    if sql.startswith("insert into business_dependency_revisions") and "input_revision" in sql]
    assert input_writes == ([sorted([f"project:{p}" for p in expected] +
                                   [f"comparison:{p}" for p in expected])] if expected else [])
    sqls = [sql for sql, _ in cursor.calls]
    assert sqls[0].startswith("select pg_advisory_xact_lock(")
    first_scope = next(i for i, sql in enumerate(sqls) if sql == "select txid_current() as transaction_id")
    first_master_lock = next(i for i, sql in enumerate(sqls) if "from cloud_project_master" in sql and "for update" in sql)
    assert first_scope < first_master_lock
    if projects:
        assert first_master_lock < next(i for i, sql in enumerate(sqls) if sql.startswith("insert into cloud_project_budget_versions"))


@pytest.mark.parametrize("mode,baseline_complete,legacy_seal,global_repair,scoped", [
    ("eager", False, False, False, False),
    ("deferred_v1", False, False, False, False),
    ("deferred_v1", True, True, False, False),
    ("deferred_v1", True, False, True, False),
    ("eager", True, True, False, True),
])
def test_budget_import_preserves_mode_and_falls_back_for_incompatible_baseline(
    monkeypatch, mode, baseline_complete, legacy_seal, global_repair, scoped,
):
    from test_projection_bootstrap_recovery import _run_immediate

    cursor, operation = _budget_scope_import_case(
        monkeypatch, mode=mode, baseline_complete=baseline_complete,
        legacy_seal=legacy_seal, global_repair=global_repair,
    )
    result = _run_immediate(operation)
    assert result["rows_imported"] == 1
    assert len(cursor.jobs) == 1
    job = cursor.jobs[0]
    assert job["project_ids"] == (["A"] if scoped else [])
    assert job["request_scope"].get("publication_mode") == ("deferred_v1" if mode == "deferred_v1" else None)
    assert cursor.inputs["global"] == 3 + (not scoped)
    assert cursor.inputs["project:A"] == 4 + scoped
    assert cursor.inputs["project:B"] == 6
    assert cursor.revisions["global"] == 5 + (not scoped)
    checks = [sql for sql, _ in cursor.calls if sql.endswith("as required")]
    assert bool(checks) == (mode == "deferred_v1")
    assert any(sql.endswith("as supported") for sql, _ in cursor.calls) == (not global_repair)


def test_budget_import_partial_write_failure_never_enqueues_or_advances_input_revision(monkeypatch):
    from test_projection_bootstrap_recovery import _run_immediate

    cursor, operation = _budget_scope_import_case(monkeypatch, projects=("A", "B"), fail_tab=2)
    with pytest.raises(RuntimeError, match="synthetic budget tab write failed"):
        _run_immediate(operation)
    assert isinstance(cursor.connection.exit_error, RuntimeError)
    assert cursor.jobs == []
    assert cursor.inputs == {"global": 3, "project:A": 4, "project:B": 6}
    assert not any(sql.startswith("insert into business_mutations") for sql, _ in cursor.calls)
