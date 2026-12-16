from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

from business_api.ai_analysis_jobs import APPLY_AI_COST_ANALYSIS_JOB_TYPE
from business_api.authority_jobs import ReportSnapshotResult, capture_cost_report_snapshot
from business_api.change_events import canonical_content_hash
from business_api.compute_projection_jobs import run_compute_projection_jobs
from business_api.impact import ImpactGraph
from business_api.models import (
    ComputeJobStartRequest,
    ImpactRule,
    MutationDryRunRequest,
    SourceImportRequest,
    UserContext,
)
from business_api.postgres_mutations import apply_typed_mutation
from business_api.postgres_pool import AsyncPostgresPool
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from business_api.runtime_snapshots import (
    attach_financial_contract,
    normalize_runtime_snapshot,
)
from business_api.sessions import PostgresSessionChecker, SessionCheckError
from costflow import ui_colors
from costflow.schema import record_id_for_key
from costflow.services.project_facts import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _show_fixture_projects_in_cost_summary

postgres_dsn = _postgres_dsn


def test_flow_code_sql_digest_matches_native_display_with_empty_recognition(postgres_dsn):
    from business_api.postgres_read_models import (
        _decode_flow_inventory_values,
        _flow_detail,
        _flow_query_cell_sql,
    )
    from costflow.services.cloud_runtime import _canonical_flow_row_bytes
    from costflow.services.runtime_presentation import (
        flow_display_aliases,
        normalize_runtime_presentation_row,
    )

    # The first case reproduces the two real project-1620 rows: the source
    # dictionary display differs from the original split code and has commas.
    raw = "010-2820 Toilet, Bath, and Laundry Accessories Materials"
    display = "10-28-0020 Bathroom and Laundry Accessories Materials | Bath | and Laundry Accessories Materials"
    cases = [
        ("99-11-010103", "99-11-010103", "99-11-010103", "original", "", "", "Design", "99-11-010103 Design"),
        (raw, raw, "", "unmatched", display, "Bathroom and Laundry Accessories Materials |  | ", "", display),
        ("01-00-0000", "02-00-0000", "", "unmatched", "01-00-0000 General", "General", "", "01-00-0000 General"),
        ("01-00-0000", "02-00-0000", "02-00-0000", "confirmed", "01-00-0000 General", "General", "Site", "02-00-0000 Site"),
        ("01-00-0000", "02-00-0000", "", "manual_override", "01-00-0000 General", "General", "", ""),
    ]
    differences = []
    with connect(postgres_dsn, row_factory=dict_row) as conn:
        for source, split, recognized, state, shown, source_desc, recognized_desc, expected in cases:
            row = {
                "is_leaf": True,
                "include_in_dynamic": "yes",
                "sw_cost_code": source, "cost_code": source, "split_cost_code": split,
                "recognized_cost_code": recognized, "recognized_cost_code_state": state,
                "flow_cost_code_display": shown, "flow_cost_code_description": source_desc,
                "recognized_cost_code_description": recognized_desc,
            }
            detail = _flow_detail(row)
            canonical = _decode_flow_inventory_values(_canonical_flow_row_bytes(detail).decode())
            for exact in (False, True):
                displayed = {**detail, "_exact_p1_display": exact}
                displayed.update(flow_display_aliases(displayed))
                displayed_canonical = _decode_flow_inventory_values(_canonical_flow_row_bytes(displayed).decode())
                if displayed["recognized_cost_code"] != expected or displayed_canonical["recognized_cost_code"] != expected:
                    differences.append({"state": state, "exact": exact, "display": displayed["recognized_cost_code"], "canonical": displayed_canonical["recognized_cost_code"], "expected": expected})
                _presentation, runtime_values = normalize_runtime_presentation_row(
                    "flow", row_key="leaf", raw=displayed, values=displayed,
                )
                runtime_canonical = _decode_flow_inventory_values(_canonical_flow_row_bytes(runtime_values).decode())
                assert runtime_values["recognized_cost_code"] == runtime_canonical["recognized_cost_code"] == expected
            query = "select " + _flow_query_cell_sql("recognized_cost_code") + " as value from " + (
                "(values(%s::text,%s::text,%s::text,%s::text)) "
                "leaf(recognized_cost_code,recognized_cost_code_state,cost_code,recognized_cost_code_desc) "
                "cross join (values(%s::text,''::text)) source(sw_cost_code,desc_cost_code) "
                "cross join (values(%s::text,%s::text)) flow_code_dictionary(display,description) "
                "cross join (values(%s::text)) recognized_code_dictionary(description)"
            )
            stored = recognized_desc if state == "original" else "stale description"
            dictionary = None if state == "original" else recognized_desc
            actual = conn.execute(query, (recognized, state, split, stored, source, shown, source_desc, dictionary)).fetchone()["value"]
            if actual != expected or canonical["recognized_cost_code"] != expected:
                differences.append({"state": state, "sql": actual, "native": canonical["recognized_cost_code"], "expected": expected})
    assert not differences


def test_flow_filter_matches_visible_recognition_and_preserves_source_digest(postgres_dsn):
    from business_api.postgres_read_models import (
        _decode_flow_inventory_values,
        _flow_detail,
        _flow_query_cell_sql,
    )
    from costflow.services.cloud_runtime import _canonical_flow_row_bytes
    from costflow.services.runtime_presentation import flow_display_aliases

    with connect(postgres_dsn, row_factory=dict_row) as conn:
        for recognized, source, leaf, state, is_leaf, expected in (
            ("", "Multiple Projects", "", "", True, ""),
            ("", "Original project", "Split project", "", True, ""),
            ("Recognized project", "Original project", "Split project", "", True, "Recognized project"),
            ("", "", "Split project", "", True, ""),
            ("", "Original project", "Split project", "user", True, ""),
            ("", "Original project", "Split project", "", False, ""),
        ):
            detail = _flow_detail({"is_leaf": is_leaf, "include_in_dynamic": "yes",
                                   "recognized_project_name": recognized, "recognized_project_state": state,
                                   "sw_project_addr": source, "project_name": source, "split_project_name": leaf})
            displayed = {**detail, **flow_display_aliases(detail)}
            query = "select " + _flow_query_cell_sql("recognized_project_name") + " as value from " + (
                "(values(%s::text,%s::text,%s::text,%s::boolean)) "
                "leaf(recognized_project_name,project_name,recognized_project_state,is_leaf) "
                "cross join (values(%s::text,''::text,''::text)) source(sw_project_addr,desc_project_addr,desc_project)"
            )
            actual = conn.execute(query, (recognized, leaf, state, is_leaf, source)).fetchone()["value"]
            assert actual == displayed["recognized_project_name"] == expected
            displayed.update(_source_project_name=source, _source_recognized_project_name=recognized)
            canonical = _decode_flow_inventory_values(_canonical_flow_row_bytes(displayed).decode())
            assert canonical["recognized_project_name"] == (recognized or source)


POSTGRES_DSN = str(os.environ.get("COSTFLOW_TEST_POSTGRES_DSN") or "").strip()
POSTGRES_ADMIN_DSN = str(os.environ.get("COSTFLOW_TEST_POSTGRES_ADMIN_DSN") or "").strip()

try:
    from psycopg import AsyncConnection, connect
    from psycopg.rows import dict_row
except ModuleNotFoundError as exc:
    if POSTGRES_DSN and POSTGRES_ADMIN_DSN:
        raise RuntimeError(
            "real PostgreSQL authority gate requires the psycopg staging dependency"
        ) from exc
    AsyncConnection = connect = dict_row = None


CUTOVER_POLICY_PATH = Path(
    os.environ.get(
        "COSTFLOW_TEST_CUTOVER_POLICY_PATH",
        Path(__file__).resolve().parents[1] / "business_api/full_cloud_cutover_policy_v1.json",
    )
)


def _body(operation: str, entity_type: str, entity_id: str, payload: dict):
    return MutationDryRunRequest(
        operation=operation,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=payload,
        client_mutation_id=f"pg-{operation}-{entity_type}",
    )


def _scoped_admin_dsn(postgres_dsn: str) -> str:
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    return make_conninfo(POSTGRES_ADMIN_DSN, options=conninfo_to_dict(postgres_dsn)["options"])


