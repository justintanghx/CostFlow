from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
from typing import Any

import pytest

from business_api.change_events import (
    canonical_content_hash,
    projection_completion_event_id,
    projection_completion_payload,
)
from business_api.impact import ImpactGraph
from business_api.models import (
    SourceImportRequest,
    SourceMetaRecord,
    UserContext,
)
from business_api.postgres_repository import (
    PostgresBusinessRepository,
    _apply_manual_amount_rebase,
    _load_ramp_repository_rows,
    _migrate_ramp_record_identity,
)
from business_api.ramp_legacy_migration import (
    PHASE3_RAMP_CONSTRUCTION_SHA256,
    PHASE3_RAMP_FOCUSED_RECEIPT_SCHEMA,
    PHASE3_RAMP_OTHER_SHA256,
    PHASE3_RAMP_STAGING_CONTRACT_ID,
    _canonical_hash,
    build_phase3_ramp_focused_staging_receipt,
    phase3_legacy_snapshot_sha256,
    validate_phase3_ramp_focused_staging_receipt,
    validate_phase3_ramp_projection_delivery,
    validate_phase3_ramp_staging_binding,
    verify_phase3_ramp_staging_binding,
)
from business_api.ramp_reconciliation import (
    RampReconciliationError,
    scale_manual_leaf_amounts,
)
from business_api.repository import (
    InMemoryBusinessRepository,
    StoredSourceImport,
    _ramp_repository_plan,
)
from business_api.source_identity import record_id_for_key


def _row(
    *,
    parent: str = "a" * 64,
    fingerprint: str = "b" * 64,
    content_hash: str = "c" * 64,
    raw_hash: str = "d" * 64,
    amount: str = "10.00",
    provisional_key: str = "ramp:provisional:untrusted",
) -> dict[str, object]:
    return {
        "record_key": provisional_key,
        "transaction_parent_hash": parent,
        "canonical_fingerprint": fingerprint,
        "canonical_content_hash": content_hash,
        "raw_row_hash": raw_hash,
        "amount": amount,
        "canonical_fields": {
            "transaction_date": "2026-07-19",
            "project": "Project",
            "merchant_name": "Vendor",
            "user": "User",
            "card_last_4": "1234",
            "memo": "Memo",
            "category": "Category",
            "cost_code_id": "cc-id",
            "cost_code": "01-100",
            "amount": amount,
        },
    }


def _request(
    *,
    rows: list[dict[str, object]],
    base_revision: int,
    form_key: str = "other_ramp",
    key: str,
    resolutions: list[dict[str, object]] | None = None,
) -> SourceImportRequest:
    return SourceImportRequest(
        source_kind="source_rows",
        source_key="ramp",
        base_revision=base_revision,
        client_import_id=key,
        idempotency_key=key,
        actor_session_id="session-1",
        import_mode="snapshot",
        form_key=form_key,
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
        rows=rows,
        ramp_resolutions=list(resolutions or []),
    )


