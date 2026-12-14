from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from business_api.compute_projection_jobs import complete_compute_job
from business_api.impact import ImpactGraph
from business_api.postgres_repository import _source_import_job_request_scope
from business_api.vendor_supplier_jobs import (
    VENDOR_RECOGNITION_SCHEMA_VERSION,
    SupplierRollupResult,
    VendorResolutionResult,
    rebuild_vendor_resolution,
    recalculate_supplier_rollups,
)
from costflow.project_map import VendorIndex, VendorResolver, make_vendor
from costflow.schema import record_id_for_key
from tests.dependency_cursor import DependencyCursor


def test_source_import_vendor_resolution_job_uses_global_stale_repair_scope() -> None:
    scoped = {
        "source_records": [{"source_key": "speed_lark", "record_key": "row-1"}],
        "marker": "keep-for-other-jobs",
    }

    assert _source_import_job_request_scope("rebuild_vendor_resolution", scoped) == {
        "source_records": []
    }
    assert _source_import_job_request_scope("recalculate_supplier_rollups", scoped) == scoped


class _VendorCursor(DependencyCursor):
    def __init__(self, *, stale_record_indexes: tuple[int, ...] = ()) -> None:
        super().__init__()
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1
        self._rows: list[dict[str, Any]] = []
        self.record_keys = (
            "speed:request:1",
            "speed:request:2",
            "speed:request:3",
            "speed:request:4",
            "speed:request:5",
        )
        self.flow_output_revisions = [11] * len(self.record_keys)
        self.stale_record_indexes = stale_record_indexes

    async def executemany(self, sql, params):
        for values in params:
            await self.execute(sql, values)

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        normalized = " ".join(sql.split()).lower()
        self.calls.append((normalized, tuple(params)))
        dependency = self.dependency_rows(normalized, params)
        if dependency is not None:
            self._rows = dependency
            return
        if "vendor_record_flow_provenance" in normalized:
            self._rows = [{"source_key": source, "record_key": record, "required_revision": 11,
                           "active_source": True, "leaf_count": 1, "stale_leaf_count": 0,
                           "unproven_leaf_count": 0} for source, record in zip(params[0], params[1], strict=True)]
        elif "missing_leaf_count" in normalized:
            self._rows = [{"missing_leaf_count": 0}]
        elif "business_flow_leaf_financial_fingerprints" in normalized:
            self._rows = []
        elif "from canonical_flow_cost_facts fact" in normalized:
            self._rows = []
        elif "from business_vendor_resolution_outputs" in normalized:
            self._rows = []
        elif (
            "from business_compute_jobs" in normalized
            and "rebuild_project_resolution" in normalized
        ):
            self._rows = [{"output_revision": 11}]
        elif "from business_flow_projection_outputs" in normalized:
            self._rows = [{"output_revision": 11}]
        elif "from business_projection_revisions" in normalized and "for update" in normalized:
            self._rows = [{"revision": 4}]
        elif (
            "with active_identities as" in normalized
            and "select active.source_key,active.record_key" in normalized
        ):
            self._rows = [
                {
                    "source_key": "speed",
                    "record_key": self.record_keys[index],
                }
                for index in self.stale_record_indexes
            ]
        elif "with active_identities as" in normalized:
            self._rows = [
                {
                    "active_identity_count": 5,
                    "extra_resolution_count": 0,
                    "current_resolution_count": 5,
                    "missing_resolution_count": 0,
                    "duplicate_resolution_count": 0,
                    "stale_batch_count": 0,
                    "stale_revision_count": 0,
                    "missing_match_key_count": 0,
                }
            ]
        elif (
            "count(*) as row_count" in normalized
            and "from business_vendor_resolution_rows" in normalized
        ):
            self._rows = [
                {
                    "row_count": 5,
                    "min_output_revision": 5,
                    "max_output_revision": 5,
                }
            ]
        elif "from cloud_vendor_master" in normalized:
            self._rows = [
                {
                    "vendor_id": "V-1",
                    "vendor_number": "V-001",
                    "vendor_name": "Home Depot",
                    "scope_of_work": "Materials",
                    "scope_cost_codes": "",
                    "input_hash": "",
                    "cached_codes": "",
                },
                {
                    "vendor_id": "V-2",
                    "vendor_number": "V-002",
                    "vendor_name": "Fresh Supply",
                    "scope_of_work": "Supply",
                    "scope_cost_codes": "",
                    "input_hash": "",
                    "cached_codes": "",
                },
            ]
        elif "from source_transactions source" in normalized:
            rows = [
                {
                    "source_key": "speed",
                    "record_key": self.record_keys[0],
                    "payee": "Fresh Supply",
                    "source_batch_id": "batch-1",
                    "flow_output_revision": self.flow_output_revisions[0],
                },
                {
                    "source_key": "speed",
                    "record_key": self.record_keys[1],
                    "payee": "Fresh Supply",
                    "source_batch_id": "batch-1",
                    "flow_output_revision": self.flow_output_revisions[1],
                },
                {
                    "source_key": "speed",
                    "record_key": self.record_keys[2],
                    "payee": "Fresh Supply",
                    "source_batch_id": "batch-1",
                    "flow_output_revision": self.flow_output_revisions[2],
                },
                {
                    "source_key": "speed",
                    "record_key": self.record_keys[3],
                    "payee": "Mystery Payee",
                    "source_batch_id": "batch-1",
                    "flow_output_revision": self.flow_output_revisions[3],
                },
                {
                    "source_key": "speed",
                    "record_key": self.record_keys[4],
                    "payee": "Fresh Supply",
                    "source_batch_id": "batch-1",
                    "flow_output_revision": self.flow_output_revisions[4],
                },
            ]
            self._rows = (
                [rows[index] for index in self.stale_record_indexes]
                if "with scoped(source_key,record_key)" in normalized
                else rows
            )
        elif normalized.startswith("delete from business_vendor_resolution_rows resolution"):
            self._rows = []
        elif "from business_vendor_resolution_rows" in normalized:
            self._rows = [
                {
                    "record_id": record_id_for_key(self.record_keys[1]),
                    "recognized_vendor_id": "V-OLD",
                    "vendor_number": "V-OLD",
                    "recognized_vendor_name": "Deleted Supplier",
                    "recognized_vendor_state": "confirmed",
                    "recognized_vendor_method": "exact_name",
                    "recognized_vendor_score": 1.0,
                    "is_user_override": False,
                },
                {
                    "record_id": record_id_for_key(self.record_keys[2]),
                    "recognized_vendor_id": "V-1",
                    "vendor_number": "V-001",
                    "recognized_vendor_name": "Home Depot",
                    "recognized_vendor_state": "confirmed",
                    "recognized_vendor_method": "exact_name",
                    "recognized_vendor_score": 1.0,
                    "is_user_override": False,
                },
            ]
        elif "from cell_state" in normalized:
            self._rows = [
                {
                    "record_id": record_id_for_key(self.record_keys[0]),
                    "column": "recognized_vendor_id",
                    "value": "V-1",
                },
                {
                    "record_id": record_id_for_key(self.record_keys[0]),
                    "column": "recognized_vendor_name",
                    "value": "Manual Home Depot",
                },
                {
                    "record_id": record_id_for_key(self.record_keys[4]),
                    "column": "recognized_vendor_id",
                    "value": "",
                },
                {
                    "record_id": record_id_for_key(self.record_keys[4]),
                    "column": "recognized_vendor_name",
                    "value": "Manual Unlisted Supplier",
                },
            ]
        else:
            self._rows = []

    async def fetchone(self) -> dict[str, Any] | None:
        return dict(self._rows[0]) if self._rows else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._rows]