def test_grouped_pending_override_rebuilds_stale_project_financial_schema(postgres_dsn) -> None:
    from test_business_api_postgres_roundtrip import _run_async

    from business_api.analysis_projections import _financial_facts_by_code
    from business_api.project_rollup_jobs import (
        COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
        rebuild_project_rollup,
    )
    from business_api.read_models import ReadModelUnavailable

    admin_dsn = _scoped_admin_dsn(postgres_dsn)

    async def scenario():
        project_id = f"pg-grouped-pending-{uuid.uuid4().hex}"
        connection = await AsyncConnection.connect(admin_dsn, row_factory=dict_row)
        try:
            async with connection.cursor() as cur:
                await cur.execute(
                    "insert into cloud_project_master(org_id,project_id,project_name) "
                    "values('local',%s,'Grouped pending fixture')",
                    (project_id,),
                )
                await _show_fixture_projects_in_cost_summary(cur)
                await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                                  "values('local','01-00-0000','General',1)")
                await cur.execute(
                    "insert into cloud_cost_code_overrides("
                    "org_id,project_id,cost_code,field_key,override_value,revision) "
                    "values('local',%s,'01-00-0000','unincurred','4,691.63',7)",
                    (project_id,),
                )
                await cur.execute(
                    "insert into business_project_rollup_rows("
                    "org_id,project_id,values,output_revision) values('local',%s,%s::jsonb,0)",
                    (project_id, json.dumps({
                        "financial_authority_profile": "calculation_2_2_0_p1",
                        "financial_by_cost_code_schema_version":
                            "costflow.project_cost_code_financial_fact.v7",
                    })),
                )
                await cur.execute(
                    "select project_id,values,output_revision from business_project_rollup_rows "
                    "where org_id='local' and project_id=%s", (project_id,),
                )
                with pytest.raises(ReadModelUnavailable, match="financial schema is stale"):
                    _financial_facts_by_code(
                        await cur.fetchall(), project_ids=(project_id,), entries={},
                        expected_revision=0,
                    )

                # Seed legacy authority as the administrator; execute the
                # shipping rebuild with exactly the worker's database role.
                await cur.execute("set local role costflow_business")
                result = await rebuild_project_rollup(cur, {
                    "job_id": f"job-{project_id}", "project_ids": [project_id],
                })
                await cur.execute(
                    "select project_id,values,output_revision from business_project_financial_current_read "
                    "where org_id='local' and project_id=%s", (project_id,),
                )
                rows = await cur.fetchall()
                facts = _financial_facts_by_code(
                    rows, project_ids=(project_id,), entries={"01-00-0000": {"level": 1}},
                    expected_revision=result.output_revision,
                )
                assert rows[0]["values"]["financial_by_cost_code_schema_version"] == (
                    COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
                )
                assert facts["01-00-0000"]["pending_amount"] == 4691.63
                assert rows[0]["values"]["summary_pending_cost"] == 4691.63
                await cur.execute(
                    "select override_value,revision from cloud_cost_code_overrides "
                    "where org_id='local' and project_id=%s", (project_id,),
                )
                assert await cur.fetchone() == {"override_value": "4,691.63", "revision": 7}
        finally:
            await connection.rollback()
            await connection.close()

    _run_async(scenario())


def test_financial_contract_reads_one_revision_bound_definition_from_real_postgres(postgres_dsn) -> None:
    project_id = f"pg-financial-{uuid.uuid4().hex}"
    conn = connect(postgres_dsn, row_factory=dict_row)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "select coalesce(max(output_revision),0)+1 as revision "
                "from business_project_rollup_outputs"
            )
            output_revision = int(cur.fetchone()["revision"])
            values = {
                "summary_project_id": project_id,
                "summary_project_name": "Financial fixture",
                "summary_budget_amount": 1000,
                "summary_dynamic_cost": 900,
                "summary_incurred_cost": 600,
                "summary_paid_amount": 600,
                "summary_pending_cost": 400,
                "summary_budget_overrun": 0,
                "summary_budget_surplus": 400,
                "summary_remaining_payment": 300,
            }
            snapshot_identity = [{"project_id": project_id, "values": values}]
            snapshot_hash = canonical_content_hash(snapshot_identity)
            cur.execute(
                """insert into cloud_project_master(org_id,project_id,project_name,is_deleted)
                values('local',%s,'Financial fixture',0)""",
                (project_id,),
            )
            cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                        "values('local',%s,'yes')", (project_id,))
            cur.execute(
                """insert into business_project_rollup_rows(
                    org_id,project_id,values,output_revision,updated_at
                ) values('local',%s,%s::jsonb,%s,now())""",
                (
                    project_id,
                    json.dumps(values, separators=(",", ":")),
                    output_revision,
                ),
            )
            cur.execute(
                """insert into business_project_rollup_snapshot_rows(
                    output_revision,org_id,project_id,values,created_at
                ) values(%s,'local',%s,%s::jsonb,now())""",
                (output_revision, project_id, json.dumps(values, separators=(",", ":"))),
            )
            cur.execute(
                """insert into business_project_rollup_outputs(
                    output_revision,job_id,job_type,project_ids,row_count,created_at,content_hash
                ) values(%s,%s,'recalculate_project_rollups',%s::jsonb,1,now(),%s)""",
                (
                    output_revision,
                    f"pg-financial-{uuid.uuid4().hex}",
                    json.dumps([project_id], separators=(",", ":")),
                    snapshot_hash,
                ),
            )

        def query_runner(sql: str, params: tuple[object, ...]):
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return [dict(row) for row in cur.fetchall()]

        provider = PostgresReadModelProvider(
            postgres_dsn,
            query_runner=query_runner,
        )
        contract = provider.financial_summary(
            project_ids=(project_id,),
            scope_key=project_id,
        )
        user = UserContext(
            user_id=str(uuid.uuid4()),
            role="admin",
            display_name="Financial fixture",
            project_ids=[project_id],
        )
        cost_summary = provider.cost_summary(user=user, project_ids=(project_id,))
        native = attach_financial_contract(
            cost_summary,
            contract,
            scope_key=project_id,
            project_ids=(project_id,),
        )
        client_snapshot = normalize_runtime_snapshot("cost_summary", native)

        assert contract["scope"] == {
            "scope_key": project_id,
            "project_ids": [project_id],
        }
        assert contract["project_revisions"] == {project_id: output_revision}
        assert contract["metrics"] == {
            "budget_amount": 1000.0,
            "dynamic_cost": 900.0,
            "incurred_cost": 600.0,
            "paid_amount": 600.0,
            "pending_cost": 400.0,
            "budget_overrun": 0.0,
            "budget_surplus": 400.0,
            "remaining_unpaid": 300.0,
        }
        assert contract["revision"].startswith("financial:")
        assert len(contract["content_hash"]) == 64
        assert cost_summary["projection_revision"] == f"cost_summary:{output_revision}"
        assert cost_summary["content_hash"] == snapshot_hash
        assert len(cost_summary["rows"]) == 1
        assert cost_summary["rows"][0]["values"] == {**values, "summary_project_number": ""}
        client_values = client_snapshot["rows"][0]["values"]
        assert {key: client_values[key] for key in values} == values
        assert client_snapshot["projection_revision"] == f"cost_summary:{output_revision}"
        assert client_snapshot["presentation"]["metadata"]["financial_contract"] == contract
    finally:
        conn.rollback()
        conn.close()