def _import(
    repository: InMemoryBusinessRepository,
    request: SourceImportRequest,
):
    request = asyncio.run(_bind_request(repository, request))
    return asyncio.run(
        repository.import_source(
            request,
            user=UserContext(user_id="user-1"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id=f"operation-{request.client_import_id}",
            diagnostics_id=f"diagnostics-{request.client_import_id}",
        )
    )


async def _bind_request(
    repository,
    request: SourceImportRequest,
) -> SourceImportRequest:
    preview = await repository.preview_source_import(
        source_key="ramp",
        import_mode="snapshot",
        incoming_rows=tuple(dict(row) for row in request.rows),
        form_key=request.form_key,
        ramp_resolutions=tuple(
            dict(item) for item in request.ramp_resolutions
        ),
    )
    return request.model_copy(
        update={
            "reconciliation_plan_hash": preview[
                "reconciliation_plan_hash"
            ]
        }
    )


def _legacy_repository_row(
    key: str,
    *,
    link: str,
    manual: bool,
) -> dict[str, object]:
    return {
        "record_key": key,
        "identity_version": "",
        "url": link,
        "amount": "10.00",
        "canonical_fields": {
            "url": link,
            "amount": "10.00",
            "desc_project": "",
            "payee": "Merchant",
            "payer": "Person - 1234",
        },
        "has_manual_overlay": manual,
        "manual_overlay_hash": "manual-history" if manual else "",
        "audit_history": (
            [{"audit_id": "audit-before"}] if manual else []
        ),
        "adjustment_history": (
            [{"adjustment_id": "adjustment-before"}] if manual else []
        ),
        "conflict_history": (
            [{"conflict_id": "conflict-before"}] if manual else []
        ),
        "manual_rows": (
            [
                {
                    "row_id": "manual-leaf",
                    "parent_row_id": "manual-root",
                    "sort_order": 1,
                    "split_amount": "10.00",
                }
            ]
            if manual
            else []
        ),
        "is_deleted": False,
    }


def _seed_inmemory_legacy_ramp(
    repository: InMemoryBusinessRepository,
    *,
    link: str,
) -> None:
    rows = [
        _legacy_repository_row(
            "legacy-manual",
            link=link,
            manual=True,
        ),
        _legacy_repository_row(
            "legacy-other",
            link=link,
            manual=False,
        ),
    ]
    repository.source_imports["ramp"] = StoredSourceImport(
        source_kind="source_rows",
        source_key="ramp",
        source_batch_id="legacy-batch",
        rows_by_record_key={
            str(row["record_key"]): row for row in rows
        },
        source_meta=SourceMetaRecord(source_key="ramp"),
    )


def test_inmemory_ramp_replay_is_audit_only_and_ignores_provisional_key() -> None:
    repository = InMemoryBusinessRepository()
    first_row = _row()
    first_row["raw_json"] = {"unknown_column": "before"}
    first = _import(
        repository,
        _request(rows=[first_row], base_revision=0, key="first"),
    )
    replay_row = _row(
        raw_hash="e" * 64,
        provisional_key="ramp:another-provisional-key",
    )
    replay_row["raw_json"] = {"unknown_column": "after"}
    preview = asyncio.run(
        repository.preview_source_import(
            source_key="ramp",
            import_mode="snapshot",
            incoming_record_keys=("ramp:attacker-controlled",),
            incoming_rows=(replay_row,),
            form_key="other_ramp",
        )
    )
    replay = _import(
        repository,
        _request(
            rows=[replay_row],
            base_revision=1,
            key="raw-audit-replay",
        ),
    )

    assert first.business_changed is True
    assert first.receipt_status == "applied"
    assert preview["exact_existing_count"] == 1
    assert preview["new_count"] == 0
    assert preview["current_collection_revision"] == 1
    assert replay.business_changed is False
    assert replay.receipt_status == "audit_only"
    assert replay.revision == 1
    assert replay.rows_imported == 0
    assert replay.queued_jobs == []
    stored = repository.source_imports["ramp"].rows_by_record_key
    assert list(stored) == [
        f"ramp:txn:{'a' * 64}:line:{'b' * 64}:occ:1"
    ]
    assert stored[next(iter(stored))]["raw_row_hash"] == "e" * 64
    assert stored[next(iter(stored))]["raw_json"] == {
        "unknown_column": "after"
    }


def test_inmemory_ramp_global_ordinal_and_form_scoped_retirement() -> None:
    repository = InMemoryBusinessRepository()
    _import(
        repository,
        _request(rows=[_row()], base_revision=0, key="other-first"),
    )
    _import(
        repository,
        _request(
            rows=[_row(provisional_key="construction-provisional")],
            base_revision=1,
            form_key="construction_ramp",
            key="construction-first",
        ),
    )
    replacement = _row(
        parent="1" * 64,
        fingerprint="2" * 64,
        content_hash="3" * 64,
        raw_hash="4" * 64,
    )
    _import(
        repository,
        _request(
            rows=[replacement],
            base_revision=2,
            form_key="other_ramp",
            key="other-replacement",
        ),
    )

    rows = repository.source_imports["ramp"].rows_by_record_key
    shared = [
        row
        for row in rows.values()
        if row.get("transaction_parent_hash") == "a" * 64
    ]
    assert sorted(int(row["occurrence_ordinal"]) for row in shared) == [1, 2]
    assert next(
        row for row in shared if row["source_form_key"] == "other_ramp"
    )["is_deleted"] is True
    assert next(
        row
        for row in shared
        if row["source_form_key"] == "construction_ramp"
    )["is_deleted"] is False


def test_inmemory_ramp_unresolved_ambiguity_fails_without_revision_or_jobs() -> None:
    repository = InMemoryBusinessRepository()
    initial = [
        _row(content_hash="1" * 64, raw_hash="a" * 64),
        _row(content_hash="2" * 64, raw_hash="b" * 64),
    ]
    _import(
        repository,
        _request(rows=initial, base_revision=0, key="ambiguous-initial"),
    )
    before_rows = {
        key: dict(value)
        for key, value in repository.source_imports[
            "ramp"
        ].rows_by_record_key.items()
    }
    before_jobs = len(repository.jobs)

    with pytest.raises(
        RampReconciliationError, match="ramp_reconciliation_ambiguous"
    ):
        _import(
            repository,
            _request(
                rows=[
                    _row(content_hash="3" * 64, raw_hash="c" * 64),
                    _row(content_hash="4" * 64, raw_hash="d" * 64),
                ],
                base_revision=1,
                key="ambiguous-confirm",
            ),
        )

    assert repository.revisions["source_rows:ramp"] == 1
    assert len(repository.jobs) == before_jobs
    assert (
        repository.source_imports["ramp"].rows_by_record_key
        == before_rows
    )


def test_inmemory_ramp_stale_manual_overlay_plan_fails_without_writes() -> None:
    repository = InMemoryBusinessRepository()
    _import(
        repository,
        _request(rows=[_row()], base_revision=0, key="stale-seed"),
    )
    stored = repository.source_imports["ramp"].rows_by_record_key
    record_key = next(iter(stored))
    stored[record_key].update(
        {
            "has_manual_overlay": True,
            "has_manual_amount_tree": True,
            "manual_overlay_hash": "manual-before",
            "manual_rows": [
                {
                    "row_id": "leaf",
                    "parent_row_id": "root",
                    "sort_order": 1,
                    "split_amount": "10.00",
                }
            ],
        }
    )
    changed = _row(
        amount="20.00",
        content_hash="1" * 64,
        raw_hash="2" * 64,
    )
    request = _request(
        rows=[changed],
        base_revision=1,
        key="stale-confirm",
    )
    request = asyncio.run(_bind_request(repository, request))
    before_jobs = len(repository.jobs)
    before_revision = repository.revisions["source_rows:ramp"]
    stored[record_key]["manual_overlay_hash"] = "manual-concurrent-edit"

    with pytest.raises(
        RampReconciliationError,
        match="ramp_reconciliation_stale_preview",
    ):
        asyncio.run(
            repository.import_source(
                request,
                user=UserContext(user_id="user-1"),
                impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id="operation-stale-confirm",
                diagnostics_id="diagnostics-stale-confirm",
            )
        )

    assert repository.revisions["source_rows:ramp"] == before_revision
    assert len(repository.jobs) == before_jobs
    assert stored[record_key]["amount"] == "10.00"


def test_inmemory_retirement_receipt_preserves_manual_overlay_history() -> None:
    repository = InMemoryBusinessRepository()
    _import(
        repository,
        _request(rows=[_row()], base_revision=0, key="retire-seed"),
    )
    stored = repository.source_imports["ramp"].rows_by_record_key
    record_key = next(iter(stored))
    stored[record_key].update(
        {
            "has_manual_overlay": True,
            "has_manual_amount_tree": True,
            "manual_overlay_hash": "manual-history",
            "manual_rows": [
                {
                    "row_id": "leaf",
                    "parent_row_id": "root",
                    "sort_order": 1,
                    "split_amount": "10.00",
                }
            ],
        }
    )

    response = _import(
        repository,
        _request(
            rows=[
                _row(
                    parent="1" * 64,
                    fingerprint="2" * 64,
                    content_hash="3" * 64,
                    raw_hash="4" * 64,
                )
            ],
            base_revision=1,
            key="retire-replace",
        ),
    )

    retired = repository.source_imports["ramp"].rows_by_record_key[
        record_key
    ]
    assert retired["is_deleted"] is True
    assert retired["manual_overlay_hash"] == "manual-history"
    readback = response.authoritative_readback
    old_row = next(
        row
        for row in readback["affected_rows"]
        if row["record_key"] == record_key
    )
    assert old_row["manual_overlay_state"] == (
        "inactive_due_to_source_retirement"
    )
    assert old_row["overlay_preserved"] is True
    assert response.ramp_reconciliation["authoritative_readback"] == (
        readback
    )


def test_inmemory_legacy_resolution_migrates_manual_history_to_paired_key() -> None:
    repository = InMemoryBusinessRepository()
    link = "https://ramp.example/legacy-duplicate"
    _seed_inmemory_legacy_ramp(repository, link=link)
    parent = hashlib.sha256(link.encode("utf-8")).hexdigest()
    incoming = [
        _row(
            parent=parent,
            content_hash="1" * 64,
            raw_hash="2" * 64,
        ),
        _row(
            parent=parent,
            content_hash="3" * 64,
            raw_hash="4" * 64,
        ),
    ]
    preview = asyncio.run(
        repository.preview_source_import(
            source_key="ramp",
            import_mode="snapshot",
            incoming_rows=tuple(incoming),
            form_key="other_ramp",
        )
    )
    ambiguity_id = preview["ambiguous_matches"][0]["ambiguity_id"]
    resolution = {
        "ambiguity_id": ambiguity_id,
        "pairs": [
            {
                "existing_record_key": "legacy-other",
                "incoming_index": 0,
            },
            {
                "existing_record_key": "legacy-manual",
                "incoming_index": 1,
            },
        ],
        "as_new_incoming_indexes": [],
        "retire_existing_record_keys": [],
    }

    response = _import(
        repository,
        _request(
            rows=incoming,
            base_revision=0,
            key="legacy-resolved",
            resolutions=[resolution],
        ),
    )

    stored = repository.source_imports["ramp"].rows_by_record_key
    manual_key = f"ramp:txn:{parent}:line:{'b' * 64}:occ:2"
    assert response.business_changed is True
    assert response.rows_imported == 2
    assert "legacy-manual" not in stored
    assert "legacy-other" not in stored
    assert stored[manual_key]["manual_overlay_hash"] == "manual-history"
    assert stored[manual_key]["manual_rows"][0]["row_id"] == "manual-leaf"
    assert stored[manual_key]["audit_history"] == [
        {"audit_id": "audit-before"}
    ]
    assert stored[manual_key]["adjustment_history"] == [
        {"adjustment_id": "adjustment-before"}
    ]
    assert stored[manual_key]["conflict_history"] == [
        {"conflict_id": "conflict-before"}
    ]


def test_inmemory_legacy_cancelled_or_incomplete_resolution_changes_nothing() -> None:
    repository = InMemoryBusinessRepository()
    link = "https://ramp.example/legacy-cancel"
    _seed_inmemory_legacy_ramp(repository, link=link)
    parent = hashlib.sha256(link.encode("utf-8")).hexdigest()
    incoming = [
        _row(parent=parent, content_hash="1" * 64),
        _row(parent=parent, content_hash="2" * 64),
    ]
    before = {
        key: dict(row)
        for key, row in repository.source_imports[
            "ramp"
        ].rows_by_record_key.items()
    }
    before_jobs = len(repository.jobs)

    with pytest.raises(
        RampReconciliationError,
        match="ramp_reconciliation_ambiguous",
    ):
        _import(
            repository,
            _request(
                rows=incoming,
                base_revision=0,
                key="legacy-cancelled",
            ),
        )

    assert repository.revisions.get("source_rows:ramp", 0) == 0
    assert len(repository.jobs) == before_jobs
    assert (
        repository.source_imports["ramp"].rows_by_record_key
        == before
    )


def test_inmemory_ramp_amount_change_preserves_and_scales_manual_leaves() -> None:
    repository = InMemoryBusinessRepository()
    _import(
        repository,
        _request(
            rows=[
                _row(
                    amount="3.00",
                    content_hash="1" * 64,
                    raw_hash="2" * 64,
                )
            ],
            base_revision=0,
            key="manual-initial",
        ),
    )
    stored = repository.source_imports["ramp"].rows_by_record_key
    record_key = next(iter(stored))
    stored[record_key].update(
        {
            "has_manual_overlay": True,
            "manual_overlay_hash": "manual-before",
            "manual_rows": [
                {
                    "row_id": "root",
                    "parent_row_id": None,
                    "sort_order": 0,
                    "split_amount": "3.00",
                },
                {
                    "row_id": "leaf-a",
                    "parent_row_id": "root",
                    "sort_order": 1,
                    "split_amount": "1.00",
                },
                {
                    "row_id": "leaf-b",
                    "parent_row_id": "root",
                    "sort_order": 2,
                    "split_amount": "1.00",
                },
                {
                    "row_id": "leaf-c",
                    "parent_row_id": "root",
                    "sort_order": 3,
                    "split_amount": "1.00",
                },
            ],
        }
    )

    response = _import(
        repository,
        _request(
            rows=[
                _row(
                    amount="10.00",
                    content_hash="3" * 64,
                    raw_hash="4" * 64,
                )
            ],
            base_revision=1,
            key="manual-amount-change",
        ),
    )

    updated = repository.source_imports["ramp"].rows_by_record_key[record_key]
    manual_rows = {
        str(row["row_id"]): row
        for row in list(updated["manual_rows"])
    }
    assert response.business_changed is True
    assert updated["has_manual_overlay"] is True
    assert updated["manual_overlay_hash"] == "manual-before"
    assert manual_rows["root"]["split_amount"] == "3.00"
    assert [
        manual_rows[row_id]["split_amount"]
        for row_id in ("leaf-a", "leaf-b", "leaf-c")
    ] == ["3.33", "3.33", "3.34"]


def test_repository_plan_uses_fail_closed_initial_legacy_migration() -> None:
    link = "https://app.ramp.com/details/list/receipt/legacy"
    parent = hashlib.sha256(link.encode("utf-8")).hexdigest()
    incoming = [
        _row(parent=parent, fingerprint="1" * 64),
        _row(parent=parent, fingerprint="2" * 64),
    ]
    existing = [
        {
            "record_key": "ramp:legacy:1",
            "identity_version": "",
            "url": link,
            "amount": "10.00",
            "has_manual_overlay": True,
            "manual_overlay_hash": "manual",
            "is_deleted": False,
        },
        {
            "record_key": "ramp:legacy:2",
            "identity_version": "",
            "url": link,
            "amount": "10.00",
            "is_deleted": False,
        },
    ]

    plan = _ramp_repository_plan(
        existing_rows=existing,
        incoming_rows=incoming,
        form_key="other_ramp",
    )

    assert plan["legacy_migration"] is True
    assert plan["confirm_allowed"] is False
    assert plan["ambiguous_matches"][0]["reason"] == (
        "legacy_manual_duplicate_ambiguous"
    )
    with pytest.raises(
        ValueError, match="initial_ramp_v2_migration_requires_other_ramp"
    ):
        _ramp_repository_plan(
            existing_rows=existing,
            incoming_rows=incoming,
            form_key="construction_ramp",
        )


def test_repository_plan_allows_construction_first_without_active_legacy() -> None:
    plan = _ramp_repository_plan(
        existing_rows=[],
        incoming_rows=[_row()],
        form_key="construction_ramp",
    )

    assert plan["confirm_allowed"] is True
    assert plan["ambiguous_matches"] == []
    assert plan["counts"]["new"] == 1
    assert plan["legacy_migration"] is False


def _phase3_legacy_and_other_rows(
    *,
    unmatched_manual: bool = False,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    legacy_rows: list[dict[str, object]] = []
    incoming_rows: list[dict[str, object]] = []
    for index in range(3_075):
        link = f"https://ramp.example/phase3/matched/{index}"
        parent = hashlib.sha256(link.encode("utf-8")).hexdigest()
        fingerprint = hashlib.sha256(
            f"fingerprint:{index}".encode()
        ).hexdigest()
        legacy_rows.append(
            {
                "record_key": f"legacy-{index}",
                "identity_version": "",
                "canonical_fields": {
                    "url": link,
                    "amount": "10.00",
                },
                "has_manual_overlay": False,
                "manual_overlay_hash": "",
                "is_deleted": False,
            }
        )
        incoming_rows.append(
            _row(
                parent=parent,
                fingerprint=fingerprint,
                content_hash=hashlib.sha256(
                    f"content:{index}".encode()
                ).hexdigest(),
                raw_hash=hashlib.sha256(
                    f"raw:{index}".encode()
                ).hexdigest(),
            )
        )
    legacy_rows.append(
        {
            "record_key": "legacy-unmatched",
            "identity_version": "",
            "canonical_fields": {
                "url": "https://ramp.example/phase3/unmatched",
                "amount": "10.00",
            },
            "has_manual_overlay": unmatched_manual,
            "manual_overlay_hash": "m" * 64 if unmatched_manual else "",
            "is_deleted": False,
        }
    )
    for index in range(3_075, 3_100):
        link = f"https://ramp.example/phase3/new/{index}"
        incoming_rows.append(
            _row(
                parent=hashlib.sha256(link.encode("utf-8")).hexdigest(),
                fingerprint=hashlib.sha256(
                    f"fingerprint:{index}".encode()
                ).hexdigest(),
                content_hash=hashlib.sha256(
                    f"content:{index}".encode()
                ).hexdigest(),
                raw_hash=hashlib.sha256(
                    f"raw:{index}".encode()
                ).hexdigest(),
            )
        )
    return legacy_rows, incoming_rows


def test_phase3_staging_contract_binds_fixed_legacy_and_other_snapshot() -> None:
    legacy_rows, incoming_rows = _phase3_legacy_and_other_rows()
    expected_legacy_hash = phase3_legacy_snapshot_sha256(legacy_rows)

    plan = _ramp_repository_plan(
        existing_rows=legacy_rows,
        incoming_rows=incoming_rows,
        form_key="other_ramp",
        file_sha256=PHASE3_RAMP_OTHER_SHA256,
        staging_contract={
            "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
            "legacy_snapshot_sha256": expected_legacy_hash,
        },
    )

    binding = plan["phase3_staging_binding"]
    assert binding["contract_id"] == PHASE3_RAMP_STAGING_CONTRACT_ID
    assert binding["file_sha256"] == PHASE3_RAMP_OTHER_SHA256
    assert binding["input_row_count"] == 3_100
    assert binding["legacy_snapshot_sha256"] == expected_legacy_hash
    assert binding["legacy_active_count"] == 3_076
    assert binding["legacy_matched_count"] == 3_075
    assert binding["new_count"] == 25
    assert binding["retire_count"] == 1
    assert binding["ambiguous_count"] == 0
    assert binding["retired_manual_count"] == 0
    assert len(binding["binding_sha256"]) == 64
    contract = {
        "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
        "legacy_snapshot_sha256": expected_legacy_hash,
    }
    assert validate_phase3_ramp_staging_binding(
        contract=contract,
        binding=binding,
    ) == binding
    tampered = dict(binding)
    tampered["new_count"] = 26
    with pytest.raises(
        ValueError,
        match="phase3_ramp_staging_binding_hash_mismatch",
    ):
        validate_phase3_ramp_staging_binding(
            contract=contract,
            binding=tampered,
        )


def test_phase3_staging_contract_rejects_manual_unmatched_legacy_row() -> None:
    legacy_rows, incoming_rows = _phase3_legacy_and_other_rows(
        unmatched_manual=True
    )

    with pytest.raises(
        ValueError,
        match="phase3_ramp_retired_manual_state_mismatch",
    ):
        _ramp_repository_plan(
            existing_rows=legacy_rows,
            incoming_rows=incoming_rows,
            form_key="other_ramp",
            file_sha256=PHASE3_RAMP_OTHER_SHA256,
            staging_contract={
                "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
                "legacy_snapshot_sha256": phase3_legacy_snapshot_sha256(
                    legacy_rows
                ),
            },
        )


def test_phase3_construction_binding_requires_zero_cross_form_overlap() -> None:
    other_rows = []
    for index in range(3_100):
        parent = hashlib.sha256(
            f"other-parent:{index}".encode()
        ).hexdigest()
        fingerprint = hashlib.sha256(
            f"other-fingerprint:{index}".encode()
        ).hexdigest()
        row = _row(
            parent=parent,
            fingerprint=fingerprint,
            content_hash=hashlib.sha256(
                f"other-content:{index}".encode()
            ).hexdigest(),
        )
        row.update(
            {
                "record_key": (
                    f"ramp:txn:{parent}:line:{fingerprint}:occ:1"
                ),
                "source_form_key": "other_ramp",
                "identity_version": "ramp.identity.v2",
                "occurrence_ordinal": 1,
                "is_deleted": False,
            }
        )
        other_rows.append(row)
    construction_rows = [
        _row(
            parent=hashlib.sha256(
                f"construction-parent:{index}".encode()
            ).hexdigest(),
            fingerprint=hashlib.sha256(
                f"construction-fingerprint:{index}".encode()
            ).hexdigest(),
            content_hash=hashlib.sha256(
                f"construction-content:{index}".encode()
            ).hexdigest(),
        )
        for index in range(520)
    ]
    plan = {
        "counts": {
            "exact_existing": 0,
            "new": 520,
            "amount_only_change": 0,
            "content_change": 0,
            "retire": 0,
            "reactivate": 0,
            "ambiguous": 0,
        }
    }
    contract = {
        "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
        "legacy_snapshot_sha256": "e" * 64,
    }

    binding = verify_phase3_ramp_staging_binding(
        contract=contract,
        form_key="construction_ramp",
        file_sha256=PHASE3_RAMP_CONSTRUCTION_SHA256,
        existing_rows=other_rows,
        incoming_rows=construction_rows,
        plan=plan,
    )

    assert binding["input_row_count"] == 520
    assert binding["other_active_count"] == 3_100
    assert binding["cross_parent_count"] == 0
    assert binding["cross_identity_count"] == 0
    assert binding["cross_content_count"] == 0

    construction_rows[0]["transaction_parent_hash"] = other_rows[0][
        "transaction_parent_hash"
    ]
    with pytest.raises(
        ValueError,
        match="phase3_ramp_construction_overlap",
    ):
        verify_phase3_ramp_staging_binding(
            contract=contract,
            form_key="construction_ramp",
            file_sha256=PHASE3_RAMP_CONSTRUCTION_SHA256,
            existing_rows=other_rows,
            incoming_rows=construction_rows,
            plan=plan,
        )


def _phase3_projection_delivery(source_batch_id: str) -> dict[str, object]:
    job_types = (
        "fingerprint_source_rows",
        "rebuild_split_rows",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    )
    queued_jobs = []
    run_items = []
    job_readbacks = []
    events = []
    for index, job_type in enumerate(job_types, start=1):
        job_id = f"{source_batch_id}-job-{index}"
        output_revision = 100 + index
        queued = {
            "job_id": job_id,
            "audit_id": f"audit-{index}",
            "operation_id": f"operation-{index}",
            "diagnostics_id": f"diagnostics-{index}",
            "job_type": job_type,
            "status": "queued",
            "source_key": "ramp",
            "source_batch_id": source_batch_id,
            "cache_scopes": ["source", "project", "global"],
            "project_ids": [],
        }
        queued_jobs.append(queued)
        run_items.append(
            {
                "job_id": job_id,
                "job_type": job_type,
                "status": "succeeded",
                "output_revision": output_revision,
            }
        )
        job_readbacks.append(
            {
                "job_id": job_id,
                "job_type": job_type,
                "status": "succeeded",
                "output_revision": output_revision,
                "source_key": "ramp",
                "source_batch_id": source_batch_id,
            }
        )
        payload = projection_completion_payload(
            queued,
            output_revision=output_revision,
        )
        scope_key = "__org__"
        events.append(
            {
                "sequence": 10 + index,
                "event_id": projection_completion_event_id(
                    job_id=job_id,
                    output_revision=output_revision,
                    scope_key=scope_key,
                ),
                "scope_key": scope_key,
                "event_type": "business-change",
                "revision": str(output_revision),
                "content_hash": canonical_content_hash(payload),
                "audit_id": f"job:{job_id}:{scope_key}",
                "operation_id": queued["operation_id"],
                "diagnostics_id": queued["diagnostics_id"],
                "client_mutation_id": "",
                "operation": "projection_job_completed",
                "entity_type": "compute_job",
                "entity_id": job_id,
                "field_key": job_type,
                "revision_scope": "collection",
                "actor_id": "system",
                "actor_display_name": "system",
                "is_deleted": False,
                "payload": payload,
            }
        )
    return {
        "derived_target": {
            "view_key": "cost_summary",
            "event_scope": "__org__",
            "observer_scope_key": "__org__",
            "target_basis": "queued_jobs_global_scope",
        },
        "queued_jobs": queued_jobs,
        "baseline": {
            "view_key": "cost_summary",
            "scope_key": "__org__",
            "revision": "cost_summary:99",
            "content_hash": hashlib.sha256(
                f"{source_batch_id}:baseline".encode()
            ).hexdigest(),
            "event_sequence": 10,
            "row_count": 1,
        },
        "run_once": {
            "attempted": len(job_types),
            "completed": len(job_types),
            "failed": 0,
            "items": run_items,
        },
        "job_readbacks": job_readbacks,
        "sse": {"events": events},
        "publication": {
            "ui_thread_only": True,
            "scope_changed_count": 1,
            "request_count": 1,
            "loaded_count": 1,
            "grid_apply_count": 1,
            "paint_count": 1,
            "listener_failure_count": 0,
            "errors": [],
            "loaded_revisions": ["cost_summary:105"],
            "grid_apply_revisions": ["cost_summary:105"],
            "paint_revisions": ["cost_summary:105"],
            "publication_trace": [
                {
                    "ordinal": 1,
                    "stage": "grid_apply",
                    "revision": "cost_summary:105",
                },
                {
                    "ordinal": 2,
                    "stage": "loaded",
                    "revision": "cost_summary:105",
                },
                {
                    "ordinal": 3,
                    "stage": "paint",
                    "revision": "cost_summary:105",
                },
            ],
        },
        "final": {
            "view_key": "cost_summary",
            "scope_key": "__org__",
            "revision": "cost_summary:105",
            "content_hash": hashlib.sha256(
                f"{source_batch_id}:final".encode()
            ).hexdigest(),
            "event_sequence": 15,
            "row_count": 1,
        },
    }


def test_phase3_projection_delivery_accepts_persisted_recovery_without_rerun() -> None:
    delivery = _phase3_projection_delivery("batch-recovery")
    queued_jobs = delivery["queued_jobs"]
    assert isinstance(queued_jobs, list)
    delivery["execution_mode"] = "persisted_recovery"
    delivery["run_once"] = {
        "execution_mode": "persisted_recovery",
        "attempted": 0,
        "completed": 0,
        "failed": 0,
        "items": [],
        "skipped_succeeded_job_ids": sorted(
            str(row["job_id"]) for row in queued_jobs
        ),
        "continuation_payload_sha256": "a" * 64,
        "no_second_upload": True,
        "replay_after_event_id": 0,
    }

    validated = validate_phase3_ramp_projection_delivery(
        delivery=delivery,
        source_batch_id="batch-recovery",
    )

    assert validated["execution_mode"] == "persisted_recovery"
    assert validated["run_once"]["attempted"] == 0


def _phase3_focused_receipt_inputs():
    legacy_rows, incoming_rows = _phase3_legacy_and_other_rows()
    contract = {
        "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
        "legacy_snapshot_sha256": phase3_legacy_snapshot_sha256(legacy_rows),
    }
    plan = _ramp_repository_plan(
        existing_rows=legacy_rows,
        incoming_rows=incoming_rows,
        form_key="other_ramp",
        file_sha256=PHASE3_RAMP_OTHER_SHA256,
        staging_contract=contract,
    )
    staging_binding = dict(plan["phase3_staging_binding"])
    reconciliation_plan_hash = "f" * 64
    collection_snapshot_hash = "9" * 64
    run_id = "phase3-other-run"
    preview = {
        "run_id": run_id,
        "status": "awaiting_confirmation",
        "report": {
            "form_key": "other_ramp",
            "file_sha256": PHASE3_RAMP_OTHER_SHA256,
            "input_row_count": 3_100,
            "phase3_staging_binding": staging_binding,
            "identity_reconciliation": {
                "form_key": "other_ramp",
                "input_row_count": 3_100,
                "source_revision": 0,
                "current_collection_revision": 0,
                "confirm_allowed": True,
                "counts": dict(plan["counts"]),
                "raw_multiset_hash": str(plan["raw_multiset_hash"]),
                "canonical_multiset_hash": str(
                    plan["canonical_multiset_hash"]
                ),
                "manual_overlay_impacts": list(
                    plan["manual_overlay_impacts"]
                ),
                "reconciliation_plan_hash": reconciliation_plan_hash,
                "phase3_staging_binding": staging_binding,
            },
        },
    }
    authoritative_readback = {
        "collection_active_count": 3_100,
        "collection_retired_count": 1,
        "form_active_counts": {"other_ramp": 3_100},
        "collection_snapshot_hash": collection_snapshot_hash,
        "affected_rows": [
            {
                "record_key": "legacy-unmatched",
                "is_deleted": True,
                "manual_overlay_state": "none",
                "overlay_preserved": None,
            }
        ],
    }
    reconciliation_receipt = {
        "receipt_version": "ramp.import-receipt.v2",
        "receipt_status": "applied",
        "source_batch_id": "batch-other",
        "form_key": "other_ramp",
        "input_row_count": 3_100,
        "base_revision": 0,
        "result_revision": 1,
        "counts": dict(plan["counts"]),
        "raw_multiset_hash": str(plan["raw_multiset_hash"]),
        "canonical_multiset_hash": str(
            plan["canonical_multiset_hash"]
        ),
        "reconciliation_plan_hash": reconciliation_plan_hash,
        "preview_reconciliation_plan_hash": reconciliation_plan_hash,
        "authoritative_readback": authoritative_readback,
        "phase3_staging_binding": staging_binding,
    }
    confirm_result = {
        "status": "succeeded",
        "revision": 1,
        "source_batch_id": "batch-other",
        "receipt_status": "applied",
        "phase3_staging_binding": staging_binding,
        "ramp_reconciliation": reconciliation_receipt,
        "authoritative_readback": authoritative_readback,
    }
    qt_entry_receipt = {
        "entrypoint": (
            "costflow.workers.business_api_source_import_worker."
            "BusinessApiSourceImportWorker"
        ),
        "form_key": "other_ramp",
        "run_id": run_id,
        "events": [
            {
                "event": "preview_ready",
                "run_id": run_id,
                "form_key": "other_ramp",
                "reconciliation_plan_hash": reconciliation_plan_hash,
            },
            {
                "event": "confirm_submitted",
                "run_id": run_id,
                "form_key": "other_ramp",
                "reconciliation_plan_hash": reconciliation_plan_hash,
            },
            {
                "event": "confirmed",
                "run_id": run_id,
                "form_key": "other_ramp",
                "revision": 1,
                "source_batch_id": "batch-other",
                "collection_snapshot_hash": collection_snapshot_hash,
            },
        ],
    }
    second_client_readback = {
        "revision": 1,
        "collection_snapshot_hash": collection_snapshot_hash,
        "form_active_counts": {"other_ramp": 3_100},
    }
    release_binding = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "canonical_snapshot_sha256": "c" * 64,
        "source_archive_sha256": "d" * 64,
    }
    return {
        "contract": contract,
        "release_binding": release_binding,
        "qt_preview": preview,
        "confirm_result": confirm_result,
        "qt_entry_receipt": qt_entry_receipt,
        "second_client_readback": second_client_readback,
        "projection_delivery": _phase3_projection_delivery("batch-other"),
    }


def _phase3_construction_focused_receipt_inputs():
    other_rows = []
    for index in range(3_100):
        parent = hashlib.sha256(
            f"focused-other-parent:{index}".encode()
        ).hexdigest()
        fingerprint = hashlib.sha256(
            f"focused-other-fingerprint:{index}".encode()
        ).hexdigest()
        row = _row(
            parent=parent,
            fingerprint=fingerprint,
            content_hash=hashlib.sha256(
                f"focused-other-content:{index}".encode()
            ).hexdigest(),
        )
        row.update(
            {
                "record_key": (
                    f"ramp:txn:{parent}:line:{fingerprint}:occ:1"
                ),
                "source_form_key": "other_ramp",
                "identity_version": "ramp.identity.v2",
                "occurrence_ordinal": 1,
                "is_deleted": False,
            }
        )
        other_rows.append(row)
    construction_rows = [
        _row(
            parent=hashlib.sha256(
                f"focused-construction-parent:{index}".encode()
            ).hexdigest(),
            fingerprint=hashlib.sha256(
                f"focused-construction-fingerprint:{index}".encode()
            ).hexdigest(),
            content_hash=hashlib.sha256(
                f"focused-construction-content:{index}".encode()
            ).hexdigest(),
        )
        for index in range(520)
    ]
    counts = {
        "exact_existing": 0,
        "new": 520,
        "amount_only_change": 0,
        "content_change": 0,
        "retire": 0,
        "reactivate": 0,
        "ambiguous": 0,
    }
    contract = {
        "contract_id": PHASE3_RAMP_STAGING_CONTRACT_ID,
        "legacy_snapshot_sha256": "e" * 64,
    }
    staging_binding = verify_phase3_ramp_staging_binding(
        contract=contract,
        form_key="construction_ramp",
        file_sha256=PHASE3_RAMP_CONSTRUCTION_SHA256,
        existing_rows=other_rows,
        incoming_rows=construction_rows,
        plan={"counts": counts},
    )
    plan_hash = "8" * 64
    raw_multiset_hash = "7" * 64
    canonical_multiset_hash = "6" * 64
    collection_snapshot_hash = "5" * 64
    run_id = "phase3-construction-run"
    authoritative_readback = {
        "collection_active_count": 3_620,
        "collection_retired_count": 1,
        "form_active_counts": {
            "construction_ramp": 520,
            "other_ramp": 3_100,
        },
        "collection_snapshot_hash": collection_snapshot_hash,
        "affected_rows": [
            {
                "record_key": "construction-new",
                "is_deleted": False,
                "manual_overlay_state": "none",
            }
        ],
    }
    preview = {
        "run_id": run_id,
        "status": "awaiting_confirmation",
        "report": {
            "form_key": "construction_ramp",
            "file_sha256": PHASE3_RAMP_CONSTRUCTION_SHA256,
            "input_row_count": 520,
            "phase3_staging_binding": staging_binding,
            "identity_reconciliation": {
                "form_key": "construction_ramp",
                "input_row_count": 520,
                "source_revision": 1,
                "current_collection_revision": 1,
                "confirm_allowed": True,
                "counts": counts,
                "raw_multiset_hash": raw_multiset_hash,
                "canonical_multiset_hash": canonical_multiset_hash,
                "manual_overlay_impacts": [],
                "reconciliation_plan_hash": plan_hash,
                "phase3_staging_binding": staging_binding,
            },
        },
    }
    confirm_result = {
        "status": "succeeded",
        "revision": 2,
        "source_batch_id": "batch-construction",
        "receipt_status": "applied",
        "phase3_staging_binding": staging_binding,
        "ramp_reconciliation": {
            "receipt_version": "ramp.import-receipt.v2",
            "receipt_status": "applied",
            "source_batch_id": "batch-construction",
            "form_key": "construction_ramp",
            "input_row_count": 520,
            "base_revision": 1,
            "result_revision": 2,
            "counts": counts,
            "raw_multiset_hash": raw_multiset_hash,
            "canonical_multiset_hash": canonical_multiset_hash,
            "reconciliation_plan_hash": plan_hash,
            "preview_reconciliation_plan_hash": plan_hash,
            "authoritative_readback": authoritative_readback,
            "phase3_staging_binding": staging_binding,
        },
        "authoritative_readback": authoritative_readback,
    }
    qt_entry_receipt = {
        "entrypoint": (
            "costflow.workers.business_api_source_import_worker."
            "BusinessApiSourceImportWorker"
        ),
        "form_key": "construction_ramp",
        "run_id": run_id,
        "events": [
            {
                "event": "preview_ready",
                "run_id": run_id,
                "form_key": "construction_ramp",
                "reconciliation_plan_hash": plan_hash,
            },
            {
                "event": "confirm_submitted",
                "run_id": run_id,
                "form_key": "construction_ramp",
                "reconciliation_plan_hash": plan_hash,
            },
            {
                "event": "confirmed",
                "run_id": run_id,
                "form_key": "construction_ramp",
                "revision": 2,
                "source_batch_id": "batch-construction",
                "collection_snapshot_hash": collection_snapshot_hash,
            },
        ],
    }
    release_binding = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "canonical_snapshot_sha256": "c" * 64,
        "source_archive_sha256": "d" * 64,
    }
    return {
        "contract": contract,
        "release_binding": release_binding,
        "qt_preview": preview,
        "confirm_result": confirm_result,
        "qt_entry_receipt": qt_entry_receipt,
        "second_client_readback": {
            "revision": 2,
            "collection_snapshot_hash": collection_snapshot_hash,
            "form_active_counts": {
                "construction_ramp": 520,
                "other_ramp": 3_100,
            },
        },
        "projection_delivery": _phase3_projection_delivery(
            "batch-construction"
        ),
    }