class _SupplierCursor(DependencyCursor):
    def __init__(self, *, persisted_project_ids: tuple[str, ...] = ("project-1",)) -> None:
        super().__init__()
        self.dependency_projects = persisted_project_ids
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1
        self._rows: list[dict[str, Any]] = []
        self.persisted_project_ids = persisted_project_ids

    async def executemany(self, sql, params):
        for values in params:
            await self.execute(sql, values)

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        normalized = " ".join(sql.split()).lower()
        self.calls.append((normalized, tuple(params)))
        dependency = self.dependency_rows(normalized, params)
        if dependency is not None:
            self._rows = dependency
            return
        if "supplier_current_vendor_revision" in normalized:
            self._rows = [{"revision": 5}]
        elif "invalid_supplier_versions" in normalized:
            self._rows = [{"invalid_supplier_versions": 0}]
        elif (
            "from business_supplier_rollup_outputs" in normalized
            and "where output_revision" in normalized
        ):
            self._rows = [{"row_count": 4, "leaf_output_revision": 11}]
        elif "from business_supplier_rollup_outputs" in normalized:
            self._rows = []
        elif (
            "from business_compute_jobs" in normalized and "rebuild_vendor_resolution" in normalized
        ):
            self._rows = [{"output_revision": 5}]
        elif "select project_ids,request_scope from business_compute_jobs" in normalized:
            self._rows = [
                {
                    "project_ids": list(self.persisted_project_ids),
                    "request_scope": {
                        "source_records": [{"source_key": "speed_lark", "record_key": "row-1"}]
                    },
                }
            ]
        elif "from business_projection_revisions" in normalized and "for update" in normalized:
            self._rows = [{"revision": 2}]
        elif "count(*) as row_count" in normalized and "supplier_rollup_rows" in normalized:
            self._rows = [
                {
                    "row_count": 4,
                    "min_output_revision": 3,
                    "max_output_revision": 3,
                    "min_vendor_resolution_revision": 5,
                    "max_vendor_resolution_revision": 5,
                    "leaf_output_revision": 11,
                }
            ]
        elif "from cloud_vendor_master" in normalized:
            self._rows = [
                {
                    "vendor_id": "V-1",
                    "vendor_number": "V-001",
                    "vendor_name": "Home Depot",
                    "scope_of_work": "Materials",
                    "scope_cost_codes": "",
                    "input_hash": "",
                    "cached_codes": "",
                },
                {
                    "vendor_id": "V-2",
                    "vendor_number": "V-002",
                    "vendor_name": "Zero Flow Vendor",
                    "scope_of_work": "Other",
                    "scope_cost_codes": "",
                    "input_hash": "",
                    "cached_codes": "",
                },
            ]
        elif "from business_flow_projection_leaf_rows leaf" in normalized:
            self._rows = [
                {
                    "project_id": "project-1",
                    "row_id": "leaf-1",
                    "record_id": 101,
                    "split_amount": "10.00",
                    "leaf_output_revision": 11,
                    "recognition_schema_version": VENDOR_RECOGNITION_SCHEMA_VERSION,
                    "raw_payee": "Home Depot",
                    "recognized_vendor_id": "V-1",
                    "vendor_number": "V-001",
                    "recognized_vendor_name": "Home Depot",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "dynamic_override": "",
                },
                {
                    "project_id": "project-1",
                    "row_id": "leaf-2",
                    "record_id": 101,
                    "split_amount": "5.00",
                    "leaf_output_revision": 11,
                    "recognition_schema_version": VENDOR_RECOGNITION_SCHEMA_VERSION,
                    "raw_payee": "Home Depot",
                    "recognized_vendor_id": "V-1",
                    "vendor_number": "V-001",
                    "recognized_vendor_name": "Home Depot",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "dynamic_override": "",
                },
                {
                    "project_id": "project-1",
                    "row_id": "leaf-3",
                    "record_id": 102,
                    "split_amount": "7.00",
                    "leaf_output_revision": 11,
                    "recognition_schema_version": VENDOR_RECOGNITION_SCHEMA_VERSION,
                    "raw_payee": "Mystery Payee",
                    "recognized_vendor_id": "",
                    "vendor_number": "",
                    "recognized_vendor_name": "",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "dynamic_override": "",
                },
                {
                    "project_id": "project-1",
                    "row_id": "leaf-recalled",
                    "record_id": 103,
                    "split_amount": "5000.00",
                    "leaf_output_revision": 11,
                    "recognition_schema_version": VENDOR_RECOGNITION_SCHEMA_VERSION,
                    "raw_payee": "Bulkbuild Material",
                    "recognized_vendor_id": "",
                    "vendor_number": "",
                    "recognized_vendor_name": "",
                    "flow_type": "Speed Lark",
                    "status": "Recalled",
                    "dynamic_override": "",
                },
            ]
            if (
                "canonical_flow_cost_facts.v1" in normalized
                and "fact.include_in_dynamic='yes'" in normalized
            ):
                self._rows = [row for row in self._rows if row.get("status") != "Recalled"]
        else:
            self._rows = []

    async def fetchone(self) -> dict[str, Any] | None:
        return dict(self._rows[0]) if self._rows else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._rows]


