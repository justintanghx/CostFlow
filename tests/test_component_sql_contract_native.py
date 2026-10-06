"""Opt-in real local PostgreSQL SQL/client contracts; no Docker or production DSN.

Set COSTFLOW_TEST_PG_BIN and COSTFLOW_TEST_PG_SHARE to an existing local install.
Every server is a new private Unix-socket-only synthetic cluster, intrinsically
expires after 180 seconds, and is stopped before another case. This does not
qualify the Supabase PG15 image, OCI isolation, file ownership or production fit.
"""

import copy
import hashlib
import json
import os
import signal
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests import native_same_host_components_recovery as native

restore = native.restore
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
PSQL_FLAGS = ["-AtX", "--quiet", "--set=ON_ERROR_STOP=1", "--set=VERBOSITY=verbose", "--single-transaction", "--file=-"]
OLD_QUERY = b"SELECT json_build_array(rolsuper,rolcanlogin,rolcreaterole,rolcreatedb,rolreplication,rolbypassrls,rolpassword,rolconfig)::text FROM pg_authid WHERE rolname='supabase_admin';"


@pytest.fixture(scope="module")
def real_pg(tmp_path_factory):
    binary, share = os.environ.get("COSTFLOW_TEST_PG_BIN"), os.environ.get("COSTFLOW_TEST_PG_SHARE")
    if not binary or not share:
        pytest.skip("real PostgreSQL bins/share not supplied; mocks are not native SQL evidence")
    root = tmp_path_factory.mktemp("real-component-sql")
    root.chmod(0o700)
    binary, share = Path(binary), Path(share)
    version = subprocess.check_output([str(binary / "postgres"), "--version"], env=ENV, timeout=10).decode().strip()
    evidence = {"schema": "costflow.local_real_sql_contract.v1", "postgres_version": version,
                "psql_version": subprocess.check_output([str(binary / "psql"), "--version"], env=ENV, timeout=10).decode().strip(),
                "transport": "actual local subprocesses and private Unix sockets; Docker argv translated",
                "supabase_pg15_image_qualified": False, "oci_isolation_qualified": False,
                "files_uid_gid_qualified": False, "production_data_used": False, "checks": {}, "clusters": [], "cases": {}}
    @contextmanager
    def cluster(name):
        directory = root / name
        directory.mkdir(mode=0o700)
        data, socket = directory / "data", directory / "socket"
        socket.mkdir(mode=0o700)
        init = subprocess.run([str(binary / "initdb"), "-D", str(data), "-L", str(share), "-U", restore.RESTORE_ROLE,
                               "--no-locale", "--encoding=UTF8", "--auth=trust"], capture_output=True, env=ENV, timeout=30)
        assert init.returncode == 0, init.stderr.decode()
        lifecycle = {"name": name, "listen_addresses": "", "intrinsic_timeout_seconds": 180,
                     "stopped": False, "shared_buffers_mb": 16, "max_connections": 8}
        evidence["clusters"].append(lifecycle)
        with (directory / "server.log").open("wb") as log:
            process = subprocess.Popen(["/usr/bin/timeout", "--signal=TERM", "--kill-after=5s", "180s",
                str(binary / "postgres"), "-D", str(data), "-k", str(socket), "-p", "55439",
                "-c", "listen_addresses=", "-c", "shared_buffers=16MB", "-c", "max_connections=8",
                "-c", "dynamic_library_path=" + str(binary.parent / "lib")],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=ENV, start_new_session=True)
            def client(tool, args, **kwargs):
                return subprocess.run([str(binary / tool), "-h", str(socket), "-p", "55439", *args],
                                      env=ENV, timeout=kwargs.pop("timeout", 20), **kwargs)
            client.command = lambda tool, args: [str(binary / tool), "-h", str(socket), "-p", "55439", *args]
            try:
                for _ in range(100):
                    ready = client("pg_isready", ["-U", restore.RESTORE_ROLE, "-d", "postgres"], capture_output=True)
                    if ready.returncode == 0:
                        break
                    assert process.poll() is None, "real local PostgreSQL exited before readiness"
                    time.sleep(.05)
                assert ready.returncode == 0
                yield client
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                lifecycle["server_exit_code"] = process.wait(timeout=10)
                lifecycle["stopped"] = True
                absent = client("pg_isready", ["-U", restore.RESTORE_ROLE, "-d", "postgres"], capture_output=True)
                lifecycle["socket_server_absence_verified"] = absent.returncode != 0
                assert lifecycle["socket_server_absence_verified"]
    yield cluster, root, evidence
    destination = os.environ.get("COSTFLOW_TEST_SQL_EVIDENCE")
    if destination:
        path = Path(destination)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode())
            os.fsync(fd)
        finally:
            os.close(fd)