def test_phase3_focused_receipt_is_derived_from_real_seam_evidence() -> None:
    inputs = _phase3_focused_receipt_inputs()

    receipt = build_phase3_ramp_focused_staging_receipt(**inputs)

    assert receipt["schema"] == PHASE3_RAMP_FOCUSED_RECEIPT_SCHEMA
    assert receipt["ready"] is True
    assert receipt["qt_api_postgres"] is True
    assert receipt["form_key"] == "other_ramp"
    assert receipt["input_row_count"] == 3_100
    assert receipt["input_file_sha256"] == PHASE3_RAMP_OTHER_SHA256
    assert receipt["confirm"]["result_revision"] == 1
    assert receipt["projection_delivery"] == inputs["projection_delivery"]
    assert (
        receipt["second_client_readback"]["collection_snapshot_hash"]
        == receipt["confirm"]["authoritative_readback"][
            "collection_snapshot_hash"
        ]
    )
    assert validate_phase3_ramp_focused_staging_receipt(
        contract=inputs["contract"],
        receipt=receipt,
        expected_binding=inputs["release_binding"],
    ) == receipt


def test_phase3_focused_receipt_accepts_real_preview_count_shape() -> None:
    inputs = _phase3_focused_receipt_inputs()
    reconciliation = inputs["qt_preview"]["report"]["identity_reconciliation"]
    counts = reconciliation.pop("counts")
    reconciliation.update(
        {
            "exact_existing_count": counts["exact_existing"],
            "new_count": counts["new"],
            "amount_only_change_count": counts["amount_only_change"],
            "content_change_count": counts["content_change"],
            "retire_count": counts["retire"],
            "reactivate_count": counts["reactivate"],
            "ambiguous_matches": [],
        }
    )

    receipt = build_phase3_ramp_focused_staging_receipt(**inputs)

    assert receipt["preview"]["counts"] == counts