def test_flow_projection_normalizes_legacy_source_cost_codes_without_mutating_source(postgres_dsn) -> None:
    from tests.test_business_api_postgres_roundtrip import _run_async

    admin_dsn = _scoped_admin_dsn(postgres_dsn)
    token = uuid.uuid4().hex
    project_id = f"pg-flow-code-{token}"
    source_key = f"pg-speed-code-{token}"
    aa = 10 + int(token[:2], 16) % 90
    bb = 10 + int(token[2:4], 16) % 90
    cc = 10 + int(token[4:6], 16) % 90
    canonical_code = f"{aa:02d}-{bb:02d}-00{cc:02d}"
    compact_code = f"0{aa:02d}-{bb:02d}{cc:02d}"
    description = f"Legacy Boundary {token}"
    source_values = (
        f"{compact_code} 预留金",
        f"{canonical_code} 预留金",
        f"{canonical_code} Stale wording",
        f"{compact_code} 预留金 | ABC 原始值",
        "ABC 原始值",
    )
    record_keys = tuple(f"request_no:legacy-{index}-{token}" for index in range(5))
    record_ids = tuple(record_id_for_key(record_key) for record_key in record_keys)
    conn = connect(admin_dsn, row_factory=dict_row)
    try:
        with conn.cursor() as cur:
            cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                        "values('local',%s,%s)", (project_id, f"PG Flow Code {token}"))
            cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                        "values('local',%s,'yes')", (project_id,))
            cur.execute(
                "select coalesce(max(output_revision),0)+1 as revision "
                "from business_flow_projection_outputs"
            )
            output_revision = int(cur.fetchone()["revision"])
            cur.execute(
                """insert into cloud_cost_code_dict(
                  org_id,code,description,desc_zh,scope_en,scope_zh,level,
                  sort_index,revision,is_deleted
                ) values('local',%s,%s,'','','',3,0,1,0)""",
                (canonical_code, description),
            )
            for index, (record_key, record_id, source_value) in enumerate(
                zip(record_keys, record_ids, source_values, strict=True),
                start=1,
            ):
                cur.execute(
                    """insert into source_transactions(
                      source_key,record_key,flow_type,status,sw_cost_code,amount,
                      source_record_id,source_batch_id,org_id,revision,is_deleted
                    ) values(%s,%s,'Speed Lark','Approved',%s,'10',%s,%s,'local',1,0)""",
                    (
                        source_key,
                        record_key,
                        source_value,
                        str(record_id),
                        f"pg-code-batch-{token}",
                    ),
                )
                cur.execute(
                    """insert into business_flow_projection_leaf_rows(
                      org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                      recognized_project_id,recognized_project_state,recognized_project_name,
                      recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,
                      split_amount,source_batch_id,output_revision
                    ) values('local',%s,%s,%s,%s,3,%s,true,%s,'confirmed',%s,
                             %s,%s,%s,10,%s,%s)""",
                    (
                        source_key,
                        record_key,
                        record_id,
                        f"pg-code-row-{index}-{token}",
                        index,
                        project_id,
                        f"PG Flow Code {token}",
                        canonical_code if index < 5 else source_value,
                        "confirmed" if index < 5 else "unmatched",
                        description if index < 5 else "",
                        f"pg-code-batch-{token}",
                        output_revision,
                    ),
                )
            cur.execute(
                """insert into business_flow_projection_outputs(
                  output_revision,source_key,source_batch_id,detail_rows,
                  rollup_rows,leaf_rows,created_at
                ) values(%s,%s,%s,5,1,5,now())""",
                (output_revision, source_key, f"pg-code-batch-{token}"),
            )
        conn.commit()

        async def publish_fixture():
            from business_api.authority_jobs import (
                fingerprint_source_rows,
                recalculate_contract_rollups,
            )
            from business_api.project_analysis_outputs import rebuild_project_analysis
            from business_api.vendor_supplier_jobs import rebuild_vendor_resolution

            async with await AsyncConnection.connect(postgres_dsn, row_factory=dict_row) as runtime_conn:
                async with runtime_conn.cursor() as cur:
                    await fingerprint_source_rows(cur, {"job_id": uuid.uuid4().hex, "source_key": source_key})
                    await rebuild_vendor_resolution(cur, {"job_id": uuid.uuid4().hex, "source_key": source_key,
                                                           "job_type": "rebuild_vendor_resolution"})
                    await recalculate_contract_rollups(cur, {"job_id": uuid.uuid4().hex,
                                                             "project_ids": [project_id],
                                                             "job_type": "recalculate_contract_rollups"})
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": [project_id],
                                                        "job_type": "recalculate_project_rollups"})

        _run_async(publish_fixture())

        def query_runner(sql: str, params: tuple[object, ...]):
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return [dict(row) for row in cur.fetchall()]

        provider = PostgresReadModelProvider(
            admin_dsn,
            query_runner=query_runner,
            query_runner_trust_jsonb=True,
        )
        page = provider.flow_projection(project_ids=(project_id,), limit=10)
        runtime = normalize_runtime_snapshot("flow", page)
        from costflow.services.cloud_runtime import canonical_flow_content_hash

        assert canonical_flow_content_hash(runtime["rows"]) == page["full_content_hash"]
        details_by_key = {row["record_key"]: row for row in page["details"]}
        runtime_by_key = {
            row["values"]["record_key"]: row for row in runtime["rows"]
        }

        for record_key, source_value in zip(record_keys, source_values, strict=True):
            rendered = runtime_by_key[record_key]
            assert rendered["values"]["sw_cost_code"] == source_value
            assert "sw_cost_code" not in rendered["cell_backgrounds"]
            assert "sw_cost_code" not in rendered["tooltips"]

        for record_key in record_keys[:3]:
            detail = details_by_key[record_key]
            assert detail["sw_cost_code"] == f"{canonical_code} {description}"
            assert detail["flow_cost_code_all_matched"] is True
            assert "sw_cost_code" not in runtime_by_key[record_key]["cell_backgrounds"]
        multi = details_by_key[record_keys[3]]
        assert multi["sw_cost_code"] == (
            f"{canonical_code} {description} | ABC 原始值"
        )
        assert multi["flow_cost_code_all_matched"] is False
        # The source contains an unrecognized token, but this leaf has a
        # confirmed recognized code: only the recognized result owns status.
        assert "recognized_cost_code" not in runtime_by_key[record_keys[3]]["cell_backgrounds"]
        unknown = details_by_key[record_keys[4]]
        assert unknown["sw_cost_code"] == "ABC 原始值"
        assert unknown["flow_cost_code_all_matched"] is False
        assert (
            runtime_by_key[record_keys[4]]["cell_backgrounds"]["recognized_cost_code"]
            == ui_colors.RECOGNITION_UNMATCHED
        )
        assert runtime_by_key[record_keys[4]]["values"]["recognized_cost_code"] == "ABC 原始值"

        with conn.cursor() as cur:
            cur.execute(
                """select record_key,sw_cost_code from source_transactions
                where source_key=%s order by record_key""",
                (source_key,),
            )
            persisted = {row["record_key"]: row["sw_cost_code"] for row in cur.fetchall()}
        assert persisted == dict(zip(record_keys, source_values, strict=True))
    finally:
        conn.rollback()
        conn.close()


def test_project_scoped_supplier_and_contract_ledger_use_authoritative_project_identity(postgres_dsn) -> None:
    from tests.test_business_api_postgres_roundtrip import _run_async

    _run_async(_assert_project_scoped_supplier_and_contract_identity(postgres_dsn))


async def _assert_project_scoped_supplier_and_contract_identity(dsn) -> None:
    from business_api.authority_jobs import fingerprint_source_rows
    from business_api.vendor_supplier_jobs import (
        VENDOR_RECOGNITION_SCHEMA_VERSION,
        _effective_vendor_match_key,
    )

    token = uuid.uuid4().hex
    project_ids = (f"pg-scope-a-{token}", f"pg-scope-b-{token}")
    project_names = (f"PG Scope A {token}", f"PG Scope B {token}")
    vendor_ids = (f"pg-vendor-a-{token}", f"pg-vendor-b-{token}")
    source_keys = (f"pg-speed-a-{token}", f"pg-speed-b-{token}")
    record_keys = (f"request_no:a-{token}", f"request_no:b-{token}")
    record_ids = (int(token[:12], 16), int(token[12:24], 16))
    contract_ids = (f"pg-contract-a-{token}", f"pg-contract-b-{token}")
    conn = await AsyncConnection.connect(dsn, row_factory=dict_row)
    try:
        async with conn.cursor() as cur:
            await cur.execute(
                "insert into cloud_cost_code_dict(org_id,code,description,level) "
                "values('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),"
                "('local','01-01-0010','Labor',3)"
            )
            for project_id, project_name in zip(project_ids, project_names, strict=True):
                await cur.execute(
                    """insert into cloud_project_master(
                      org_id,project_id,project_name,project_number,raw_json,revision,is_deleted
                    ) values('local',%s,%s,%s,'{}',1,0)""",
                    (project_id, project_name, project_id),
                )
                await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                            "values('local',%s,'yes')", (project_id,))
            for vendor_id, suffix in zip(vendor_ids, ("A", "B"), strict=True):
                await cur.execute(
                    """insert into cloud_vendor_master(
                      org_id,vendor_id,vendor_name,vendor_number,revision,is_deleted
                    ) values('local',%s,%s,%s,1,0)""",
                    (vendor_id, f"PG Vendor {suffix} {token}", f"VEN-{suffix}-{token[:6]}"),
                )
            for index, (
                project_id,
                vendor_id,
                source_key,
                record_key,
                record_id,
            ) in enumerate(
                zip(
                    project_ids,
                    vendor_ids,
                    source_keys,
                    record_keys,
                    record_ids,
                    strict=True,
                ),
                start=1,
            ):
                await cur.execute(
                    """insert into source_transactions(
                      source_key,record_key,flow_type,status,payee,amount,
                      source_record_id,source_batch_id,org_id,revision,is_deleted
                    ) values(%s,%s,'Speed Lark','Approved',%s,%s,%s,%s,'local',1,0)""",
                    (
                        source_key,
                        record_key,
                        f"PG Vendor {index} {token}",
                        str(index * 100),
                        str(record_id),
                        f"pg-batch-{index}-{token}",
                    ),
                )
                await cur.execute(
                    """insert into business_flow_projection_leaf_rows(
                      org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                      recognized_project_id,recognized_project_state,recognized_project_name,
                      split_amount,source_batch_id,output_revision
                    ) values('local',%s,%s,%s,%s,3,%s,true,%s,'confirmed',%s,%s,%s,1)""",
                    (
                        source_key,
                        record_key,
                        record_id,
                        f"pg-row-{index}-{token}",
                        index,
                        project_id,
                        project_names[index - 1],
                        index * 100,
                        f"pg-batch-{index}-{token}",
                    ),
                )
                await cur.execute(
                    """insert into business_vendor_resolution_rows(
                      org_id,source_key,record_key,record_id,raw_payee,
                      recognized_vendor_id,recognized_vendor_name,recognized_vendor_state,
                      source_batch_id,flow_output_revision,output_revision,
                      effective_match_key,recognition_schema_version
                    ) values('local',%s,%s,%s,%s,%s,%s,'confirmed',%s,1,1,%s,%s)""",
                    (
                        source_key,
                        record_key,
                        record_id,
                        f"PG Vendor {index} {token}",
                        vendor_id,
                        f"PG Vendor {index} {token}",
                        f"pg-batch-{index}-{token}",
                        _effective_vendor_match_key(f"PG Vendor {index} {token}", f"PG Vendor {index} {token}"),
                        VENDOR_RECOGNITION_SCHEMA_VERSION,
                    ),
                )
                await fingerprint_source_rows(cur, {"job_id": uuid.uuid4().hex, "source_key": source_key})
            await cur.execute(
                "select coalesce(max(output_revision),0)+1 as revision "
                "from business_supplier_rollup_outputs"
            )
            supplier_revision = int((await cur.fetchone())["revision"])
            await cur.execute(
                """insert into business_supplier_rollup_outputs(
                  output_revision,job_id,job_type,project_ids,row_count,
                  vendor_resolution_revision,leaf_output_revision
                ) values(%s,%s,'recalculate_supplier_rollups','[]',2,1,1)""",
                (supplier_revision, f"pg-supplier-{token}"),
            )
            for contract_id, project_id, suffix in zip(
                contract_ids, project_ids, ("A", "B"), strict=True
            ):
                await cur.execute(
                    """insert into cloud_contract_ledger(
                      id,org_id,contract_no,contract_name,project_id,raw_json,revision,is_deleted
                    ) values(%s,'local',%s,%s,%s,'{}',1,0)""",
                    (contract_id, f"PG-{suffix}-{token[:6]}", f"Contract {suffix}", project_id),
                )

        from business_api.project_analysis_outputs import (
            _build_with_transaction_reader,
            rebuild_project_analysis,
        )

        def read_published(fetchall):
            provider = PostgresReadModelProvider(dsn, query_runner=fetchall, query_runner_trust_jsonb=True)
            return (
                provider.analysis_projection(view_key="supplier", project_ids=(project_ids[0],), limit=250),
                provider.contract_ledger(project_ids=(project_ids[0],), limit=250),
            )

        async with conn.cursor() as cur:
            await cur.execute(
                "insert into business_flow_projection_outputs(output_revision,detail_rows,rollup_rows,leaf_rows) "
                "select coalesce(max(output_revision),0)+1,2,2,2 from business_flow_projection_outputs"
            )
            await cur.execute(
                "insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                "select coalesce(max(output_revision),0)+1,%s,'recalculate_contract_rollups',2 "
                "from business_contract_rollup_outputs", (f"pg-contract-output-{token}",),
            )
            await rebuild_project_analysis(cur, {
                "job_id": f"pg-project-publication-{token}",
                "job_type": "recalculate_project_rollups", "project_ids": list(project_ids),
            })
            supplier, ledger = await _build_with_transaction_reader(cur, read_published)

        assert supplier["source_complete"] is True and supplier["projection_revision"]
        assert supplier["total_count"] == 1 and not supplier["has_more"]
        assert supplier["project_ids"] == [project_ids[0]]
        assert [row["values"]["vendor_id"] for row in supplier["rows"]] == [vendor_ids[0]]
        assert [row["project_name"] for row in ledger["contracts"]] == [project_names[0]]
        assert [row["project_id"] for row in ledger["contracts"]] == [project_ids[0]]
    finally:
        await conn.rollback()
        await conn.close()


