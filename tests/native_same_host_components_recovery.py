"""Disabled native component candidate; fixed synthetic fixtures, no production.

Reuses the accepted public image, native I/O/path/receipt adapters and retained
restore helper. The old single-DB/decode/controller-loss lane is not invoked.
"""

import argparse
import copy
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests import native_same_host_supabase_recovery as base  # noqa: E402
from tests.synthetic_recovery_paths import directory_identity  # noqa: E402

restore = base.restore
IMAGE, IMAGE_ID = base.IMAGE, base.IMAGE_ID
MIB, GIB = base.MIB, base.GIB
ACTIVATION_REF = "refs/heads/cloud/same-host-components-template0-20261004"
WORK_SECONDS, CLEANUP_SECONDS = 660, 90
SOURCE_DATABASES = {"postgres": "components_source_primary", "_supabase": "components_source_secondary"}
SOURCE_BASELINE_SQL = """SELECT json_build_object(
'extensions',(SELECT json_agg(extname ORDER BY extname) FROM pg_catalog.pg_extension),
'schemas',(SELECT json_agg(nspname ORDER BY nspname) FROM pg_catalog.pg_namespace
 WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'),
'event_triggers',(SELECT count(*) FROM pg_catalog.pg_event_trigger),
'relations',(SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'),
'routines',(SELECT count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
 WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'),
'types',(SELECT count(*) FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid=t.typnamespace
 WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'))::text;
"""
BOOTSTRAP_GRAPHQL_SQL = """SELECT json_build_object(
'extension',(SELECT json_build_object('name',e.extname,'version',e.extversion,'owner',r.rolname)
 FROM pg_catalog.pg_extension e JOIN pg_catalog.pg_roles r ON r.oid=e.extowner WHERE e.extname='pg_graphql'),
'routine_count',(SELECT count(*) FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
 WHERE n.nspname='graphql_public' AND p.proname='graphql'),
'routines',(SELECT json_agg(row_to_json(f)) FROM (SELECT pg_catalog.pg_get_function_identity_arguments(p.oid) AS arguments,
 r.rolname AS owner,e.extname AS extension FROM pg_catalog.pg_proc p
 JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace JOIN pg_catalog.pg_roles r ON r.oid=p.proowner
 LEFT JOIN pg_catalog.pg_depend d ON d.classid='pg_catalog.pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e'
 AND d.refclassid='pg_catalog.pg_extension'::regclass LEFT JOIN pg_catalog.pg_extension e ON e.oid=d.refobjid
 WHERE n.nspname='graphql_public' AND p.proname='graphql' ORDER BY p.oid LIMIT 8) f))::text;
"""
GLOBALS = """CREATE ROLE synthetic_owner NOLOGIN;
CREATE ROLE synthetic_member NOLOGIN;
GRANT synthetic_owner TO synthetic_member;
ALTER ROLE synthetic_member SET statement_timeout='3000ms';
"""
GLOBAL_ORACLE = """SELECT json_build_object(
'roles',(SELECT json_agg(ROW(rolname,rolsuper,rolcreaterole,rolcreatedb,rolcanlogin,rolconfig) ORDER BY rolname)
 FROM pg_roles WHERE rolname IN ('synthetic_owner','synthetic_member')),
'membership',(SELECT count(*) FROM pg_auth_members m JOIN pg_roles a ON a.oid=m.roleid
 JOIN pg_roles b ON b.oid=m.member WHERE a.rolname='synthetic_owner' AND b.rolname='synthetic_member'))::text;"""
DB_ORACLE = base.ORACLE.removesuffix(")::text;") + """,
'database_owner',(SELECT r.rolname FROM pg_database d JOIN pg_roles r ON r.oid=d.datdba WHERE d.datname=current_database()),
'member_connect_explicit',(SELECT bool_or(a.privilege_type='CONNECT' AND a.grantee=(SELECT oid FROM pg_roles WHERE rolname='synthetic_member'))
 FROM pg_database d CROSS JOIN LATERAL aclexplode(COALESCE(d.datacl,acldefault('d',d.datdba))) a WHERE d.datname=current_database()),
'work_mem',current_setting('work_mem'),
'member_search_path',(SELECT s.setconfig FROM pg_db_role_setting s JOIN pg_roles r ON r.oid=s.setrole
 WHERE r.rolname='synthetic_member' AND s.setdatabase=(SELECT oid FROM pg_database WHERE datname=current_database())))::text;
"""
DB_METADATA = """ALTER DATABASE {target_database} OWNER TO supabase_admin;
ALTER DATABASE {target_database} SET work_mem='4MB';
GRANT CONNECT ON DATABASE {target_database} TO synthetic_member;
ALTER ROLE synthetic_member IN DATABASE {target_database} SET search_path=public;
"""
POSITIVE_COMPONENT_CHECKS = ("native_globals_oracle", "native_two_database_oracles",
          "native_sequence_replay_after_injected_drift", "native_files_and_final_tree")
CHECKS = ("exact_image_id", "native_clean_template0_sources", *POSITIVE_COMPONENT_CHECKS,
          "native_pg_restore_failure_cleanup", "native_late_oracle_failure_cleanup")


SQL_JOURNAL_MAX = 32 * 1024
SQL_EVENTS_MAX = 128
TOC_MAX = 64 * 1024
TOC_SUMMARY_MAX = 4096
DELIVERY_MAX = 4096
TOC_FIELDS = {"toc_bytes","toc_sha256","entry_count","graphql_wrapper_definition_count",
    "graphql_wrapper_acl_count","pg_graphql_extension_count","selected_public_graphql_entries","sql_or_data_rows_recorded"}
TOC_DUMP_FIELDS = {"dump_bytes","dump_sha256"}
TOC_GRAPHQL_PATTERNS = {
    "graphql_wrapper_definition_count":r'[0-9]+; [0-9]+ [0-9]+ FUNCTION graphql_public graphql\([^\r\n)]*\) [A-Za-z_][A-Za-z0-9_]{0,62}',
    "graphql_wrapper_acl_count":r'[0-9]+; [0-9]+ [0-9]+ ACL graphql_public FUNCTION graphql\([^\r\n)]*\) [A-Za-z_][A-Za-z0-9_]{0,62}',
    "pg_graphql_extension_count":r'[0-9]+; [0-9]+ [0-9]+ EXTENSION - pg_graphql (?:-|[A-Za-z_][A-Za-z0-9_]{0,62})?'}


def journal_bytes(value):
    return len(json.dumps(value,ensure_ascii=True,separators=(",", ":")).encode("ascii"))


def exec_parts(command):
    """Only the three retained exec forms; global Docker options precede exec."""
    if "exec" not in command:
        return None
    parts = command[command.index("exec") + 1:]
    if parts[:1] == ["-i"]:
        parts = parts[1:]
    if parts[:2] == ["--user", "0:0"]:
        parts = parts[2:]
    if len(parts) < 2 or parts[0].startswith("-"):
        return None
    return parts[0], Path(parts[1]).name


def command_operation(command):
    return "exec_"+command_tool(command) if exec_parts(command) else base.command_operation(command)


def command_tool(command):
    parts = exec_parts(command)
    return parts[1] if parts and parts[1] in base.KNOWN_EXEC_TOOLS else "docker"