def test_phase3_construction_focused_receipt_binds_unified_scope() -> None:
    inputs = _phase3_construction_focused_receipt_inputs()

    receipt = build_phase3_ramp_focused_staging_receipt(**inputs)

    assert receipt["form_key"] == "construction_ramp"
    assert receipt["input_row_count"] == 520
    assert (
        receipt["confirm"]["authoritative_readback"][
            "collection_active_count"
        ]
        == 3_620
    )
    assert validate_phase3_ramp_focused_staging_receipt(
        contract=inputs["contract"],
        receipt=receipt,
        expected_binding=inputs["release_binding"],
    ) == receipt


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (
            lambda values: values["qt_entry_receipt"]["events"].pop(1),
            "phase3_ramp_qt_event_sequence_mismatch",
        ),
        (
            lambda values: values["second_client_readback"].update(
                revision=2
            ),
            "phase3_ramp_second_client_revision_mismatch",
        ),
        (
            lambda values: values["confirm_result"][
                "ramp_reconciliation"
            ].update(preview_reconciliation_plan_hash="0" * 64),
            "phase3_ramp_reconciliation_plan_mismatch",
        ),
        (
            lambda values: values["confirm_result"].update(
                authoritative_readback={
                    **values["confirm_result"]["authoritative_readback"],
                    "collection_snapshot_hash": "0" * 64,
                }
            ),
            "phase3_ramp_authoritative_readback_binding_mismatch",
        ),
        (
            lambda values: values["confirm_result"].update(
                phase3_staging_binding={
                    **values["confirm_result"]["phase3_staging_binding"],
                    "stage": "forged",
                }
            ),
            "phase3_ramp_staging_binding_mismatch",
        ),
    ],
)
def test_phase3_focused_receipt_fails_closed_on_cross_layer_drift(
    mutation,
    error,
) -> None:
    inputs = _phase3_focused_receipt_inputs()
    mutation(inputs)

    with pytest.raises(ValueError, match=error):
        build_phase3_ramp_focused_staging_receipt(**inputs)