def sql(client, payload, database="postgres", extra=()):
    return client("psql", ["-U", restore.RESTORE_ROLE, "-d", database, *PSQL_FLAGS, *extra],
                  input=payload, capture_output=True)


def ok(client, payload, database="postgres"):
    result = sql(client, payload, database)
    assert result.returncode == 0, result.stderr.decode()
    return result.stdout


def test_real_psql_executor_catalog_variables_transactions_and_role_defaults(real_pg):
    cluster, root, evidence = real_pg
    with cluster("client-contract") as client:
        bad = sql(client, b"SET TRANSACTION READ ONLY;\n" + OLD_QUERY)
        assert bad.returncode == 3 and restore._component_sqlstate(bad.stderr) == "42703"
        evidence["checks"]["old_catalog_query"] = {"returncode": bad.returncode, "sqlstate": "42703",
                                                    "synthetic_stderr": bad.stderr.decode()}
        payload = b"SET TRANSACTION READ ONLY;\nSELECT json_build_object('fixture',37)::text;"
        observed = []
        command = client.command("psql", ["-U", restore.RESTORE_ROLE, "-d", "postgres", *PSQL_FLAGS])
        def retained(command, **kwargs):
            return restore._diagnostic_run(command, private_dir=root, check_capacity=lambda: None,
                synthetic_observer=lambda **event: observed.append(event), **kwargs)
        bridge = restore._run(retained, command, timeout=10, env=ENV, input_data=payload)
        assert bridge.returncode == 0 and bridge.stdout == '{"fixture" : 37}\n'
        assert observed[0]["returncode"] == 0 and observed[0]["stderr_bytes"] == 0
        evidence["checks"]["retained_tempfile_popen_stdin_bridge"] = {"returncode": 0,
            "input_bytes": len(payload), "input_sha256": hashlib.sha256(payload).hexdigest(),
            "exact_json_stdout_sha256": hashlib.sha256(bridge.stdout.encode()).hexdigest()}
        query = b"SET TRANSACTION READ ONLY;\n" + restore.COMPONENT_EXECUTOR_SQL
        before = ok(client, query)
        assert json.loads(before)[:2] == [True, True] and json.loads(before)[-1] is None
        ok(client, b"ALTER ROLE supabase_admin SET work_mem='4MB';")
        configured = ok(client, query)
        assert json.loads(configured)[-1] == ["work_mem=4MB"] and configured != before
        ok(client, b"ALTER ROLE supabase_admin PASSWORD 'synthetic-local-password';")
        changed = ok(client, query)
        assert hashlib.sha256(changed).digest() != hashlib.sha256(configured).digest()
        # Preserve actual pg_authid password fingerprint; never put these stdout bytes in evidence.
        variable = sql(client, b"SELECT :'value';", extra=["--set=value=synthetic-variable"])
        assert variable.returncode == 0 and variable.stdout == b"synthetic-variable\n"
        identifier = sql(client, b'CREATE TABLE :"name" (id integer); SELECT to_regclass(\'"Mixed Name"\') IS NOT NULL;',
                         extra=["--set=name=Mixed Name"])
        assert identifier.returncode == 0 and identifier.stdout == b"t\n"
        command_variable = client("psql", ["-U", restore.RESTORE_ROLE, "-d", "postgres", "-AtX",
            "--set=ON_ERROR_STOP=1", "--set=VERBOSITY=verbose", "--set=value=synthetic-variable", "--command", "SELECT :'value';"], capture_output=True)
        assert command_variable.returncode != 0 and restore._component_sqlstate(command_variable.stderr) == "42601"
        atomic = sql(client, b"CREATE ROLE synthetic_rolled_back NOLOGIN; SELECT 1/0; CREATE ROLE synthetic_never_reached NOLOGIN;")
        assert atomic.returncode == 3 and restore._component_sqlstate(atomic.stderr) == "22012"
        assert ok(client, b"SELECT count(*) FROM pg_roles WHERE rolname IN ('synthetic_rolled_back','synthetic_never_reached');") == b"0\n"
        readonly = sql(client, b"SET TRANSACTION READ ONLY; WITH x AS (INSERT INTO \"Mixed Name\" VALUES(1) RETURNING *) SELECT count(*) FROM x;")
        assert readonly.returncode == 3 and restore._component_sqlstate(readonly.stderr) == "25006"
        assert ok(client, b'SELECT count(*) FROM "Mixed Name";') == b"0\n"
        create_in_tx = sql(client, b"CREATE DATABASE forbidden_in_transaction;")
        assert create_in_tx.returncode == 3 and restore._component_sqlstate(create_in_tx.stderr) == "25001"
        created = client("createdb", ["-U", restore.RESTORE_ROLE, "--template=template0", "--owner=supabase_admin", "synthetic_created"], capture_output=True)
        collision = client("createdb", ["-U", restore.RESTORE_ROLE, "--template=template0", "--owner=supabase_admin", "synthetic_created"], capture_output=True)
        assert created.returncode == 0 and collision.returncode != 0
        assert ok(client, b"SELECT current_user||'|'||current_database();", "synthetic_created") == b"supabase_admin|synthetic_created\n"
        evidence["checks"]["actual_client_contracts"] = {"executor_config_and_real_password_fingerprint": True,
            "stdin_variables_and_quoted_identifier": True, "command_variable_sqlstate": "42601",
            "on_error_stop_atomic_rollback_sqlstate": "22012", "readonly_cte_sqlstate": "25006",
            "create_database_in_transaction_sqlstate": "25001", "standalone_createdb_rc": created.returncode,
            "existing_database_collision_rc": collision.returncode, "exact_stdout_newline_no_status_tags": True}