class _ReplayCursor(DependencyCursor):
    def __init__(self, row: dict[str, Any] | None) -> None:
        super().__init__()
        self._dependency_rows = None
        self.row = dict(row) if row is not None else None
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()).lower(), tuple(params)))
        self._dependency_rows = self.dependency_rows(sql, params)

    async def fetchone(self) -> dict[str, Any] | None:
        if self._dependency_rows is not None:
            return self._dependency_rows[0] if self._dependency_rows else None
        return dict(self.row) if self.row is not None else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._dependency_rows or []


def _inserted_values(cursor, table, width):
    for sql, params in cursor.calls:
        if f"insert into {table}" in sql:
            assert len(params) % width == 0
            assert sql.count("%s") == len(params)
            yield from (params[offset:offset + width] for offset in range(0, len(params), width))


def _persisted_vendor_rows(cursor: _VendorCursor) -> list[dict[str, Any]]:
    rows = []
    for params in _inserted_values(cursor, "business_vendor_resolution_rows", 17):
        rows.append(
            {
                "record_key": params[2],
                "record_id": params[3],
                "raw_payee": params[4],
                "vendor_id": params[5],
                "vendor_number": params[6],
                "vendor_name": params[7],
                "state": params[8],
                "method": params[9],
                "score": params[10],
                "is_user_override": params[11],
                "effective_match_key": params[15],
            }
        )
    return rows


def _persisted_supplier_rows(cursor: _SupplierCursor) -> list[dict[str, Any]]:
    rows = []
    for params in _inserted_values(cursor, "business_supplier_rollup_rows", 15):
        rows.append(
            {
                "project_id": params[1],
                "group_key": params[2],
                "section": params[3],
                "vendor_id": params[4],
                "vendor_number": params[5],
                "vendor_name": params[6],
                "scope": params[7],
                "is_master": params[8],
                "is_unmatched": params[9],
                "flow_count": params[10],
                "split_amount": float(params[11]),
            }
        )
    return rows