def test_phase3_focused_receipt_validator_rejects_tampering() -> None:
    inputs = _phase3_focused_receipt_inputs()
    receipt = build_phase3_ramp_focused_staging_receipt(**inputs)
    tampered = copy.deepcopy(receipt)
    tampered["confirm"]["authoritative_readback"][
        "collection_snapshot_hash"
    ] = "0" * 64

    with pytest.raises(
        ValueError,
        match="phase3_ramp_focused_receipt_hash_mismatch",
    ):
        validate_phase3_ramp_focused_staging_receipt(
            contract=inputs["contract"],
            receipt=tampered,
            expected_binding=inputs["release_binding"],
        )


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (
            lambda delivery: delivery["queued_jobs"].pop(),
            "phase3_ramp_projection_job_set_mismatch",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0]["payload"].update(
                job_id="unknown-job"
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0].update(
                scope_key="caller-project"
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0].update(
                event_id="projection-" + "0" * 64
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0].update(
                content_hash="0" * 64
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0].update(
                operation_id="caller-supplied"
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["publication"].update(paint_count=0),
            "phase3_ramp_projection_publication_invalid",
        ),
        (
            lambda delivery: delivery["final"].update(
                content_hash=delivery["baseline"]["content_hash"]
            ),
            "phase3_ramp_projection_final_invalid",
        ),
        (
            lambda delivery: delivery["baseline"].update(
                scope_key="caller-project"
            ),
            "phase3_ramp_projection_baseline_invalid",
        ),
        (
            lambda delivery: delivery["publication"].update(
                loaded_revisions=[]
            ),
            "phase3_ramp_projection_publication_invalid",
        ),
    ],
)
def test_phase3_focused_receipt_builder_rejects_projection_delivery_tampering(
    mutation,
    error,
) -> None:
    inputs = _phase3_focused_receipt_inputs()
    mutation(inputs["projection_delivery"])

    with pytest.raises(ValueError, match=error):
        build_phase3_ramp_focused_staging_receipt(**inputs)


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (
            lambda delivery: delivery["queued_jobs"].pop(),
            "phase3_ramp_projection_job_set_mismatch",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0]["payload"].update(
                job_id="unknown-job"
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0].update(
                scope_key="caller-project"
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0].update(
                event_id="projection-" + "0" * 64
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["sse"]["events"][0].update(
                actor_display_name="different-actor"
            ),
            "phase3_ramp_projection_sse_event_invalid",
        ),
        (
            lambda delivery: delivery["publication"].update(paint_count=0),
            "phase3_ramp_projection_publication_invalid",
        ),
        (
            lambda delivery: delivery["final"].update(
                content_hash=delivery["baseline"]["content_hash"]
            ),
            "phase3_ramp_projection_final_invalid",
        ),
        (
            lambda delivery: delivery["derived_target"].update(
                observer_scope_key="caller-project"
            ),
            "phase3_ramp_projection_target_invalid",
        ),
        (
            lambda delivery: delivery["baseline"].update(
                revision="arbitrary"
            ),
            "phase3_ramp_projection_baseline_invalid",
        ),
        (
            lambda delivery: delivery["publication"][
                "publication_trace"
            ].reverse(),
            "phase3_ramp_projection_publication_invalid",
        ),
        (
            lambda delivery: delivery["publication"].update(
                paint_revisions=["cost_summary:104"]
            ),
            "phase3_ramp_projection_publication_invalid",
        ),
    ],
)
def test_phase3_focused_receipt_validator_rechecks_projection_delivery(
    mutation,
    error,
) -> None:
    inputs = _phase3_focused_receipt_inputs()
    receipt = build_phase3_ramp_focused_staging_receipt(**inputs)
    tampered = copy.deepcopy(receipt)
    mutation(tampered["projection_delivery"])
    tampered.pop("receipt_sha256")
    tampered["receipt_sha256"] = _canonical_hash(
        "ramp.phase3.focused-receipt.v1",
        tampered,
    )

    with pytest.raises(ValueError, match=error):
        validate_phase3_ramp_focused_staging_receipt(
            contract=inputs["contract"],
            receipt=tampered,
            expected_binding=inputs["release_binding"],
        )