@pytest.fixture(scope="module")
def real_components(real_pg):
    cluster, root, evidence = real_pg
    state = root / "artifacts"
    state.mkdir(mode=0o700)
    dumps, outputs = {}, {}
    with cluster("capture-source") as client:
        ok(client, native.GLOBALS.encode())
        evidence["checks"]["clean_template0_source_databases"] = {}
        for logical,database in native.SOURCE_DATABASES.items():
            def source_runner(command,**kwargs):
                assert native.exec_parts(command)==("synthetic-local-cluster","createdb")
                kwargs.pop("env",None)
                return client("createdb",command[command.index("createdb")+1:],**kwargs)
            restore._create_restore_database(runner=source_runner,container_id="synthetic-local-cluster",database=database,timeout=10)
            baseline=native.checked_source_baseline(ok(client,native.SOURCE_BASELINE_SQL.encode(),database))
            evidence["checks"]["clean_template0_source_databases"][logical]={"physical_database":database,"baseline":baseline}
            ok(client, (native.base.SEED + "ALTER TABLE public.fixture OWNER TO synthetic_owner; ALTER SEQUENCE public.fixture_sequence OWNER TO synthetic_owner;\n" + native.DB_METADATA.replace("{target_database}", '"' + database + '"')).encode(), database)
            outputs[logical] = ok(client, native.DB_ORACLE.encode(), database)
            assert json.loads(outputs[logical])["rows"] == 37
            dump = client("pg_dump", ["-U", restore.RESTORE_ROLE, "-d", database, "-Fc"], capture_output=True)
            assert dump.returncode == 0 and len(dump.stdout) < 8 * native.MIB
            dumps[logical] = native.artifact(state, logical + ".dump", dump.stdout)
            toc=client("pg_restore",["--list",dumps[logical]["path"]],capture_output=True)
            assert toc.returncode==0 and b"graphql" not in toc.stdout
            evidence["checks"]["clean_template0_source_databases"][logical]["dump_toc_sha256"]=hashlib.sha256(toc.stdout).hexdigest()
            observed=[]
            def retained_toc(command,_observed=observed,**kwargs):
                return restore._diagnostic_run(command,private_dir=root,check_capacity=lambda:None,
                    synthetic_observer=lambda **event:_observed.append(event),**kwargs)
            streamed=restore._run(retained_toc,client.command("pg_restore",["--list"]),timeout=10,env=ENV,input_data=dump.stdout)
            assert streamed.returncode==0 and streamed.stdout.encode()==toc.stdout
            assert observed[0]["returncode"]==0
            summary=native.summarize_toc(streamed.stdout.encode())
            summary.update(dump_bytes=dumps[logical]["bytes"],dump_sha256=dumps[logical]["sha256"])
            native.validate_toc_summary(summary,complete=True)
            assert summary["graphql_wrapper_definition_count"]==summary["graphql_wrapper_acl_count"]==summary["pg_graphql_extension_count"]==0
            evidence["checks"]["clean_template0_source_databases"][logical]["retained_binary_stdin_toc_summary"]=summary
        outputs["globals"] = ok(client, native.GLOBAL_ORACLE.encode())
        raw_globals = client("pg_dumpall", ["-U", restore.RESTORE_ROLE, "--globals-only"], capture_output=True)
        assert raw_globals.returncode == 0
        component, _ = native.build_components(state, dumps, native.artifact(state, "globals.raw.sql", raw_globals.stdout), outputs)
    # The real SQL contract intentionally excludes root-owned file transport.
    component.update(archives={}, archive_members={}, plan_sha256="f" * 64)
    component["globals"]["sql_bytes"] = native.GLOBALS.encode()
    component["globals"]["oracle"]["sql_bytes"] = native.GLOBAL_ORACLE.encode()
    for index, value in enumerate(component["databases"].values(), 1):
        value.update(metadata_bytes=native.DB_METADATA.encode(), dump_location=f"/restore/components/{index}.dump",
            sequences=[{"schema": "public", "name": "fixture_sequence", "last_value": 41, "is_called": False}])
        value["oracle"]["sql_bytes"] = native.DB_ORACLE.encode()
    return component, state, cluster, evidence