@pytest.mark.parametrize("entity,candidate_change,projects,scoped", [
    ("split_row", False, ["project-1"], True),
    ("split_row", True, ["project-1"], True),
    ("project_master", False, ["project-1"], False),
    ("project_mapping", False, ["project-1"], False),
    ("split_row", False, [], True),
])
def test_proven_record_vendor_freshness_does_not_relax_master_coverage(
    entity, candidate_change, projects, scoped,
) -> None:
    class PendingPeerCursor(_VendorCursor):
        async def execute(self, sql, params=()):
            await super().execute(sql, params)
            if "as current_resolution_count" in sql:
                scoped_query = len(params) == 3
                self._rows = [{
                    "organization_active_identity_count": 5,
                    "extra_resolution_count": 0,
                    "active_identity_count": 1 if scoped_query else 5,
                    "current_resolution_count": 1 if scoped_query else 4,
                    "missing_resolution_count": 0,
                    "duplicate_resolution_count": 0,
                    "stale_batch_count": 0,
                    "stale_revision_count": 0 if scoped_query else 1,
                    "missing_match_key_count": 0,
                }]

    cursor = PendingPeerCursor(stale_record_indexes=(0,))
    job = {"job_id": "vendor-scoped", "job_type": "rebuild_vendor_resolution",
           "operation_id": "operation-1", "project_ids": projects,
           "request_scope": {"mutation_entity_type": entity, "candidate_change": candidate_change,
               "source_records": [{"source_key": "speed", "record_key": cursor.record_keys[0]}]}}
    if scoped:
        result = asyncio.run(rebuild_vendor_resolution(cursor, job))
        assert result == VendorResolutionResult(5, 5, 11)
        assert [row["record_key"] for row in _persisted_vendor_rows(cursor)] == [cursor.record_keys[0]]
        coverage_call = next(params for sql, params in cursor.calls if "as current_resolution_count" in sql)
        assert coverage_call == ("local", ["speed"], [cursor.record_keys[0]])
    else:
        with pytest.raises(RuntimeError, match="stale_revision=1"):
            asyncio.run(rebuild_vendor_resolution(cursor, job))
        assert not any("insert into business_vendor_resolution_outputs" in sql for sql, _params in cursor.calls)


def test_standard_preference_resolves_complete_attested_trade_typo() -> None:
    from decimal import Decimal

    from business_api.flow_leaf_projection import _vendor_resolver_from_rows
    from business_api.vendor_supplier_jobs import _resolve_row, _supplier_rollup_rows
    from costflow.services.supplier_identity import supplier_resolver

    masters = [
        {"vendor_id": "standard-A", "vendor_number": "STD-A", "vendor_name": "Example State Lumber"},
        {"vendor_id": "supplement-B", "vendor_name": "Example State Lumer", "is_supplemental": True,
         "recognition_aliases": ["The Example State Lumer"]},
    ]
    source = {"source_key": "speed_lark", "record_key": "attested-owner",
              "payee": "Example State Lumer", "flow_output_revision": 1}
    resolver = supplier_resolver(masters, prefer_standard=True)
    assert resolver.resolve("The Example State Lumer").vendor_id == "standard-A"
    assert _vendor_resolver_from_rows(masters).resolve(source["payee"]).vendor_id == "standard-A"
    resolved = _resolve_row(source, resolver=resolver, master_by_id={m["vendor_id"]: m for m in masters}, overrides={})
    assert (resolved.state, resolved.vendor_id, resolved.vendor_name) == ("confirmed", "standard-A", "Example State Lumber")
    leaf = {"project_id": "project", "raw_payee": source["payee"],
            "recognized_vendor_id": resolved.vendor_id, "split_amount": "100.00"}
    rows = _supplier_rollup_rows(masters=masters, leaf_rows=[leaf])
    assert [(r.group_key, r.split_amount) for r in rows if r.split_amount] == [
        ("master:standard-A", Decimal("100.00"))]


def test_standard_preference_keeps_suggested_owner_out_of_financial_rollup() -> None:
    from decimal import Decimal

    from business_api.flow_leaf_projection import _vendor_resolver_from_rows
    from business_api.vendor_supplier_jobs import _resolve_row, _supplier_rollup_rows
    from costflow.services.supplier_identity import supplier_resolver

    masters = [
        {"vendor_id": "standard-A", "vendor_number": "STD-A", "vendor_name": "Example State Lumber"},
        {"vendor_id": "supplement-B", "vendor_name": "Example Stat Lumer", "is_supplemental": True,
         "recognition_aliases": ["The Example Stat Lumer"]},
    ]
    source = {"source_key": "speed_lark", "record_key": "suggested-owner",
              "payee": "Example Stat Lumer", "flow_output_revision": 1}
    by_id = {m["vendor_id"]: m for m in masters}
    resolver = supplier_resolver(masters, prefer_standard=True)
    assert resolver.resolve("The Example Stat Lumer").vendor_id == ""
    assert _vendor_resolver_from_rows(masters).resolve(source["payee"]).vendor_id == ""
    resolved = _resolve_row(source, resolver=resolver, master_by_id=by_id, overrides={})
    assert (resolved.state, resolved.method, resolved.vendor_id) == ("suggested", "fuzzy_token", "")
    assert resolved.vendor_name == "Example Stat Lumer"  # An unbound suggestion cannot rename the payee.
    leaf = {"project_id": "project", "raw_payee": source["payee"],
            "recognized_vendor_id": resolved.vendor_id, "split_amount": "100.00"}
    rows = _supplier_rollup_rows(masters=masters, leaf_rows=[leaf])
    assert [(r.group_key, r.split_amount) for r in rows if r.split_amount] == [
        ("unmatched:Example Stat Lumer", Decimal("100.00"))]
    manual = _resolve_row(source, resolver=resolver, master_by_id=by_id, overrides={
        record_id_for_key(source["record_key"]): {"recognized_vendor_id": "supplement-B",
                                                 "recognized_vendor_name": "Manual B"}})
    assert (manual.state, manual.vendor_id, manual.vendor_name) == ("user", "supplement-B", "Manual B")
    manual_rows = _supplier_rollup_rows(masters=masters, leaf_rows=[{**leaf,
        "recognized_vendor_id": manual.vendor_id}])
    assert [(r.group_key, r.split_amount) for r in manual_rows if r.split_amount] == [
        ("master:supplement-B", Decimal("100.00"))]