class _ManualRebaseCursor:
    def __init__(self, *, affected_rows: list[int] | None = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self._affected_rows = list(affected_rows or [])
        self.rowcount = 0

    async def execute(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> None:
        assert sql.count("%s") == len(params)
        self.calls.append((" ".join(sql.split()).casefold(), params))
        self.rowcount = (
            self._affected_rows.pop(0) if self._affected_rows else 1
        )


def test_postgres_manual_amount_rebase_updates_only_stable_leaf_rows() -> None:
    cursor = _ManualRebaseCursor()
    existing = {
        "amount": "3.00",
        "manual_rows": [
            {
                "row_id": "root",
                "parent_row_id": None,
                "sort_order": 0,
                "split_amount": "3.00",
            },
            {
                "row_id": "leaf-a",
                "parent_row_id": "root",
                "sort_order": 1,
                "split_amount": "1.00",
            },
            {
                "row_id": "leaf-b",
                "parent_row_id": "root",
                "sort_order": 2,
                "split_amount": "1.00",
            },
            {
                "row_id": "leaf-c",
                "parent_row_id": "root",
                "sort_order": 3,
                "split_amount": "1.00",
            },
        ],
    }
    result = asyncio.run(
        _apply_manual_amount_rebase(
            cursor,
            existing_row=existing,
            incoming_row={"amount": "10.00"},
            record_key="ramp:stable",
            expected_plan=scale_manual_leaf_amounts(
                old_amount="3.00",
                new_amount="10.00",
                leaves=[
                    {"row_id": "leaf-a", "sort_order": 1, "amount": "1.00"},
                    {"row_id": "leaf-b", "sort_order": 2, "amount": "1.00"},
                    {"row_id": "leaf-c", "sort_order": 3, "amount": "1.00"},
                ],
            ),
        )
    )

    assert result["residual_row_id"] == "leaf-c"
    assert [str(call[1][0]) for call in cursor.calls] == [
        "3.33",
        "3.33",
        "3.34",
    ]
    assert [call[1][1] for call in cursor.calls] == [
        "leaf-a",
        "leaf-b",
        "leaf-c",
    ]
    assert all("update split_rows" in call[0] for call in cursor.calls)
    assert all(
        "(record_key=%s or record_id=%s)" in call[0]
        for call in cursor.calls
    )
    assert all(call[1][2] == "ramp:stable" for call in cursor.calls)
    assert all(
        call[1][3] == record_id_for_key("ramp:stable")
        for call in cursor.calls
    )


def test_postgres_manual_amount_rebase_rejects_plan_drift_before_writes() -> None:
    cursor = _ManualRebaseCursor()
    existing = {
        "amount": "3.00",
        "manual_rows": [
            {
                "row_id": "leaf-a",
                "parent_row_id": "root",
                "sort_order": 1,
                "split_amount": "1.00",
            },
            {
                "row_id": "leaf-b",
                "parent_row_id": "root",
                "sort_order": 2,
                "split_amount": "2.00",
            },
        ],
    }

    with pytest.raises(
        RampReconciliationError,
        match="ramp_reconciliation_stale_preview",
    ):
        asyncio.run(
            _apply_manual_amount_rebase(
                cursor,
                existing_row=existing,
                incoming_row={"amount": "6.00"},
                record_key="ramp:stable",
                expected_plan={
                    "old_amount": "3.00",
                    "new_amount": "6.00",
                    "ratio": "2",
                    "residual": "0.00",
                    "residual_row_id": "leaf-b",
                    "leaves": [
                        {
                            "row_id": "leaf-a",
                            "sort_order": 1,
                            "old_amount": "1.00",
                            "new_amount": "1.99",
                        },
                        {
                            "row_id": "leaf-b",
                            "sort_order": 2,
                            "old_amount": "2.00",
                            "new_amount": "4.01",
                        },
                    ],
                },
            )
        )

    assert cursor.calls == []


class _PreviewCursor:
    def __init__(self) -> None:
        self.sql = ""
        self.queries: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback) -> None:
        return None

    async def execute(
        self, sql: str, _params: tuple[Any, ...] = ()
    ) -> None:
        self.sql = " ".join(sql.split()).casefold()
        self.queries.append(self.sql)

    async def fetchone(self):
        if "from business_revisions" in self.sql:
            return {"revision": 7}
        return None

    async def fetchall(self):
        if "from source_transactions" in self.sql:
            return [
                {
                    "source_key": "ramp",
                    "record_key": (
                        f"ramp:txn:{'a' * 64}:line:{'b' * 64}:occ:4"
                    ),
                    "source_form_key": "other_ramp",
                    "identity_version": "ramp.identity.v2",
                    "transaction_parent_hash": "a" * 64,
                    "canonical_fingerprint": "b" * 64,
                    "occurrence_ordinal": 4,
                    "raw_row_hash": "d" * 64,
                    "canonical_content_hash": "c" * 64,
                    "amount": "10.00",
                    "raw_json": {
                        "canonical": _row()["canonical_fields"]
                    },
                    "is_deleted": 0,
                }
            ]
        return []


class _PreviewConnection:
    def __init__(self) -> None:
        self.cursor_value = _PreviewCursor()

    async def __aenter__(self):
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback) -> None:
        return None

    def cursor(self):
        return self.cursor_value