@pytest.mark.parametrize("case", ["components_positive", "corrupt_secondary_dump", "late_primary_oracle_drift"])
def test_real_two_database_restore_sql_and_independent_failure_cases(real_components, case):
    component, state, cluster, evidence = real_components
    trial = copy.deepcopy(component)
    if case == "corrupt_secondary_dump":
        trial["databases"]["_supabase"]["dump"] = native.artifact(state, "corrupt-secondary.dump", b"PGDMP" + b"\0" * 24)
    record = evidence["cases"][case] = {"sql_only": True, "file_members_excluded": True,
        "sequence_drift_injections": 0, "successful_restore_targets": [], "sql_journal": {}}
    journal = native.SQLJournal(record)
    journal.case = case
    with cluster(case) as client:
        mounted = {value["dump_location"]: Path(value["dump"]["path"]) for value in trial["databases"].values()}
        def transport(command, **kwargs):
            # Actual psql/createdb/pg_restore subprocesses; only Docker transport is translated.
            parts = native.exec_parts(command)
            assert parts and parts[0] == "synthetic-local-cluster"
            tool = parts[1]
            args = command[command.index(tool) + 1:]
            if tool in {"psql", "createdb", "pg_restore"}:
                args = [str(mounted.get(arg, arg)) for arg in args]
                kwargs.pop("env", None)
                result = client(tool, args, **kwargs)
                if tool == "pg_restore" and result.returncode == 0:
                    database = args[args.index("-d") + 1]
                    ok(client, b"SELECT pg_catalog.setval('public.fixture_sequence',93,true);", database)
                    record["sequence_drift_injections"] += 1
                    record["successful_restore_targets"].append(database)
                return result
            if tool == "stat":
                output = str(mounted[args[-1]].stat().st_size) + "\n"
            elif tool == "sha256sum":
                path = mounted[args[-1]]
                output = hashlib.sha256(path.read_bytes()).hexdigest() + "  " + args[-1] + "\n"
            elif tool == "find":
                # No file members in this SQL-only plan; synthetic injection at the final-readback boundary.
                output = ""
                if case == "late_primary_oracle_drift":
                    ok(client, b"UPDATE public.fixture SET value='synthetic-late-drift' WHERE id=1;", trial["databases"]["postgres"]["target"])
                    record["late_oracle_drift_injected"] = True
            else:
                pytest.fail("unexpected local SQL transport command")
            return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")
        try:
            restored = restore._restore_components(trial, runner=transport, container_id="synthetic-local-cluster",
                timeout=20, synthetic_observer=journal.record)
        except restore.RestoreFailure as error:
            record.update(error_code=error.error_code, component_failure=getattr(error, "component_failure", None))
            if case == "components_positive":
                raise
            assert error.error_code == ("component_database_restore_failed" if case == "corrupt_secondary_dump" else "component_independent_oracle_mismatch")
            if case == "corrupt_secondary_dump":
                assert record["successful_restore_targets"] == [trial["databases"]["postgres"]["target"]]
                assert record["component_failure"]["operation"] == "restore_dump"
                assert record["component_failure"]["database_ordinal"] == 2 and record["component_failure"]["returncode"] != 0
            else:
                assert record["late_oracle_drift_injected"] and record["component_failure"]["operation"] == "database_oracle_final"
                assert record["component_failure"]["returncode"] == 0
            record["expected_failure_observed"] = True
        else:
            assert case == "components_positive" and restored["databases"] == 2 and record["sequence_drift_injections"] == 2
            assert restored["file_members"] == 0
            record["final_database_sequence_and_global_oracles_matched"] = True
            for value in trial["databases"].values():
                assert ok(client, b"SELECT last_value::text||'|'||is_called::text FROM public.fixture_sequence;", value["target"]) == b"41|false\n"
        assert all("returncode" in event and "sqlstate" in event for event in journal.data["events"])
    record["owned_server_cleanup_verified"] = True