def test_cutover_before_image_schema_has_post_apply_hash_guard(postgres_dsn) -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        conn = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select is_nullable,column_default
                    from information_schema.columns
                    where table_schema=current_schema()
                      and table_name='business_cutover_before_images'
                      and column_name='applied_content_hash'"""
                )
                row = await cur.fetchone()
                assert row is not None
                assert row["is_nullable"] == "NO"
                assert "''::text" in str(row["column_default"])
        finally:
            await conn.close()

    asyncio.run(scenario())


def test_business_role_session_acl_protects_real_postgres_mutations(postgres_dsn) -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        token = uuid.uuid4().hex
        user_id = str(uuid.uuid4())
        session_id = str(uuid.uuid4())
        project_id = f"pg-session-project-{token}"
        entity_key = f"project_profile:{project_id}"
        idempotency_key = f"pg-session-mutation-{token}"
        admin = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        checker = PostgresSessionChecker(postgres_dsn)
        repository = PostgresBusinessRepository(postgres_dsn)
        audit_id = ""
        try:
            migration_sql = Path("business_api/sql/032_runtime_role_acl_closure.sql").read_text(
                encoding="utf-8"
            )
            async with admin.cursor() as cur:
                await cur.execute("select current_schema() as schema")
                schema = (await cur.fetchone())["schema"]
                assert schema != "public"
                # These retained production session columns are intentionally
                # outside the runtime role's grant; the general fixture is smaller.
                await cur.execute("alter table cloud_sessions add column if not exists username text, "
                                  "add column if not exists last_seen_at timestamptz")
                # Reapply the shipping ACL after the common fixture's setup
                # grants, to exercise its real column-level restrictions.
                await cur.execute(migration_sql.replace("public.", f'"{schema}".'))
                await cur.execute(
                    """select rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls
                    from pg_roles where rolname='costflow_business'"""
                )
                role = dict(await cur.fetchone())
                assert role == {
                    "rolsuper": False,
                    "rolcreatedb": False,
                    "rolcreaterole": False,
                    "rolreplication": False,
                    "rolbypassrls": False,
                }
                await cur.execute(
                    """select
                      has_column_privilege('costflow_business','cloud_sessions','session_id','select')
                        as can_select_session_id,
                      has_column_privilege('costflow_business','cloud_sessions','user_id','select')
                        as can_select_user_id,
                      has_column_privilege('costflow_business','cloud_sessions','revoked_at','select')
                        as can_select_revoked_at,
                      has_column_privilege('costflow_business','cloud_sessions','login_at','select')
                        as can_select_login_at,
                      has_column_privilege('costflow_business','cloud_sessions','username','select')
                        as can_select_username,
                      has_column_privilege('costflow_business','cloud_sessions','revoked_at','update')
                        as can_update_revoked_at,
                      has_column_privilege('costflow_business','cloud_sessions','username','update')
                        as can_update_username,
                      has_table_privilege('costflow_business','cloud_sessions','insert')
                        as can_insert,
                      has_table_privilege('costflow_business','cloud_sessions','delete')
                        as can_delete"""
                )
                assert dict(await cur.fetchone()) == {
                    "can_select_session_id": True,
                    "can_select_user_id": True,
                    "can_select_revoked_at": True,
                    "can_select_login_at": True,
                    "can_select_username": False,
                    "can_update_revoked_at": True,
                    "can_update_username": False,
                    "can_insert": False,
                    "can_delete": False,
                }
                await cur.execute(
                    """select policyname,cmd,roles,qual,with_check
                    from pg_policies
                    where schemaname=current_schema() and tablename='cloud_sessions'
                      and policyname=any(%s)
                    order by policyname""",
                    (
                        [
                            "costflow_business_session_select",
                            "costflow_business_session_update",
                        ],
                    ),
                )
                policies = [dict(row) for row in await cur.fetchall()]
                assert [(row["policyname"], row["cmd"]) for row in policies] == [
                    ("costflow_business_session_select", "SELECT"),
                    ("costflow_business_session_update", "UPDATE"),
                ]
                assert all(row["roles"] == ["costflow_business"] for row in policies)
                assert all(row["qual"] == "true" for row in policies)
                assert policies[1]["with_check"] == "true"
                runtime_write_tables = [
                    "cloud_budget_rows",
                    "cloud_contract_ledger",
                    "cloud_contract_ledger_lines",
                    "cloud_contract_row_overrides",
                    "cloud_cost_code_dict",
                    "cloud_off_process_cost",
                ]
                await cur.execute(
                    """select table_name,
                      has_table_privilege(
                        'costflow_business',format('%%I',table_name),'SELECT'
                      ) as can_select,
                      has_table_privilege(
                        'costflow_business',format('%%I',table_name),'INSERT'
                      ) as can_insert,
                      has_table_privilege(
                        'costflow_business',format('%%I',table_name),'UPDATE'
                      ) as can_update,
                      has_table_privilege(
                        'costflow_business',format('%%I',table_name),'DELETE'
                      ) as can_delete
                    from unnest(%s::text[]) as target(table_name)
                    order by table_name""",
                    (runtime_write_tables,),
                )
                grants = [dict(row) for row in await cur.fetchall()]
                assert [row["table_name"] for row in grants] == sorted(runtime_write_tables)
                assert all(
                    row["can_select"] and row["can_insert"] and row["can_update"] for row in grants
                )
                assert {row["table_name"] for row in grants if row["can_delete"]} == {
                    "cloud_budget_rows"
                }
                await cur.execute(
                    """select tablename,cmd,roles,qual,with_check
                    from pg_policies
                    where schemaname=current_schema()
                      and tablename=any(%s::text[])
                      and policyname='costflow_business_runtime_write'
                    order by tablename""",
                    (runtime_write_tables,),
                )
                write_policies = [dict(row) for row in await cur.fetchall()]
                assert [row["tablename"] for row in write_policies] == sorted(runtime_write_tables)
                assert all(row["cmd"] == "ALL" for row in write_policies)
                assert all(row["roles"] == ["costflow_business"] for row in write_policies)
                assert all(row["qual"] == "true" for row in write_policies)
                assert all(row["with_check"] == "true" for row in write_policies)
                await cur.execute(
                    """select to_regclass('cloud_worker_master') is null as legacy_absent,
                      has_table_privilege('costflow_business','business_retired_worker_master','SELECT') as can_select,
                      has_table_privilege('costflow_business','business_retired_worker_master','INSERT') as can_insert,
                      has_table_privilege('costflow_business','business_retired_worker_master','UPDATE') as can_update,
                      has_table_privilege('costflow_business','business_retired_worker_master','DELETE') as can_delete"""
                )
                assert dict(await cur.fetchone()) == {
                    "legacy_absent": True, "can_select": True,
                    "can_insert": False, "can_update": False, "can_delete": False,
                }
                await cur.execute(
                    """select table_name,
                      has_table_privilege(
                        'costflow_business',format('%%I',table_name),'DELETE'
                      ) as can_delete
                    from unnest(%s::text[]) as target(table_name)
                    order by table_name""",
                    (
                        [
                            "cloud_budget_rows",
                            "cloud_project_budget_tabs",
                            "cloud_project_budget_versions",
                            "business_contract_rollup_rows",
                            "business_source_fingerprint_rows",
                        ],
                    ),
                )
                assert all(row["can_delete"] for row in await cur.fetchall())
                await cur.execute(
                    """insert into cloud_project_master(
                      org_id,project_id,project_name,project_number,raw_json,revision,is_deleted
                    ) values('local',%s,%s,%s,'{}',1,0)""",
                    (project_id, project_id, project_id),
                )
                await cur.execute(
                    """insert into cloud_sessions(session_id,user_id,username,login_at,last_seen_at)
                    values(%s,%s,'staging-session-acl',now(),now())""",
                    (session_id, user_id),
                )
            await admin.commit()

            user = UserContext(user_id=user_id, role="admin", project_ids=[project_id])
            await checker.require_active(user=user, session_id=session_id)
            response = await repository.commit_mutation(
                MutationDryRunRequest(
                    operation="upsert",
                    entity_type="project_profile",
                    entity_id=project_id,
                    base_revision=0,
                    payload={"field_key": "project_type", "new_value": "Session ACL"},
                    client_mutation_id=idempotency_key,
                    actor_session_id=session_id,
                    idempotency_key=idempotency_key,
                ),
                user=user,
                impact=ImpactGraph().resolve("upsert", "project_profile"),
                operation_id=f"pg-session-op-{token}",
                diagnostics_id=f"pg-session-diag-{token}",
            )
            audit_id = response.audit_id
            assert response.authoritative["project_type"] == "Session ACL"

            async with admin.cursor() as cur:
                await cur.execute(
                    "update cloud_sessions set revoked_at=now() where session_id=%s",
                    (session_id,),
                )
            await admin.commit()
            with pytest.raises(SessionCheckError) as revoked:
                await checker.require_active(user=user, session_id=session_id)
            assert revoked.value.code == "session_revoked"

            async with admin.cursor() as cur:
                await cur.execute(
                    """update cloud_sessions
                    set revoked_at=null,login_at=now()-interval '8 days'
                    where session_id=%s""",
                    (session_id,),
                )
            await admin.commit()
            # The current contract removes the absolute seven-day age limit.
            # JWT validity is enforced independently by the auth backend.
            await checker.require_active(user=user, session_id=session_id)
            for rejected_user, rejected_session, code in (
                (user, "", "actor_session_id_required"),
                (user, f"unknown-{token}", "session_unknown"),
                (UserContext(user_id=f"other-{token}", role="admin"), session_id, "session_unknown"),
            ):
                with pytest.raises(SessionCheckError) as rejected:
                    await checker.require_active(user=rejected_user, session_id=rejected_session)
                assert rejected.value.code == code
        finally:
            await checker._pool.close()
            await repository._pool.close()
            await admin.rollback()
            async with admin.cursor() as cur:
                if audit_id:
                    await cur.execute(
                        "delete from business_change_events where audit_id=%s", (audit_id,)
                    )
                    await cur.execute(
                        "delete from business_mutation_event_receipts where audit_id=%s", (audit_id,)
                    )
                    await cur.execute(
                        "delete from business_mutations where audit_id=%s", (audit_id,)
                    )
                await cur.execute(
                    "delete from business_revisions where entity_key=%s", (entity_key,)
                )
                await cur.execute(
                    "delete from cloud_project_profile where org_id='local' and project_id=%s",
                    (project_id,),
                )
                await cur.execute(
                    "delete from cloud_project_master where org_id='local' and project_id=%s",
                    (project_id,),
                )
                await cur.execute("delete from cloud_sessions where session_id=%s", (session_id,))
            await admin.commit()
            await admin.close()

    asyncio.run(scenario())


def test_cutover_policy_targets_have_complete_real_postgres_schema_matrix(postgres_dsn) -> None:
    assert CUTOVER_POLICY_PATH.is_file(), (
        f"full-cloud cutover policy is required for the real PostgreSQL gate: {CUTOVER_POLICY_PATH}"
    )
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    policy = json.loads(CUTOVER_POLICY_PATH.read_text(encoding="utf-8"))
    target_actions: dict[str, set[str]] = {}
    for table_policy in policy["tables"].values():
        target = str(table_policy.get("target_table") or "").strip()
        if target:
            target_actions.setdefault(target, set()).add(
                str(table_policy.get("cloud_absent_action") or "preserve")
            )
    assert len(target_actions) == 39

    async def scenario() -> None:
        conn = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                issues: list[str] = []
                for target, actions in sorted(target_actions.items()):
                    if target == "cloud_worker_master":
                        # The v1 cutover policy is historical evidence. Formal
                        # migration 056 preserves these rows under a read-only
                        # name; it must not recreate a writable cutover target.
                        await cur.execute("select to_regclass('cloud_worker_master') as old_table,"
                                          "to_regclass('business_retired_worker_master') as retired_table")
                        retirement = await cur.fetchone()
                        if retirement["retired_table"] is not None:
                            assert retirement["old_table"] is None
                            target = "business_retired_worker_master"
                            await cur.execute("select has_table_privilege('costflow_business',%s,'SELECT') as readable,"
                                              "has_table_privilege('costflow_business',%s,'INSERT,UPDATE,DELETE,TRUNCATE') as writable",
                                              (target, target))
                            privilege = await cur.fetchone()
                            assert privilege["readable"] and not privilege["writable"]
                    await cur.execute(
                        """select column_name,is_nullable,column_default,is_identity,is_generated
                        from information_schema.columns
                        where table_schema=current_schema() and table_name=%s
                        order by ordinal_position""",
                        (target,),
                    )
                    columns = [dict(row) for row in await cur.fetchall()]
                    if not columns:
                        issues.append(f"cutover target is absent: {target}")
                        continue
                    names = {str(row["column_name"]) for row in columns}
                    required = {
                        str(row["column_name"])
                        for row in columns
                        if str(row["is_nullable"]).upper() == "NO"
                        and row["column_default"] is None
                        and str(row["is_identity"]).upper() != "YES"
                        and str(row["is_generated"]).upper() in {"", "NEVER"}
                    }
                    await cur.execute(
                        """select attribute.attname as column_name
                        from pg_catalog.pg_index index_definition
                        join pg_catalog.pg_class target_table
                          on target_table.oid=index_definition.indrelid
                        join pg_catalog.pg_namespace namespace
                          on namespace.oid=target_table.relnamespace
                        join lateral unnest(index_definition.indkey)
                          with ordinality as key(attnum,key_order) on true
                        join pg_catalog.pg_attribute attribute
                          on attribute.attrelid=target_table.oid
                         and attribute.attnum=key.attnum
                        where namespace.nspname=current_schema()
                          and target_table.relname=%s
                          and index_definition.indisprimary
                        order by key.key_order""",
                        (target,),
                    )
                    primary_key = [str(row["column_name"]) for row in await cur.fetchall()]
                    if not primary_key:
                        issues.append(f"cutover target has no primary key: {target}")
                    if not required:
                        issues.append(f"cutover target has no required insert identity: {target}")
                    if "tombstone" in actions:
                        missing = {"org_id", "is_deleted", "deleted_at"} - names
                        if missing:
                            issues.append(
                                f"cutover target lacks tombstones: {target}: {sorted(missing)}"
                            )
                assert not issues, "\n".join(issues)
        finally:
            await conn.close()

    asyncio.run(scenario())


def test_cloud_authority_targets_upsert_tombstone_restore_in_real_postgres(postgres_dsn) -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        user = UserContext(user_id="pg-user", role="editor", project_ids=[])
        conn = await AsyncConnection.connect(postgres_dsn, row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                cases = (
                    (
                        "knowledge_base_entry",
                        "991001",
                        {"id": 991001, "content": "real-postgres"},
                        "cloud_knowledge_base_entries",
                        "id",
                        991001,
                    ),
                    (
                        "reconciliation_result",
                        "991002",
                        {"record_id": 991002, "status": "matched", "payload": {"ok": True}},
                        "cloud_reconciliation_results",
                        "record_id",
                        991002,
                    ),
                    (
                        "ai_cost_analysis",
                        "pg-analysis-991003",
                        {"id": "pg-analysis-991003", "status": "pending"},
                        "ai_cost_analysis",
                        "id",
                        "pg-analysis-991003",
                    ),
                    (
                        "source_version_record",
                        "pg-source:pg-version",
                        {
                            "source_key": "pg-source",
                            "version_id": "pg-version",
                            "row_count": 3,
                        },
                        "cloud_source_version_records",
                        "source_key || ':' || version_id",
                        "pg-source:pg-version",
                    ),
                )
                for entity_type, entity_id, payload, table, key_sql, key_value in cases:
                    for operation in ("upsert", "delete", "restore"):
                        await apply_typed_mutation(
                            cur,
                            _body(operation, entity_type, entity_id, payload),
                            user,
                        )
                    await cur.execute(
                        f"""select revision,is_deleted from {table}
                        where org_id='local' and {key_sql}=%s""",
                        (key_value,),
                    )
                    row = await cur.fetchone()
                    assert row is not None
                    assert int(row["revision"]) == 3
                    assert int(row["is_deleted"]) == 0
        finally:
            await conn.rollback()
            await conn.close()

    asyncio.run(scenario())


def test_existing_row_revision_bootstraps_real_postgres_occ_guard(postgres_dsn) -> None:
    """A pre-cloud row must be editable before it has a business revision row."""

    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        token = uuid.uuid4().hex
        project_id = f"pg-existing-profile-{token}"
        entity_key = f"project_profile:{project_id}"
        mutation_id = f"pg-existing-profile-mutation-{token}"
        admin = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            try:
                async with admin.cursor() as cur:
                    await cur.execute(
                        """insert into cloud_project_master(
                      org_id,project_id,project_name,project_number,raw_json,revision,is_deleted
                    ) values('local',%s,%s,%s,'{}',4,0)""",
                        (project_id, f"Existing profile {token}", project_id),
                    )
                    await cur.execute(
                        """insert into cloud_project_profile(
                      org_id,project_id,latest_progress,revision,is_deleted
                    ) values('local',%s,'Before',3,0)""",
                        (project_id,),
                    )
                    await cur.execute(
                        "delete from business_revisions where entity_key=%s",
                        (entity_key,),
                    )
                await admin.commit()

                response = await repository.commit_mutation(
                    MutationDryRunRequest(
                        operation="upsert",
                        entity_type="project_profile",
                        entity_id=project_id,
                        field_key="latest_progress",
                        revision_scope="row",
                        expected_revision=3,
                        base_revision=3,
                        payload={"field_key": "latest_progress", "new_value": "After"},
                        client_mutation_id=mutation_id,
                        idempotency_key=mutation_id,
                    ),
                    user=UserContext(
                        user_id=f"pg-existing-profile-user-{token}",
                        role="admin",
                        project_ids=[project_id],
                    ),
                    impact=ImpactGraph().resolve("upsert", "project_profile"),
                    operation_id=f"pg-existing-profile-operation-{token}",
                    diagnostics_id=f"pg-existing-profile-diagnostics-{token}",
                )

                assert response.revision == 4
                assert response.authoritative["latest_progress"] == "After"
                async with admin.cursor() as cur:
                    await cur.execute(
                        """select pp.latest_progress,pp.revision,r.revision as business_revision
                    from cloud_project_profile pp
                    join business_revisions r on r.entity_key=%s
                    where pp.org_id='local' and pp.project_id=%s""",
                        (entity_key, project_id),
                    )
                    assert dict(await cur.fetchone()) == {
                        "latest_progress": "After",
                        "revision": 4,
                        "business_revision": 4,
                    }
            finally:
                await admin.rollback()
                await admin.close()
        finally:
            await repository._pool.close()

    asyncio.run(scenario())


def test_mutation_idempotency_serializes_concurrency_and_rejects_cross_path_reuse(postgres_dsn) -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        token = uuid.uuid4().hex
        project_id = f"pg-idempotency-project-{token}"
        idempotency_key = f"pg-idempotency-shared-{token}"
        pool = AsyncPostgresPool(postgres_dsn, min_size=1, max_size=2)
        repository = PostgresBusinessRepository(postgres_dsn, connection_pool=pool)
        admin = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        try:
            async with admin.cursor() as cur:
                await cur.execute(
                    """insert into cloud_project_master(
                      org_id,project_id,project_name,project_number,raw_json,revision,is_deleted
                    ) values('local',%s,%s,%s,'{}',1,0)""",
                    (project_id, f"PG idempotency {token}", project_id),
                )
            await admin.commit()

            body = MutationDryRunRequest(
                operation="upsert",
                entity_type="project_profile",
                entity_id=project_id,
                revision_scope="row",
                expected_revision=0,
                payload={"field_key": "latest_progress", "new_value": "Concurrent"},
                client_mutation_id=idempotency_key,
                idempotency_key=idempotency_key,
            )
            user = UserContext(
                user_id=f"pg-idempotency-user-{token}",
                role="admin",
                project_ids=[project_id],
            )
            impact = ImpactGraph().resolve("upsert", "project_profile")

            first, replay = await asyncio.gather(
                repository.commit_mutation(
                    body,
                    user=user,
                    impact=impact,
                    operation_id=f"pg-idempotency-operation-a-{token}",
                    diagnostics_id=f"pg-idempotency-diagnostics-a-{token}",
                ),
                repository.commit_mutation(
                    body,
                    user=user,
                    impact=impact,
                    operation_id=f"pg-idempotency-operation-b-{token}",
                    diagnostics_id=f"pg-idempotency-diagnostics-b-{token}",
                ),
            )
            assert replay.audit_id == first.audit_id
            assert replay.revision == first.revision == 1

            with pytest.raises(MutationRejected) as different_payload:
                await repository.commit_mutation(
                    body.model_copy(
                        update={
                            "payload": {
                                "field_key": "latest_progress",
                                "new_value": "Different",
                            }
                        }
                    ),
                    user=user,
                    impact=impact,
                    operation_id=f"pg-idempotency-operation-c-{token}",
                    diagnostics_id=f"pg-idempotency-diagnostics-c-{token}",
                )
            assert different_payload.value.status_code == 409
            assert different_payload.value.code == "idempotency_key_reused"

            with pytest.raises(MutationRejected) as cross_path:
                await repository.import_source(
                    SourceImportRequest(
                        source_kind="source_rows",
                        source_key=f"pg-idempotency-source-{token}",
                        base_revision=0,
                        rows=[{"record_key": f"row-{token}", "amount": "1"}],
                        client_import_id=idempotency_key,
                        idempotency_key=idempotency_key,
                    ),
                    user=user,
                    impact=ImpactGraph().resolve("import", "source_rows"),
                    operation_id=f"pg-idempotency-import-operation-{token}",
                    diagnostics_id=f"pg-idempotency-import-diagnostics-{token}",
                )
            assert cross_path.value.status_code == 409
            assert cross_path.value.code == "idempotency_key_reused"
        finally:
            await admin.close()
            await pool.close()

    asyncio.run(scenario())


def test_blank_cost_code_pending_edit_persists_zero_lock_in_real_postgres(postgres_dsn) -> None:
    """A blank pending edit keeps its exact Cost Code node locked at zero."""
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        token = uuid.uuid4().hex
        project_id = f"pg-pending-locks-{token}"
        code_prefix = str(int(token[:16], 16))
        codes = (
            (f"{code_prefix}-00-0000", 1, "150"),
            (f"{code_prefix}-10-0000", 2, "600"),
            (f"{code_prefix}-10-0010", 3, "0"),
        )
        user = UserContext(
            user_id=f"pg-pending-locks-user-{token}",
            role="admin",
            project_ids=[project_id],
        )
        conn = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into cloud_project_master(
                      org_id,project_id,project_name,project_number,raw_json,revision,is_deleted
                    ) values('local',%s,%s,%s,'{}',1,0)""",
                    (project_id, f"PG pending locks {token}", project_id),
                )
                for sort_index, (cost_code, level, _value) in enumerate(codes, start=1):
                    await cur.execute(
                        """insert into cloud_cost_code_dict(
                          org_id,code,description,desc_zh,scope_en,scope_zh,level,
                          sort_index,revision,is_deleted
                        ) values('local',%s,%s,'','','',%s,%s,1,0)""",
                        (cost_code, f"PG pending level {level} {token}", level, sort_index),
                    )

                l3_code, _l3_level, l3_value = codes[2]
                await cur.execute(
                    """insert into cloud_cost_code_overrides(org_id,project_id,cost_code,
                    field_key,override_value,revision,is_deleted)
                    values('local',%s,%s,'unincurred',%s,1,0)""",
                    (project_id, l3_code, l3_value),
                )
                for cost_code, level, value in codes[:2]:
                    await apply_typed_mutation(
                        cur,
                        _body(
                            "upsert",
                            "cost_code_override",
                            f"{project_id}:{cost_code}:unincurred",
                            {
                                "project_id": project_id,
                                "cost_code": cost_code,
                                "field_key": "unincurred",
                                "cost_code_level": level,
                                "new_value": value,
                            },
                        ),
                        user,
                    )

                with pytest.raises(MutationRejected) as rejected:
                    await apply_typed_mutation(cur, _body(
                        "upsert", "cost_code_override", f"{project_id}:{l3_code}:unincurred",
                        {"project_id": project_id, "cost_code": l3_code, "field_key": "unincurred",
                         "cost_code_level": 3, "new_value": "99999"}), user)
                assert rejected.value.code == "unsupported_cost_code_level"
                cost_code_values = [cost_code for cost_code, _level, _value in codes]
                await cur.execute(
                    """select cost_code,override_value,revision,is_deleted,deleted_at
                    from cloud_cost_code_overrides
                    where org_id='local' and project_id=%s and field_key='unincurred'
                      and cost_code=any(%s::text[])
                    order by cost_code""",
                    (project_id, cost_code_values),
                )
                initial = {row["cost_code"]: dict(row) for row in await cur.fetchall()}
                assert initial == {
                    cost_code: {
                        "cost_code": cost_code,
                        "override_value": value,
                        "revision": 1,
                        "is_deleted": 0,
                        "deleted_at": None,
                    }
                    for cost_code, _level, value in codes
                }

                l2_code, l2_level, _l2_value = codes[1]
                await apply_typed_mutation(
                    cur,
                    _body(
                        "upsert",
                        "cost_code_override",
                        f"{project_id}:{l2_code}:unincurred",
                        {
                            "project_id": project_id,
                            "cost_code": l2_code,
                            "field_key": "unincurred",
                            "cost_code_level": l2_level,
                            "new_value": "",
                        },
                    ),
                    user,
                )

                await cur.execute(
                    """select cost_code,override_value,revision,is_deleted,deleted_at
                    from cloud_cost_code_overrides
                    where org_id='local' and project_id=%s and field_key='unincurred'
                      and cost_code=any(%s::text[])
                    order by cost_code""",
                    (project_id, cost_code_values),
                )
                after_clear = {row["cost_code"]: dict(row) for row in await cur.fetchall()}

                l1_code, _l1_level, l1_value = codes[0]
                l3_code, _l3_level, l3_value = codes[2]
                assert (
                    after_clear[l1_code]
                    == initial[l1_code]
                    == {
                        "cost_code": l1_code,
                        "override_value": l1_value,
                        "revision": 1,
                        "is_deleted": 0,
                        "deleted_at": None,
                    }
                )
                assert (
                    after_clear[l3_code]
                    == initial[l3_code]
                    == {
                        "cost_code": l3_code,
                        "override_value": l3_value,
                        "revision": 1,
                        "is_deleted": 0,
                        "deleted_at": None,
                    }
                )
                assert after_clear[l2_code]["override_value"] == "0"
                assert after_clear[l2_code]["revision"] == 2
                assert after_clear[l2_code]["is_deleted"] == 0
                assert after_clear[l2_code]["deleted_at"] is None
            await conn.commit()
            # Read from another connection after commit, not the writer's cache.
            async with await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row) as reader:
                async with reader.cursor() as cur:
                    await cur.execute("""select cost_code,override_value,revision,is_deleted,deleted_at
                    from cloud_cost_code_overrides where org_id='local' and project_id=%s
                    and field_key='unincurred' order by cost_code""", (project_id,))
                    assert {row["cost_code"]: dict(row) for row in await cur.fetchall()} == after_clear
        finally:
            await conn.rollback()
            await conn.close()

    asyncio.run(scenario())