class SQLJournal:
    """Never rolling: retain every fixed synthetic SQL/client step or stop safely."""
    def __init__(self, receipt):
        self.case = "source"
        self.data = {"schema": "costflow.synthetic_sql_journal.v1", "events": [],
                     "maximum_bytes": SQL_JOURNAL_MAX, "maximum_events": SQL_EVENTS_MAX,
                     "stderr_limit_bytes_per_event": 4096, "stdout_and_sql_recorded": False}
        receipt["sql_journal"] = self.data

    def record(self, event):
        event = dict(event, case=self.case, step=len(self.data["events"]) + 1)
        stderr = event.pop("synthetic_stderr", "")
        raw = stderr.encode("utf-8", errors="replace") if isinstance(stderr, str) else stderr
        event.update(base.safe_stderr("psql", raw))
        if not raw:
            event.pop("stderr_policy",None)
        event.pop("stderr_capture_truncated", None)
        event["stderr_truncated"] = event.get("stderr_bytes", 0) > len(raw[:4096])
        base.require(len(self.data["events"]) < SQL_EVENTS_MAX, "ci_sql_journal_bound")
        # Keep the overflowing failure facts too, without unbounded raw stderr.
        proposed = {**self.data, "events": [*self.data["events"], event]}
        if journal_bytes(proposed) > SQL_JOURNAL_MAX:
            event["stderr"] = ""
            event["stderr_truncated"] = event.get("stderr_bytes", 0) > 0
            base.require(journal_bytes({**self.data,"events":[*self.data["events"],event]})
                         <= SQL_JOURNAL_MAX,"ci_sql_journal_bound")
            self.data["events"].append(event)
            raise restore.RestoreFailure("ci_sql_journal_bound")
        self.data["events"].append(event)

    def require_room(self):
        # Reserve one complete bounded failure before starting another SQL/client step.
        base.require(len(self.data["events"])<SQL_EVENTS_MAX
                     and journal_bytes(self.data)<=SQL_JOURNAL_MAX-4608,
                     "ci_sql_journal_bound")

    def observer(self, stage, operation, ordinal=None, payload=None):
        def observe(*, returncode, stderr, stderr_bytes, error):
            event = {"stage": stage, "operation": operation, "database_ordinal": ordinal,
                     "returncode": returncode, "sqlstate": restore._component_sqlstate(stderr),
                     "stderr_bytes": stderr_bytes, "synthetic_stderr": stderr}
            if payload is not None:
                event.update(input_bytes=len(payload), input_sha256=hashlib.sha256(payload).hexdigest())
            if error is not None:
                event["command_error"] = base.error_facts(error).get("error_code",type(error).__name__)
                event.update(base.error_facts(error))
            self.record(event)
        return observe


def run_isolated_cases(cases, *, execute, cleanup, capacity, outcomes, on_failure=None):
    """Continue only after exact owned cleanup/absence and fresh reserve checks."""
    blocked = False
    for index, case in enumerate(cases):
        failure = None
        try:
            execute(case)
        except Exception as error:
            failure = error
            if on_failure is not None:
                on_failure(case,error)
            outcomes.setdefault(case, {}).update(expectation="failed", **base.error_facts(error))
            blocked = True
        try:
            cleanup(case)
            capacity()
            if failure is not None and getattr(failure, "error_code", "") in {
                    "ci_sql_journal_bound", "ci_component_deadline", "ci_component_reserve",
                    "diagnostic_deadline", "diagnostic_production_reserve_breached", "diagnostic_storage_binding_changed"}:
                raise failure
            outcomes.setdefault(case, {})["owned_cleanup_and_reserve_verified"] = True
        except Exception as error:
            if on_failure is not None:
                on_failure(case,error)
            outcomes.setdefault(case, {}).update(owned_cleanup_and_reserve_verified=False,
                                                isolation_error=base.error_facts(error))
            for remaining in cases[index + 1:]:
                outcomes[remaining] = {"status": "not_run_unsafe", "reason": "owned_cleanup_or_reserve_unverified"}
            raise
    return not blocked


def fit_receipt_diagnostics(receipt, diagnostics):
    """Reserve the retained writer's final stage; only redundant rolling events trim."""
    diagnostics.bounded()
    while len(json.dumps(receipt,sort_keys=True,separators=(",", ":")).encode("ascii")) > base.TEXT_MAX-512:
        events=diagnostics.data["events"]
        base.require(bool(events),"ci_receipt_fixed_facts_bound")
        events.pop(0)
        diagnostics.data["events_dropped"]+=1


def reviewed_ci(environment, now=None):
    now = now or datetime.now(UTC)
    base.require(environment.get("GITHUB_ACTIONS") == "true"
        and environment.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
        and environment.get("GITHUB_REF") == ACTIVATION_REF and environment.get("GITHUB_RUN_ATTEMPT") == "1",
        "ci_exact_component_activation_required")
    base.require(environment.get("MAX_INCREMENTAL_USD") == "0" and environment.get("REVIEWED_PLAN") == "GitHubFree"
        and environment.get("REVIEWED_ZERO_USD_STOP_USAGE") == "true"
        and re.fullmatch(r"[0-9a-f]{64}", environment.get("PARENT_REVIEW_SHA256", "")), "ci_parent_zero_cost_review_required")
    try:
        reviewed = datetime.fromisoformat(environment.get("BUDGET_REVIEW_UTC", "").replace("Z", "+00:00"))
        minutes = Decimal(environment.get("FREE_MINUTES_REMAINING", ""))
        storage = environment.get("RESERVED_ARTIFACT_BYTES", "")
        valid = reviewed.tzinfo is not None and 0 <= (now-reviewed).total_seconds() <= 6*3600
        valid = valid and minutes.is_finite() and 15 <= minutes <= 2000
        valid = valid and re.fullmatch(r"[0-9]{1,18}",storage) is not None and int(storage)>=128*1024
    except (ValueError, InvalidOperation, TypeError):
        valid = False
    base.require(valid, "ci_reviewed_component_allowance_required")
    return {"parent_review_sha256":environment["PARENT_REVIEW_SHA256"], "reviewed_at":reviewed.isoformat(),
        "reviewed_minutes":str(minutes),"reserved_artifact_bytes":int(storage),"worst_job_minutes":15,"max_incremental_usd":0,
        "stop_usage_zero_usd":True,"current_billing_api_read":False}


def plan():
    return {"schema":"costflow.synthetic_components_ci_plan.v1", "proposal_default_disabled":True,
        "runner":"ubuntu-24.04 standard x64", "jobs":1,"job_timeout_minutes":15,
        "work_deadline_seconds":WORK_SECONDS,"owned_cleanup_reserve_seconds":CLEANUP_SECONDS,
        "image":IMAGE,"image_id":IMAGE_ID,"pull_attempts_at_most":1,"pull_timeout_seconds":240,
        "maximum_active_pg_containers":1,"pg_cpus":1,"pg_memory_mib":768,"pgdata_tmpfs_mib":256,
        "file_tmpfs_mib":8,"source_and_target_network":"none","published_ports":0,
        "minimum_available_memory_bytes":4*GIB,"minimum_root_free_bytes":10*GIB,
        "root_reserve_bytes":4*GIB,"maximum_observed_root_growth_bytes":4*GIB,
        "fixture_databases":2,"source_databases":SOURCE_DATABASES,"source_template":"template0",
        "bootstrap_database_seeded_or_data_dumped":False,"bootstrap_schema_only_dump":True,
        "maximum_toc_bytes":TOC_MAX,"maximum_toc_summary_bytes":TOC_SUMMARY_MAX,
        "fixture_rows_per_database":37,"maximum_dump_bytes":8*MIB,
        "maximum_receipt_bytes":base.TEXT_MAX,"maximum_sql_journal_bytes":SQL_JOURNAL_MAX,"maximum_result_bytes":128*1024,"retention_days":1,
        "maximum_delivery_manifest_bytes":DELIVERY_MAX,"result_delivery_independent_of_qualification":True,
        "cases":["components_positive","corrupt_secondary_dump","late_primary_oracle_drift"],
        "old_single_database_lane_invoked":False,"production_inputs_allowed":False,
        "production_pgdata_limit_defined":False,"incremental_spend_usd":0}