class _PreviewPool:
    def __init__(self) -> None:
        self.connection = _PreviewConnection()

    async def acquire(self):
        return self.connection


class _ConfirmCursor(_PreviewCursor):
    def __init__(self) -> None:
        super().__init__()
        self.current_revision = 0
        self.authoritative_record_key = ""
        self.authoritative_content_hash = ""
        self.authoritative_raw_hash = ""
        self.authoritative_amount = ""
        self.authoritative_parent = ""
        self.authoritative_fingerprint = ""
        self.authoritative_ordinal = 0
        self.authoritative_form = ""

    async def execute(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> None:
        assert sql.count("%s") == len(params), "SQL placeholder mismatch"
        await super().execute(sql, params)
        if "insert into source_transactions" in self.sql:
            self.authoritative_record_key = str(params[1])
            self.authoritative_content_hash = str(params[40])
            self.authoritative_raw_hash = str(params[39])
            self.authoritative_amount = str(params[15])
            self.authoritative_form = str(params[34])
            self.authoritative_parent = str(params[36])
            self.authoritative_fingerprint = str(params[37])
            self.authoritative_ordinal = int(params[38])
        if (
            "update business_revisions set revision=" in self.sql
            and params
        ):
            self.current_revision = int(params[0])

    async def fetchone(self):
        if "select * from business_mutations" in self.sql:
            return None
        if (
            "select revision from business_revisions" in self.sql
        ):
            return {"revision": self.current_revision}
        if "returning event_sequence" in self.sql:
            return {"event_sequence": 1}
        return None

    async def fetchall(self):
        if (
            "select source_key,record_key,source_form_key" in self.sql
            and "from source_transactions" in self.sql
        ):
            if not self.authoritative_record_key:
                return []
            return [
                {
                    "source_key": "ramp",
                    "record_key": self.authoritative_record_key,
                    "source_form_key": self.authoritative_form,
                    "identity_version": "ramp.identity.v2",
                    "transaction_parent_hash": self.authoritative_parent,
                    "canonical_fingerprint": (
                        self.authoritative_fingerprint
                    ),
                    "occurrence_ordinal": self.authoritative_ordinal,
                    "raw_row_hash": self.authoritative_raw_hash,
                    "canonical_content_hash": (
                        self.authoritative_content_hash
                    ),
                    "amount": self.authoritative_amount,
                    "raw_json": {
                        "canonical": _row()["canonical_fields"]
                    },
                    "is_deleted": 0,
                }
            ]
        if (
            "select record_key,canonical_content_hash" in self.sql
            and "from source_transactions" in self.sql
        ):
            return [
                {
                    "record_key": self.authoritative_record_key,
                    "canonical_content_hash": (
                        self.authoritative_content_hash
                    ),
                }
            ]
        return []


class _ConfirmConnection(_PreviewConnection):
    def __init__(self) -> None:
        self.cursor_value = _ConfirmCursor()


class _ConfirmPool:
    def __init__(self) -> None:
        self.connection = _ConfirmConnection()

    async def acquire(self):
        return self.connection


class _LegacyPreviewCursor(_PreviewCursor):
    def __init__(self, *, link: str) -> None:
        super().__init__()
        self.link = link

    def legacy_rows(self) -> list[dict[str, object]]:
        return [
            {
                "source_key": "ramp",
                "record_key": "legacy-manual",
                "identity_version": "",
                "amount": "10.00",
                "url": self.link,
                "raw_json": {
                    "canonical_fields": {
                        "url": self.link,
                        "amount": "10.00",
                        "payee": "Merchant",
                        "payer": "Person - 1234",
                    }
                },
                "is_deleted": 0,
            },
            {
                "source_key": "ramp",
                "record_key": "legacy-other",
                "identity_version": "",
                "amount": "10.00",
                "url": self.link,
                "raw_json": {
                    "canonical_fields": {
                        "url": self.link,
                        "amount": "10.00",
                        "payee": "Merchant",
                        "payer": "Person - 1234",
                    }
                },
                "is_deleted": 0,
            },
        ]

    async def fetchall(self):
        if (
            "select source_key,record_key,source_form_key" in self.sql
            and "from source_transactions" in self.sql
        ):
            return self.legacy_rows()
        if "from split_rows" in self.sql:
            return [
                {
                    "row_id": "manual-leaf",
                    "record_id": 1,
                    "record_key": "legacy-manual",
                    "parent_row_id": "manual-root",
                    "sort_order": 1,
                    "split_amount": "10.00",
                    "is_user_modified": 1,
                }
            ]
        if "from business_audit_history" in self.sql:
            return [
                {
                    "history_kind": "adjustment",
                    "source_key": "history-1",
                    "reference_key": "legacy-manual",
                    "payload": {"manual": True},
                    "key_amount": "10.00",
                    "migrated_at": "2026-07-19T00:00:00+00:00",
                }
            ]
        return []


class _LegacyPreviewConnection(_PreviewConnection):
    def __init__(self, *, link: str) -> None:
        self.cursor_value = _LegacyPreviewCursor(link=link)


class _LegacyPreviewPool:
    def __init__(self, *, link: str) -> None:
        self.connection = _LegacyPreviewConnection(link=link)

    async def acquire(self):
        return self.connection


class _LegacyConfirmCursor(_ConfirmCursor):
    def __init__(self, *, link: str) -> None:
        super().__init__()
        self.link = link
        self.current_revision = 7
        self.migrations: list[tuple[str, str]] = []

    async def execute(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
    ) -> None:
        await super().execute(sql, params)
        if self.sql.startswith(
            "update source_transactions set record_key="
        ):
            self.migrations.append((str(params[2]), str(params[0])))

    async def fetchall(self):
        if (
            "select source_key,record_key,source_form_key" in self.sql
            and "from source_transactions" in self.sql
        ):
            return _LegacyPreviewCursor(link=self.link).legacy_rows()
        if "from split_rows" in self.sql:
            return [
                {
                    "row_id": "manual-leaf",
                    "record_id": 1,
                    "record_key": "legacy-manual",
                    "parent_row_id": "manual-root",
                    "sort_order": 1,
                    "split_amount": "10.00",
                    "is_user_modified": 1,
                }
            ]
        if "from business_audit_history" in self.sql:
            return [
                {
                    "history_kind": "adjustment",
                    "source_key": "history-1",
                    "reference_key": "legacy-manual",
                    "payload": {"manual": True},
                    "key_amount": "10.00",
                    "migrated_at": "2026-07-19T00:00:00+00:00",
                }
            ]
        return await super().fetchall()


class _LegacyConfirmConnection(_PreviewConnection):
    def __init__(self, *, link: str) -> None:
        self.cursor_value = _LegacyConfirmCursor(link=link)


class _LegacyConfirmPool:
    def __init__(self, *, link: str) -> None:
        self.connection = _LegacyConfirmConnection(link=link)

    async def acquire(self):
        return self.connection


class _IdentityMigrationCursor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
    ) -> None:
        assert sql.count("%s") == len(params)
        self.calls.append((" ".join(sql.split()).casefold(), params))


def test_postgres_ramp_preview_reads_full_rows_and_collection_revision() -> None:
    pool = _PreviewPool()
    repository = PostgresBusinessRepository(
        "postgresql://unused", connection_pool=pool
    )
    preview = asyncio.run(
        repository.preview_source_import(
            source_key="ramp",
            import_mode="snapshot",
            incoming_record_keys=("ramp:must-not-be-trusted",),
            incoming_rows=(_row(),),
            form_key="other_ramp",
        )
    )

    assert preview["exact_existing_count"] == 1
    assert preview["new_count"] == 0
    assert preview["current_collection_revision"] == 7
    assert preview["source_revision"] == 7
    assert len(preview["reconciliation_plan_hash"]) == 64
    assert any(
        "from source_transactions" in sql
        for sql in pool.connection.cursor_value.queries
    )
    assert all(
        "ramp:must-not-be-trusted" not in sql
        for sql in pool.connection.cursor_value.queries
        )