def test_contract_project_edit_resolves_authoritative_name_in_real_postgres(postgres_dsn) -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        token = uuid.uuid4().hex
        project_ids = (f"pg-edit-a-{token}", f"pg-edit-b-{token}")
        project_names = (f"PG Edit A {token}", f"PG Edit B {token}")
        contract_id = f"pg-edit-contract-{token}"
        user = UserContext(
            user_id=f"pg-edit-user-{token}",
            role="editor",
            project_ids=list(project_ids),
        )
        conn = await AsyncConnection.connect(_scoped_admin_dsn(postgres_dsn), row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                for project_id, project_name in zip(project_ids, project_names, strict=True):
                    await cur.execute(
                        """insert into cloud_project_master(
                          org_id,project_id,project_name,project_number,raw_json,revision,is_deleted
                        ) values('local',%s,%s,%s,'{}',1,0)""",
                        (project_id, project_name, project_id),
                    )
                await cur.execute(
                    """insert into cloud_contract_ledger(
                      id,org_id,contract_no,contract_name,project_id,raw_json,revision,is_deleted
                    ) values(%s,'local',%s,'PG edit contract',%s,'{}',1,0)""",
                    (contract_id, f"PG-EDIT-{token[:6]}", project_ids[0]),
                )
                await apply_typed_mutation(
                    cur,
                    _body(
                        "upsert",
                        "contract_ledger",
                        contract_id,
                        {
                            "id": contract_id,
                            "project_id": project_ids[0],
                            "field_key": "project_id",
                            "new_value": project_names[1],
                        },
                    ),
                    user,
                )
                await cur.execute(
                    "select project_id from cloud_contract_ledger where org_id='local' and id=%s",
                    (contract_id,),
                )
                assert (await cur.fetchone())["project_id"] == project_ids[1]
        finally:
            await conn.rollback()
            await conn.close()

    asyncio.run(scenario())


def test_report_capture_job_persists_authoritative_snapshot_in_real_postgres(postgres_dsn) -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        run_id = uuid.uuid4().hex
        project_id = f"pg-report-project-{run_id}"
        job_id = f"pg-report-job-{run_id}"
        conn = await AsyncConnection.connect(postgres_dsn, row_factory=dict_row)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into business_project_rollup_rows(
                        org_id,project_id,values,output_revision,updated_at
                    ) values('local',%s,%s::jsonb,77,now())""",
                    (
                        project_id,
                        json.dumps(
                            {
                                "summary_budget_amount": 1200,
                                "summary_dynamic_cost": 450,
                                "financial_authority_profile": ("calculation_2_2_0_p1"),
                                "financial_by_cost_code_schema_version": COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
                                "budget_version_id": "pg-budget-current",
                                "financial_by_cost_code": [
                                    {
                                        "cost_code": "01",
                                        "budget_amount": 1200,
                                        "incurred_amount": 450,
                                        "paid_amount": 450,
                                        "pending_amount": 750,
                                        "dynamic_amount": 1200,
                                    }
                                ],
                            },
                            separators=(",", ":"),
                        ),
                    ),
                )
                result = await capture_cost_report_snapshot(
                    cur,
                    {
                        "job_id": job_id,
                        "job_type": "capture_cost_report_snapshot",
                        "project_ids": [project_id],
                        "request_payload": {"label": "Real PG report"},
                    },
                )
                assert isinstance(result, ReportSnapshotResult)
                assert result.output_revision > 0
                assert result.row_count == 1
                await cur.execute(
                    """select snapshot_json,content_hash from cloud_cost_snapshots
                    where org_id='local' and project_id=%s""",
                    (project_id,),
                )
                snapshot = await cur.fetchone()
                assert snapshot is not None
                assert len(str(snapshot["content_hash"])) == 64
                await cur.execute(
                    """select row_count from business_report_capture_outputs
                    where job_id=%s and output_revision=%s""",
                    (job_id, result.output_revision),
                )
                assert int((await cur.fetchone())["row_count"]) == 1
        finally:
            await conn.rollback()
            await conn.close()

    asyncio.run(scenario())


def test_source_import_incremental_keeps_missing_rows_and_explicit_snapshot_tombstones(postgres_dsn) -> None:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            user = UserContext(user_id="pg-user", role="editor")
            run_id = uuid.uuid4().hex
            source_key = f"pg-source-{run_id}"
            impact = ImpactRule(
                operation="import",
                entity_type="source_rows",
                direct_tables=["source_transactions"],
                read_models=["flow_projection"],
                compute_jobs=[],
                cache_scopes=["source"],
            )
            first = SourceImportRequest(
                source_kind="source_rows",
                source_key=source_key,
                base_revision=0,
                client_import_id=f"pg-import-1-{run_id}",
                idempotency_key=f"pg-import-1-{run_id}",
                rows=[{"record_key": "row-1"}, {"record_key": "row-2"}],
            )
            second = SourceImportRequest(
                source_kind="source_rows",
                source_key=source_key,
                base_revision=1,
                client_import_id=f"pg-import-2-{run_id}",
                idempotency_key=f"pg-import-2-{run_id}",
                rows=[{"record_key": "row-2", "status": "updated"}],
            )
            third = SourceImportRequest(
                source_kind="source_rows",
                source_key=source_key,
                base_revision=2,
                client_import_id=f"pg-import-3-{run_id}",
                idempotency_key=f"pg-import-3-{run_id}",
                rows=[{"record_key": "row-2", "status": "snapshot"}],
                import_mode="snapshot",
            )
            await repository.import_source(
                first,
                user=user,
                impact=impact,
                operation_id="pg-source-op-1",
                diagnostics_id="pg-source-diag-1",
            )
            await repository.import_source(
                second,
                user=user,
                impact=impact,
                operation_id="pg-source-op-2",
                diagnostics_id="pg-source-diag-2",
            )
            conn = await AsyncConnection.connect(postgres_dsn, row_factory=dict_row)
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """select record_key,revision,is_deleted from source_transactions
                    where source_key=%s order by record_key""",
                        (source_key,),
                    )
                    assert [dict(row) for row in await cur.fetchall()] == [
                        {"record_key": "row-1", "revision": 1, "is_deleted": 0},
                        {"record_key": "row-2", "revision": 2, "is_deleted": 0},
                    ]
            finally:
                await conn.close()
            await repository.import_source(
                third,
                user=user,
                impact=impact,
                operation_id="pg-source-op-3",
                diagnostics_id="pg-source-diag-3",
            )
            conn = await AsyncConnection.connect(postgres_dsn, row_factory=dict_row)
            try:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """select record_key,revision,is_deleted from source_transactions
                    where source_key=%s order by record_key""",
                        (source_key,),
                    )
                    rows = [dict(row) for row in await cur.fetchall()]
                    assert rows == [
                        {"record_key": "row-1", "revision": 3, "is_deleted": 1},
                        {"record_key": "row-2", "revision": 3, "is_deleted": 0},
                    ]
                    await cur.execute(
                        """select count(*) as count from cloud_source_import_versions
                    where org_id='local' and source_key=%s
                      and coalesce(is_deleted,0)=0""",
                        (source_key,),
                    )
                    assert int((await cur.fetchone())["count"]) == 3
            finally:
                await conn.rollback()
                await conn.close()
        finally:
            await repository._pool.close()

    asyncio.run(scenario())


def test_apply_ai_analysis_job_is_leased_idempotent_revision_guarded_and_multi_project(postgres_dsn) -> None:
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    admin_dsn = make_conninfo(POSTGRES_ADMIN_DSN, options=conninfo_to_dict(postgres_dsn)['options'])
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        token = uuid.uuid4().hex
        source_key = f"ai-source-{token}"
        source_batch_id = f"ai-batch-{token}"
        record_key = f"request_no:ai-{token}"
        record_id = record_id_for_key(record_key)
        analysis_id = f"ai-analysis-{token}"
        project_ids = (f"ai-p1-{token}", f"ai-p2-{token}")
        project_names = (f"AI Project One {token}", f"AI Project Two {token}")
        cost_codes = (f"91-01-{token[:4]}", f"91-02-{token[:4]}")
        idempotency_key = f"ai-job-{token}"
        stale_idempotency_key = f"ai-job-stale-{token}"
        pool = AsyncPostgresPool(postgres_dsn, min_size=1, max_size=2)
        repository = PostgresBusinessRepository(postgres_dsn, connection_pool=pool)
        admin = await AsyncConnection.connect(admin_dsn, row_factory=dict_row)
        runtime = None
        first_job_id = ""
        stale_job_id = ""
        output_revision = 0
        try:
            async with admin.cursor() as cur:
                for project_id, project_name in zip(project_ids, project_names, strict=True):
                    await cur.execute(
                        """insert into cloud_project_master(
                          org_id,project_id,project_name,project_number,raw_json,revision,is_deleted
                        ) values('local',%s,%s,%s,'{}',1,0)
                        on conflict(org_id,project_id) do update set
                          project_name=excluded.project_name,project_number=excluded.project_number,
                          is_deleted=0""",
                        (project_id, project_name, project_id),
                    )
                for sort_index, code in enumerate(cost_codes, start=1):
                    await cur.execute(
                        """insert into cloud_cost_code_dict(
                          org_id,code,description,desc_zh,scope_en,scope_zh,level,
                          sort_index,revision,is_deleted
                        ) values('local',%s,%s,%s,'','',3,%s,1,0)
                        on conflict(org_id,code) do update set is_deleted=0""",
                        (code, f"AI code {sort_index}", f"AI code {sort_index}", sort_index),
                    )
                await cur.execute(
                    """insert into source_transactions(
                      source_key,record_key,amount,sw_project_addr,desc_project_addr,
                      source_record_id,source_batch_id,org_id,revision,is_deleted
                    ) values(%s,%s,'1000',%s,%s,%s,%s,'local',1,0)""",
                    (
                        source_key,
                        record_key,
                        project_names[0],
                        project_names[0],
                        str(record_id),
                        source_batch_id,
                    ),
                )
                await cur.execute(
                    """insert into ai_cost_analysis(
                      id,org_id,record_id,project_id,status,reported_total,rows_json,
                      revision,is_deleted
                    ) values(%s,'local',%s,%s,'pending',990,%s,1,0)""",
                    (
                        analysis_id,
                        record_id,
                        project_ids[0],
                        json.dumps(
                            [
                                {
                                    "project": project_names[0],
                                    "code": cost_codes[0],
                                    "amount": 600,
                                },
                                {
                                    "project": project_names[1],
                                    "code": cost_codes[1],
                                    "amount": 390,
                                },
                            ],
                            ensure_ascii=False,
                        ),
                    ),
                )
            await admin.commit()

            user = UserContext(
                user_id=f"ai-user-{token}", role="editor", project_ids=list(project_ids)
            )
            request = ComputeJobStartRequest(
                job_type=APPLY_AI_COST_ANALYSIS_JOB_TYPE,
                payload={"analysis_id": analysis_id, "expected_analysis_revision": 1},
                project_ids=["client-untrusted-project"],
                idempotency_key=idempotency_key,
            )
            first = await repository.queue_compute_job(
                request,
                user=user,
                operation_id=f"ai-op-{token}",
                diagnostics_id=f"ai-diag-{token}",
            )
            replay = await repository.queue_compute_job(
                request,
                user=user,
                operation_id=f"ai-op-replay-{token}",
                diagnostics_id=f"ai-diag-replay-{token}",
            )
            first_job_id = first.job_id
            assert first.project_ids == list(project_ids)
            assert replay.job_id == first.job_id
            async with admin.cursor() as cur:
                await cur.execute(
                    "update business_compute_jobs set not_before='1970-01-01' where job_id=%s",
                    (first_job_id,),
                )
            await admin.commit()

            runtime = await AsyncConnection.connect(postgres_dsn, row_factory=dict_row)
            run = await run_compute_projection_jobs(
                runtime,
                max_jobs=1,
                worker_id=f"ai-worker-{token}",
                lease_seconds=30,
                retry_delay_seconds=0,
            )
            assert run.completed == 1
            assert run.failed == 0
            assert run.items[0].job_id == first_job_id
            output_revision = int(run.items[0].output_revision or 0)
            assert output_revision > 0

            async with runtime.cursor() as cur:
                await cur.execute(
                    """select status,revision from ai_cost_analysis
                    where org_id='local' and id=%s""",
                    (analysis_id,),
                )
                assert dict(await cur.fetchone()) == {"status": "applied", "revision": 2}
                await cur.execute(
                    """select level,sort_order,parent_row_id,split_amount,
                              recognized_project_id,recognized_cost_code
                    from split_rows where org_id='local' and record_id=%s
                      and coalesce(is_deleted,0)=0 order by sort_order,row_id""",
                    (record_id,),
                )
                split_rows = [dict(row) for row in await cur.fetchall()]
                assert [int(row["level"]) for row in split_rows] == [1, 3, 3]
                assert (
                    sum(
                        float(row["split_amount"] or 0)
                        for row in split_rows
                        if int(row["level"]) == 3
                    )
                    == 1000.0
                )
                assert {
                    str(row["recognized_project_id"])
                    for row in split_rows
                    if int(row["level"]) == 3
                } == set(project_ids)
                await cur.execute(
                    """select status,attempts,lease_owner,lease_token,output_revision
                    from business_compute_jobs where job_id=%s""",
                    (first_job_id,),
                )
                job = dict(await cur.fetchone())
                assert job["status"] == "succeeded"
                assert int(job["attempts"]) == 1
                assert job["lease_owner"] is None
                assert job["lease_token"] is None
                assert int(job["output_revision"]) == output_revision
                await cur.execute(
                    """select event_sequences,row_count,analysis_revision
                    from business_ai_analysis_apply_outputs where job_id=%s""",
                    (first_job_id,),
                )
                manifest = dict(await cur.fetchone())
                event_sequences = [int(value) for value in manifest["event_sequences"]]
                assert len(event_sequences) == 2
                assert int(manifest["row_count"]) == 3
                assert int(manifest["analysis_revision"]) == 2
                await cur.execute(
                    """select event_sequence,scope_key,authoritative_result,content_hash
                    from business_change_events where event_sequence=any(%s)
                    order by scope_key""",
                    (event_sequences,),
                )
                events = [dict(row) for row in await cur.fetchall()]
                assert [str(row["scope_key"]) for row in events] == sorted(project_ids)
                assert all(
                    str(row["content_hash"])
                    == canonical_content_hash(dict(row["authoritative_result"]))
                    for row in events
                )

            stale = await repository.queue_compute_job(
                ComputeJobStartRequest(
                    job_type=APPLY_AI_COST_ANALYSIS_JOB_TYPE,
                    payload={"analysis_id": analysis_id, "expected_analysis_revision": 1},
                    idempotency_key=stale_idempotency_key,
                ),
                user=user,
                operation_id=f"ai-stale-op-{token}",
                diagnostics_id=f"ai-stale-diag-{token}",
            )
            stale_job_id = stale.job_id
            async with admin.cursor() as cur:
                await cur.execute(
                    "update business_compute_jobs set not_before='1970-01-01' where job_id=%s",
                    (stale_job_id,),
                )
            await admin.commit()
            stale_run = await run_compute_projection_jobs(
                runtime,
                max_jobs=1,
                worker_id=f"ai-stale-worker-{token}",
                lease_seconds=30,
                retry_delay_seconds=0,
            )
            assert stale_run.completed == 0
            assert stale_run.failed == 1
            assert stale_run.items[0].job_id == stale_job_id
            assert stale_run.items[0].status == "failed"
            assert "revision is stale" in stale_run.items[0].detail
        finally:
            if runtime is not None:
                await runtime.close()
            await pool.close()
            try:
                await admin.rollback()
                async with admin.cursor() as cur:
                    await cur.execute(
                        "delete from business_ai_analysis_apply_outputs where job_id=any(%s)",
                        ([value for value in (first_job_id, stale_job_id) if value],),
                    )
                    await cur.execute(
                        "delete from business_change_events where entity_id=%s",
                        (analysis_id,),
                    )
                    await cur.execute(
                        "delete from business_compute_jobs where job_id=any(%s)",
                        ([value for value in (first_job_id, stale_job_id) if value],),
                    )
                    await cur.execute(
                        "delete from business_mutations where entity_id=any(%s)",
                        ([value for value in (first_job_id, stale_job_id) if value],),
                    )
                    await cur.execute(
                        "delete from business_flow_projection_outputs where source_key=%s",
                        (source_key,),
                    )
                    for table in (
                        "business_flow_projection_leaf_rows",
                        "business_flow_projection_rollups",
                        "business_flow_projection_rows",
                    ):
                        await cur.execute(f"delete from {table} where source_key=%s", (source_key,))
                    await cur.execute(
                        "delete from split_rows where org_id='local' and record_id=%s",
                        (record_id,),
                    )
                    await cur.execute(
                        "delete from ai_cost_analysis where org_id='local' and id=%s",
                        (analysis_id,),
                    )
                    await cur.execute(
                        "delete from source_transactions where source_key=%s",
                        (source_key,),
                    )
                    await cur.execute(
                        "delete from cloud_project_master where org_id='local' and project_id=any(%s)",
                        (list(project_ids),),
                    )
                    await cur.execute(
                        "delete from cloud_cost_code_dict where org_id='local' and code=any(%s)",
                        (list(cost_codes),),
                    )
                await admin.commit()
            finally:
                await admin.close()

    asyncio.run(scenario())