def test_unlisted_caption_only_unifies_safe_spelling_and_reuses_previous_batches():
    from business_api.vendor_supplier_jobs import _resolve_row, _unlisted_captions

    resolver = VendorResolver(VendorIndex([]))
    names = ["Greenleaf Electric, LLC.", "Greenleaf Electric, LLC.", "GREENLEAF ELECTRIC LLC",
             "Greenleaf Electric Inc.", "Branch 1.5", "Branch 15", ""]
    rows = [_resolve_row({"record_key": str(i), "payee": name},
                         resolver=resolver, master_by_id={}, overrides={}) for i, name in enumerate(names)]
    changed = _unlisted_captions(rows, [])
    assert [r.vendor_name for r in changed] == [names[0], names[0], names[0], *names[3:]]
    assert [r.raw_payee for r in changed] == names
    assert all(not r.vendor_id for r in changed)
    assert _unlisted_captions([rows[2]], [names[0]])[0].vendor_name == names[0]
    assert _unlisted_captions(rows, [names[0], names[2]]) == changed


def test_unlisted_separators_keep_joined_parties_and_account_numbers_distinct():
    from costflow.services.supplier_identity import unlisted_supplier_captions

    pairs = [("O’Neil Jr. / Laurel Tree Co", "O'Neil Jr/Laurel Tree Co"),
             ("Guild A-B.,Inc.", "Guild A-B., Inc"), ("99-Green", "99 Green"),
             ("Cedar's Florist Studio", "Cedars Florist Studio"),
             ("County of Silver Oaks", "Silver Oaks County"),
             ("Silver Water Board (SWB)", "Silver Water Board")]
    distinct = ["O'Neil Jr", "O'Neil Jr / Lane Tree Co", "Account 99-Green", "Account 99 Green",
                "1,200", "1200", "Ann's Roe", "Anns Roe", "Guild A B., Inc", "City of Silver Oaks",
                "Other Water Board (SWB)", "Silver Water Board (SF)"]
    names = [n for pair in pairs for n in pair] + distinct
    captions = unlisted_supplier_captions(names)
    for left, right in pairs:
        assert captions[left] == captions[right]
    assert [captions[n] for n in distinct] == distinct


def test_vendor_resolution_preserves_user_override_and_recomputes_all_automatic_rows() -> None:
    cursor = _VendorCursor()
    job = {
        "job_id": "vendor-job-1",
        "job_type": "rebuild_vendor_resolution",
        "operation_id": "operation-1",
        "source_key": "speed",
        "source_batch_id": "",  # A master edit recomputes recognition without auto-supplementing.
    }

    result = asyncio.run(rebuild_vendor_resolution(cursor, job))

    assert result == VendorResolutionResult(
        output_revision=5,
        row_count=5,
        flow_output_revision=11,
    )
    rows = _persisted_vendor_rows(cursor)
    oracle = VendorResolver(
        VendorIndex(
            [
                make_vendor("V-1", "Home Depot", vendor_number="V-001"),
                make_vendor("V-2", "Fresh Supply", vendor_number="V-002"),
            ]
        )
    ).resolve("Fresh Supply")
    assert rows == [
        {
            "record_key": cursor.record_keys[0],
            "record_id": record_id_for_key(cursor.record_keys[0]),
            "raw_payee": "Fresh Supply",
            "vendor_id": "V-1",
            "vendor_number": "V-001",
            "vendor_name": "Manual Home Depot",
            "state": "user",
            "method": "user",
            "score": 1.0,
            "is_user_override": True,
            "effective_match_key": "manual home depot",
        },
        {
            "record_key": cursor.record_keys[1],
            "record_id": record_id_for_key(cursor.record_keys[1]),
            "raw_payee": "Fresh Supply",
            "vendor_id": "V-2",
            "vendor_number": "V-002",
            "vendor_name": "Fresh Supply",
            "state": "confirmed",
            "method": "exact_name",
            "score": 1.0,
            "is_user_override": False,
            "effective_match_key": "fresh supply",
        },
        {
            "record_key": cursor.record_keys[2],
            "record_id": record_id_for_key(cursor.record_keys[2]),
            "raw_payee": "Fresh Supply",
            "vendor_id": "V-2",
            "vendor_number": "V-002",
            "vendor_name": "Fresh Supply",
            "state": "confirmed",
            "method": "exact_name",
            "score": 1.0,
            "is_user_override": False,
            "effective_match_key": "fresh supply",
        },
        {
            "record_key": cursor.record_keys[3],
            "record_id": record_id_for_key(cursor.record_keys[3]),
            "raw_payee": "Mystery Payee",
            "vendor_id": "",
            "vendor_number": "",
            "vendor_name": "Mystery Payee",
            "state": "unmatched",
            "method": "",
            "score": 0.0,
            "is_user_override": False,
            "effective_match_key": "mystery payee",
        },
        {
            "record_key": cursor.record_keys[4],
            "record_id": record_id_for_key(cursor.record_keys[4]),
            "raw_payee": "Fresh Supply",
            "vendor_id": "",
            "vendor_number": "",
            "vendor_name": "Manual Unlisted Supplier",
            "state": "user",
            "method": "user",
            "score": 1.0,
            "is_user_override": True,
            "effective_match_key": "manual unlisted supplier",
        },
    ]
    assert (
        rows[1]["vendor_id"],
        rows[1]["vendor_name"],
        rows[1]["state"],
        rows[1]["method"],
        rows[1]["score"],
    ) == (
        oracle.vendor_id,
        oracle.vendor_name,
        oracle.state,
        oracle.method,
        oracle.score,
    )
    assert not any(sql.startswith("update business_vendor_resolution_rows") for sql, _ in cursor.calls)
    assert any("with active_identities as" in sql for sql, _params in cursor.calls)

    stale_cursor = _VendorCursor(stale_record_indexes=(0, 4))
    stale_cursor.flow_output_revisions[0] = 10
    stale_result = asyncio.run(
        rebuild_vendor_resolution(
            stale_cursor,
            {
                **job,
                "job_id": "vendor-job-2",
                "request_scope": {"source_records": []},
            },
        )
    )

    assert stale_result == VendorResolutionResult(
        output_revision=5,
        row_count=5,
        flow_output_revision=11,
    )
    assert [row["record_key"] for row in _persisted_vendor_rows(stale_cursor)] == [
        stale_cursor.record_keys[0],
        stale_cursor.record_keys[4],
    ]
    assert [
        params[13]
        for params in _inserted_values(stale_cursor, "business_vendor_resolution_rows", 17)
    ] == [10, 11]
    assert any(
        sql.startswith("delete from business_vendor_resolution_rows resolution")
        and "not exists" in sql
        for sql, _params in stale_cursor.calls
    )
    assert any(
        "resolution.flow_output_revision is distinct from active.flow_output_revision" in sql
        for sql, _params in stale_cursor.calls
    )