def local_dump_restore(client,root,name,source):
    dump=client("pg_dump",["-U",restore.RESTORE_ROLE,"-d",source,"-Fc"],capture_output=True)
    assert dump.returncode==0 and len(dump.stdout)<8*native.MIB
    descriptor=native.artifact(root,name+".dump",dump.stdout)
    toc=client("pg_restore",["--list",descriptor["path"]],capture_output=True)
    assert toc.returncode==0 and len(toc.stdout)<16*1024
    def transport(command,**kwargs):
        tool=native.exec_parts(command)[1]
        assert tool in {"createdb","pg_restore"}
        args=command[command.index(tool)+1:]
        args=[descriptor["path"] if value=="/restore/input.dump" else value for value in args]
        assert "--no-acl" not in args and "--no-owner" not in args
        kwargs.pop("env",None)
        return client(tool,args,**kwargs)
    target="costflow_restore_"+name
    restore._create_restore_database(runner=transport,container_id="synthetic-local-cluster",database=target,timeout=10)
    result=restore._restore_dump(runner=transport,container_id="synthetic-local-cluster",database=target,
        no_owner=False,no_acl=False,schemas=[],timeout=20)
    return target,result,toc.stdout,descriptor


def test_real_extension_event_trigger_membership_dump_acl_gap(real_pg):
    cluster,root,evidence=real_pg
    with cluster("extension-acl-gap") as client:
        ok(client,native.GLOBALS.encode()+b"""
CREATE SCHEMA graphql_public;
CREATE FUNCTION public.synthetic_extension_hook() RETURNS event_trigger LANGUAGE plpgsql AS $hook$
BEGIN
 IF EXISTS (SELECT 1 FROM pg_event_trigger_ddl_commands() ev JOIN pg_proc p ON p.oid=ev.objid
            WHERE ev.classid='pg_proc'::regclass AND p.proname='hstore_in') THEN
  CREATE FUNCTION graphql_public.graphql("operationName" text DEFAULT NULL, query text DEFAULT NULL,
    variables jsonb DEFAULT NULL, extensions jsonb DEFAULT NULL) RETURNS jsonb LANGUAGE sql AS 'SELECT ''{}''::jsonb';
 END IF;
END;
$hook$;
CREATE EVENT TRIGGER synthetic_extension_hook ON ddl_command_end WHEN TAG IN ('CREATE FUNCTION')
 EXECUTE FUNCTION public.synthetic_extension_hook();
CREATE EXTENSION hstore;
-- ACL changes after extension creation are dumped even though the member definition is omitted.
GRANT EXECUTE ON FUNCTION graphql_public.graphql(text,text,jsonb,jsonb) TO synthetic_member;
""")
        catalog=json.loads(ok(client,native.BOOTSTRAP_GRAPHQL_SQL.encode()))
        native.validate_source_catalog(catalog)
        assert catalog["routine_count"]==1
        assert catalog["routines"][0]["owner"]==restore.RESTORE_ROLE
        assert catalog["routines"][0]["extension"]=="hstore"
        assert catalog["routines"][0]["arguments"]=='"operationName" text, query text, variables jsonb, extensions jsonb'
        schema_dump=client("pg_dump",["-U",restore.RESTORE_ROLE,"-d","postgres","-Fc","--schema-only"],capture_output=True)
        assert schema_dump.returncode==0 and len(schema_dump.stdout)<8*native.MIB
        schema_toc=client("pg_restore",["--list"],input=schema_dump.stdout,capture_output=True)
        assert schema_toc.returncode==0
        schema_summary=native.summarize_toc(schema_toc.stdout)
        schema_summary.update(dump_bytes=len(schema_dump.stdout),dump_sha256=hashlib.sha256(schema_dump.stdout).hexdigest())
        native.validate_toc_summary(schema_summary,complete=True)
        assert schema_summary["graphql_wrapper_definition_count"]==0 and schema_summary["graphql_wrapper_acl_count"]==1
        target,result,toc,dump=local_dump_restore(client,root,"extension_acl_gap","postgres")
        lines=[line for line in toc.decode().splitlines() if 'graphql' in line]
        assert any('ACL graphql_public FUNCTION graphql(' in line for line in lines)
        assert not any(' FUNCTION graphql_public graphql(' in line for line in lines)
        assert result.returncode==1 and 'function graphql_public.graphql(text, text, jsonb, jsonb) does not exist' in result.stderr
        assert restore._component_sqlstate(result.stderr) is None
        target_catalog=json.loads(ok(client,native.BOOTSTRAP_GRAPHQL_SQL.encode(),target))
        assert target_catalog["routine_count"]==0
        partial=ok(client,b"SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname='hstore');",target)==b"t\n"
        assert partial
        evidence["checks"]["extension_event_trigger_acl_gap"]={"surrogate_extension":"hstore",
            "supabase_pg_graphql_runtime_observed":False,"source_catalog":catalog,"target_catalog":target_catalog,
            "selected_dump_toc":lines,"dump_sha256":dump["sha256"],"toc_sha256":hashlib.sha256(toc).hexdigest(),
            "pg_restore_returncode":result.returncode,"sqlstate":None,"synthetic_stderr":result.stderr,
            "schema_only_dump_sha256":hashlib.sha256(schema_dump.stdout).hexdigest(),"schema_only_toc_summary":schema_summary,
            "partial_restore_extension_created":partial,"acl_and_owner_replay_enabled":True}