def checked_source_baseline(raw):
    baseline = json.loads(raw)
    base.require(type(baseline) is dict and baseline == {"extensions":["plpgsql"],"schemas":["public"],
                 "event_triggers":0,"relations":0,"routines":0,"types":0}
                 and all(type(baseline[key]) is int for key in ("event_triggers","relations","routines","types")),
                 "ci_source_template0_not_clean")
    return baseline


def summarize_toc(raw):
    """Fixed synthetic/public image metadata only; never dump SQL or data rows."""
    base.require(0<len(raw)<=TOC_MAX,"ci_dump_toc_bound")
    lines=raw.decode("utf-8").splitlines()
    entries=[line for line in lines if re.match(r"^[0-9]+; ",line)]
    matching={key:[line for line in entries if re.fullmatch(pattern,line)] for key,pattern in TOC_GRAPHQL_PATTERNS.items()}
    selected=[line for rows in matching.values() for line in rows]
    base.require(len(selected)<=8 and all(len(line.encode())<=256 for line in selected),"ci_dump_toc_selection_bound")
    summary={"toc_bytes":len(raw),"toc_sha256":hashlib.sha256(raw).hexdigest(),"entry_count":len(entries),
        **{key:len(rows) for key,rows in matching.items()},"selected_public_graphql_entries":selected,
        "sql_or_data_rows_recorded":False}
    base.require(journal_bytes(summary)<=TOC_SUMMARY_MAX,"ci_dump_toc_summary_bound")
    return summary


def validate_source_catalog(catalog):
    base.require(type(catalog) is dict and set(catalog)=={"extension","routine_count","routines"}
        and journal_bytes(catalog)<=4096 and type(catalog["routine_count"]) is int
        and 0<=catalog["routine_count"]<=8,"receipt_bootstrap_catalog_rejected")
    extension=catalog["extension"]
    if extension is not None:
        base.require(type(extension) is dict and set(extension)=={"name","version","owner"}
            and extension["name"]=="pg_graphql" and type(extension["version"]) is str
            and restore.EXTENSION_VERSION_RE.fullmatch(extension["version"])
            and type(extension["owner"]) is str and restore.DATABASE_RE.fullmatch(extension["owner"]),
            "receipt_bootstrap_catalog_rejected")
    rows=catalog["routines"]
    base.require((rows is None and catalog["routine_count"]==0)
        or (type(rows) is list and len(rows)==catalog["routine_count"] and len(rows)>0),"receipt_bootstrap_catalog_rejected")
    for row in rows or []:
        base.require(type(row) is dict and set(row)=={"arguments","owner","extension"}
            and type(row["arguments"]) is str and 0<len(row["arguments"].encode())<=256
            and not re.search(r"[\x00-\x1f\x7f]",row["arguments"])
            and type(row["owner"]) is str and restore.DATABASE_RE.fullmatch(row["owner"])
            and (row["extension"] is None or (type(row["extension"]) is str
                and restore.EXTENSION_NAME_RE.fullmatch(row["extension"]))),"receipt_bootstrap_catalog_rejected")