def test_postgres_manual_amount_rebase_rejects_missing_leaf_update() -> None:
    cursor = _ManualRebaseCursor(affected_rows=[1, 0])
    existing = {
        "amount": "2.00",
        "manual_rows": [
            {
                "row_id": "leaf-a",
                "parent_row_id": "root",
                "sort_order": 1,
                "split_amount": "1.00",
            },
            {
                "row_id": "leaf-b",
                "parent_row_id": "root",
                "sort_order": 2,
                "split_amount": "1.00",
            },
        ],
    }
    expected = scale_manual_leaf_amounts(
        old_amount="2.00",
        new_amount="4.00",
        leaves=[
            {"row_id": "leaf-a", "sort_order": 1, "amount": "1.00"},
            {"row_id": "leaf-b", "sort_order": 2, "amount": "1.00"},
        ],
    )

    with pytest.raises(
        RampReconciliationError,
        match="ramp_manual_amount_rebase_row_missing",
    ):
        asyncio.run(
            _apply_manual_amount_rebase(
                cursor,
                existing_row=existing,
                incoming_row={"amount": "4.00"},
                record_key="ramp:stable",
                expected_plan=expected,
            )
        )

    assert len(cursor.calls) == 2


def test_postgres_ramp_confirm_replans_after_collection_for_update() -> None:
    source = inspect.getsource(
        PostgresBusinessRepository._import_ramp_source
    )

    assert source.index("for update") < source.index(
        "_load_ramp_repository_rows"
    )
    assert source.index("_load_ramp_repository_rows") < source.index(
        "_ramp_repository_plan"
    )
    assert "verify_ramp_reconciliation_plan" in source
    assert "lock_manual_rows=True" in source
    assert "ramp_reconciliation_ambiguous" in source
    assert "if business_changed:" in source
    assert "receipt_status = (" in source
    loader_source = inspect.getsource(_load_ramp_repository_rows)
    assert "source_row_lock" in loader_source
    assert "manual_row_lock" in loader_source
    assert "cell_state_row_lock" in loader_source


def test_postgres_ramp_confirm_assigns_authoritative_key_and_writes_jobs() -> None:
    pool = _ConfirmPool()
    repository = PostgresBusinessRepository(
        "postgresql://unused", connection_pool=pool
    )
    request = asyncio.run(
        _bind_request(
            repository,
            _request(rows=[_row()], base_revision=0, key="pg-confirm"),
        )
    )
    response = asyncio.run(
        repository.import_source(
            request,
            user=UserContext(user_id="user-1"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id="operation-pg-confirm",
            diagnostics_id="diagnostics-pg-confirm",
        )
    )

    assert response.business_changed is True
    assert response.receipt_status == "applied"
    assert response.revision == 1
    assert response.rows_imported == 1
    assert response.queued_jobs
    assert response.ramp_reconciliation["reconciliation_plan_hash"]
    assert response.ramp_reconciliation[
        "preview_reconciliation_plan_hash"
    ] == request.reconciliation_plan_hash
    assert response.ramp_reconciliation["receipt_version"] == (
        "ramp.import-receipt.v2"
    )
    assert response.ramp_reconciliation["source_batch_id"] == (
        response.source_batch_id
    )
    assert response.ramp_reconciliation["base_revision"] == 0
    assert response.ramp_reconciliation["result_revision"] == 1
    assert response.authoritative_readback["collection_active_count"] == 1
    expected_key = (
        f"ramp:txn:{'a' * 64}:line:{'b' * 64}:occ:1"
    )
    assert pool.connection.cursor_value.authoritative_record_key == expected_key
    sql = "\n".join(pool.connection.cursor_value.queries)
    assert "source_form_key" in sql
    assert "canonical_multiset_hash" in sql
    assert "insert into business_compute_jobs" in sql


def test_postgres_ramp_replay_writes_receipt_without_business_state() -> None:
    pool = _ConfirmPool()
    repository = PostgresBusinessRepository(
        "postgresql://unused", connection_pool=pool
    )
    first_request = asyncio.run(
        _bind_request(
            repository,
            _request(rows=[_row()], base_revision=0, key="pg-first"),
        )
    )
    asyncio.run(
        repository.import_source(
            first_request,
            user=UserContext(user_id="user-1"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id="operation-pg-first",
            diagnostics_id="diagnostics-pg-first",
        )
    )
    first_query_count = len(pool.connection.cursor_value.queries)
    replay_request = asyncio.run(
        _bind_request(
            repository,
            _request(
                rows=[
                    _row(
                        raw_hash="e" * 64,
                        provisional_key="ramp:changed-provisional",
                    )
                ],
                base_revision=1,
                key="pg-audit-only",
            ),
        )
    )
    replay = asyncio.run(
        repository.import_source(
            replay_request,
            user=UserContext(user_id="user-1"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id="operation-pg-audit-only",
            diagnostics_id="diagnostics-pg-audit-only",
        )
    )

    assert replay.business_changed is False
    assert replay.receipt_status == "audit_only"
    assert replay.revision == 1
    assert replay.rows_imported == 0
    assert replay.queued_jobs == []
    replay_sql = "\n".join(
        pool.connection.cursor_value.queries[first_query_count:]
    )
    assert "insert into source_import_batches" in replay_sql
    assert "insert into cloud_source_import_versions" in replay_sql
    assert "insert into source_transactions" not in replay_sql
    assert "update source_transactions set raw_json=" in replay_sql
    assert "insert into business_compute_jobs" not in replay_sql
    assert "insert into business_source_snapshot_manifests" not in replay_sql


def test_postgres_legacy_confirm_uses_resolved_second_preview() -> None:
    link = "https://ramp.example/pg-legacy-duplicate"
    parent = hashlib.sha256(link.encode("utf-8")).hexdigest()
    incoming = [
        _row(
            parent=parent,
            content_hash="1" * 64,
            raw_hash="2" * 64,
        ),
        _row(
            parent=parent,
            content_hash="3" * 64,
            raw_hash="4" * 64,
        ),
    ]
    preview_pool = _LegacyPreviewPool(link=link)
    preview_repository = PostgresBusinessRepository(
        "postgresql://unused",
        connection_pool=preview_pool,
    )
    preview = asyncio.run(
        preview_repository.preview_source_import(
            source_key="ramp",
            import_mode="snapshot",
            incoming_rows=tuple(incoming),
            form_key="other_ramp",
        )
    )
    ambiguity_id = preview["ambiguous_matches"][0]["ambiguity_id"]
    resolution = {
        "ambiguity_id": ambiguity_id,
        "pairs": [
            {
                "existing_record_key": "legacy-other",
                "incoming_index": 0,
            },
            {
                "existing_record_key": "legacy-manual",
                "incoming_index": 1,
            },
        ],
        "as_new_incoming_indexes": [],
        "retire_existing_record_keys": [],
    }
    resolved_preview = asyncio.run(
        preview_repository.preview_source_import(
            source_key="ramp",
            import_mode="snapshot",
            incoming_rows=tuple(incoming),
            form_key="other_ramp",
            ramp_resolutions=(resolution,),
        )
    )
    assert resolved_preview["confirm_allowed"] is True
    assert resolved_preview["reconciliation_plan_hash"] != (
        preview["reconciliation_plan_hash"]
    )

    confirm_pool = _LegacyConfirmPool(link=link)
    confirm_repository = PostgresBusinessRepository(
        "postgresql://unused",
        connection_pool=confirm_pool,
    )
    request = _request(
        rows=incoming,
        base_revision=7,
        key="pg-legacy-resolved",
        resolutions=[resolution],
    ).model_copy(
        update={
            "reconciliation_plan_hash": resolved_preview[
                "reconciliation_plan_hash"
            ]
        }
    )
    response = asyncio.run(
        confirm_repository.import_source(
            request,
            user=UserContext(user_id="user-1"),
            impact=ImpactGraph().resolve("import", "source_rows"),
            operation_id="operation-pg-legacy-resolved",
            diagnostics_id="diagnostics-pg-legacy-resolved",
        )
    )

    manual_key = f"ramp:txn:{parent}:line:{'b' * 64}:occ:2"
    assert response.revision == 8
    assert response.rows_imported == 2
    assert response.ramp_reconciliation[
        "preview_reconciliation_plan_hash"
    ] == resolved_preview["reconciliation_plan_hash"]
    assert (
        "legacy-manual",
        manual_key,
    ) in confirm_pool.connection.cursor_value.migrations
    sql = "\n".join(confirm_pool.connection.cursor_value.queries)
    assert "update business_audit_history set reference_key=" in sql
    assert "update business_adjustment_history set reference_key=" in sql
    assert "update business_conflict_history set reference_key=" in sql
    assert "delete from" not in sql


def test_postgres_legacy_identity_migration_preserves_all_durable_history() -> None:
    cursor = _IdentityMigrationCursor()

    asyncio.run(
        _migrate_ramp_record_identity(
            cursor,
            old_record_key="legacy-manual",
            new_record_key="ramp:stable",
        )
    )

    sql = "\n".join(call[0] for call in cursor.calls)
    assert "update split_rows" in sql
    assert "update cell_state" in sql
    assert "update business_audit_history set reference_key=" in sql
    assert "update business_adjustment_history set reference_key=" in sql
    assert "update business_conflict_history set reference_key=" in sql
    assert "delete from" not in sql