def test_vendor_match_key_uses_effective_python_casefold_semantics() -> None:
    from business_api.vendor_supplier_jobs import _effective_vendor_match_key

    assert _effective_vendor_match_key(" ß ", "ignored") == "ss"
    assert _effective_vendor_match_key("", " Raw Payee ") == "raw payee"
    assert _effective_vendor_match_key("", "$100", VENDOR_RECOGNITION_SCHEMA_VERSION) == ""


def test_legacy_vendor_match_key_upgrade_uses_exact_casefold_per_identity() -> None:
    from business_api.vendor_match_key_upgrade import _match_key_updates

    updates = _match_key_updates(
        [
            {
                "org_id": "local",
                "source_key": "ramp",
                "record_key": "legacy-1",
                "recognized_vendor_name": " ß ",
                "raw_payee": "ignored",
            },
            {
                "org_id": "local",
                "source_key": "legacy",
                "record_key": "legacy-2",
                "recognized_vendor_name": "",
                "raw_payee": "  İSTANBUL PAYEE ",
            },
        ]
    )

    assert updates == [
        ("ss", "local", "ramp", "legacy-1"),
        ("i̇stanbul payee", "local", "legacy", "legacy-2"),
    ]


def test_supplier_rollup_includes_zero_master_and_leaf_unmatched_totals() -> None:
    cursor = _SupplierCursor()
    job = {
        "job_id": "supplier-job-1",
        "job_type": "recalculate_supplier_rollups",
        "operation_id": "operation-1",
        "project_ids": [],
        "request_scope": {"source_records": [{"source_key": "speed_lark", "record_key": "row-1"}]},
    }

    result = asyncio.run(recalculate_supplier_rollups(cursor, job))

    assert result == SupplierRollupResult(
        output_revision=3,
        row_count=4,
        vendor_resolution_revision=5,
        leaf_output_revision=11,
    )
    rows = _persisted_supplier_rows(cursor)
    assert rows == [
        {
            "project_id": "",
            "group_key": "master:V-1",
            "section": "confirmed",
            "vendor_id": "V-1",
            "vendor_number": "V-001",
            "vendor_name": "Home Depot",
            "scope": "Materials",
            "is_master": True,
            "is_unmatched": False,
            "flow_count": 0,
            "split_amount": 0.0,
        },
        {
            "project_id": "",
            "group_key": "master:V-2",
            "section": "confirmed",
            "vendor_id": "V-2",
            "vendor_number": "V-002",
            "vendor_name": "Zero Flow Vendor",
            "scope": "Other",
            "is_master": True,
            "is_unmatched": False,
            "flow_count": 0,
            "split_amount": 0.0,
        },
        {
            "project_id": "project-1",
            "group_key": "master:V-1",
            "section": "confirmed",
            "vendor_id": "V-1",
            "vendor_number": "V-001",
            "vendor_name": "Home Depot",
            "scope": "Materials",
            "is_master": True,
            "is_unmatched": False,
            "flow_count": 2,
            "split_amount": 15.0,
        },
        {
            "project_id": "project-1",
            "group_key": "unmatched:Mystery Payee",
            "section": "unconfirmed",
            "vendor_id": "",
            "vendor_number": "",
            "vendor_name": "Mystery Payee",
            "scope": "",
            "is_master": False,
            "is_unmatched": True,
            "flow_count": 1,
            "split_amount": 7.0,
        },
    ]
    leaf_query = next(
        sql
        for sql, _params in cursor.calls
        if "from canonical_flow_cost_facts fact" in sql
    )
    assert "from cloud_project_master" in leaf_query
    assert "original_name_group" in leaf_query
    assert "project.project_id=fact.project_id" in leaf_query
    assert "coalesce(project.is_deleted,0)=0" in leaf_query
    assert "canonical_flow_cost_facts.v1" in leaf_query
    assert "leaf.recognized_project_state in" in leaf_query
    assert "'confirmed','suggested','manual_override','user'" in leaf_query
    assert "join lateral" not in leaf_query
    assert "fact.project_id=any" in leaf_query
    assert "join source_transactions source" in leaf_query
    assert "include_state.column='include_in_dynamic'" in leaf_query
    assert "fact.include_in_dynamic='yes'" in leaf_query
    # A manual include=yes must remain effective even for rejected/recalled flows.
    assert "not in ('rejected','recalled')" not in leaf_query
    assert any(
        "select project_ids,request_scope from business_compute_jobs" in sql
        for sql, _params in cursor.calls
    )
    assert not any(
        "update business_supplier_rollup_rows" in sql and "vendor_resolution_revision" in sql
        for sql, _params in cursor.calls
    )

    no_project_cursor = _SupplierCursor(persisted_project_ids=())
    no_project_result = asyncio.run(recalculate_supplier_rollups(no_project_cursor, job))
    assert no_project_result == SupplierRollupResult(
        output_revision=3,
        row_count=4,
        vendor_resolution_revision=5,
        leaf_output_revision=11,
    )
    no_project_sql = "\n".join(sql for sql, _params in no_project_cursor.calls)
    assert "from cloud_vendor_master" not in no_project_sql
    assert "where output_revision=%s" in no_project_sql
    assert "update business_supplier_rollup_rows" not in no_project_sql