def validate_toc_summary(summary,*,complete):
    base.require(type(summary) is dict and (set(summary)==TOC_FIELDS|TOC_DUMP_FIELDS
        or (not complete and set(summary)==TOC_FIELDS)) and journal_bytes(summary)<=TOC_SUMMARY_MAX,
        "receipt_toc_summary_rejected")
    for key,minimum,maximum in (("toc_bytes",1,TOC_MAX),("entry_count",0,TOC_MAX),
            *((key,0,8) for key in TOC_GRAPHQL_PATTERNS)):
        base.require(type(summary[key]) is int and minimum<=summary[key]<=maximum,"receipt_toc_summary_rejected")
    base.require(type(summary["toc_sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}",summary["toc_sha256"])
        and summary["sql_or_data_rows_recorded"] is False,"receipt_toc_summary_rejected")
    if TOC_DUMP_FIELDS<=set(summary):
        base.require(type(summary["dump_bytes"]) is int and 0<summary["dump_bytes"]<=8*MIB
            and type(summary["dump_sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}",summary["dump_sha256"]),
            "receipt_toc_summary_rejected")
    selected=summary["selected_public_graphql_entries"]
    base.require(type(selected) is list and len(selected)<=8 and all(type(line) is str and len(line.encode())<=256 for line in selected),
                 "receipt_toc_summary_rejected")
    counts={key:sum(bool(re.fullmatch(pattern,line)) for line in selected) for key,pattern in TOC_GRAPHQL_PATTERNS.items()}
    base.require(sum(counts.values())==len(selected) and len(selected)<=summary["entry_count"]
        and all(summary[key]==count for key,count in counts.items()),"receipt_toc_summary_rejected")


def descriptor(path):
    raw = path.read_bytes()
    return {"path":str(path),"bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()}


def artifact(state, name, raw):
    path = state/name
    fd = os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd,raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    return descriptor(path)


def persist_component_plan(state,name,value):
    # The native partial-failure case must first restore postgres, then _supabase.
    base.require(tuple(value["databases"])==("postgres","_supabase"),"ci_component_database_order")
    return artifact(state,name,(json.dumps(value,separators=(",",":"))+"\n").encode())


def build_components(state, dumps, raw_globals, oracle_outputs):
    """Only hardcoded synthetic bytes; no external file/DSN/data input interface."""
    def covered(value):
        return {key:value[key] for key in ("sha256","bytes")}|{"readback_verified":True}
    def oracle(name):
        source = artifact(state,name+"-source-oracle.json",oracle_outputs[name])
        sql = GLOBAL_ORACLE if name=="globals" else DB_ORACLE
        return {"sql":artifact(state,name+"-oracle.sql",sql.encode()),
            "expected_stdout_sha256":source["sha256"],"source_sha256":source["sha256"]}, source
    global_oracle,_ = oracle("globals")
    oracles, sources, archives, inventory = {}, {}, {}, []
    for name in dumps:
        oracles[name],sources[name] = oracle(name)
    for component in ("files","configuration","attachments"):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream,mode="w",format=tarfile.USTAR_FORMAT) as archive:
            for name,directory,raw,mode in (("settings",True,b"",0o750),
                    ("settings/fixture.conf",False,("synthetic-"+component+"\n").encode(),0o600)):
                member = tarfile.TarInfo(name)
                member.type = tarfile.DIRTYPE if directory else tarfile.REGTYPE
                member.size,member.uid,member.gid,member.mode = len(raw),998,998,mode
                archive.addfile(member,None if directory else io.BytesIO(raw))
                inventory.append({"component":component,"name":name,"directory":directory,"bytes":len(raw),
                    "uid":998,"gid":998,"mode":mode,"sha256":hashlib.sha256(raw).hexdigest()})
        archives[component] = artifact(state,component+".tar",stream.getvalue())
    images = artifact(state,"synthetic-images.json",json.dumps({"image":IMAGE,"image_id":IMAGE_ID}).encode())
    coverage = json.loads((ROOT/"docs/recovery_coverage_manifest.template.json").read_bytes())
    now = datetime.now(UTC).isoformat()
    coverage.update(source_fingerprint_sha256="1"*64)
    coverage["capture"].update(started_at=now,completed_at=now,all_writers_quiesced=True,
        scope_inventory_sha256="2"*64,quiescence_readback_sha256="3"*64)
    coverage["databases"] = {name:covered(value) for name,value in dumps.items()}
    coverage["components"] = {name:covered(value) for name,value in archives.items()}
    coverage["components"].update(globals=covered(raw_globals),image_inventory=covered(images),business_oracle=covered(sources["postgres"]))
    coverage["services"] = {name:{"reference":IMAGE,"image_id":IMAGE_ID} for name in coverage["services"]}
    coverage["oracle"].update(independently_captured=True,canonical_snapshot_sha256="4"*64,business_manifest_sha256=sources["postgres"]["sha256"])
    # Coverage transfer/custody assertions are explicitly synthetic; no transfer occurs.
    coverage["private_transfer"].update(destination="existing_onedrive",owner_selection_sha256="5"*64,
        client_side_encrypted=True,separate_key_custody=True,ciphertext={"sha256":"6"*64,"bytes":1,"readback_verified":True})
    coverage["retention"].update(existing_policy_sha256="7"*64,max_bytes=MIB,max_days=1,quota_verified=True)
    reconciled = artifact(state,"globals.reconciled.sql",GLOBALS.encode())
    result = {"schema":"costflow.restore_components.v1","source_fingerprint_sha256":"1"*64,
        "canonical_snapshot_sha256":"4"*64,"business_manifest_sha256":sources["postgres"]["sha256"],
        "globals":{"raw":raw_globals,"reconciled_sql":reconciled,"oracle":global_oracle},"databases":{},
        "archives":archives,"file_inventory":sorted(inventory,key=lambda row:(row["component"],row["name"])),
        "file_tmpfs_mib":8,"maximum_expanded_file_bytes":MIB,"restored_pgdata_peak_bytes":256*MIB,
        "independent_oracles":True,"bootstrap_mapping_review_sha256":"8"*64,"target_adaptation_sha256":"9"*64}
    for name,value in dumps.items():
        sequence = artifact(state,name+"-sequences.json",json.dumps({"schema":"costflow.fenced_sequence_values.v1","database":name,
            "sequences":[{"schema":"public","name":"fixture_sequence","last_value":41,"is_called":False}]}).encode())
        result["databases"][name] = {"target":"costflow_restore_"+name.lstrip("_"),"dump":value,
            "metadata_sql":artifact(state,name+"-metadata.sql",DB_METADATA.encode()),"oracle":oracles[name],"sequence_values":sequence}
    return result,coverage


def validate(output):
    path=output/"receipt.json"
    base.require(path.is_file() and not path.is_symlink() and 0<path.stat().st_size<=base.TEXT_MAX,"receipt_bound")
    return validate_record(path.read_bytes())


def validate_record(raw):
    base.require(0<len(raw)<=base.TEXT_MAX,"receipt_bound")
    record=json.loads(raw)
    base.require(type(record) is dict,"receipt_scope")
    base.require(record.get("schema")=="costflow.synthetic_components_ci_receipt.v2"
        and record.get("status") in {"passed","blocked","cleanup_incomplete"}
        and all(record.get(key) is False for key in ("production_backup_restore_qualified","full_stack_qualified","production_data_used")),"receipt_scope")
    if record["status"]=="passed":
        base.require(record.get("owned_container_cleanup") is True
            and all(record.get("checks",{}).get(key) is True for key in CHECKS)
            and all(record.get("cases",{}).get(case,{}).get("expectation")=="passed"
                    and record["cases"][case].get("owned_cleanup_and_reserve_verified") is True for case in plan()["cases"]),"receipt_complete")
        baselines=record.get("source_fixture_baselines",{})
        base.require(set(baselines)==set(SOURCE_DATABASES),"receipt_clean_sources_required")
        for value in baselines.values():
            checked_source_baseline(json.dumps(value))
        base.require(set(record.get("dump_toc_summaries",{}))=={"bootstrap",*SOURCE_DATABASES}
            and "bootstrap_graphql_catalog" in record,"receipt_source_metadata_required")
    if "bootstrap_graphql_catalog" in record:
        validate_source_catalog(record["bootstrap_graphql_catalog"])
    base.require(type(record.get("dump_toc_summaries",{})) is dict
        and set(record.get("dump_toc_summaries",{}))<={"bootstrap",*SOURCE_DATABASES},"receipt_source_metadata_required")
    for logical,summary in record.get("dump_toc_summaries",{}).items():
        validate_toc_summary(summary,complete=record["status"]=="passed")
        if record["status"]=="passed" and logical in SOURCE_DATABASES:
            base.require(summary["graphql_wrapper_definition_count"]==summary["graphql_wrapper_acl_count"]
                ==summary["pg_graphql_extension_count"]==0,"receipt_clean_fixture_graphql_in_dump")
    journal=record.get("sql_journal",{})
    base.require(journal.get("schema")=="costflow.synthetic_sql_journal.v1"
        and len(journal.get("events",[]))<=SQL_EVENTS_MAX
        and journal_bytes(journal)<=SQL_JOURNAL_MAX,"receipt_sql_journal_bound")
    for event in journal["events"]:
        base.require(event.get("case") in {"source",*plan()["cases"]}
            and all(re.fullmatch(r"[a-z_]{1,48}",event.get(key,"")) for key in ("stage","operation"))
            and (event.get("returncode") is None or type(event["returncode"]) is int)
            and (event.get("sqlstate") is None or re.fullmatch(r"[0-9A-Z]{5}",event["sqlstate"]))
            and len(event.get("stderr","").encode())<=4096,"receipt_sql_operation_contract")
    return record


def preserve_receipt(output,evidence_output,*,source_commit=None,source_tree=None,environment=None):
    """Deliver bounded synthetic bytes independently of the qualification verdict."""
    environment=os.environ if environment is None else environment
    base.require(output.is_absolute() and evidence_output.is_absolute()
        and output.parent==evidence_output.parent and output.name=="components-recovery-receipt"
        and evidence_output.name=="components-recovery-evidence"
        and not output.is_relative_to(ROOT) and ".." not in output.parts,"receipt_delivery_paths")
    owner=ROOT.stat()
    namespace_root_owner=os.stat("/").st_uid
    trusted_owners={0,os.geteuid(),owner.st_uid,namespace_root_owner}
    def bind_directory(path,stack):
        # Hold every ancestor; links, replacement and writable owners fail closed.
        bindings=[]
        visited=Path("/")
        descriptor=os.open("/",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        stack.callback(os.close,descriptor)
        for component in (None,*path.parts[1:]):
            parent=descriptor
            if component is not None:
                visited/=component
                descriptor=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=parent)
                stack.callback(os.close,descriptor)
            info=os.fstat(descriptor)
            sticky_tmp=visited==Path("/tmp") and info.st_uid==namespace_root_owner and bool(info.st_mode&stat.S_ISVTX)
            base.require(info.st_uid in trusted_owners and (not info.st_mode&0o022 or sticky_tmp),"receipt_directory_permissions")
            bindings.append((parent,component,descriptor,directory_identity(info)))
        def recheck():
            for parent,component,fd,identity in bindings:
                base.require(directory_identity(os.fstat(fd))==identity
                    and (component is None or directory_identity(os.stat(component,dir_fd=parent,follow_symlinks=False))==identity),
                    "receipt_directory_changed")
        recheck()
        return descriptor,recheck
    def error_facts(error):
        facts=base.error_facts(error)
        if isinstance(error,json.JSONDecodeError):
            facts.update(json_line=error.lineno,json_column=error.colno,json_position=error.pos)
        return facts
    raw=None
    metadata={"schema":"costflow.synthetic_components_delivery.v1","receipt_available":False,
        "original_bytes_observed":None,"captured_bytes":0,"captured_sha256":None,
        "receipt_truncated":False,"source_file_changed":False,"native_components_qualified":False,
        "production_backup_restore_qualified":False,"full_stack_qualified":False}
    outcomes={key:environment.get(key,"unknown") for key in ("QUALIFICATION_OUTCOME","RECEIPT_VALIDATION_OUTCOME")}
    metadata.update({key.lower():value if value in {"success","failure","cancelled","skipped"} else "unknown"
        for key,value in outcomes.items()})
    with ExitStack() as destination:
        parent,parent_recheck=bind_directory(evidence_output.parent,destination)
        os.mkdir(evidence_output.name,mode=0o700,dir_fd=parent)  # Never reuse old staging.
        created=os.stat(evidence_output.name,dir_fd=parent,follow_symlinks=False)
        base.require(stat.S_ISDIR(created.st_mode) and created.st_uid==os.geteuid()
            and stat.S_IMODE(created.st_mode)==0o700,"receipt_delivery_created_directory")
        stage=os.open(evidence_output.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=parent)
        destination.callback(os.close,stage)
        stage_identity=directory_identity(created)
        base.require(directory_identity(os.fstat(stage))==stage_identity,"receipt_delivery_directory_changed")
        def stage_recheck():
            parent_recheck()
            base.require(directory_identity(os.fstat(stage))==stage_identity
                and directory_identity(os.stat(evidence_output.name,dir_fd=parent,follow_symlinks=False))==stage_identity,
                "receipt_delivery_directory_changed")
        stage_recheck()
        try:
            with ExitStack() as source:
                directory,source_recheck=bind_directory(output,source)
                fd=os.open("receipt.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directory)
                source.callback(os.close,fd)
                before=os.fstat(fd)
                metadata["original_bytes_observed"]=before.st_size
                base.require(stat.S_ISREG(before.st_mode) and before.st_nlink==1
                    and before.st_uid in {0,os.geteuid(),owner.st_uid} and not before.st_mode&0o022,"receipt_unsafe_file")
                raw=b""
                while len(raw)<=base.TEXT_MAX:
                    chunk=os.read(fd,base.TEXT_MAX+1-len(raw))
                    if not chunk:
                        break
                    raw+=chunk
                metadata["receipt_truncated"]=before.st_size>base.TEXT_MAX or len(raw)>base.TEXT_MAX
                try:
                    source_recheck()
                    identity=restore._diagnostic_file_identity(before)
                    base.require(identity==restore._diagnostic_file_identity(os.fstat(fd))
                        ==restore._diagnostic_file_identity(os.stat("receipt.json",dir_fd=directory,follow_symlinks=False)),
                        "receipt_changed_during_capture")
                except Exception:
                    metadata["source_file_changed"]=True
                    raise
                base.require(len(raw)==min(before.st_size,base.TEXT_MAX+1),"receipt_incomplete_capture")
        except Exception as error:
            metadata["capture_error"]=error_facts(error)
        if raw is not None:
            raw=raw[:base.TEXT_MAX]
            metadata.update(receipt_available=True,captured_bytes=len(raw),captured_sha256=hashlib.sha256(raw).hexdigest())
            try:
                base.require(not metadata["receipt_truncated"] and "capture_error" not in metadata,"receipt_bound")
                record=validate_record(raw)
                metadata["receipt_validation"]="passed"
                metadata["receipt_status"]=record["status"]
                identity=all(type(value) is str and re.fullmatch(r"[0-9a-f]{40}",value)
                    for value in (source_commit,source_tree)) and (record.get("source_commit"),record.get("source_tree"))==(source_commit,source_tree)
                metadata["source_identity_matches"]=bool(identity)
                metadata["native_components_qualified"]=bool(identity and record["status"]=="passed"
                    and all(value=="success" for value in outcomes.values()))
            except Exception as error:
                metadata.update(receipt_validation="rejected",validation_error=error_facts(error))
        else:
            metadata["receipt_validation"]="unavailable"
        encoded=(json.dumps(metadata,sort_keys=True,separators=(",", ":"))+"\n").encode("ascii")
        base.require(len(encoded)<=DELIVERY_MAX and len(encoded)+(len(raw) if raw is not None else 0)<=128*1024,"receipt_delivery_bound")
        for name,payload in (("receipt.json",raw),("delivery.json",encoded)):
            if payload is None:
                continue
            stage_recheck()
            fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=stage)
            with os.fdopen(fd,"wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fchmod(handle.fileno(),0o600)
                os.fchown(handle.fileno(),owner.st_uid,owner.st_gid)
                os.fsync(handle.fileno())
        stage_recheck()
        os.fchown(stage,owner.st_uid,owner.st_gid)
        stage_identity=directory_identity(os.fstat(stage))
        os.fsync(stage)
        stage_recheck()
    return metadata


def cleanup_owned_name(runner,name,run_id,dump_sha256):
    """Reuse exact helper identity/removal; Docker discovery must return full ID."""
    query=["docker","ps","-aq","--no-trunc","--filter","name=^/"+name+"$"]
    found=restore._run(runner,query,timeout=10)
    base.require(found.returncode==0,"ci_cleanup_query_failed")
    cid=(found.stdout or "").strip()
    if not cid:
        return
    base.require(re.fullmatch(r"[0-9a-f]{64}",cid) is not None,"ci_cleanup_full_owned_id_required")
    restore._verify_container_identity(runner=runner,container_id=cid,container_name=name,image_id=IMAGE_ID,
        run_id=run_id,dump_sha256=dump_sha256,timeout=10)
    base.require(restore._run(runner,["docker","rm","--force",cid],timeout=10).returncode==0,"ci_owned_cleanup_failed")
    absent=restore._run(runner,query,timeout=10)
    base.require(absent.returncode==0 and not (absent.stdout or "").strip(),"ci_owned_absence_failed")


def run(args):
    receipt={"schema":"costflow.synthetic_components_ci_receipt.v2","status":"blocked","plan":plan(),"checks":{},
        "production_backup_restore_qualified":False,"full_stack_qualified":False,"production_data_used":False,
        "owned_container_cleanup":False,"image_pull_attempts":0,"offhost_transfer_performed":False,
        "coverage_transfer_assertions_are_synthetic":True,"coverage_service_bindings_are_synthetic":True,
        "cases":{case:{"status":"not_run_setup_failed","reason":"source_setup_not_completed"} for case in plan()["cases"]}}
    diagnostics=base.Diagnostics(receipt)
    journal=SQLJournal(receipt)
    sql_context=None
    context={"output":None,"written":False}
    expected={}
    deadline=time.monotonic()+WORK_SECONDS
    cleanup_mode=False
    original=restore._diagnostic_run
    try:
        diagnostics.stage("parent_component_review")
        receipt["allowance"]=reviewed_ci(os.environ)
        base.require(os.getuid()==os.geteuid()==0,"ci_ephemeral_root_required")
        git=["git","-c","safe.directory="+str(ROOT),"-C",str(ROOT)]
        base.require(re.fullmatch(r"[0-9a-f]{40}",args.source_commit or "") and re.fullmatch(r"[0-9a-f]{40}",args.source_tree or ""),"ci_frozen_source_required")
        base.require(subprocess.check_output([*git,"rev-parse","HEAD"],timeout=10).decode().strip()==args.source_commit
            and subprocess.check_output([*git,"rev-parse","HEAD^{tree}"],timeout=10).decode().strip()==args.source_tree
            and not subprocess.check_output([*git,"status","--porcelain"],timeout=10).strip(),"ci_source_identity")
        output=args.output.absolute()
        base.require(not output.exists() and output.resolve()==output and not output.is_relative_to(ROOT),"ci_new_output_required")
        output.mkdir(mode=0o700)
        context["output"]=output
        private=Path(tempfile.mkdtemp(prefix="components-ci-",dir=output))
        config=private/"docker-config"
        config.mkdir(mode=0o700)
        receipt.update(source_commit=args.source_commit,source_tree=args.source_tree)
        memory,initial_free,_=restore._diagnostic_capacity()
        base.require(memory>=4*GIB and initial_free>=10*GIB,"ci_initial_headroom")

        def capacity():
            base.require(time.monotonic()<deadline,"ci_component_deadline")
            if not cleanup_mode:
                journal.require_room()
                memory,free,_=restore._diagnostic_capacity()
                base.require(memory>=2*GIB and free>=4*GIB and initial_free-free<=4*GIB,"ci_component_reserve")
        def docker(command,**kwargs):
            capacity()
            argv=["docker","--config",str(config),"--host","unix:///var/run/docker.sock",*command[1:]]
            kwargs.update(env={"PATH":"/usr/bin:/bin","LANG":"C","LC_ALL":"C"},timeout=min(kwargs.get("timeout",10),max(.1,deadline-time.monotonic())))
            tool=command_tool(command)
            extra=None
            if tool=="psql":
                if "--set=VERBOSITY=verbose" not in argv:
                    argv.insert(argv.index("psql")+1,"--set=VERBOSITY=verbose")
                extra=journal.observer(*(sql_context or ("source","verify_restore_role",None,None)))
            elif tool=="createdb":
                extra=journal.observer(*(sql_context or ("source","create_source_database",None,None)))
            elif tool=="pg_restore" and sql_context is not None:
                extra=journal.observer(*sql_context)
            basic=diagnostics.observer(tool,command_operation(command))
            def observe(**facts):
                basic(**facts)
                if extra is not None:
                    extra(**facts)
            return original(argv,private_dir=private,check_capacity=capacity,synthetic_observer=observe,**kwargs)
        def scalar(cid,database,sql,*,stage,operation,ordinal=None):
            nonlocal sql_context
            payload=sql.encode()
            command=["docker","exec","-i",cid,"psql","-U",restore.RESTORE_ROLE,"-d",database,"-AtX","--quiet",
                "--set=ON_ERROR_STOP=1","--set=VERBOSITY=verbose","--single-transaction","--file=-"]
            sql_context=(stage,operation,ordinal,payload)
            try:
                result=restore._run(docker,command,timeout=30,input_data=payload)
            finally:
                sql_context=None
            base.require(result.returncode==0,"ci_synthetic_sql_failed")
            return (result.stdout or "").encode()
        def stream_diagnostics(operation,ordinal=None):
            class StreamDiagnostics:
                stage=diagnostics.stage
                fail=diagnostics.fail
                def observer(self,tool):
                    basic=diagnostics.observer(tool)
                    extra=journal.observer("source",operation,ordinal)
                    def observe(**facts):
                        basic(**facts)
                        extra(**facts)
                    return observe
            return StreamDiagnostics()
        def dump_toc(cid,path,*,operation,ordinal=None):
            nonlocal sql_context
            base.require(0<path.stat().st_size<=8*MIB,"ci_synthetic_dump_bound")
            payload=path.read_bytes()
            sql_context=("source",operation,ordinal,payload)
            try:
                result=restore._run(docker,["docker","exec","-i",cid,"/usr/bin/pg_restore","--list"],
                                    timeout=30,input_data=payload)
            finally:
                sql_context=None
            base.require(result.returncode==0,"ci_dump_toc_client_failed")
            summary=summarize_toc((result.stdout or "").encode())
            summary.update(dump_bytes=len(payload),dump_sha256=hashlib.sha256(payload).hexdigest())
            validate_toc_summary(summary,complete=True)
            return summary
        def absent(name):
            found=restore._run(docker,["docker","ps","-aq","--filter","name=^/"+name+"$"],timeout=10)
            base.require(found.returncode==0 and not found.stdout.strip(),"ci_owned_absence_failed")

        with ExitStack() as bindings:
            paths=base.FixturePaths.create(diagnostics.stage,creation=receipt.setdefault("synthetic_fixture_creation",{}))
            bindings.enter_context(base.fixture_binding(paths))
            state=paths.state
            receipt["synthetic_fixture_path_binding"]=paths.record()
            backing=restore._run(docker,["docker","info","--format","{{json .}}"],timeout=10)
            info=json.loads(backing.stdout)
            base.require(backing.returncode==0 and info["Driver"] in {"overlay2","overlayfs"} and info["DockerRootDir"]=="/var/lib/docker","ci_docker_backing_profile")
            image=restore._run(docker,["docker","image","inspect","--format","{{.Id}}",IMAGE],timeout=10)
            if image.returncode:
                receipt["image_pull_attempts"]=1
                base.require(restore._run(docker,["docker","pull","--quiet","--platform","linux/amd64",IMAGE],timeout=240).returncode==0,"ci_single_pull_failed")
            base.require(restore._image_provenance(runner=docker,image=IMAGE,timeout=10)[0]==IMAGE_ID,"ci_exact_image_id")
            receipt["checks"]["exact_image_id"]=True
            defaults=state/"image-defaults"
            defaults.mkdir(mode=0o700)
            for relative,digest in restore.SUPABASE_IMAGE_DEFAULTS.items():
                raw=(ROOT/"deployment/server-reference/vendor/supabase/pg15-image-defaults"/relative).read_bytes()
                base.require(hashlib.sha256(raw).hexdigest()==digest,"ci_public_defaults_hash")
                path=defaults/relative
                path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                path.write_bytes(raw)
                path.chmod(0o644)
            startup_hash=restore._diagnostic_startup_digest(["docker-entrypoint.sh","postgres","-D","/etc/postgresql"])
            startup=restore._diagnostic_startup(runner=docker,budget={"image":IMAGE,"image_startup_sha256":startup_hash,"timeout_seconds":180})
            marker=artifact(state,"source-marker.dump",b"PGDMP-synthetic-startup-marker")
            source_id="20261004t000000z-components-source"
            source_name=restore.CONTAINER_PREFIX+source_id
            absent(source_name)
            expected[source_name]=(source_id,marker["sha256"])
            cid=restore._create_container(runner=docker,dump_path=Path(marker["path"]),dump_sha256=marker["sha256"],image=IMAGE,
                container_name=source_name,run_id=source_id,password="synthetic-fixture-only-password",timeout=10,
                memory_mib=768,cpus=1,network_none=True,pgdata_tmpfs_mib=256,diagnostic_startup_argv=startup,
                diagnostic_image_defaults=restore._diagnostic_image_defaults(IMAGE))
            restore._verify_container_identity(runner=docker,container_id=cid,container_name=source_name,image_id=IMAGE_ID,run_id=source_id,dump_sha256=marker["sha256"],timeout=10)
            restore._verify_resource_limits(runner=docker,container_id=cid,memory_mib=768,cpus=1,timeout=10,log_none=True)
            profile={"image":IMAGE,"pgdata_tmpfs_mib":256,"timeout_seconds":180,"image_startup_sha256":startup_hash}
            restore._verify_diagnostic_isolation(runner=docker,container_id=cid,dump_path=Path(marker["path"]),budget=profile,timeout=10)
            restore._wait_ready(runner=docker,container_id=cid,database="postgres",timeout=5,sleeper=time.sleep,log_none=True)
            restore._verify_restore_role(runner=docker,container_id=cid,database="postgres",timeout=10)
            bootstrap=json.loads(scalar(cid,"postgres",BOOTSTRAP_GRAPHQL_SQL,stage="source",operation="capture_bootstrap_graphql"))
            base.require(bootstrap["routine_count"]<=8 and journal_bytes(bootstrap)<=4096,"ci_bootstrap_graphql_bound")
            validate_source_catalog(bootstrap)
            receipt["bootstrap_graphql_catalog"]=bootstrap
            bootstrap_dump=state/"bootstrap-schema-only.dump"
            base.fixture_stream(["/usr/bin/docker","--config",str(config),"--host","unix:///var/run/docker.sock","exec",cid,
                "/usr/bin/pg_dump","-U",restore.RESTORE_ROLE,"-d","postgres","-Fc","--schema-only"],bootstrap_dump,
                tool="pg_dump",timeout=30,private=private,capacity=capacity,diagnostics=stream_diagnostics("capture_bootstrap_schema_dump"))
            receipt["dump_toc_summaries"]={"bootstrap":dump_toc(cid,bootstrap_dump,operation="read_bootstrap_dump_toc")}
            scalar(cid,"postgres",GLOBALS,stage="source",operation="seed_globals")
            receipt["source_fixture_baselines"]={}
            for ordinal,(logical,database) in enumerate(SOURCE_DATABASES.items(),1):
                sql_context=("source","create_source_database",ordinal,None)
                try:
                    restore._create_restore_database(runner=docker,container_id=cid,database=database,timeout=10)
                finally:
                    sql_context=None
                receipt["source_fixture_baselines"][logical]=checked_source_baseline(
                    scalar(cid,database,SOURCE_BASELINE_SQL,stage="source",operation="source_clean_baseline",ordinal=ordinal))
                scalar(cid,database,base.SEED+"ALTER TABLE public.fixture OWNER TO synthetic_owner; ALTER SEQUENCE public.fixture_sequence OWNER TO synthetic_owner;\n"+DB_METADATA.replace("{target_database}", '"'+database+'"'),stage="source",operation="seed_database",ordinal=ordinal)
            receipt["checks"]["native_clean_template0_sources"]=True
            capture_started=datetime.now(UTC).isoformat()
            outputs={"globals":scalar(cid,"postgres",GLOBAL_ORACLE,stage="source",operation="capture_globals_oracle")}
            dumps={}
            for ordinal,(logical,database) in enumerate(SOURCE_DATABASES.items(),1):
                outputs[logical]=scalar(cid,database,DB_ORACLE,stage="source",operation="capture_database_oracle",ordinal=ordinal)
                base.require(json.loads(outputs[logical])["rows"]==37,"ci_synthetic_seed_oracle")
                path=state/(logical+".dump")
                base.fixture_stream(["/usr/bin/docker","--config",str(config),"--host","unix:///var/run/docker.sock","exec",cid,
                    "/usr/bin/pg_dump","-U",restore.RESTORE_ROLE,"-d",database,"-Fc"],path,tool="pg_dump",timeout=30,private=private,capacity=capacity,diagnostics=stream_diagnostics("capture_dump",ordinal))
                dumps[logical]=descriptor(path)
                base.require(dumps[logical]["bytes"]<=8*MIB,"ci_synthetic_dump_bound")
                toc=dump_toc(cid,path,operation="read_fixture_dump_toc",ordinal=ordinal)
                receipt["dump_toc_summaries"][logical]=toc
                base.require(toc["graphql_wrapper_definition_count"]==toc["graphql_wrapper_acl_count"]
                    ==toc["pg_graphql_extension_count"]==0,"ci_clean_fixture_graphql_in_dump")
            raw_globals=state/"globals.raw.sql"
            base.fixture_stream(["/usr/bin/docker","--config",str(config),"--host","unix:///var/run/docker.sock","exec",cid,
                "/usr/bin/pg_dumpall","-U",restore.RESTORE_ROLE,"--globals-only"],raw_globals,tool="pg_dump",timeout=30,private=private,capacity=capacity,diagnostics=stream_diagnostics("capture_raw_globals"))
            component,coverage=build_components(state,dumps,descriptor(raw_globals),outputs)
            coverage["capture"].update(started_at=capture_started,completed_at=datetime.now(UTC).isoformat())
            measured=restore._run(docker,["docker","exec",cid,"du","-sb","/var/lib/postgresql/data"],timeout=10)
            base.require(measured.returncode==0 and 0<int(measured.stdout.split()[0])<=256*MIB,"ci_source_pgdata_measurement")
            receipt["observed_source_pgdata_bytes"]=int(measured.stdout.split()[0])
            restore._verify_container_identity(runner=docker,container_id=cid,container_name=source_name,image_id=IMAGE_ID,run_id=source_id,dump_sha256=marker["sha256"],timeout=10)
            base.require(restore._run(docker,["docker","rm","--force",cid],timeout=10).returncode==0,"ci_source_cleanup")
            absent(source_name)
            outcomes=receipt.setdefault("cases",{})
            case_names={}
            def execute_case(case):
                outcomes[case]={"status":"started"}
                journal.case=case
                trial=copy.deepcopy(component)
                trial_coverage=copy.deepcopy(coverage)
                if case=="corrupt_secondary_dump":
                    bad=artifact(state,"corrupt-secondary.dump",b"PGDMP"+b"\0"*24)
                    trial["databases"]["_supabase"]["dump"]=bad
                    trial_coverage["databases"]["_supabase"]={key:bad[key] for key in ("bytes","sha256")}|{"readback_verified":True}
                coverage_path=state/(case+"-coverage.json")
                trial["coverage"]={"path":str(coverage_path),"sha256":base.write_private(coverage_path,trial_coverage)}
                plan_path=state/(case+"-components.json")
                plan_sha=persist_component_plan(state,plan_path.name,trial)["sha256"]
                memory,free,swap=restore._diagnostic_capacity()
                precheck={"schema":"costflow.same_host_restore_resource_observation.v1","status":"resource_observation","restore_admitted":False,
                    "observed_at":datetime.now(UTC).isoformat(),"root":{"available_bytes":free},"memory_bytes":{"MemAvailable":memory,"SwapFree":swap},
                    "local_backup_check":{"selected_daily":{"status":"hash_observation","stat_unchanged":True,"sha256":dumps["postgres"]["sha256"]}}}
                precheck_path=state/(case+"-precheck.json")
                precheck_sha=base.write_private(precheck_path,precheck)
                budget={"schema":"costflow.same_host_components_budget.v1","components_plan_sha256":plan_sha,"instance_id":"lhins-aj1j9uqu",
                    "accepted_decision_reference":"synthetic-only-"+case,"precheck_sha256":precheck_sha,"source_dump_sha256":dumps["postgres"]["sha256"],
                    "decoded_dump_sha256":dumps["postgres"]["sha256"],"decoded_bytes":dumps["postgres"]["bytes"],"decoded_source_binding_reference":"native-synthetic-custom-pg_dump-no-decoder-rerun",
                    "image":IMAGE,"image_id":IMAGE_ID,"image_startup_sha256":startup_hash,"memory_mib":768,"pgdata_tmpfs_mib":256,
                    "production_memory_reserve_bytes":2*GIB,"helper_memory_reserve_bytes":128*MIB,"production_root_reserve_bytes":4*GIB,
                    "additional_root_peak_bytes":dumps["postgres"]["bytes"]+24*MIB,"swap_free_floor_bytes":0,"docker_root_dir":"/var/lib/docker","timeout_seconds":180,
                    "isolated_image_startup_qualification_reference":"native-synthetic-source-this-job","controller_loss_cleanup_qualification_reference":"accepted-native-run37146137477"}
                budget_path=state/(case+"-budget.json")
                budget_sha=base.write_private(budget_path,budget)
                run_id="20261004t000000z-"+case.replace("_","-")
                name=restore.CONTAINER_PREFIX+run_id
                absent(name)
                expected[name]=(run_id,dumps["postgres"]["sha256"])
                case_names[case]=name
                events={"sequence_drift_injections":0,"late_oracle_drift_injected":False,"successful_restore_targets":[]}
                diagnostics.stage(case,"restore_helper")
                def observed(command,*,events=events,case=case,trial=trial,**kwargs):
                    capacity()
                    helper_check=kwargs["check_capacity"]
                    def combined():
                        capacity()
                        helper_check()
                    kwargs["check_capacity"]=combined
                    tool=command_tool(command)
                    basic=diagnostics.observer(tool,command_operation(command))
                    extra=None
                    if tool=="psql" and "--file=-" not in command:
                        operation="aggregate_readback" if command[-1]==restore.DIAGNOSTIC_SQL else "verify_restore_role"
                        extra=journal.observer("target",operation)
                        command=list(command)
                        command.insert(command.index("psql")+1,"--set=VERBOSITY=verbose")
                    def observe(**facts):
                        basic(**facts)
                        if extra is not None:
                            extra(**facts)
                    result=original(command,synthetic_observer=observe,**kwargs)
                    if result.returncode==0 and "exec" in command:
                        if "pg_restore" in command:
                            target=command[command.index("-d")+1]
                            target_cid=exec_parts(command)[0]
                            scalar(target_cid,target,"SELECT pg_catalog.setval('public.fixture_sequence',93,true);",stage="injection",operation="inject_sequence_drift",ordinal=len(events["successful_restore_targets"])+1)
                            events["sequence_drift_injections"]+=1
                            events["successful_restore_targets"].append(target)
                        elif "find" in command and case=="late_primary_oracle_drift" and not events["late_oracle_drift_injected"]:
                            target_cid=exec_parts(command)[0]
                            scalar(target_cid,trial["databases"]["postgres"]["target"],"UPDATE public.fixture SET value='synthetic-late-drift' WHERE id=1;",stage="injection",operation="inject_late_oracle_drift",ordinal=1)
                            events["late_oracle_drift_injected"]=True
                        elif command[-1]==restore.DIAGNOSTIC_SQL and case=="components_positive":
                            target_cid=exec_parts(command)[0]
                            measured=restore._run(docker,["docker","exec",target_cid,"du","-sb","/var/lib/postgresql/data"],timeout=10)
                            base.require(measured.returncode==0 and 0<int(measured.stdout.split()[0])<=256*MIB,"ci_restored_pgdata_measurement")
                            events["observed_restored_pgdata_bytes"]=int(measured.stdout.split()[0])
                    return result
                restore._diagnostic_run=observed
                stream=io.StringIO()
                try:
                    code=restore.main(["--same-host-diagnostic","--dump",dumps["postgres"]["path"],"--budget-json",str(budget_path),
                        "--expected-budget-sha256",budget_sha,"--precheck-json",str(precheck_path),"--restore-components",str(plan_path),
                        "--expected-restore-components-sha256",plan_sha,"--json-out",str(state/(case+"-result.json")),"--apply"],
                        run_id_factory=lambda run_id=run_id:run_id,stdout=stream,synthetic_component_observer=journal.record)
                finally:
                    restore._diagnostic_run=original
                result=json.loads(stream.getvalue())
                outcomes[case]={"exit_code":code,"status":result["status"],"error_code":result.get("error_code"),
                    "components":result.get("components"),"events":events,"cleanup":result["cleanup"],
                    "failure_stage":result.get("failure_stage"),"exception_type":result.get("exception_type"),"errno":result.get("errno"),
                    "component_failure":result.get("component_failure")}
                absent(name)
                base.require(result.get("cleanup")=="passed","ci_component_helper_cleanup")
                if result.get("error_code") in {"diagnostic_deadline","diagnostic_production_reserve_breached","diagnostic_storage_binding_changed","ci_sql_journal_bound"}:
                    raise restore.RestoreFailure(result["error_code"])
                if case=="components_positive":
                    base.require(code==0 and result["components"]["databases"]==2 and result["components"]["file_members"]==6 and events["sequence_drift_injections"]==2,"ci_native_components_positive")
                    receipt["checks"].update(dict.fromkeys(POSITIVE_COMPONENT_CHECKS,True))
                elif case=="corrupt_secondary_dump":
                    base.require(code==2 and result.get("error_code")=="component_database_restore_failed"
                        and events["successful_restore_targets"]==[trial["databases"]["postgres"]["target"]],"ci_native_corrupt_dump_failure")
                    receipt["checks"]["native_pg_restore_failure_cleanup"]=True
                else:
                    base.require(code==2 and result.get("error_code")=="component_independent_oracle_mismatch" and events["late_oracle_drift_injected"],"ci_native_late_oracle_failure")
                    receipt["checks"]["native_late_oracle_failure_cleanup"]=True
                outcomes[case]["expectation"]="passed"
            def cleanup_case(case):
                if case in case_names:
                    name=case_names[case]
                    cleanup_owned_name(docker,name,*expected[name])
                else:
                    # If preparation failed, exact planned name still needs a no-flight readback.
                    absent(restore.CONTAINER_PREFIX+"20261004t000000z-"+case.replace("_","-"))
            all_passed=run_isolated_cases(plan()["cases"],execute=execute_case,cleanup=cleanup_case,
                capacity=capacity,outcomes=outcomes,on_failure=lambda case,error: diagnostics.fail(error))
            if all_passed:
                receipt["status"]="passed"
            else:
                receipt["error_code"]="ci_component_case_expectation_failed"
    except (Exception,KeyboardInterrupt) as error:
        diagnostics.fail(error)
        receipt["error_code"]=getattr(error,"error_code","ci_component_operation_failed")
    finally:
        restore._diagnostic_run=original
        if context["output"] is not None:
            cleanup_mode=True
            deadline=time.monotonic()+CLEANUP_SECONDS
            errors=[]
            for name,(run_id,sha) in expected.items():
                try:
                    cleanup_owned_name(docker,name,run_id,sha)
                except Exception as error:
                    diagnostics.fail(error)
                    errors.append("owned_identity_or_absence_unverified")
            receipt["owned_container_cleanup"]=not errors
            receipt["private_synthetic_files_disposal"]="ephemeral VM teardown; teardown not observed"
            if errors:
                receipt.update(status="cleanup_incomplete",cleanup_errors=errors)
            fit_receipt_diagnostics(receipt,diagnostics)
            base.write_receipt(receipt,diagnostics,context)
    return 0 if receipt["status"]=="passed" else 2


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    group=parser.add_mutually_exclusive_group()
    group.add_argument("--run",action="store_true")
    group.add_argument("--validate-only",action="store_true")
    group.add_argument("--preserve-receipt",action="store_true")
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--output",type=Path)
    parser.add_argument("--evidence-output",type=Path)
    args=parser.parse_args(argv)
    if not args.run and not args.validate_only and not args.preserve_receipt:
        print(json.dumps(plan(),sort_keys=True))
        return 0
    base.require(args.output is not None,"ci_output_required")
    if args.preserve_receipt:
        base.require(args.evidence_output is not None,"ci_evidence_output_required")
        result=preserve_receipt(args.output,args.evidence_output,source_commit=args.source_commit,source_tree=args.source_tree)
        print(json.dumps(result,sort_keys=True))
        return 0
    if args.validate_only:
        validate(args.output)
        print("synthetic components receipt validated")
        return 0
    return run(args)


if __name__=="__main__":
    raise SystemExit(main())