def test_real_standalone_function_definition_owner_and_acl_roundtrip(real_pg):
    cluster,root,evidence=real_pg
    with cluster("standalone-function-acl") as client:
        ok(client,native.GLOBALS.encode())
        assert client("createdb",["-U",restore.RESTORE_ROLE,"--template=template0","standalone_source"],capture_output=True).returncode==0
        native.checked_source_baseline(ok(client,native.SOURCE_BASELINE_SQL.encode(),"standalone_source"))
        ok(client,b"""CREATE SCHEMA graphql_public AUTHORIZATION synthetic_owner;
CREATE FUNCTION graphql_public.graphql("operationName" text DEFAULT NULL, query text DEFAULT NULL,
 variables jsonb DEFAULT NULL, extensions jsonb DEFAULT NULL) RETURNS jsonb LANGUAGE sql AS 'SELECT ''{}''::jsonb';
ALTER FUNCTION graphql_public.graphql(text,text,jsonb,jsonb) OWNER TO synthetic_owner;
REVOKE ALL ON FUNCTION graphql_public.graphql(text,text,jsonb,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION graphql_public.graphql(text,text,jsonb,jsonb) TO synthetic_member WITH GRANT OPTION;
""","standalone_source")
        oracle=b"""SELECT json_build_object('owner',r.rolname,'security_definer',p.prosecdef,
'arguments',pg_get_function_identity_arguments(p.oid),'acl',p.proacl::text)::text
FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_roles r ON r.oid=p.proowner
WHERE n.nspname='graphql_public' AND p.proname='graphql';"""
        before=ok(client,oracle,"standalone_source")
        target,result,toc,dump=local_dump_restore(client,root,"standalone_acl","standalone_source")
        assert result.returncode==0 and ok(client,oracle,target)==before
        assert b' FUNCTION graphql_public graphql(' in toc and b'ACL graphql_public FUNCTION graphql(' in toc
        evidence["checks"]["standalone_function_owner_acl_roundtrip"]={"pg_restore_returncode":0,
            "owner_security_definer_signature_acl_matched":True,"oracle":json.loads(before),
            "dump_sha256":dump["sha256"],"toc_sha256":hashlib.sha256(toc).hexdigest(),"acl_and_owner_replay_enabled":True}


