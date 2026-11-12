"""Captured-input business path, only inside the owned runner's fresh database.

Not a live Lark capture. The sole external-read replacement returns the fixed
capture after verifying its original source/schema digests. Mapping, app auth,
session, OCC, transaction, journal and persistence remain real candidate code.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace

import httpx
from psycopg import sql
from psycopg.types.json import Jsonb

from business_api import source_contract_import as source
from business_api.app import create_app
from business_api.config import Settings
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.sessions import PostgresSessionChecker
from business_api.source_contract_rebuild import ledger_snapshot_hash, read_rebuild_snapshot
from costflow.services.contract_source_records import assess_source_contract_packet
from tests.test_business_api_postgres_roundtrip import postgres_dsn
from tests.test_source_contract_recovery_entry import Auth

TABLES = {
    "cloud_project_master",
    "cloud_vendor_master",
    "cloud_cost_code_dict",
    "cloud_contract_ledger",
    "cloud_contract_row_overrides",
    "split_rows",
    "source_transactions",
    "cell_state",
    "cloud_project_mapping",
    "cloud_vendor_mapping",
    "business_retained_flow_recognition",
    "cloud_project_profile",
    "cloud_project_budget_versions",
    "cloud_budget_rows",
    "cloud_project_cost_overrides",
    "cloud_cost_code_overrides",
    "cloud_off_process_cost",
    "cloud_custom_cell_values",
    "cloud_off_process_payments",
}


async def insert_inputs(cur, table, rows):
    """Only reviewed fixture inputs, original column values; never value coercion."""
    assert table in TABLES
    await cur.execute(
        "select column_name,data_type from information_schema.columns "
        "where table_schema=current_schema() and table_name=%s",
        (table,),
    )
    types = {r["column_name"]: r["data_type"] for r in await cur.fetchall()}
    for original in rows:
        row = {"org_id": "local", **original}
        # Evidence envelopes use original columns only. Unknown fields fail,
        # rather than silently losing an input that affects recognition.
        assert set(row) <= set(types), (table, sorted(set(row) - set(types)))
        columns = list(row)
        values = []
        for column in columns:
            value = row[column]
            if isinstance(value, (dict, list)):
                value = (
                    Jsonb(value)
                    if types[column] == "jsonb"
                    else json.dumps(value, ensure_ascii=False)
                )
            values.append(value)
        await cur.execute(
            sql.SQL("insert into {} ({}) values ({})").format(
                sql.Identifier(table),
                sql.SQL(",").join(map(sql.Identifier, columns)),
                sql.SQL(",").join(sql.Placeholder() for _ in columns),
            ),
            values,
        )


async def verify_input_types(cur):
    expected = {
        ("cloud_project_budget_versions", "budget_amount"): "double precision",
        ("cloud_project_mapping", "confidence"): "double precision",
        ("cloud_project_mapping", "split_amount_total"): "double precision",
        ("cloud_vendor_mapping", "confidence"): "double precision",
        ("split_rows", "revision"): "integer",
    }
    for table in (
        "cloud_project_budget_versions",
        "cloud_project_cost_overrides",
        "cloud_cost_code_overrides",
        "cloud_contract_row_overrides",
        "cloud_project_profile",
        "split_rows",
    ):
        expected[table, "content_hash"] = "text"
    for field in (
        "floor_count",
        "main_living_area",
        "main_floor_1_area",
        "main_floor_2_area",
        "main_floor_3_area",
        "main_garage_area",
        "main_porch_area",
        "main_balcony_deck_area",
        "main_exterior_wall_area",
        "main_roof_area",
        "adu_living_area",
        "adu_garage_area",
        "adu_porch_area",
        "adu_balcony_deck_area",
        "adu_exterior_wall_area",
        "adu_roof_area",
        "plot_area",
    ):
        expected["cloud_project_profile", field] = "double precision"
    for field in ("created_at", "updated_at", "deleted_at", "raw_json"):
        expected["cloud_project_profile", field] = "text"
    for field in ("updated_at", "deleted_at"):
        expected["split_rows", field] = "text"
    await cur.execute(
        "select table_name,column_name,data_type from information_schema.columns "
        "where table_schema=current_schema()"
    )
    actual = {(r["table_name"], r["column_name"]): r["data_type"] for r in await cur.fetchall()}
    assert {key: actual.get(key) for key in expected} == expected, (
        "captured input type contract mismatch"
    )
    return len(expected)


async def import_and_manual(dsn, inputs, capture_binding):
    capture_bytes = Path(inputs["capture"]).read_bytes()
    masters = json.loads(Path(inputs["masters"]).read_bytes())
    manual = json.loads(Path(inputs["manual"]).read_bytes())["tables"]
    subset = json.loads(Path(inputs["subset"]).read_bytes())
    assert len(subset["records"]) == 185 and len(subset["missing_vendor_requests"]) == 14
    multi_case = json.loads(Path(inputs["multi_contract_case"]).read_bytes())
    assert multi_case["current_original_ready"] and len(multi_case["selected_packets"]) == 3
    assert multi_case["source"]["record_key"] not in {r["record_key"] for r in subset["records"]}
    subset["records"].append(multi_case["source"])
    existing_rows = {r["row_id"] for r in subset["tables"]["split_rows"]}
    assert not existing_rows.intersection(r["row_id"] for r in multi_case["split_rows"])
    subset["tables"]["split_rows"].extend(multi_case["split_rows"])
    assert capture_binding["count"] == 5498 and len(masters["projects"]) == 492
    assert (
        len(manual["cloud_contract_row_overrides"]) == 13
        and len(manual["referenced_contracts"]) == 5
    )
    repo = PostgresBusinessRepository(dsn)
    sessions = PostgresSessionChecker(dsn, connection_pool=repo._pool)
    original_reader = source.verify_current_capture
    reader_calls = []

    async def fixed_capture(parsed):
        assert parsed.source_metadata["source_hash"] == capture_binding["source_hash"]
        assert parsed.source_metadata["schema_digest"] == capture_binding["schema_digest"]
        assert (
            source.digest(parsed.rows) == capture_binding["source_hash"]
            and len(parsed.rows) == 5498
        )
        reader_calls.append(True)
        return parsed.rows  # Same fixed capture digest, explicitly not a live re-read.

    try:
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                type_checks = await verify_input_types(cur)
                # Retire only the helper's two synthetic demo master rows.
                await cur.execute(
                    "update cloud_project_master set is_deleted=1 where project_id='project-1'"
                )
                await cur.execute(
                    "update cloud_vendor_master set is_deleted=1 where vendor_id='vendor-1'"
                )
                for table, key in [
                    ("cloud_project_master", "projects"),
                    ("cloud_vendor_master", "vendors"),
                    ("cloud_cost_code_dict", "cost_codes"),
                ]:
                    await insert_inputs(cur, table, masters[key])
                assert (
                    subset["tables"]["cloud_contract_row_overrides"]
                    == manual["cloud_contract_row_overrides"]
                )
                assert subset["tables"]["cloud_contract_ledger"] == manual["referenced_contracts"]
                for table, rows in subset["tables"].items():
                    await insert_inputs(cur, table, rows)
                await insert_inputs(cur, "source_transactions", subset["records"])
                before = await read_rebuild_snapshot(cur, org_id="local")
        source.verify_current_capture = fixed_capture
        user = UserContext(user_id="user-1", org_id="local", role="admin")
        app = create_app(
            Settings(supabase_anon_key="test"),
            repository=repo,
            auth_backend=Auth(user),
            session_checker=sessions,
        )
        revision = await repo.source_revision(
            source_kind="file_import", source_key="contract_ledger"
        )
        # Avoid a second full Python object graph alongside the real API parser.
        # The capture bytes were verified by the frozen bundle before this call.
        from datetime import datetime

        from business_api.contract_reset_plan import build_reset_plan

        reset_plan = build_reset_plan(
            before,
            run_id="captured-contract-reset-once",
            cutoff=datetime.now(UTC).isoformat(),
        )
        body = (
            b'{"schema":'
            + json.dumps(source.PROTOCOL).encode()
            + b',"capture":'
            + capture_bytes
            + b',"mode":"replace_all_recoverable","expected_ledger_hash":'
            + json.dumps(ledger_snapshot_hash(before)).encode()
            + b',"historical_contract_reset":'
            + json.dumps(reset_plan).encode()
            + b"}"
        )
        del capture_bytes
        headers = {
            "Authorization": "Bearer valid",
            "X-CostFlow-Actor-Session-Id": "session-1",
            "X-CostFlow-Client-Version": "2.4.26",
            "X-CostFlow-Org-Id": "local",
            "X-CostFlow-Base-Revision": str(revision),
            "X-CostFlow-Import-Type": "contract_ledger",
            "X-CostFlow-Filename": "captured-contracts.json",
            "Idempotency-Key": "captured-business-once",
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as client:
            response = await client.post("/imports/files", headers=headers, content=body)
            assert response.status_code == 200, ("preview_http", response.status_code)
            preview = response.json()
            assert preview["status"] == "awaiting_confirmation"
            response = await client.post(
                "/imports/files/" + preview["run_id"] + "/confirm",
                headers=headers,
                json={"preview_token": preview["preview_token"], "base_revision": revision},
            )
            assert response.status_code == 200, ("confirm_http", response.status_code)
        confirmed = response.json()
        confirmed = confirmed.get("result", confirmed)
        imported_jobs = confirmed["queued_jobs"]
        assert imported_jobs and all("job_id" in j for j in imported_jobs)
        assert reader_calls, "fixed registered capture boundary was not exercised"
        del body, preview, response
        async with repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select id,raw_json from cloud_contract_ledger where coalesce(is_deleted,0)=0"
                )
                active = await cur.fetchall()
                assert len(active) == 5498
                packets = []
                for row in active:
                    raw = (
                        json.loads(row["raw_json"])
                        if isinstance(row["raw_json"], str)
                        else row["raw_json"]
                    )
                    packets.append(raw["_source_contract"])
                packets.sort(key=lambda packet: packet["source_identity"][-1])
                assert source.digest(packets) == capture_binding["packets_hash"], (
                    "published packets differ from frozen mapper receipt"
                )
                dictionary = frozenset(r["code"] for r in masters["cost_codes"])
                eligible = [
                    p
                    for p in packets
                    if assess_source_contract_packet(
                        p, contract_id=p["source_contract"]["contract_id"], dictionary=dictionary
                    ).eligible
                ]
                assert len(eligible) == 278
                assert sum(p["source_contract"]["total_minor"] for p in eligible) == 1408975323
                await cur.execute(
                    "select row_id,contract_ids_json,raw_json,is_deleted from cloud_contract_row_overrides"
                )
                after = {row["row_id"]: row for row in await cur.fetchall()}
                states = []
                for old in manual["cloud_contract_row_overrides"]:
                    new = after[old["row_id"]]
                    assert json.loads(new["contract_ids_json"]) == json.loads(
                        old["contract_ids_json"]
                    )
                    raw = (
                        json.loads(new["raw_json"])
                        if isinstance(new["raw_json"], str)
                        else new["raw_json"]
                    )
                    assert new["is_deleted"] == 1
                    states.append("cancelled_once")
                assert states == ["cancelled_once"] * 13
                await cur.execute(
                    "select count(*) as n from cloud_contract_ledger where id=any(%s) and is_deleted=1",
                    ([r["id"] for r in manual["referenced_contracts"]],),
                )
                assert (await cur.fetchone())["n"] == 5
                await cur.execute(
                    "select count(*) as n from business_source_contract_rebuilds where before_snapshot is not null"
                )
                assert (await cur.fetchone())["n"] == 1
        del active, packets, eligible
        gc.collect()
        projection = await selected_projection_and_summary(
            repo, dsn, subset, user, inputs, imported_jobs
        )
        return {
            "captured_import": True,
            "manual_protection": True,
            "eligible_count": 278,
            "eligible_minor": 1408975323,
            "source_count": 5498,
            "legacy_retained_inactive": 5,
            "historical_choices_reset": 12,
            "historical_clear_reset": 1,
            "live_capture": False,
            "selected_business": projection,
            "input_catalog_type_checks": type_checks,
        }
    finally:
        source.verify_current_capture = original_reader
        await repo._pool.close()


async def selected_projection_and_summary(repo, dsn, subset, user, inputs, imported_jobs):
    """Actual queue/worker, only the fresh fixture's selected historical sources.

    The full 492-project master dictionary is not a claim that 492 financial
    publications or all current production source inputs have been recreated.
    """
    from business_api.compute_projection_jobs import run_compute_projection_jobs
    from business_api.models import ComputeJobStartRequest
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.project_fact_views import build_project_view_native
    from costflow.services.project_facts import project_facts_content_hash

    operation = "captured-selected-business"
    phases = [
        (kind, key, [])
        for kind in ("fingerprint_source_rows",)
        for key in sorted({row["source_key"] for row in subset["records"]})
    ]
    phases.extend(
        (kind, "", ["S0047", "S0134"])
        for kind in (
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_contract_rollups",
            "recalculate_project_rollups",
        )
    )
    completed = []
    for index, (kind, key, projects) in enumerate(phases):
        if kind == "rebuild_vendor_resolution":
            record_jobs = [
                j
                for j in imported_jobs
                if j["job_type"] in ("rebuild_split_rows", "rebuild_vendor_resolution")
            ]
            assert any(j["job_type"] == "rebuild_split_rows" for j in record_jobs)
            for original in record_jobs:
                async with repo._pool.connection() as conn:
                    actual = await run_compute_projection_jobs(
                        conn, target_job_ids=(original["job_id"],), max_jobs=1
                    )
                assert actual.completed == 1, (
                    "imported_record_job",
                    original["job_type"],
                    actual.model_dump(),
                )
                completed.append(
                    {
                        "kind": original["job_type"],
                        "job_id": original["job_id"],
                        "from_actual_import_queue": True,
                    }
                )
        queued = await repo.queue_compute_job(
            ComputeJobStartRequest(
                job_type=kind,
                source_key=key,
                project_ids=projects,
                idempotency_key=operation + ":" + str(index),
            ),
            user=user,
            operation_id=operation,
            diagnostics_id=operation,
        )
        async with repo._pool.connection() as conn:
            result = await run_compute_projection_jobs(
                conn, target_job_ids=(queued.job_id,), max_jobs=1
            )
        assert result.completed == 1, (kind, result.model_dump())
        completed.append({"kind": kind, "job_id": queued.job_id})
    async with repo._pool.connection() as conn:
        async with conn.cursor() as cur:
            diagnostics = await source_evidence_checks(cur, subset, inputs)
            await cur.execute(
                "select count(*) as n,count(distinct (source_key,record_key,row_id)) as distinct_n "
                "from business_flow_projection_leaf_rows"
            )
            counts = await cur.fetchone()
            assert counts["n"] == counts["distinct_n"] and counts["n"] > 0
            await cur.execute(
                "select recognized_project_id,sum(split_amount) as amount,count(*) as n "
                "from business_flow_projection_leaf_rows where is_leaf "
                "group by recognized_project_id order by recognized_project_id"
            )
            buckets = [dict(r) for r in await cur.fetchall()]
            await cur.execute(
                "select sum(split_amount) as amount from business_flow_projection_leaf_rows where is_leaf"
            )
            total = (await cur.fetchone())["amount"]
            from tests.contract_business_oracle import assert_source_conservation

            await cur.execute(
                "select source_key,record_key,row_id,split_amount from business_flow_projection_leaf_rows where is_leaf"
            )
            source_conservation = assert_source_conservation(
                subset["records"],
                subset["tables"]["split_rows"],
                [dict(r) for r in await cur.fetchall()],
            )
            # Readback explicitly preserves the unassigned bucket. It is never
            # quietly added to 975 or discarded from the selected-scope sum.
            await cur.execute("select row_id,contract_ids_json from cloud_contract_row_overrides")
            choices = {r["row_id"]: r["contract_ids_json"] for r in await cur.fetchall()}
            for original in subset["tables"]["cloud_contract_row_overrides"]:
                assert json.loads(choices[original["row_id"]]) == json.loads(
                    original["contract_ids_json"]
                )
            await cur.execute(
                "select row_id,split_amount,recognized_cost_code,recognized_cost_code_state,"
                "recognized_project_id,recognized_project_state,is_user_modified from split_rows"
            )
            retained = {r["row_id"]: r for r in await cur.fetchall()}
            for original in subset["tables"]["split_rows"]:
                assert all(
                    retained[original["row_id"]][key] == original[key]
                    for key in retained[original["row_id"]]
                    if key != "row_id"
                )

    async with repo._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "select row_id,split_amount,recognized_cost_code from business_flow_projection_leaf_rows "
                "where is_leaf and recognized_project_id='S0047'"
            )
            published_expected = {row["row_id"]: dict(row) for row in await cur.fetchall()}

    def read_native():
        provider = PostgresReadModelProvider(dsn)
        try:
            facts, digest, revision, _ = provider.project_runtime_snapshot(
                project_id="S0047", view_key="project_facts", metadata_only=False
            )
            assert project_facts_content_hash(facts) == digest
            from costflow.services.project_facts import unpack_project_facts
            from tests.contract_business_oracle import minor

            scope = unpack_project_facts(
                facts, expected_hash=digest, expected_org_id="local", expected_project_id="S0047"
            )
            inputs = list(scope.get("flows") or []) + list(scope.get("inactive_flows") or [])
            published = {row["row_id"]: row for row in inputs}
            assert len(published) == len(inputs) and set(published) == set(published_expected), (
                "native project leaf membership mismatch"
            )
            for row_id, expected in published_expected.items():
                assert minor(published[row_id]["split_amount"]) == minor(
                    expected["split_amount"]
                ), "native project amount mismatch"
            views = {
                key: build_project_view_native(
                    facts,
                    key,
                    expected_hash=digest,
                    expected_org_id="local",
                    expected_project_id="S0047",
                )
                for key in ("cost_code", "cost_summary_detail", "cost_summary")
            }
            from tests.contract_business_oracle import assert_native_financial_views

            view_checks = assert_native_financial_views(scope, views)
            Path("/work/selected-975-facts.json").write_text(
                json.dumps(facts, ensure_ascii=False), encoding="utf-8"
            )
            Path("/work/selected-975-native-views.json").write_text(
                json.dumps(views, ensure_ascii=False), encoding="utf-8"
            )
            return {
                "facts_hash": digest,
                "revision": revision,
                "native_views": list(views),
                "independent_view_checks": view_checks,
                "financial_metrics": views["cost_summary"]["rows"],
            }
        finally:
            provider.close()

    native = await asyncio.to_thread(read_native)
    return {
        "source_count": len(subset["records"]),
        "completed_jobs": completed,
        "evidence_checks": diagnostics,
        "leaf_rows": counts["n"],
        "project_and_unassigned_buckets": [
            {**row, "amount": str(row["amount"])} for row in buckets
        ],
        "selected_leaf_total": str(total),
        "independent_source_conservation": source_conservation,
        "native_readback": native,
        "full_975_financial_equivalence": "pending: selected historical scope only",
        "desktop_workbook_export": "pending: saved native packet is not actual Qt workbook export",
    }


async def source_evidence_checks(cur, subset, inputs):
    from collections import Counter

    from business_api.flow_leaf_projection import (
        _contract_authority_rows,
        _cost_code_rows,
        _project_authority_rows,
        _projection_engine_from_rows,
        _record_from_source,
        _source_rows,
        _stamp_record_vendor,
        _vendor_authority_rows,
    )
    from business_api.lark_source_identity import request_number
    from business_api.source_import_changes import source_business_values
    from costflow.integrations.lark_business_mapping import lark_text_value
    from costflow.integrations.payment_original_source import PaymentOriginalAdapter
    from costflow.integrations.source_ingestion import (
        FLOW_TRANSACTION_COLUMNS,
        LEGACY_TOTAL_TO_FLOW,
        PAYMENT_LEVEL_TO_FLOW_TYPE,
    )
    from costflow.services.contract_source_allocation import money_minor

    engine, vendor = _projection_engine_from_rows(
        project_rows=await _project_authority_rows(cur),
        cost_code_rows=await _cost_code_rows(cur),
        vendor_rows=await _vendor_authority_rows(cur),
        contract_rows=await _contract_authority_rows(cur),
    )
    assert engine.contract_index.source_mode
    from costflow.integrations.source_flow_evidence import source_form_flow_result
    from tests.contract_business_oracle import assert_project_contract_allocations

    await cur.execute(
        "select source_key,record_key,recognized_project_id,recognized_cost_code,split_amount,contract_allocation "
        "from business_flow_projection_leaf_rows where is_leaf"
    )
    actual_by_source = {}
    for leaf in await cur.fetchall():
        actual_by_source.setdefault((leaf["source_key"], leaf["record_key"]), []).append(dict(leaf))
    protected_records = {
        r["record_key"] for r in subset["tables"]["split_rows"] if r.get("is_user_modified")
    }
    frozen = json.loads(Path(inputs["allocation_expectations"]).read_bytes())
    expected_checked = {tuple(r["identity"]): r["expected"] for r in frozen["checked"]}
    expected_unknown = {tuple(r["identity"]): r for r in frozen["unknown"]}
    assert len(expected_checked) == 121 and len(expected_unknown) == 64
    allocation_checks = []
    allocation_unknown = []
    multi_case = json.loads(Path(inputs["multi_contract_case"]).read_bytes())
    for original in subset["records"]:
        if original["record_key"] == multi_case["source"]["record_key"]:
            continue
        identity = (original["source_key"], original["record_key"])
        bound = source_form_flow_result(
            original,
            project_resolver=engine._source_project_resolver or engine._ensure_project_resolver(),
            vendor_resolver=vendor,
            code_index=engine.cost_code_index,
        )
        if original["record_key"] in protected_records:
            allocation_unknown.append(
                {
                    "source_key": identity[0],
                    "record_key": identity[1],
                    "reason": "protected_manual_topology_requires_separate_allocation_readback",
                }
            )
            continue
        if not bound.ready:
            allocation_unknown.append(
                {
                    "source_key": identity[0],
                    "record_key": identity[1],
                    "reason": "original_detail_not_ready",
                    "details": list(bound.reasons),
                }
            )
            continue
        assert identity in expected_checked, "unexpected ready/protected classification"
        actual = []
        for leaf in actual_by_source.get(identity, []):
            packet = leaf["contract_allocation"]
            packet = json.loads(packet) if isinstance(packet, str) else packet
            assert packet, ("ready source missing allocation", identity)
            assert leaf["recognized_project_id"] == packet["project_id"]
            assert leaf["recognized_cost_code"] == packet["code"]
            assert money_minor(leaf["split_amount"]) == packet["amount_minor"]
            actual.append(packet)
        frozen_actual = sorted(
            [
                list((r["source_item_id"], r["project_id"], r["code"], r.get("contract_id", ""))),
                r["amount_minor"],
            ]
            for r in actual
        )
        assert frozen_actual == expected_checked[identity], (
            "allocation differs from frozen original-input oracle"
        )
        check = assert_project_contract_allocations(
            original["amount"], bound.details, engine.contract_index.source_eligibilities, actual
        )
        allocation_checks.append({"source_key": identity[0], "record_key": identity[1], **check})
    assert {(r["source_key"], r["record_key"]) for r in allocation_checks} == set(expected_checked)
    actual_unknown = {
        (r["source_key"], r["record_key"]): {
            "identity": [r["source_key"], r["record_key"]],
            **{k: v for k, v in r.items() if k not in {"source_key", "record_key"}},
        }
        for r in allocation_unknown
    }
    assert actual_unknown == expected_unknown, "unexpected missing-evidence/protection set"
    assert sum(any(v[0][3] for v in rows) for rows in expected_checked.values()) == 16
    assert len(allocation_checks) + len(allocation_unknown) == 185
    real_multi = await supplemental_multicontract_readback(cur, multi_case, engine, vendor)
    sources = await _source_rows(cur, source_key="payment_lark")
    selected = [r for r in sources if str(r["request_no"]) in subset["missing_vendor_requests"]]
    assert len(selected) == 14
    levels = Counter()
    amounts = Counter()
    missing = []
    for row in selected:
        original = row["original_form"]
        level = original["record"]["fields"]["Level"]
        levels[level] += 1
        amounts[level] += money_minor(row["amount"])
        record = _record_from_source(row)
        _stamp_record_vendor(record, vendor)
        engine.auto_split(record)
        result = record.derived["source_flow_result"]
        missing.append(
            {
                "request_no": row["request_no"],
                "level": level,
                "ready": result.ready,
                "reasons": list(result.reasons),
                "project_ids": sorted({d.project_id for d in result.details}),
            }
        )
    assert dict(levels) == {
        "Entity Expense": 10,
        "Project Expense (Soft Cost)": 1,
        "Project Expense": 3,
    }
    assert dict(amounts) == {
        "Entity Expense": 5683522,
        "Project Expense (Soft Cost)": 1256200,
        "Project Expense": 297571,
    }
    # Four project-related records stay evidence-driven. No fallback to 975.
    assert all("S0047" not in r["project_ids"] for r in missing if r["level"] != "Entity Expense")

    old = json.loads(Path(inputs["payment_original"]).read_bytes())
    current = json.loads(Path(inputs["payment_current"]).read_bytes())
    spec = json.loads(Path("costflow/integrations/original_form_whitelist.json").read_bytes())[
        "payment"
    ]
    adapter = PaymentOriginalAdapter(old["selected_fields"], spec)
    decoded = [adapter.decode(r) for r in old["records"]]
    byrequest = {
        request_number(d.request_no): (r, d) for r, d in zip(old["records"], decoded, strict=True)
    }
    assert len(byrequest) == len(old["records"])
    existing = {
        request_number(r["request_no"]) for r in current["payment_sources_after"]["records"]
    }
    pending = []
    for now in current["records"]:
        number = request_number(lark_text_value(now["fields"].get("Request No.", [])))
        if (
            number in existing
            or now["fields"].get("Status") != "Approved"
            or number not in byrequest
        ):
            continue
        original, decoded = byrequest[number]
        assert original["record_id"] == now["record_id"]
        values = decoded.normalized_fields
        level = original["fields"].get("Level", "")
        row = {key: "" for key in FLOW_TRANSACTION_COLUMNS}
        row.update(values)
        row.update(
            source_key="payment_lark",
            record_key="payment_lark:request:" + number,
            source_row=0,
            source_sheet="Payment Request 2026",
            flow_type=PAYMENT_LEVEL_TO_FLOW_TYPE.get(level.casefold(), "Payment Lark"),
            desc_project=values["sw_project_addr"],
            desc_project_addr=values["sw_project_addr"],
            desc_cost_code=values["sw_cost_code"],
            sw_split_amount=values["flow_split_amount"] or values["amount"],
        )
        row["raw_json"] = {header: row[key] for header, key in LEGACY_TOTAL_TO_FLOW.items()}
        row["raw_json"]["__lark_source_level"] = level
        value = source_business_values(row, "payment_lark")
        assert "_original_form" not in value["raw_json"]
        record = _record_from_source(value)
        _stamp_record_vendor(record, vendor)
        engine.auto_split(record)
        result = record.derived["source_flow_result"]
        assert not result.ready and "original_form_evidence_missing" in result.reasons
        pending.append(money_minor(values["amount"]))
    assert len(pending) == 190 and sum(pending) == 136221303
    return {
        "allocation_oracle": {
            "checked_sources": allocation_checks,
            "unknown_sources": allocation_unknown,
            "multi_contract_details": sum(c["multi_contract_details"] for c in allocation_checks),
        },
        "missing_vendor14": missing,
        "missing_vendor_level_counts": dict(levels),
        "missing_vendor_level_minor": dict(amounts),
        "supplemental_real_multicontract": real_multi,
        "Payment190": {
            "count": 190,
            "known_minor": sum(pending),
            "ready": 0,
            "reason": "original_form_evidence_missing",
            "scope": "current status joined to old details only; no source publication or valid allocation",
        },
    }


def run(manifest):
    assert os.environ["COSTFLOW_TEST_RETAIN_SCHEMAS"] == "1"
    # Selected historical source scope is not full production/492 equivalence.
    # Real desktop workbook export remains a separate consumer qualification.
    assert manifest["business_stage"] == "captured-import-and-selected-business"
    generator = postgres_dsn.__wrapped__(SimpleNamespace(param="092"))
    try:
        dsn = next(generator)
        result = asyncio.run(
            import_and_manual(dsn, manifest["inputs"], manifest["capture_binding"])
        )
        return {
            **result,
            "passed": True,
            "scope": "captured import, manual protection and selected source business",
            "business_acceptance_complete": False,
            "remaining": [
                "full 975 equivalence and desktop workbook export",
                "492 input/core reuse qualification",
            ],
        }
    finally:
        generator.close()


async def supplemental_multicontract_readback(cur, case, engine, vendor):
    """One captured real multi-contract flow; manual cents remain independent."""
    from costflow.integrations.source_flow_evidence import source_form_flow_result
    from tests.contract_business_oracle import allocation_reference, minor

    original = dict(case["source"])
    raw = original["raw_json"]
    raw = json.loads(raw) if isinstance(raw, str) else raw
    original["original_form"] = raw["_original_form"]
    bound = source_form_flow_result(
        original,
        project_resolver=engine._source_project_resolver,
        vendor_resolver=vendor,
        code_index=engine.cost_code_index,
    )
    assert bound.ready and len(bound.details) == 9
    auto = allocation_reference(bound.details, engine.contract_index.source_eligibilities)
    assert [[list(k), v] for k, v in sorted(auto.items())] == case[
        "independent_automatic_reference"
    ]
    assert sum(auto.values()) == minor(original["amount"])
    parents = {r["parent_row_id"] for r in case["split_rows"] if r.get("parent_row_id")}
    retained = [
        r for r in case["split_rows"] if r["row_id"] not in parents and not r.get("is_deleted")
    ]
    assert len(retained) == 2
    row_ids = [r["row_id"] for r in retained]
    await cur.execute(
        "select row_id,split_amount,recognized_project_id,recognized_cost_code,warning_flags "
        "from business_flow_projection_leaf_rows where org_id=%s and row_id=any(%s::text[]) and is_leaf",
        ("local", row_ids),
    )
    actual = {r["row_id"]: dict(r) for r in await cur.fetchall()}
    assert set(actual) == set(row_ids), "protected manual topology changed"
    for old in retained:
        row = actual[old["row_id"]]
        assert minor(row["split_amount"]) == minor(old["split_amount"])
        assert row["recognized_project_id"] == old["recognized_project_id"]
        assert row["recognized_cost_code"] == old["recognized_cost_code"]
        flags = row["warning_flags"]
        flags = json.loads(flags) if isinstance(flags, str) else flags
        assert set(flags).intersection(
            {
                "historical_contract_reset_source_mapping_required",
                "manual_source_item_mapping_required",
            }
        )
    await cur.execute(
        "select row_id,contract_ids_json,allocations_json from business_contract_attribution_rows "
        "where org_id=%s and row_id=any(%s::text[])",
        ("local", row_ids),
    )
    assert not await cur.fetchall(), (
        "unmapped manual leaf acquired unsupported automatic attribution"
    )
    protected_total = sum(minor(r["split_amount"]) for r in retained)
    return {
        "source_records": 1,
        "automatic_details": len(bound.details),
        "automatic_allocation_parts": len(auto),
        "automatic_reference_contract_count": len({k[3] for k in auto if k[3]}),
        "protected_leaves": len(retained),
        "final_contract_attribution": "blocked_source_item_mapping",
        "raw_minor": minor(original["amount"]),
        "protected_effective_minor": protected_total,
        "protected_difference_minor": protected_total - minor(original["amount"]),
        "no_manual_amount_rewrite": True,
    }