def test_vendor_and_supplier_jobs_replay_their_typed_manifests_without_writes() -> None:
    vendor_cursor = _ReplayCursor({"output_revision": 8, "row_count": 3, "flow_output_revision": 7})
    supplier_cursor = _ReplayCursor(
        {
            "output_revision": 9,
            "row_count": 4,
            "vendor_resolution_revision": 8,
            "leaf_output_revision": 7,
        }
    )

    vendor = asyncio.run(rebuild_vendor_resolution(vendor_cursor, {"job_id": "vendor-replay"}))
    supplier = asyncio.run(
        recalculate_supplier_rollups(supplier_cursor, {"job_id": "supplier-replay"})
    )

    assert vendor == VendorResolutionResult(8, 3, 7)
    assert supplier == SupplierRollupResult(9, 4, 8, 7)
    assert len(vendor_cursor.calls) == 1
    assert len(supplier_cursor.calls) == 1


def test_source_vendor_and_project_impacts_queue_resolution_before_supplier_rollup() -> None:
    graph = ImpactGraph()
    source = graph.resolve("import", "source_rows")
    vendor_upsert = graph.resolve("upsert", "vendor_master")
    vendor_delete = graph.resolve("delete", "vendor_master")
    project_impacts = [
        graph.resolve(operation, entity_type)
        for operation, entity_type in (
            ("bind", "project_mapping"),
            ("unbind", "project_mapping"),
            ("restore_automatic", "project_mapping"),
            ("upsert", "project_master"),
            ("delete", "project_master"),
            ("import", "project_master"),
            ("restore", "project_master"),
        )
    ]

    assert source.compute_jobs == [
        "fingerprint_source_rows",
        "rebuild_split_rows",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    ]
    assert "vendor_resolution" in source.read_models
    assert "supplier_analysis" in source.read_models
    for impact in (vendor_upsert, vendor_delete, graph.resolve("import", "vendor_master"),
                   graph.resolve("restore", "vendor_master")):
        assert impact.compute_jobs == [
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_contract_rollups",
            "recalculate_project_rollups",
        ]
    for impact in project_impacts:
        assert impact.compute_jobs == [
            "rebuild_project_resolution",
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
        ]