@pytest.mark.parametrize("fault", ["executor_sql", "database_collision"])
def test_real_component_failures_preserve_actual_operation_and_client_facts(real_components, monkeypatch, fault):
    component, _, cluster, evidence = real_components
    record = evidence["cases"][fault] = {"sql_only": True}
    journal = native.SQLJournal(record)
    with cluster(fault) as client:
        if fault == "executor_sql":
            monkeypatch.setattr(restore, "COMPONENT_EXECUTOR_SQL", OLD_QUERY)
        else:
            assert client("createdb", ["-U", restore.RESTORE_ROLE, "--template=template0", "--owner=supabase_admin",
                component["databases"]["postgres"]["target"]], capture_output=True).returncode == 0
        def transport(command, **kwargs):
            tool = native.exec_parts(command)[1]
            assert tool in {"psql", "createdb", "stat", "sha256sum"}
            if tool in {"stat", "sha256sum"}:
                value = component["databases"]["postgres"]["dump"]
                output = str(value["bytes"]) if tool == "stat" else value["sha256"] + "  dump"
                return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")
            kwargs.pop("env", None)
            return client(tool, command[command.index(tool)+1:], **kwargs)
        with pytest.raises(restore.RestoreFailure) as caught:
            restore._restore_components(component, runner=transport, container_id="synthetic-local-cluster",
                timeout=20, synthetic_observer=journal.record)
        facts = caught.value.component_failure
        assert facts["operation"] == ("executor_before_globals" if fault == "executor_sql" else "create_database")
        assert facts["returncode"] == (3 if fault == "executor_sql" else 1)
        assert facts["sqlstate"] == ("42703" if fault == "executor_sql" else None)
        assert "synthetic_stderr" not in facts
        assert journal.data["events"][-1]["stderr"]
        record.update(error_code=caught.value.error_code, component_failure=facts, expected_failure_observed=True)
    record["owned_server_cleanup_verified"] = True
