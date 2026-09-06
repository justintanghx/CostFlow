#!/usr/bin/env python3
"""Prepare one fixed typed-mutation fixture in disposable staging."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.authority_mutation_scenarios import mutation_scenarios  # noqa: E402
from scripts.phase9_terminal_credentials import (  # noqa: E402
    TerminalCredentialError,
    load_terminal_dsn,
    safe_error_payload,
)

SCHEMA = "costflow.authority_mutation_prepare.v1"
ORG = "local"
PROJECT = "authority-project"
TARGET_PROJECT = "authority-project-renamed"
OFF_ROW = "authority-off-process-cost"
OFF_UUID = "22222222-2222-5222-8222-222222222222"
PAYMENT_UUID = "11111111-1111-5111-8111-111111111111"


class MutationSetupError(RuntimeError):
    """Stable fail-closed setup error safe for terminal evidence."""


def fixture_for(operation: str, entity_type: str, dependencies: list[str]) -> dict[str, Any]:
    matches = [
        row
        for row in mutation_scenarios()
        if row["operation"] == operation and row["entity_type"] == entity_type
    ]
    if len(matches) != 1 or matches[0]["setup_dependencies"] != dependencies:
        raise MutationSetupError("mutation_setup_manifest_mismatch")
    return matches[0]


def entity_revision_key(request: dict[str, Any]) -> str:
    entity_id = str(request.get("entity_id") or "__global__").strip() or "__global__"
    scope = str(request.get("revision_scope") or "row").strip()
    if scope == "field":
        field = str(
            request.get("field_key") or request.get("payload", {}).get("field_key") or ""
        ).strip()
        if not field:
            raise MutationSetupError("mutation_setup_field_key_missing")
        return f"field:{request['entity_type']}:{entity_id}:{field}"
    if scope == "collection":
        return f"collection:{request['entity_type']}:{entity_id}"
    return f"{request['entity_type']}:{entity_id}"


def _project(cur: Any, project_id: str = PROJECT) -> None:
    cur.execute(
        """insert into cloud_project_master(org_id,project_id,project_number,project_name,
        updated_at,revision,is_deleted,deleted_at) values(%s,%s,%s,%s,now(),1,0,null)
        on conflict(org_id,project_id) do update set project_number=excluded.project_number,
        project_name=excluded.project_name,updated_at=now(),revision=1,is_deleted=0,
        deleted_at=null""",
        (ORG, project_id, project_id, f"Authority {project_id}"),
    )


def _contract(cur: Any) -> None:
    _project(cur)
    cur.execute(
        """insert into cloud_contract_ledger(id,org_id,contract_name,project_id,
        contract_amount,updated_at,revision,is_deleted,deleted_at)
        values('authority-contract',%s,'Authority Contract',%s,8000,now(),1,0,null)
        on conflict(id) do update set project_id=excluded.project_id,
        contract_amount=excluded.contract_amount,updated_at=now(),revision=1,
        is_deleted=0,deleted_at=null""",
        (ORG, PROJECT),
    )


def _off_parent(cur: Any) -> None:
    _project(cur)
    cur.execute(
        """insert into cloud_off_process_cost(id,org_id,project_id,project_name,
        cost_code,amount,cost_item,include_in_dynamic,off_process_cost_id,updated_at,
        revision,is_deleted,deleted_at) values(%s,%s,%s,'Authority Project',
        '01-00-0010','5000.00','Authority cost','yes',%s,now(),1,0,null)
        on conflict(id) do update set project_id=excluded.project_id,
        off_process_cost_id=excluded.off_process_cost_id,updated_at=now(),revision=1,
        is_deleted=0,deleted_at=null""",
        (OFF_ROW, ORG, PROJECT, OFF_UUID),
    )


def _flow_leaf(cur: Any) -> None:
    _project(cur)
    cur.execute(
        """insert into source_transactions(source_key,record_key,source_record_id,
        source_batch_id,org_id,revision,is_deleted,updated_at,raw_json)
        values('authority-source','authority-record-920001','920001','authority-batch',
        %s,1,0,extract(epoch from now()),'{}'::jsonb)
        on conflict(source_key,record_key) do update set source_record_id='920001',
        source_batch_id='authority-batch',org_id=excluded.org_id,revision=1,
        is_deleted=0,deleted_at=null,updated_at=extract(epoch from now())""",
        (ORG,),
    )
    cur.execute(
        """delete from business_flow_projection_leaf_rows
        where org_id=%s and record_id=920001""",
        (ORG,),
    )
    cur.execute(
        """insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,
        record_id,row_id,level,sort_order,is_leaf,project_name,cost_code,
        recognized_project_id,recognized_project_state,recognized_project_name,
        recognized_cost_code,recognized_cost_code_state,recognized_cost_code_desc,
        split_amount,source_batch_id,output_revision)
        values(%s,'authority-source','authority-record-920001',920001,
        'authority-leaf-920001',3,1,true,'Authority Project','01-00-0010',%s,
        'matched','Authority Project','01-00-0010','matched','Authority framing',
        100,'authority-batch',1)
        on conflict(org_id,source_key,record_key,row_id) do update set record_id=920001,
        is_leaf=true,recognized_project_id=excluded.recognized_project_id,
        output_revision=1,updated_at=now()""",
        (ORG, PROJECT),
    )


def _simple(cur: Any, entity_type: str, operation: str) -> None:
    deleted = operation == "restore"
    specs = {
        "worker_master": (
            "cloud_worker_master", "id='authority-worker'",
            "insert into cloud_worker_master(id,org_id,worker_name,updated_at,revision,is_deleted,deleted_at) values('authority-worker',%s,'Authority Worker',now(),1,%s,case when %s then now() else null end)",
            (ORG, int(deleted), deleted),
        ),
        "cost_code_dict": (
            "cloud_cost_code_dict", "org_id='local' and code='01-00-0010'",
            "insert into cloud_cost_code_dict(org_id,code,description,level,updated_at,revision,is_deleted,deleted_at) values(%s,'01-00-0010','Authority framing',3,now(),1,%s,case when %s then now() else null end)",
            (ORG, int(deleted), deleted),
        ),
        "knowledge_base_entry": (
            "cloud_knowledge_base_entries", "org_id='local' and id=920001",
            "insert into cloud_knowledge_base_entries(org_id,id,title,content,created_at,updated_at,revision,is_deleted,deleted_at) values(%s,920001,'Fixture','Authority knowledge',extract(epoch from now()),extract(epoch from now()),1,%s,case when %s then now() else null end)",
            (ORG, int(deleted), deleted),
        ),
        "reconciliation_result": (
            "cloud_reconciliation_results", "org_id='local' and record_id=920002",
            "insert into cloud_reconciliation_results(org_id,record_id,status,payload,updated_at,revision,is_deleted,deleted_at) values(%s,920002,'matched','{}',extract(epoch from now()),1,%s,case when %s then now() else null end)",
            (ORG, int(deleted), deleted),
        ),
        "ai_cost_analysis": (
            "ai_cost_analysis", "id='authority-ai-analysis'",
            "insert into ai_cost_analysis(id,org_id,project_id,status,rows_json,updated_at,revision,is_deleted,deleted_at) values('authority-ai-analysis',%s,%s,'pending','[]',extract(epoch from now())::text,1,%s,case when %s then now()::text else null end)",
            (ORG, PROJECT, int(deleted), deleted),
        ),
        "source_version_record": (
            "cloud_source_version_records", "org_id='local' and source_key='authority-source' and version_id='authority-version'",
            "insert into cloud_source_version_records(org_id,source_key,version_id,artifact_hash,row_count,updated_at,revision,is_deleted,deleted_at) values(%s,'authority-source','authority-version',repeat('a',64),1,now(),1,%s,case when %s then now() else null end)",
            (ORG, int(deleted), deleted),
        ),
    }
    table, where, insert_sql, params = specs[entity_type]
    cur.execute(f"delete from {table} where {where}")
    if operation != "upsert":
        if entity_type == "ai_cost_analysis":
            _project(cur)
        cur.execute(insert_sql, params)


def _domain(cur: Any, fixture: dict[str, Any], user_id: str) -> None:
    operation = str(fixture["operation"])
    entity_type = str(fixture["entity_type"])
    deleted = operation == "restore"
    if entity_type == "financial_ledger":
        _project(cur)
        for table in ("business_financial_ledger_links", "business_financial_ledger_flags",
                      "business_financial_ledger_comparisons", "business_financial_ledgers"):
            cur.execute(f"delete from {table} where org_id=%s and project_id=%s", (ORG, PROJECT))
    elif entity_type == "project_mapping":
        cur.execute("delete from cloud_project_mapping where org_id=%s and source_project_token='Authority Project Token'", (ORG,))
        _project(cur)
        if operation != "bind":
            cur.execute("""insert into cloud_project_mapping(org_id,source_project_token,
            project_id,mapping_state,mapping_method,confidence,revision,is_deleted)
            values(%s,'Authority Project Token',%s,'manual_override','manual',1,1,0)""", (ORG, PROJECT))
    elif entity_type == "project_profile":
        _project(cur)
        cur.execute("delete from cloud_project_profile where org_id=%s and project_id=%s", (ORG, PROJECT))
    elif entity_type == "project_master":
        cur.execute("delete from cloud_project_master where org_id=%s and project_id=%s", (ORG, PROJECT))
        if operation != "upsert":
            _project(cur)
            if deleted:
                cur.execute("update cloud_project_master set is_deleted=1,deleted_at=now(),revision=1 where org_id=%s and project_id=%s", (ORG, PROJECT))
    elif entity_type == "vendor_master":
        cur.execute("delete from cloud_vendor_master where org_id=%s and vendor_id='authority-vendor'", (ORG,))
        if operation != "upsert":
            cur.execute("""insert into cloud_vendor_master(org_id,vendor_id,vendor_name,
            updated_at,revision,is_deleted,deleted_at) values(%s,'authority-vendor',
            'Authority Vendor',now(),1,%s,case when %s then now() else null end)""", (ORG, int(deleted), deleted))
    elif entity_type == "project_cost_override":
        _project(cur)
        cur.execute("delete from cloud_project_cost_overrides where org_id=%s and project_id=%s and field_key='override_pending_cost'", (ORG, PROJECT))
    elif entity_type == "cost_code_override":
        _project(cur)
        cur.execute(
            """insert into cloud_cost_code_dict(
            org_id,code,description,level,updated_at,revision,is_deleted,deleted_at
            ) values(%s,'01-10-0000','Authority framing group',2,now(),1,0,null)
            on conflict(org_id,code) do update set
            description=excluded.description,level=excluded.level,updated_at=now(),
            revision=1,is_deleted=0,deleted_at=null""",
            (ORG,),
        )
        cur.execute(
            """delete from cloud_cost_code_overrides
            where org_id=%s and project_id=%s and cost_code='01-10-0000'
              and field_key='unincurred'""",
            (ORG, PROJECT),
        )
    elif entity_type == "custom_column":
        cur.execute("delete from cloud_custom_columns where org_id=%s and view_key='project_info' and column_key='custom_authority_note'", (ORG,))
    elif entity_type == "custom_cell_value":
        _project(cur)
        cur.execute("delete from cloud_custom_cell_values where org_id=%s and view_key='project_info' and row_key=%s and column_key='custom_authority_note'", (ORG, PROJECT))
        cur.execute("""insert into cloud_custom_columns(org_id,view_key,column_key,label,
        value_type,order_index,created_by,revision,is_deleted) values(%s,'project_info',
        'custom_authority_note','Authority note','text',990,%s,1,0)
        on conflict(org_id,view_key,column_key) do update set revision=1,is_deleted=0,deleted_at=null""", (ORG, user_id))
    elif entity_type == "user_column_pref":
        cur.execute("delete from cloud_user_column_preferences where org_id=%s and user_id=%s and view_key='flow'", (ORG, user_id))
        if operation != "upsert":
            cur.execute("""insert into cloud_user_column_preferences(org_id,user_id,
            view_key,preferences_json,revision,is_deleted,deleted_at)
            values(%s,%s,'flow','{}',1,%s,case when %s then now() else null end)""", (ORG, user_id, int(deleted), deleted))
    elif entity_type == "cell_state":
        _flow_leaf(cur)
        cur.execute(
            """delete from cell_state where org_id=%s and record_id=920001
            and "column"='include_in_dynamic'""",
            (ORG,),
        )
        if operation != "upsert":
            cur.execute("""insert into cell_state(org_id,record_id,"column",value,source,
            updated_at,is_user_modified,revision,is_deleted,deleted_at)
            values(%s,920001,'include_in_dynamic','yes','user',extract(epoch from now()),
            1,1,%s,case when %s then now() else null end)""", (ORG, int(deleted), deleted))
    elif entity_type == "vendor_resolution_override":
        _flow_leaf(cur)
        cur.execute(
            """insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name,
            updated_at,revision,is_deleted,deleted_at)
            values(%s,'authority-vendor','VEN-AUTH','Authority Vendor',now(),1,0,null)
            on conflict(org_id,vendor_id) do update set
            vendor_number=excluded.vendor_number,vendor_name=excluded.vendor_name,
            updated_at=now(),revision=1,is_deleted=0,deleted_at=null""",
            (ORG,),
        )
        cur.execute(
            """delete from cell_state where org_id=%s and record_id=920001
            and "column"=any(%s::text[])""",
            (ORG, ["recognized_vendor_id", "recognized_vendor_name"]),
        )
    elif entity_type == "contract_vendor_resolution_override":
        cur.execute(
            """delete from cloud_contract_ledger_lines
            where org_id=%s and contract_id='authority-contract'""",
            (ORG,),
        )
        _contract(cur)
        cur.execute(
            """insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name,
            updated_at,revision,is_deleted,deleted_at)
            values(%s,'authority-vendor','VEN-AUTH','Authority Vendor',now(),1,0,null)
            on conflict(org_id,vendor_id) do update set
            vendor_number=excluded.vendor_number,vendor_name=excluded.vendor_name,
            updated_at=now(),revision=1,is_deleted=0,deleted_at=null""",
            (ORG,),
        )
        cur.execute(
            """delete from cloud_custom_cell_values
            where org_id=%s and view_key='contract_ledger'
              and row_key='authority-contract'
              and column_key='recognized_vendor_id'""",
            (ORG,),
        )
    elif entity_type == "flow_amount_override":
        _flow_leaf(cur)
        cur.execute(
            """delete from cell_state where org_id=%s and record_id=920001
            and "column"='amount'""",
            (ORG,),
        )
    elif entity_type == "cost_report_snapshot":
        _project(cur)
        cur.execute("delete from cloud_cost_snapshots where org_id=%s and id='authority-report-snapshot'", (ORG,))
        cur.execute("""insert into cloud_cost_snapshots(id,org_id,project_id,label,
        updated_at,revision,is_deleted,deleted_at) values('authority-report-snapshot',
        %s,%s,'Authority snapshot',now(),1,%s,case when %s then now() else null end)""", (ORG, PROJECT, int(deleted), deleted))
    elif entity_type == "contract_row_override":
        _contract(cur)
        cur.execute("delete from cloud_contract_row_overrides where org_id=%s and row_id='920001-L3-authority'", (ORG,))
    elif entity_type == "off_process_cost":
        cur.execute("delete from cloud_off_process_payments where org_id=%s and off_process_cost_id=%s", (ORG, OFF_UUID))
        cur.execute("delete from cloud_off_process_cost where org_id=%s and id=%s", (ORG, OFF_ROW))
        if operation != "upsert":
            _off_parent(cur)
            if deleted:
                cur.execute("update cloud_off_process_cost set is_deleted=1,deleted_at=now(),revision=1 where id=%s", (OFF_ROW,))
    elif entity_type == "off_process_payment":
        _off_parent(cur)
        cur.execute("delete from cloud_off_process_payments where org_id=%s and payment_id=%s", (ORG, PAYMENT_UUID))
        cur.execute("delete from cloud_off_process_payments where org_id=%s and off_process_cost_id=%s and idempotency_key='authority-fixture-upsert-off_process_payment'", (ORG, OFF_UUID))
        if operation != "upsert":
            cur.execute("""insert into cloud_off_process_payments(payment_id,org_id,
            off_process_cost_id,amount,paid_at,idempotency_key,revision,is_deleted,deleted_at)
            values(%s,%s,%s,1200,date '2026-07-15','authority-payment-fixed',1,%s,
            case when %s then now() else null end)""", (PAYMENT_UUID, ORG, OFF_UUID, int(deleted), deleted))
    elif entity_type == "split_row":
        _project(cur)
        cur.execute("delete from split_rows where org_id=%s and row_id='920001-L3-authority'", (ORG,))
        if operation != "insert":
            cur.execute("""insert into split_rows(org_id,row_id,record_id,level,sort_order,
            project_name,cost_code,split_amount,recognized_project_id,revision,is_deleted,
            deleted_at) values(%s,'920001-L3-authority',920001,3,1,'Authority Project',
            '01-00-0010',100,%s,1,%s,case when %s then now() else null end)""", (ORG, PROJECT, int(deleted), deleted))
    elif entity_type == "contract_ledger":
        cur.execute("delete from cloud_contract_ledger_lines where org_id=%s and contract_id='authority-contract'", (ORG,))
        cur.execute("delete from cloud_contract_ledger where org_id=%s and id='authority-contract'", (ORG,))
        if operation != "upsert":
            _contract(cur)
            if deleted:
                cur.execute("update cloud_contract_ledger set is_deleted=1,deleted_at=now(),revision=1 where id='authority-contract'")
    elif entity_type == "contract_ledger_line":
        _contract(cur)
        cur.execute("delete from cloud_contract_ledger_lines where org_id=%s and id='authority-contract-line'", (ORG,))
        if operation != "upsert":
            cur.execute("""insert into cloud_contract_ledger_lines(id,org_id,contract_id,
            project_id,scope_cost_code,split_amount,updated_at,revision,is_deleted,deleted_at)
            values('authority-contract-line',%s,'authority-contract',%s,'01-00-0010',
            6000,now(),1,%s,case when %s then now() else null end)""", (ORG, PROJECT, int(deleted), deleted))
    elif entity_type in {"worker_master", "cost_code_dict", "knowledge_base_entry", "reconciliation_result", "ai_cost_analysis", "source_version_record"}:
        _simple(cur, entity_type, operation)
    elif entity_type == "project_budget_version":
        _project(cur)
        _project(cur, TARGET_PROJECT)
        ids = [PROJECT, TARGET_PROJECT]
        cur.execute("delete from cloud_budget_rows where org_id=%s and project_id=any(%s)", (ORG, ids))
        cur.execute("delete from cloud_project_budget_versions where org_id=%s and project_id=any(%s)", (ORG, ids))
        cur.execute("delete from cloud_project_budget_tabs where org_id=%s and project_id=any(%s)", (ORG, ids))
        if operation != "upsert":
            cur.execute("""insert into cloud_project_budget_versions(org_id,project_id,
            version_id,budget_amount,snapshot_json,is_current,updated_at,revision,is_deleted)
            values(%s,%s,'authority-budget-v1',20000,'[]',1,now(),1,0)""", (ORG, PROJECT))
            cur.execute("""insert into cloud_project_budget_tabs(org_id,project_id,tab_alias,
            tab_order,updated_at,revision,is_deleted,deleted_at) values(%s,%s,
            'Authority budget',999,now(),1,%s,case when %s then now() else null end)""", (ORG, PROJECT, int(deleted), deleted))
    else:
        raise MutationSetupError("mutation_setup_entity_unsupported")


def prepare_fixture(connection: Any, fixture: dict[str, Any], *, user_id: str) -> None:
    request = fixture["request"]
    with connection.cursor() as cur:
        # Disposable staging must reset prior scenario revisions exactly. Shipping
        # writers continue to run with the stale-write triggers enabled.
        cur.execute("set local session_replication_role='replica'")
        _domain(cur, fixture, user_id)
        revisions = {entity_revision_key(request): int(request.get("expected_revision") or 0)}
        revisions.update({str(key): int(value) for key, value in request.get("guard_revisions", {}).items()})
        for key, revision in revisions.items():
            cur.execute("delete from business_revisions where entity_key=%s", (key,))
            if revision > 0:
                cur.execute(
                    "insert into business_revisions(entity_key,revision) values(%s,%s)",
                    (key, revision),
                )
    connection.commit()


def _dsn(raw: dict[str, Any]) -> str:
    runtime = raw.get("runtime") if isinstance(raw.get("runtime"), dict) else {}
    last: TerminalCredentialError | None = None
    for prefix in ("costflow_staging", "costflow_semantic_"):
        try:
            runtime_dsn = load_terminal_dsn(
                dsn_env=str(runtime.get("dsn_env") or ""),
                password_file_env=str(runtime.get("dsn_password_file_env") or ""),
                database_prefix=prefix,
            ).value()
            break
        except TerminalCredentialError as exc:
            last = exc
    else:
        raise last or TerminalCredentialError("staging_target_not_disposable_loopback")
    last = None
    for prefix in ("costflow_staging", "costflow_semantic_"):
        try:
            cleanup_dsn = load_terminal_dsn(
                dsn_env="COSTFLOW_SEMANTIC_CLEANUP_DSN",
                database_prefix=prefix,
            ).value()
            break
        except TerminalCredentialError as exc:
            last = exc
    else:
        raise last or TerminalCredentialError("cleanup_dsn_missing")
    runtime_database = urllib.parse.unquote(
        urllib.parse.urlsplit(runtime_dsn).path.lstrip("/")
    )
    cleanup_database = urllib.parse.unquote(
        urllib.parse.urlsplit(cleanup_dsn).path.lstrip("/")
    )
    if not runtime_database or cleanup_database != runtime_database:
        raise TerminalCredentialError("cleanup_database_mismatch")
    return cleanup_dsn


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--operation", required=True)
    parser.add_argument("--entity-type", required=True)
    parser.add_argument("--dependencies-json", required=True)
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        dependencies = json.loads(args.dependencies_json)
        if not isinstance(dependencies, list) or not all(isinstance(item, str) for item in dependencies):
            raise MutationSetupError("mutation_setup_dependencies_invalid")
        fixture = fixture_for(args.operation, args.entity_type, dependencies)
        raw = json.loads(args.scenario.read_text(encoding="utf-8"))
        runtime = raw.get("runtime") if isinstance(raw.get("runtime"), dict) else {}
        sessions = runtime.get("sessions") if isinstance(runtime.get("sessions"), dict) else {}
        import psycopg
        from psycopg.rows import dict_row
        with psycopg.connect(_dsn(raw), row_factory=dict_row) as connection:
            with connection.cursor() as cur:
                cur.execute("select user_id::text as user_id from cloud_sessions where session_id=%s", (str(sessions.get("a") or ""),))
                row = cur.fetchone()
            user_id = str((row or {}).get("user_id") or "")
            if not user_id:
                raise MutationSetupError("mutation_setup_session_missing")
            prepare_fixture(connection, fixture, user_id=user_id)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps({
            "schema": SCHEMA,
            "operation": args.operation,
            "entity_type": args.entity_type,
            "prepared": True,
            "setup_dependencies": dependencies,
        }, sort_keys=True) + "\n", encoding="utf-8")
        return 0
    except Exception as exc:
        print(json.dumps(safe_error_payload(exc), sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