def test_upstream_dependency_gates_never_write_fake_outputs() -> None:
    vendor_cursor = _ReplayCursor(None)
    supplier_cursor = _ReplayCursor(None)

    with pytest.raises(RuntimeError, match="persisted flow projection"):
        asyncio.run(
            rebuild_vendor_resolution(
                vendor_cursor,
                {
                    "job_id": "vendor-blocked",
                    "job_type": "rebuild_vendor_resolution",
                    "operation_id": "missing-operation",
                    "source_key": "speed",
                    "request_scope": {
                        "source_records": [{"source_key": "speed", "record_key": "row-1"}]
                    },
                },
            )
        )
    with pytest.raises(RuntimeError, match="persisted vendor resolution"):
        asyncio.run(
            recalculate_supplier_rollups(
                supplier_cursor,
                {
                    "job_id": "supplier-blocked",
                    "job_type": "recalculate_supplier_rollups",
                    "operation_id": "missing-operation",
                },
            )
        )

    assert not any(
        "insert into business_vendor_resolution_rows" in sql
        or "insert into business_vendor_resolution_outputs" in sql
        for sql, _params in vendor_cursor.calls
    )
    assert any(
        "job_type in ('rebuild_split_rows','rebuild_project_resolution')" in sql
        for sql, _params in vendor_cursor.calls
    )
    assert not any(
        "insert into business_supplier_rollup_rows" in sql
        or "insert into business_supplier_rollup_outputs" in sql
        for sql, _params in supplier_cursor.calls
    )


@pytest.mark.parametrize(
    ("job_type", "result", "manifest", "message"),
    [
        (
            "rebuild_vendor_resolution",
            VendorResolutionResult(5, 3, 4),
            {"output_revision": 5, "row_count": 2, "flow_output_revision": 4},
            "partial vendor resolution manifest",
        ),
        (
            "recalculate_supplier_rollups",
            SupplierRollupResult(6, 4, 5, 4),
            {
                "output_revision": 6,
                "row_count": 4,
                "vendor_resolution_revision": 5,
                "leaf_output_revision": 3,
            },
            "partial supplier rollup manifest",
        ),
    ],
)
def test_typed_completion_rejects_partial_output_manifest(
    job_type: str,
    result: VendorResolutionResult | SupplierRollupResult,
    manifest: dict[str, Any],
    message: str,
) -> None:
    cursor = _ReplayCursor(manifest)
    with pytest.raises(RuntimeError, match=message):
        asyncio.run(
            complete_compute_job(
                cursor,
                {
                    "job_id": f"job-{job_type}",
                    "job_type": job_type,
                    "lease_token": "lease-1",
                },
                result,
            )
        )
    assert not any("status='succeeded'" in sql for sql, _params in cursor.calls)


def test_migration_028_defines_private_typed_vendor_and_supplier_outputs() -> None:
    sql = (
        Path("business_api/sql/028_vendor_supplier_projection.sql")
        .read_text(encoding="utf-8")
        .lower()
    )

    for table in (
        "business_vendor_resolution_rows",
        "business_vendor_resolution_outputs",
        "business_supplier_rollup_rows",
        "business_supplier_rollup_outputs",
    ):
        assert f"create table if not exists public.{table}" in sql
        assert table in sql
    assert "recognized_vendor_state text not null" in sql
    assert "flow_count integer not null" in sql
    assert "split_amount numeric not null" in sql
    assert "job_id text not null unique" in sql
    assert "values('vendor_resolution', 0)" in sql
    assert "values('supplier_rollup', 0)" in sql
    assert "revoke all privileges" in sql
    assert "costflow_business" in sql
    assert "contract" not in sql
    assert "payment" not in sql


def test_supplier_rollup_keeps_original_name_amount_and_vendor_boundaries():
    from decimal import Decimal

    from business_api.project_grouping import project_directory_sql
    from business_api.vendor_supplier_jobs import _resolved_leaf_rows, _supplier_rollup_rows

    class Cursor:
        policy = VENDOR_RECOGNITION_SCHEMA_VERSION

        async def execute(self, sql, params):
            assert "join " + project_directory_sql() + " project" in sql
            assert "fact.include_in_dynamic='yes'" in sql
            assert params == ("local", ["raw:345 Morse"], ["raw:345 Morse"])

        async def fetchall(self):
            return [{"project_id": "raw:345 Morse", "row_id": "L3-9", "record_id": 481578611471259461,
                     "recognized_vendor_id": "vendor-A", "raw_payee": "Supplier A",
                     "recognition_schema_version": self.policy,
                     "split_amount": Decimal("1755.29"), "leaf_output_revision": 1}]

    stale = Cursor()
    stale.policy = "vendor_names.v8"
    with pytest.raises(RuntimeError, match="current supplier recognition"):
        asyncio.run(_resolved_leaf_rows(stale, project_ids=("raw:345 Morse",)))
    leaves = asyncio.run(_resolved_leaf_rows(Cursor(), project_ids=("raw:345 Morse",)))
    masters = [{"vendor_id": "vendor-A", "vendor_name": "Supplier A"},
               {"vendor_id": "vendor-B", "vendor_name": "Supplier B"}]
    rows = _supplier_rollup_rows(masters=masters, leaf_rows=[*leaves,
        {**leaves[0], "project_id": "standard-345", "split_amount": Decimal("9.00")},
        {**leaves[0], "recognized_vendor_id": "vendor-B", "split_amount": Decimal("3.00")}])
    amounts = {(row.project_id, row.vendor_id): row.split_amount for row in rows if row.project_id}
    assert amounts == {("raw:345 Morse", "vendor-A"): Decimal("1755.29"),
                       ("raw:345 Morse", "vendor-B"): Decimal("3.00"),
                       ("standard-345", "vendor-A"): Decimal("9.00")}
