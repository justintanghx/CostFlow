"""Offline contracts only. No Docker, PostgreSQL, private input or new fixture run."""

import base64
import io
import json
import os
import signal
import subprocess
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_cloud_disk_restore as shared_tests

from scripts import cloud_backend_fixture as public
from scripts import cloud_cluster_script as cluster
from scripts import cloud_disk_restore as cloud
from scripts import phase9_local_dump_restore as retained

ROLE = "cf_restore_" + "2" * 32
base_packet = shared_tests.packet
public_simulation = shared_tests.public_simulation


def oracle():
    meta = dict(
        owner="cf_owner",
        encoding="UTF8",
        collate="C.UTF-8",
        ctype="C.UTF-8",
        provider="c",
        icu_locale=None,
        tablespace="pg_default",
        acl=None,
        settings=[],
        connection_limit=-1,
        allow_connections=True,
        is_template=False,
        comment=None,
        collation_version=None,
    )
    return dict(
        schema=cluster.ORACLE_SCHEMA,
        roles=["cf_owner", "cf_reader"],
        globals="a" * 64,
        databases={
            name: dict(
                metadata=dict(meta, is_template=name == "template1"),
                schema="b" * 64,
                data="c" * 64,
                catalog="d" * 64,
            )
            for name in ("postgres", "template1", "app_one", "app_two")
        },
    )


def contract():
    return dict(
        schema=cluster.CONTRACT_SCHEMA,
        source_kind="native_pg_dumpall",
        provenance_sha256="d" * 64,
        baseline_receipt_sha256="f" * 64,
        oracle_source_sha256="e" * 64,
        producer_major=15,
        bootstrap_role=ROLE,
        oracle=oracle(),
    )


def bound_contract():
    """Offline shapes only: these settings/ACLs are not production expectations."""
    value = contract()
    value["schema"] = cluster.BOUND_CONTRACT_SCHEMA
    value["oracle"]["schema"] = cluster.BOUND_ORACLE_SCHEMA
    value["oracle"]["roles"] += ["supabase_admin", "cf_member"]
    for item in value["oracle"]["databases"].values():
        meta = item["metadata"]
        meta.update(collate="en_US.UTF-8", ctype="en_US.UTF-8")
        meta["acl"] = ["cf_owner=CTc/cf_owner", "=c/cf_owner", "cf_reader=c/cf_owner", "cf_member=c/cf_owner"]
        meta["settings"] = [[None, ["search_path=public, extensions", "app.settings.jwt_secret=UNIT-SETTING-PRIVATE-SENTINEL"]]]
        item["metadata"] = cluster.protect_database_metadata(meta)
    manifest = dict(schema=cluster.SOURCE_MANIFEST_SCHEMA, origin="backup_snapshot", decoded_sha256="e" * 64,
        bootstrap=dict(oid=10, name="supabase_admin"), database_metadata_sha256={
            name: cluster.digest(item["metadata"]) for name, item in value["oracle"]["databases"].items()})
    value["source_manifest"] = manifest
    value["provenance_sha256"] = cluster.digest(manifest)
    return value


def test_bound_contract_protects_values_and_binds_locale_acl_settings_to_snapshot_manifest():
    value = bound_contract()
    assert cluster.validate(value, "e" * 64) is value
    assert "UNIT-SETTING-PRIVATE-SENTINEL" not in json.dumps(value)
    meta = value["oracle"]["databases"]["postgres"]["metadata"]
    assert meta["acl"]["entries"] == 4 and len(meta["acl"]["sha256"]) == 64
    assert meta["settings"]["keys"] == [[None, ["app.settings.jwt_secret", "search_path"]]]
    assert cluster.target_locale(value) == "en_US.UTF-8" and cluster.target_locale(contract()) == "C.UTF-8"


@pytest.mark.parametrize("change", ["missing_manifest", "current_observation", "manifest_hash", "source_hash",
    "database_scope", "template0", "source_oid", "source_oid_bool", "source_name_missing", "target_is_source",
    "target_collision", "unsupported_locale", "different_initdb_locales", "icu", "acl_count_only", "settings_names_only",
    "unreviewed_preload", "acl_drift", "settings_drift", "owner_drift"])
def test_bound_contract_refuses_unbound_observation_and_property_drift(change):
    value = bound_contract()
    manifest = value["source_manifest"]
    meta = value["oracle"]["databases"]["postgres"]["metadata"]
    if change == "missing_manifest":
        del value["source_manifest"]
    elif change == "current_observation":
        manifest["origin"] = "current_observation"
    elif change == "source_hash":
        manifest["decoded_sha256"] = "0" * 64
    elif change == "database_scope":
        del manifest["database_metadata_sha256"]["app_two"]
    elif change == "template0":
        manifest["database_metadata_sha256"]["template0"] = "a" * 64
    elif change == "source_oid":
        manifest["bootstrap"]["oid"] = 11
    elif change == "source_oid_bool":
        manifest["bootstrap"]["oid"] = True
    elif change == "source_name_missing":
        manifest["bootstrap"]["name"] = "missing_source_role"
    elif change == "target_is_source":
        value["bootstrap_role"] = "supabase_admin"
    elif change == "target_collision":
        value["oracle"]["roles"].append(ROLE)
    elif change == "unsupported_locale":
        meta.update(collate="arbitrary_locale", ctype="arbitrary_locale")
    elif change == "different_initdb_locales":
        meta.update(collate="C.UTF-8", ctype="C.UTF-8")
        manifest["database_metadata_sha256"]["postgres"] = cluster.digest(meta)
    elif change == "icu":
        meta.update(provider="i", icu_locale="und")
    elif change == "acl_count_only":
        del meta["acl"]["sha256"]
    elif change == "settings_names_only":
        meta["settings"]["sha256"] = None
    elif change == "unreviewed_preload":
        meta["settings"]["keys"][0][1].append("shared_preload_libraries")
        manifest["database_metadata_sha256"]["postgres"] = cluster.digest(meta)
    elif change == "acl_drift":
        meta["acl"]["sha256"] = "a" * 64
    elif change == "settings_drift":
        meta["settings"]["sha256"] = "b" * 64
    elif change == "owner_drift":
        meta["owner"] = "cf_reader"
    if change != "manifest_hash" and "source_manifest" in value:
        value["provenance_sha256"] = cluster.digest(manifest)
    else:
        value["provenance_sha256"] = "0" * 64
    with pytest.raises(retained.RestoreFailure):
        cluster.validate(value, "e" * 64)


def test_settings_and_acl_digest_sort_records_without_masking_values_or_grantors():
    raw = oracle()["databases"]["postgres"]["metadata"]
    raw["acl"] = ["cf_owner=CTc/cf_owner", "cf_reader=c/cf_owner"]
    raw["settings"] = [[None, ["search_path=public", "app.settings.jwt_secret=UNIT-SECRET"]]]
    expected = cluster.protect_database_metadata(raw)
    reversed_ = deepcopy(raw)
    reversed_["acl"].reverse()
    reversed_["settings"][0][1].reverse()
    assert cluster.protect_database_metadata(reversed_) == expected
    for altered in (dict(raw, acl=["cf_owner=CTc/cf_owner", "cf_reader=c/cf_reader"]),
                    dict(raw, settings=[[None, ["search_path=public", "app.settings.jwt_secret=OTHER-UNIT-SECRET"]]])):
        assert cluster.protect_database_metadata(altered) != expected
    assert "UNIT-SECRET" not in json.dumps(expected)


@pytest.mark.parametrize("key", ["shared_preload_libraries", "session_preload_libraries", "local_preload_libraries",
                                 "data_directory", "config_file", "listen_addresses"])
def test_bound_setting_projection_keeps_startup_profile_fixed(key):
    raw = oracle()["databases"]["postgres"]["metadata"]
    raw["settings"] = [[None, [key + "=unit_only"]]]
    with pytest.raises(retained.RestoreFailure, match="cluster_database_settings_rejected"):
        cluster.protect_database_metadata(raw)


def initdb_identity(role=ROLE):
    return {"bootstrap": [10, role], "memberships": [
        [3374, "pg_read_all_settings", 3373, "pg_monitor", 10, role, False],
        [3375, "pg_read_all_stats", 3373, "pg_monitor", 10, role, False],
        [3377, "pg_stat_scan_tables", 3373, "pg_monitor", 10, role, False],
    ]}


def pg15_oid_identity(role=ROLE):
    # PG15 json.c treats oid as JSONTYPE_OTHER, so uncast OIDs are strings.
    # Literal wire JSON avoids constructing this regression from Python ints.
    return json.loads('''{"bootstrap":["10","__BOOTSTRAP__"],"memberships":[
      ["3374","pg_read_all_settings","3373","pg_monitor","10","__BOOTSTRAP__",false],
      ["3375","pg_read_all_stats","3373","pg_monitor","10","__BOOTSTRAP__",false],
      ["3377","pg_stat_scan_tables","3373","pg_monitor","10","__BOOTSTRAP__",false]
    ]}'''.replace("__BOOTSTRAP__", role))


def test_pg15_oid_wire_strings_reject_but_bigint_json_numbers_pass():
    raw = pg15_oid_identity()
    with pytest.raises(retained.RestoreFailure, match="cluster_initdb_memberships_rejected"):
        cluster.verify_initdb(raw, ROLE)
    numeric_json = json.dumps(raw)
    for oid in (10, 3373, 3374, 3375, 3377):
        numeric_json = numeric_json.replace('"' + str(oid) + '"', str(oid))
    numeric = json.loads(numeric_json)
    assert numeric == initdb_identity() and numeric["memberships"][0][-1] is False
    assert cluster.verify_initdb(numeric, ROLE, diagnostics=lambda *args: pytest.fail("matched proof diagnostic")) == cluster.digest(
        dict(schema=cluster.BASELINE_SCHEMA, value=numeric))


def test_shared_initdb_sql_casts_all_four_oid_expressions_to_bigint():
    assert cluster.INITDB_SQL.count("::bigint") == 4
    for statement in (cluster.INITDB_SQL, cluster.TASK_SQL, cluster.GLOBAL_SQL):
        assert "json_build_array(oid::bigint,rolname)" in statement
        assert "json_build_array(a.roleid::bigint,r.rolname,a.member::bigint,m.rolname," in statement
        assert "a.grantor::bigint,g.rolname,a.admin_option)" in statement


@pytest.mark.parametrize("path", [("bootstrap", 0)] + [
    ("memberships", row, field) for row in range(3) for field in (0, 2, 4)])
def test_each_oid_still_rejects_a_numeric_string(path):
    value = initdb_identity()
    item = value
    for key in path[:-1]:
        item = item[key]
    item[path[-1]] = str(item[path[-1]])
    with pytest.raises(retained.RestoreFailure, match="cluster_initdb_memberships_rejected"):
        cluster.verify_initdb(value, ROLE)


@pytest.mark.parametrize("valid", [False, True])
def test_private_baseline_default_never_observes_or_exports_proof(valid, monkeypatch):
    proof = initdb_identity() if valid else pg15_oid_identity()
    if not valid:
        proof["PRIVATE-PROOF-KEY"] = "PRIVATE-PROOF-VALUE"
    monkeypatch.setattr(cluster, "query", lambda *args: dict(task=[], initdb=proof))
    original_verify = cluster.verify_initdb

    def verify(value, role, **kwargs):
        assert kwargs == {"diagnostics": None}
        return original_verify(value, role, **kwargs)

    monkeypatch.setattr(cluster, "verify_initdb", verify)
    monkeypatch.setattr(public, "_public_oracle_diff", lambda *args, **kwargs: pytest.fail("private diagnostic"))
    if valid:
        result = cluster.baseline(ScriptRun(), "a" * 64)
    else:
        with pytest.raises(retained.RestoreFailure, match="cluster_initdb_memberships_rejected") as error:
            cluster.baseline(ScriptRun(), "a" * 64)
        result = dict(error_code=error.value.error_code)
    assert "PRIVATE" not in json.dumps(result) and "oracle_diff" not in result


def global_observation(role=ROLE):
    return dict(roles=[["cf_owner", False]], parameter_acl_count=0, role_security_label_count=0,
        external_tablespace_count=0, initdb=initdb_identity(role), memberships=[
            dict(role=name, member="pg_monitor", grantor=role, admin_option=False)
            for name in ("pg_read_all_settings", "pg_read_all_stats", "pg_stat_scan_tables")])


def test_source_bootstrap_manifest_never_relaxes_target_identity_or_other_grantors():
    manifest = bound_contract()["source_manifest"]
    proof = initdb_identity("supabase_admin")
    assert cluster.verify_initdb(proof, "supabase_admin", source=manifest)
    with pytest.raises(retained.RestoreFailure):
        cluster.verify_initdb(proof, "supabase_admin")
    with pytest.raises(retained.RestoreFailure, match="cluster_source_bootstrap_rejected"):
        cluster.verify_initdb(initdb_identity(), ROLE, source=manifest)
    left, right = global_observation("supabase_admin"), global_observation()
    left["roles"].append(["supabase_admin", True])
    right["roles"].append(["supabase_admin", True])
    assert cluster.normalize_globals(left, "supabase_admin", source=manifest) == cluster.normalize_globals(right, ROLE)
    left["memberships"].append(dict(role="cf_reader", member="cf_member", grantor="supabase_admin", admin_option=False))
    right["memberships"].append(dict(role="cf_reader", member="cf_member", grantor=ROLE, admin_option=False))
    assert cluster.normalize_globals(left, "supabase_admin", source=manifest) != cluster.normalize_globals(right, ROLE)


@pytest.mark.parametrize("field", range(7))
def test_source_initdb_proof_retains_all_identity_and_grantor_checks(field):
    proof = initdb_identity("supabase_admin")
    old = proof["memberships"][0][field]
    proof["memberships"][0][field] = True if type(old) is bool else old + 1 if type(old) is int else "wrong_role"
    with pytest.raises(retained.RestoreFailure, match="cluster_initdb_memberships_rejected"):
        cluster.verify_initdb(proof, "supabase_admin", source=bound_contract()["source_manifest"])


def test_bound_initdb_locale_is_in_startup_identity_without_loading_production_preload():
    value = bound_contract()
    locale = cluster.target_locale(value)
    body = cluster.bootstrap(ROLE, cloud.LAYOUT_GUARD, locale=locale)
    assert "--locale=en_US.UTF-8" in body and "shared_preload_libraries=''" in body
    actual = cloud._runtime_identity(body, profile="pristine", bootstrap_role=ROLE)
    assert actual == cloud._runtime_identity(profile="pristine", bootstrap_role=ROLE, bootstrap_locale=locale)
    assert actual != cloud._runtime_identity(profile="pristine", bootstrap_role=ROLE)
    with pytest.raises(retained.RestoreFailure):
        cluster.bootstrap("supabase_admin", cloud.LAYOUT_GUARD, locale=locale)
    with pytest.raises(retained.RestoreFailure):
        cluster.bootstrap(ROLE, cloud.LAYOUT_GUARD, locale="en_US.UTF-8; unreviewed")


@pytest.mark.parametrize("change", ["source_actor", "diagnostics", "current_observation", "old_oracle"])
def test_bound_restore_refuses_identity_or_diagnostic_misuse_before_sql(tmp_path, change):
    run = ScriptRun()
    value = bound_contract()
    callback = None
    if change == "source_actor":
        run.bootstrap_role = "supabase_admin"
    elif change == "diagnostics":
        def callback(*args):
            pytest.fail("private callback")
    elif change == "current_observation":
        value["source_manifest"]["origin"] = "current_observation"
    else:
        value["oracle"]["schema"] = cluster.ORACLE_SCHEMA
    path = tmp_path / "unit-only.sql"
    path.write_bytes(b"-- offline only\n")
    with path.open("rb") as stream, pytest.raises(retained.RestoreFailure):
        cluster.restore(run, "a" * 64, stream.fileno(), value["oracle"], run.before,
                        manifest=value["source_manifest"], oracle_diagnostics=callback)
    assert not run.calls


@pytest.mark.parametrize("row", range(3))
@pytest.mark.parametrize("field", range(7))
def test_every_initdb_membership_identity_field_is_verified(row, field, monkeypatch):
    value = global_observation()
    old = value["initdb"]["memberships"][row][field]
    value["initdb"]["memberships"][row][field] = (
        True if type(old) is bool else old + 1 if type(old) is int else "unexpected_role"
    )
    with pytest.raises(retained.RestoreFailure, match="cluster_initdb_memberships_rejected"):
        cluster.normalize_globals(value, ROLE)
    monkeypatch.setattr(cluster, "query", lambda *args: dict(task=[], initdb=value["initdb"]))
    with pytest.raises(retained.RestoreFailure, match="cluster_initdb_memberships_rejected"):
        cluster.baseline(ScriptRun(), "a" * 64)


@pytest.mark.parametrize("change", ["bootstrap_oid", "bootstrap_name", "missing", "extra", "admin_type",
                                   "names_only_grantor", "names_only_admin", "duplicate"])
def test_initdb_proof_and_full_membership_rows_must_agree(change):
    value = global_observation()
    if change == "bootstrap_oid":
        value["initdb"]["bootstrap"][0] = 11
    elif change == "bootstrap_name":
        value["initdb"]["bootstrap"][1] = "another_bootstrap"
    elif change == "missing":
        value["initdb"]["memberships"].pop()
    elif change == "extra":
        value["initdb"]["memberships"].append(list(value["initdb"]["memberships"][0]))
    elif change == "admin_type":
        value["initdb"]["memberships"][0][-1] = 0  # false must retain its JSON boolean type.
    elif change == "names_only_grantor":
        value["memberships"][0]["grantor"] = "cf_owner"
    elif change == "names_only_admin":
        value["memberships"][0]["admin_option"] = True
    else:
        value["memberships"].append(dict(value["memberships"][0]))
    with pytest.raises(retained.RestoreFailure, match="cluster_initdb_memberships_rejected"):
        cluster.normalize_globals(value, ROLE)


def test_only_verified_three_grantors_normalize_across_bootstraps():
    source = public.CLUSTER_SOURCE_BOOTSTRAP
    left, right = global_observation(source), global_observation(ROLE)
    for value in (left, right):
        value["roles"].append([source, True])  # Restored source role retains its own name.
    assert cluster.verify_initdb(left["initdb"], source) != cluster.verify_initdb(right["initdb"], ROLE)
    a, b = cluster.normalize_globals(left, source), cluster.normalize_globals(right, ROLE)
    assert a == b and cluster.digest(a) == cluster.digest(b)
    assert a["schema"] == "costflow.cluster_globals.v2"
    assert a["roles"][-1][0] == source
    assert all(row["grantor"] == {"verified_initdb_bootstrap_oid": 10} for row in a["memberships"])
    assert left["memberships"][0]["grantor"] == source  # Original observation is not rewritten.


@pytest.mark.parametrize("role,member", [("pg_read_all_data", "pg_monitor"), ("cf_reader", "cf_member")])
def test_other_pg_and_business_grantors_are_never_normalized(role, member, tmp_path, monkeypatch):
    left, right = global_observation(), global_observation()
    left["memberships"].append(dict(role=role, member=member, grantor=ROLE, admin_option=False))
    right["memberships"].append(dict(role=role, member=member, grantor="cf_owner", admin_option=False))
    expected, observed = oracle(), oracle()
    expected["globals"] = cluster.digest(cluster.normalize_globals(left, ROLE))
    observed["globals"] = cluster.digest(cluster.normalize_globals(right, ROLE))
    assert expected != observed
    run = ScriptRun()
    monkeypatch.setattr(cluster, "capture", lambda *args: observed)
    monkeypatch.setattr(cluster, "baseline", lambda *args: run.before)
    path = tmp_path / "unit.sql"
    path.write_bytes(b"-- fixed unit input\n")
    with path.open("rb") as stream, pytest.raises(retained.RestoreFailure, match="cluster_independent_oracle_mismatch"):
        cluster.restore(run, "a" * 64, stream.fileno(), expected, run.before)


@pytest.mark.parametrize("change", ["legacy_contract", "legacy_oracle", "missing_oracle_version"])
def test_new_fingerprint_contract_rejects_old_unversioned_hashes(change):
    value = contract()
    if change == "legacy_contract":
        value["schema"] = "costflow.cluster_script.v1"
    elif change == "legacy_oracle":
        value["oracle"]["schema"] = "costflow.cluster_oracle.v1"
    else:
        del value["oracle"]["schema"]
    with pytest.raises(retained.RestoreFailure):
        cluster.validate(value, "e" * 64)


@pytest.mark.parametrize("mismatch", [False, True])
def test_capture_reuses_existing_queries_and_private_restore_never_collects_details(tmp_path, monkeypatch, mismatch):
    calls = []
    secret = "PRIVATE-ORACLE-VALUE-DO-NOT-EXPORT"
    globals_ = global_observation()
    globals_["roles"][0].append(secret)

    def query(run, cid, database, statement):
        calls.append((database, statement))
        if statement == cluster.GLOBAL_SQL.replace("__TASK__", ROLE):
            return deepcopy(globals_)
        if statement == cluster.DATABASE_SQL:
            return {name: item["metadata"] for name, item in oracle()["databases"].items()}
        assert statement == cluster.CATALOG_SQL
        return dict(schemas=[["public", "cf_owner", secret]], extensions=[], default_acls=[])

    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "native_hash", lambda *args: "a" * 64)
    run = ScriptRun()
    expected = cluster.capture(run, "a" * 64, ROLE)
    assert len(calls) == 6  # globals + database metadata + one catalog query per DB.
    details = {}
    assert cluster.capture(run, "a" * 64, ROLE, details=details) == expected
    assert secret in json.dumps(details) and len(calls) == 12
    original_capture = cluster.capture

    def private_capture(*args, **kwargs):
        assert not kwargs, "private must not request raw diagnostic details"
        actual = original_capture(*args, **kwargs)
        if mismatch:
            actual["globals"] = "0" * 64
        return actual

    monkeypatch.setattr(cluster, "capture", private_capture)
    monkeypatch.setattr(cluster, "baseline", lambda *args: run.before)
    monkeypatch.setattr(public, "_public_oracle_diff", lambda *args: pytest.fail("private formatter called"))
    path = tmp_path / "private-unit.sql"
    path.write_bytes(b"-- public unit bytes standing in for private transport\n")
    with path.open("rb") as stream:
        if mismatch:
            with pytest.raises(retained.RestoreFailure, match="cluster_independent_oracle_mismatch") as error:
                cluster.restore(run, "a" * 64, stream.fileno(), expected, run.before)
            result = dict(error_code=error.value.error_code)
        else:
            result = cluster.restore(run, "a" * 64, stream.fileno(), expected, run.before)
    assert secret not in json.dumps(result) and "oracle_diff" not in result
    assert len(calls) == 18


def test_oversized_optional_details_do_not_change_capture_or_acceptance(monkeypatch):
    def query(run, cid, database, statement):
        if statement == cluster.GLOBAL_SQL.replace("__TASK__", ROLE):
            return global_observation()
        if statement == cluster.DATABASE_SQL:
            return {name: item["metadata"] for name, item in oracle()["databases"].items()}
        return dict(schemas=[["public", "x" * 20000]], extensions=[], default_acls=[])

    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "native_hash", lambda *args: "a" * 64)
    details = {}
    assert cluster.capture(ScriptRun(), "a" * 64, ROLE, details=details) == cluster.capture(ScriptRun(), "a" * 64, ROLE)
    assert details == {"unavailable": True}
    assert public._public_oracle_diff(details, details)["status"] == "unavailable"


@pytest.mark.parametrize("source", [False, True])
def test_bound_capture_hashes_resident_settings_and_keeps_bootstrap_roles_separate(monkeypatch, source):
    value = bound_contract()
    manifest = value["source_manifest"]
    run = ScriptRun()
    run.bootstrap_role = "supabase_admin" if source else ROLE
    calls = []
    raw_metadata = {}
    for name, item in value["oracle"]["databases"].items():
        meta = deepcopy(item["metadata"])
        meta["acl"] = ["cf_owner=CTc/cf_owner", "=c/cf_owner", "cf_reader=c/cf_owner", "cf_member=c/cf_owner"]
        meta["settings"] = [[None, ["search_path=public, extensions", "app.settings.jwt_secret=UNIT-SETTING-PRIVATE-SENTINEL"]]]
        raw_metadata[name] = meta

    def query(run, cid, database, statement):
        calls.append(statement)
        if statement == cluster.GLOBAL_SQL.replace("__TASK__", "" if source else ROLE):
            observed = global_observation(run.bootstrap_role)
            observed["roles"].append(["supabase_admin", True])
            return observed
        if statement == cluster.DATABASE_SQL:
            return raw_metadata
        assert statement == cluster.CATALOG_SQL
        return dict(schemas=[], extensions=[["pgcrypto", "1.3", "supabase_admin", "extensions"]], default_acls=[])

    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "native_hash", lambda *args: "a" * 64)
    observed = cluster.capture(run, "a" * 64, ROLE, manifest=manifest, source=source)
    assert observed["schema"] == cluster.BOUND_ORACLE_SCHEMA and "supabase_admin" in observed["roles"]
    assert len(calls) == 6 and "UNIT-SETTING-PRIVATE-SENTINEL" not in json.dumps(observed)
    assert all(item["metadata"] == value["oracle"]["databases"][name]["metadata"]
               for name, item in observed["databases"].items())
    with pytest.raises(retained.RestoreFailure, match="cluster_private_details_forbidden"):
        cluster.capture(run, "a" * 64, ROLE, manifest=manifest, source=source, details={})


def test_source_capture_checks_complete_role_inventory_before_excluding_target(monkeypatch):
    run = ScriptRun()
    run.bootstrap_role = "supabase_admin"
    raw = global_observation("supabase_admin")
    raw["roles"] += [["supabase_admin", True], [ROLE, True]]

    def query(run, cid, database, statement):
        assert statement == cluster.GLOBAL_SQL.replace("__TASK__", "")
        return raw

    monkeypatch.setattr(cluster, "query", query)
    with pytest.raises(retained.RestoreFailure, match="cluster_bootstrap_name_collision"):
        cluster.capture(run, "a" * 64, ROLE, manifest=bound_contract()["source_manifest"], source=True)


@pytest.mark.parametrize("extension", range(7))
@pytest.mark.parametrize("field,new_value", [(1, "other_version"), (2, ROLE), (3, "other_schema")])
def test_extension_owner_and_version_stay_strict_under_bound_metadata(monkeypatch, field, new_value, extension):
    value = bound_contract()
    run = ScriptRun()
    catalog = dict(schemas=[], extensions=deepcopy(public.BOUND_READBACK_EXPECTED["extensions"]), default_acls=[])
    metadata = {name: dict(item["metadata"], acl=None, settings=[]) for name, item in value["oracle"]["databases"].items()}

    def query(run, cid, database, statement):
        if statement == cluster.GLOBAL_SQL.replace("__TASK__", ROLE):
            return global_observation()
        if statement == cluster.DATABASE_SQL:
            return metadata
        assert statement == cluster.CATALOG_SQL
        return deepcopy(catalog)

    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "native_hash", lambda *args: "a" * 64)
    before = cluster.capture(run, "a" * 64, ROLE, manifest=value["source_manifest"])
    catalog["extensions"][extension][field] = new_value
    after = cluster.capture(run, "a" * 64, ROLE, manifest=value["source_manifest"])
    assert before != after and before["databases"]["postgres"]["catalog"] != after["databases"]["postgres"]["catalog"]
    assert "REASSIGN OWNED" not in cluster.bootstrap(ROLE, cloud.LAYOUT_GUARD)


@pytest.mark.parametrize("limit", ["count", "bytes"])
def test_public_diff_is_typed_bounded_and_never_exports_values_or_unknown_keys(limit):
    left = {"schema": cluster.ORACLE_SCHEMA, "globals": {"memberships": []}}
    right = deepcopy(left)
    for _ in range(40):
        a, b = {"grantor": "PRIVATE-EXPECTED"}, {"grantor": None}
        if limit == "bytes":
            for _ in range(7):
                a, b = {"external_tablespace_count": a}, {"external_tablespace_count": b}
        left["globals"]["memberships"].append(a)
        right["globals"]["memberships"].append(b)
    report = public._public_oracle_diff(left, right)
    assert report["truncated"] and len(report["differences"]) <= 16
    assert len(json.dumps(report, sort_keys=True).encode()) <= 4096
    assert report["differences"][0]["path"].endswith("/grantor")
    assert report["differences"][0]["expected_type"] == "string"
    assert report["differences"][0]["observed_type"] == "null"
    assert len(report["differences"]) == 16 if limit == "count" else len(report["differences"]) < 16
    left["globals"] = {"PRIVATE-KEY": "PRIVATE-VALUE"}
    right["globals"] = {}
    text = json.dumps(public._public_oracle_diff(left, right))
    assert "PRIVATE" not in text and "unexpected_key" in text


@pytest.mark.parametrize("left,right,kind", [(1, True, "type"), (None, [], "type"),
    ("PRIVATE-A", "PRIVATE-B", "value"), ([1], [1, 2], "length")])
def test_public_diff_known_field_kind_and_missing_are_explicit(left, right, kind):
    a = dict(schema=cluster.ORACLE_SCHEMA, globals=dict(memberships=left))
    b = dict(schema=cluster.ORACLE_SCHEMA, globals=dict(memberships=right))
    report = public._public_oracle_diff(a, b)
    assert report["differences"][0]["path"] == "/globals/memberships"
    assert report["differences"][0]["kind"] == kind
    del b["globals"]["memberships"]
    record = public._public_oracle_diff(a, b)["differences"][0]
    assert record["kind"] == "missing" and record["observed_type"] == "missing"
    assert "PRIVATE" not in json.dumps(report)


def test_pre_oracle_diagnostic_requires_fixed_stage_and_baseline_schema():
    a = dict(schema=cluster.BASELINE_SCHEMA, initdb=initdb_identity())
    b = dict(schema=cluster.BASELINE_SCHEMA, initdb=pg15_oid_identity())
    for stage in (None, "PRIVATE-ARBITRARY-STAGE"):
        report = public._public_oracle_diff(a, b, stage=stage)
        assert report["status"] == "unavailable" and not report["differences"]
        assert "PRIVATE" not in json.dumps(report)
    report = public._public_oracle_diff(oracle(), oracle(), stage="source_initdb_baseline")
    assert report["status"] == "unavailable" and not report["differences"]


def test_cluster_closed_gate_precedes_any_files_or_runtime(monkeypatch):
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", None)
    monkeypatch.setattr(cloud, "policy", lambda *a, **k: pytest.fail("policy before closed gate"))
    result = cloud.execute({"schema": "costflow.cloud_disk_restore_request.v3"}, {}, apply=True)
    assert result["primary_error"]["code"] == "cloud_execution_not_qualified"
    assert not result["execution_performed"]


def test_pristine_profile_is_fixed_and_does_not_enter_vendor_main():
    script = cluster.bootstrap(ROLE, cloud.LAYOUT_GUARD)
    assert "source /usr/local/bin/docker-entrypoint.sh" in script
    assert (
        "docker_init_database_dir --encoding=UTF8 --locale=C.UTF-8 --auth-local=trust --auth-host=reject"
        in script
    )
    assert "POSTGRES_INITDB_ARGS=''" in script
    assert "exec postgres -D /var/lib/postgresql/data" in script
    assert "shared_preload_libraries=''" in script and "/etc/postgresql" not in script
    assert not any(
        x in script
        for x in (
            "docker_process_init_files",
            "docker_setup_db",
            "docker_temp_server_start",
            "_main ",
        )
    )
    assert cluster.bootstrap(ROLE, cloud.LAYOUT_GUARD) != cluster.bootstrap(
        "cf_restore_" + "1" * 32, cloud.LAYOUT_GUARD
    )


def test_only_explicit_initdb_template1_acl_is_supported():
    value = contract()
    meta = value["oracle"]["databases"]["template1"]["metadata"]
    meta["acl"] = ["=c/cf_owner", "cf_owner=CTc/cf_owner"]
    cluster.validate(value, "e" * 64)
    meta["acl"].append("cf_reader=CTc/cf_owner")
    with pytest.raises(retained.RestoreFailure, match="cluster_database_properties_unsupported"):
        cluster.validate(value, "e" * 64)


@pytest.mark.parametrize(
    "change",
    [
        "bootstrap_collision",
        "database_acl",
        "database_settings",
        "missing_db",
        "source_hash",
        "producer",
        "arbitrary_sql",
    ],
)
def test_cluster_contract_rejects_unsupported_scope_before_execution(change):
    value = contract()
    if change == "bootstrap_collision":
        value["oracle"]["roles"].append(ROLE)
    elif change == "database_acl":
        value["oracle"]["databases"]["app_one"]["metadata"]["acl"] = ["public=CT"]
    elif change == "database_settings":
        value["oracle"]["databases"]["app_one"]["metadata"]["settings"] = [[None, ["work_mem=1GB"]]]
    elif change == "missing_db":
        del value["oracle"]["databases"]["postgres"]
    elif change == "source_hash":
        value["oracle_source_sha256"] = "0" * 64
    elif change == "producer":
        value["producer_major"] = 18
    else:
        value["sql"] = "SELECT anything"
    with pytest.raises(retained.RestoreFailure):
        cluster.validate(value, "e" * 64)


class ScriptRun:
    def __init__(self, fault=None):
        self.bootstrap_role, self.calls, self.fault = ROLE, [], fault
        self.before = {
            "system": {db: "1" * 64 for db in ("postgres", "template0", "template1")},
            "task": "2" * 64,
        }

    def remaining(self, maximum):
        return maximum

    def command(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if "--file=-" in argv:
            assert kwargs["stdin_fd"] is not None
            os.read(kwargs["stdin_fd"], 65536)
            return subprocess.CompletedProcess(
                argv,
                3 if self.fault == "sql_error" else 0,
                "",
                "PRIVATE SQL/PASSWORD" if self.fault == "sql_error" else "",
            )
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.mark.parametrize("template0_changed", [False, True])
def test_real_baseline_command_checks_template0_without_connecting(
    tmp_path, monkeypatch, template0_changed
):
    class BaselineRun(ScriptRun):
        template0_identity = {"oid": 4, "datname": "template0", "datallowconn": False}

        def command(self, argv, **kwargs):
            assert "--dbname=template0" not in argv
            result = super().command(argv, **kwargs)
            if "--command" in argv:
                statement = argv[-1]
                if statement == cluster.SYSTEM_SQL:
                    assert (
                        "SELECT row_to_json(d) FROM pg_database d WHERE datname='template0'"
                        in statement
                    )
                    result.stdout = cluster.digest(self.template0_identity)
                elif "BEGIN READ ONLY" in statement:
                    assert cluster.TASK_SQL.replace("__TASK__", ROLE) in statement
                    result.stdout = json.dumps(dict(task=[True, True, True, True, True, False], initdb=initdb_identity()))
                else:
                    assert statement.startswith("ALTER DATABASE")
                    assert '"template0"' not in statement
            return result

    run = BaselineRun()
    before = cluster.baseline(run, "a" * 64)
    assert set(before["system"]) == {"postgres", "template1"}
    assert [
        next(arg for arg in argv if arg.startswith("--dbname=")) for argv, _ in run.calls
    ] == ["--dbname=postgres", "--dbname=template1", "--dbname=postgres"]
    if template0_changed:
        run.template0_identity = dict(run.template0_identity, datallowconn=True)
    expected = oracle()

    def capture(*args, **kwargs):
        assert not template0_changed, "catalog drift must block before oracle capture"
        return expected

    monkeypatch.setattr(cluster, "capture", capture)
    path = tmp_path / "public.sql"
    path.write_bytes(b"-- unchanged native public unit script\nSELECT 1;\n")
    with path.open("rb") as source:
        if template0_changed:
            with pytest.raises(retained.RestoreFailure, match="cluster_initdb_baseline_changed"):
                cluster.restore(run, "a" * 64, source.fileno(), expected, before)
        else:
            assert cluster.restore(run, "a" * 64, source.fileno(), expected, before)[
                "independent_oracles_matched"
            ]
    assert all("--dbname=template0" not in argv for argv, _ in run.calls)


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "sql_error",
        "early_quit",
        "truncated",
        "owner",
        "acl",
        "extension",
        "public_schema",
        "membership",
        "baseline",
        "task",
    ],
)
def test_native_script_unmodified_and_independent_oracle_required(tmp_path, monkeypatch, fault):
    original = b"-- native pg_dumpall public unit bytes\nCOPY public.sample FROM stdin;\n1\n\\.\n"
    if fault == "early_quit":
        original += b"\\q\n-- second database never restored\n"
    if fault == "truncated":
        original += b"-- second database missing\n"
    path = tmp_path / "public.sql"
    path.write_bytes(original)
    run = ScriptRun(fault)
    expected = oracle()
    actual = deepcopy(expected)
    if fault in {"early_quit", "truncated", "owner", "acl", "extension", "public_schema"}:
        actual["databases"]["app_two"]["schema"] = "0" * 64
    if fault == "membership":
        actual["globals"] = "0" * 64
    baseline = deepcopy(run.before)
    if fault == "baseline":
        baseline["system"]["postgres"] = "0" * 64
    if fault == "task":
        baseline["task"] = "0" * 64
    monkeypatch.setattr(cluster, "capture", lambda *a, **k: actual)
    monkeypatch.setattr(cluster, "baseline", lambda *a, **k: baseline)
    with path.open("rb") as source:
        if fault:
            with pytest.raises(retained.RestoreFailure):
                cluster.restore(run, "a" * 64, source.fileno(), expected, run.before)
        else:
            cluster.restore(run, "a" * 64, source.fileno(), expected, run.before)
    assert path.read_bytes() == original
    argv = run.calls[0][0]
    assert (
        "psql" in argv
        and "-X" in argv
        and "--no-password" in argv
        and "--set=ON_ERROR_STOP=1" in argv
    )
    assert "--single-transaction" not in argv
    assert "--host=/run/postgresql" in argv and "--set=VERBOSITY=sqlstate" in argv
    assert not any("skip" in str(x) for x in run.calls)


def test_public_cluster_definition_has_two_serial_fresh_clusters_and_native_dump():
    plan = public.cluster_preparation()
    assert plan["cluster_sequence"] == [
        "new_source",
        "destroy_source",
        "new_target",
        "destroy_target",
    ]
    assert plan["source_bootstrap"] != plan["target_bootstrap"]
    assert (
        "pg_dumpall" in public.CLUSTER_DUMP_COMMAND
        and "--no-role-passwords" in public.CLUSTER_DUMP_COMMAND
    )
    assert plan["rows_per_application_database"] == 3
    for clause in ("GRANT", "REVOKE", "ALTER DEFAULT PRIVILEGES", "CREATE SEQUENCE"):
        assert clause in public.CLUSTER_SEED_SQL
    assert plan["execution_supported"] is plan["restore_admitted"] is False


def test_public_cluster_plan_stays_pure_and_budget_is_public_only(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("plan touched runtime")

    monkeypatch.setattr(public, "_PristineFixtureRun", forbidden)
    monkeypatch.setattr(cloud, "controller_limits", forbidden)
    stdout = io.StringIO()
    assert public.entry(["--plan-cluster-script"], stdout=stdout) == 0
    result = json.loads(stdout.getvalue())
    assert result["public_limits"] == dict(
        total_seconds=600, phase_seconds=300, cleanup_seconds_per_phase=90,
        pg_memory_bytes=768 * cloud.MIB, pgdata_soft_budget_bytes=512 * cloud.MIB,
        disk_reserve_bytes=4 * 1024**3, inode_reserve=cloud.INODE_RESERVE,
    )
    assert cloud.TOTAL_SECONDS == 1800 and cloud.ACCEPTED_ADMISSION_SHA256 is None


@pytest.mark.parametrize("option", ["--sql", "--dsn", "--image", "--path", "--budget"])
def test_public_cluster_cli_rejects_arbitrary_inputs(monkeypatch, option):
    monkeypatch.setattr(public, "run_cluster_fixture", lambda **kw: pytest.fail("dispatched"))
    with pytest.raises(SystemExit) as error:
        public.entry(["--run-fixed-public-cluster-fixture", option, "unit"], stdout=io.StringIO())
    assert error.value.code == 2


def test_public_cluster_cli_rejects_combined_modes_and_unbounded_runner(monkeypatch):
    monkeypatch.setattr(public, "_PristineFixtureRun", lambda **kw: pytest.fail("created"))
    output = io.StringIO()
    assert public.entry(
        ["--run-fixed-public-cluster-fixture", "--run-fixed-public-fixture"], stdout=output
    ) == 2
    assert json.loads(output.getvalue())["primary_error"]["code"] == "fixture_mode_rejected"
    result = public.run_cluster_fixture(runner=subprocess.run)
    assert result["primary_error"]["code"] == "fixture_unbounded_runner_rejected"
    assert not result["execution_performed"]


@pytest.mark.parametrize("fault", [None, "reserve", "image", "pgdata", "target_sql", "output",
                                  "source_cancel", "target_cancel"])
def test_public_cluster_real_runner_route_is_bounded_and_cleans_before_output(
    public_simulation, monkeypatch, fault
):
    runs, controller_calls, client_calls = [], [], []
    original_init = public._PristineFixtureRun.__init__
    raw = b"-- fixed offline native public bytes\nSELECT 1;\n"
    expected = oracle()
    expected["databases"]["cf_cluster_one"] = expected["databases"].pop("app_one")
    expected["databases"]["cf_cluster_two"] = expected["databases"].pop("app_two")

    def init(run, role, *, runner=None):
        assert runner is None  # Exercise the real path, with only its process boundary mocked.
        original_init(run, role, runner=runner)
        runs.append(run)
        assert run.limits["total_seconds"] == 300 and run.limits["cleanup_seconds"] == 90
        assert run.limits["pg_memory_bytes"] == 768 * cloud.MIB
        assert run.limits["pgdata_bytes"] == 512 * cloud.MIB

    class Docker(shared_tests.PublicDocker):
        def __call__(self, argv, **kwargs):
            args = argv[5:]
            if args[:2] == ["volume", "create"]:
                assert not self.volumes and not self.containers, "source was not fully removed"
            if args[0] == "exec" and "/bin/bash" in args:
                self.calls.append(args)
                assert public.CLUSTER_DUMP_COMMAND in args
                return self.result(argv, base64.b64encode(raw).decode())
            if "psql" in args:
                self.calls.append(args)
                if "--file=-" in args:
                    target = "--username=" + public.CLUSTER_TARGET_BOOTSTRAP in args
                    if fault == ("target_cancel" if target else "source_cancel"):
                        raise cloud.RehearsalBlocked("runtime:interrupted")
                    payload = os.read(kwargs["stdin"], 65536)
                    if target:
                        assert payload == raw
                        if fault == "target_sql":
                            return self.result(argv, code=3, stderr="PRIVATE SQL")
                return self.result(argv)
            return super().__call__(argv, **kwargs)

    docker = Docker(failure="image_volume" if fault == "image" else None)
    if fault == "pgdata":
        docker.used = 512 * cloud.MIB + 1024

    def diagnostic(argv, **kwargs):
        assert controller_calls and all(run.runner is None for run in runs)
        assert kwargs["terminate_descendants"] is True and kwargs["timeout"] <= 210
        assert callable(kwargs["child_observer"]) and callable(kwargs["check_capacity"])
        kwargs["client_limits"]()
        kwargs["check_capacity"]()
        return docker(argv, stdin=kwargs["stdin_fd"])

    def query(run, container_id, database, statement):
        if statement == cluster.SETTINGS_SQL:
            return ["/var/lib/postgresql/data", "/var/lib/postgresql/data/postgresql.conf",
                    "/var/lib/postgresql/data/pg_hba.conf", "", "", "/run/postgresql"]
        return deepcopy(public.CLUSTER_READBACK_EXPECTED)

    monkeypatch.setattr(public._PristineFixtureRun, "__init__", init)
    monkeypatch.setattr(cloud, "controller_limits", lambda: controller_calls.append(True))
    monkeypatch.setattr(cloud, "client_limits", lambda timeout: client_calls.append(timeout))
    monkeypatch.setattr(retained, "_diagnostic_run", diagnostic)
    monkeypatch.setattr(cloud.os, "statvfs", lambda path: SimpleNamespace(
        f_bavail=4 * 1024**3 - 1 if fault == "reserve" else 8 * 1024**3,
        f_frsize=1, f_favail=20000))
    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "capture", lambda *args, **kwargs: deepcopy(expected))
    monkeypatch.setattr(cluster, "baseline", lambda *args, **kwargs: {"system": "unit", "task": "unit"})

    class Output(io.StringIO):
        def write(self, value):
            assert not docker.volumes and not docker.containers
            assert not list(public_simulation.iterdir())
            if fault == "output":
                raise BrokenPipeError("offline output failure after verified cleanup")
            return super().write(value)

    output = Output()
    if fault == "output":
        with pytest.raises(BrokenPipeError):
            public.entry(["--run-fixed-public-cluster-fixture"], stdout=output)
    else:
        code = public.entry(["--run-fixed-public-cluster-fixture"], stdout=output)
        result = json.loads(output.getvalue())
        assert result["cleanup"]["complete"] and result["cleanup_error"] is None
        assert code == (2 if fault else 0)
        assert not any(result[k] for k in ("restore_admitted", "private_apply_qualified",
                                          "real_container_execution_qualified"))
        if fault == "target_sql":
            assert result["primary_error"]["code"] == "cluster_native_psql_failed"
        if fault in {"source_cancel", "target_cancel"}:
            assert result["primary_error"]["code"] == "fixture_backend_blocked"
            assert result["primary_error"]["reason"] == "runtime:interrupted"
        if fault in {"reserve", "image"}:
            assert not any(a[:2] == ["volume", "create"] for a in docker.calls)
    assert controller_calls == [True] and cloud.ACCEPTED_ADMISSION_SHA256 is None
    assert len(runs) == (1 if fault in {"reserve", "image", "pgdata", "source_cancel"} else 2)
    assert not docker.volumes and not docker.containers and not list(public_simulation.iterdir())
    for run in runs:
        assert run.owner.deadline == run.deadline
        assert run.deadline - run.limits["cleanup_seconds"] < run.deadline
    if fault != "reserve":
        assert client_calls


@pytest.mark.parametrize("failure", ["sql", "timeout"])
def test_cluster_failure_then_term_during_real_owned_cleanup_preserves_primary(
    public_simulation, monkeypatch, failure
):
    import select

    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    processes, events = [], []

    class Docker(shared_tests.PublicDocker):
        sent_term = False

        def __call__(self, argv, **kwargs):
            args = argv[5:]
            if "psql" in args and "--file=-" in args:
                events.append("primary_failure")
                if failure == "timeout":
                    raise subprocess.TimeoutExpired(argv, 1)
                return self.result(argv, code=3, stderr="PRIVATE SQL")
            if args[0] == "rm":
                assert processes and not cloud.stack.psutil.pid_exists(processes[0].pid)
                handler = signal.getsignal(signal.SIGTERM)
                if not callable(handler) or handler == handlers[signal.SIGTERM]:
                    pytest.fail("cancellation handler restored before owned cleanup finished")
                if not self.sent_term:
                    events.append("term_during_cleanup")
                    self.sent_term = True
                    signal.raise_signal(signal.SIGTERM)  # Controller only; real cleanup defers it.
                events.append("container_remove")
            return super().__call__(argv, **kwargs)

    docker = Docker()

    def popen(argv, **kwargs):
        assert argv[5:7] == ["start", "--attach"] and len(argv) == 8
        program = ('import os,signal,time;signal.signal(signal.SIGTERM,lambda *a:os.write(2,b"FORWARDED_TERM"));'
                   'os.write(1,b"UNIT-READY");time.sleep(30)')
        process = shared_tests.UNIT_POPEN([sys.executable, "-I", "-B", "-c", program], **kwargs)
        processes.append(process)
        assert select.select([process.stdout], [], [], 3)[0]
        assert os.read(process.stdout.fileno(), 10) == b"UNIT-READY"
        docker.container(argv[-1])["State"].update(Running=True, Status="running")
        return process

    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    monkeypatch.setattr(cloud, "_StartupObserver", shared_tests.ORIGINAL_PUBLIC_OBSERVER)
    monkeypatch.setattr(cluster, "baseline", lambda *args, **kwargs: {"system": "unit", "task": "unit"})
    monkeypatch.setattr(cluster, "query", lambda *args: [
        "/var/lib/postgresql/data", "/var/lib/postgresql/data/postgresql.conf",
        "/var/lib/postgresql/data/pg_hba.conf", "", "", "/run/postgresql"])
    try:
        result = public.run_cluster_fixture(runner=docker)
        assert events.index("primary_failure") < events.index("term_during_cleanup")
        assert result["primary_error"] == {"stage": "source_seed", "code":
            "command_timed_out" if failure == "timeout" else "cluster_fixture_seed_failed"}
        # Pending TERM is reported separately on exiting the deferred cleanup;
        # primary SQL/timeout evidence is retained even though cleanup finished.
        assert result["cleanup_error"]["reason"] == "runtime:interrupted"
        assert result["status"] == "blocked" and not result["cleanup"]["complete"]
        assert len(processes) == 1 and processes[0].returncode == -signal.SIGKILL
        assert not cloud.stack.psutil.pid_exists(processes[0].pid)
        assert "FORWARDED_TERM" not in result["startup_diagnostics"]["excerpt"]
        assert not docker.volumes and not docker.containers and not list(public_simulation.iterdir())
        assert sum(a[0] == "create" and docker.flags(a, "--name")[0].endswith("-pg") for a in docker.calls) == 1
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            process.stdout.close()
            process.stderr.close()
    assert {sig: signal.getsignal(sig) for sig in handlers} == handlers


def test_v3_policy_is_explicit_source_bound_and_uses_unchanged_limits(base_packet):
    request = deepcopy(base_packet)
    request.update(
        schema="costflow.cloud_disk_restore_request.v3", cluster=contract(), decoded_sha256="e" * 64
    )
    request["runtime_startup_sha256"] = cloud._runtime_identity(
        profile="pristine", bootstrap_role=ROLE
    )["startup_sha256"]
    before = deepcopy(request)
    limits = cloud.policy(request)
    assert request == before and limits["pg_memory_bytes"] == 2 * 1024**3
    assert limits["decode_bytes"] == 5 * 1024**3 and limits["pgdata_bytes"] == 12 * 1024**3
    assert limits["total_seconds"] == 1800 and limits["cleanup_seconds"] == 90
    request["cluster"]["oracle"]["roles"].append(ROLE)
    with pytest.raises(retained.RestoreFailure, match="cluster_bootstrap_name_collision"):
        cloud.policy(request)


def test_native_oracles_are_fixed_readonly_clients_and_never_dump_to_host():
    assert "pg_dump" in cluster.NATIVE_HASH_COMMAND and "| sha256sum" in cluster.NATIVE_HASH_COMMAND
    assert "set -euo pipefail" in cluster.NATIVE_HASH_COMMAND
    assert "GRANT" not in cluster.GLOBAL_SQL and "pg_auth_members" in cluster.GLOBAL_SQL
    assert "pg_parameter_acl" in cluster.GLOBAL_SQL
    assert "datacl" in cluster.DATABASE_SQL and "setconfig" in cluster.DATABASE_SQL
    assert "n.nspname<>'public'" in cluster.SYSTEM_SQL
    assert "e.extversion" in cluster.CATALOG_SQL and "pg_default_acl" in cluster.CATALOG_SQL
    assert "nspacl" in cluster.CATALOG_SQL and "unchanged_initdb_bootstrap" in cluster.CATALOG_SQL


@pytest.mark.parametrize(
    "fault", [None, "sql_error", "early_quit", "truncated", "cleanup", "both", "source_cleanup",
              "source_timeout", "target_timeout", "source_cleanup_delay", "target_budget_clamped",
              "diagnostic_failure", "diagnostic_truncated", "diagnostic_failure_cleanup",
              "source_initdb_baseline", "source_baseline_recheck", "target_initdb_baseline",
              "baseline_diagnostic_failure", "baseline_diagnostic_truncated", "baseline_diagnostic_failure_cleanup"]
)
def test_public_native_roundtrip_two_fresh_clusters_sequential_with_failures(
    tmp_path, monkeypatch, fault
):
    events, live, constructed = [], set(), []
    baseline_calls = [0, 0]
    baseline_stages = {(0, 1): "source_initdb_baseline", (0, 2): "source_baseline_recheck",
                       (1, 1): "target_initdb_baseline"}
    failed_baseline = "source_initdb_baseline" if fault and fault.startswith("baseline_diagnostic_") else (
        fault if fault in baseline_stages.values() else None)
    clock = [1000.0]
    monkeypatch.setattr(cloud.time, "monotonic", lambda: clock[0])
    expected = oracle()
    expected["databases"]["cf_cluster_one"] = expected["databases"].pop("app_one")
    expected["databases"]["cf_cluster_two"] = expected["databases"].pop("app_two")
    raw = b"-- PostgreSQL database cluster dump\nCOPY public.sample FROM stdin;\n1\n\\.\n"
    if fault == "early_quit":
        raw += b"\\q\n-- second database never restored\n"
    elif fault == "truncated":
        raw += b"-- EOF before second database\n"

    class Run:
        def __init__(self, role, *, runner=None):
            assert not live, "clusters overlapped or source cleanup was bypassed"
            self.bootstrap_role = role
            self.ordinal = len(constructed)
            self.run_id = "public-unit-" + str(self.ordinal)
            self.pg_id = str(self.ordinal + 1) * 64
            self.volume = "unit-volume-" + str(self.ordinal)
            self.directory = tmp_path / self.run_id
            self.directory.mkdir()
            self.runtime_identity = cloud._runtime_identity(profile="pristine", bootstrap_role=role)
            self.startup_observer = self.pg_state = None
            self.postgres_start_attempted = self.postgres_start_dispatched = True
            self.clock = cloud.time.monotonic
            self.started_at = self.clock()
            self.cleaning = False
            self.deadline = self.clock() + 300
            self.owner = SimpleNamespace(deadline=self.deadline)
            self.limits = {"cleanup_seconds": 90}
            constructed.append(self)
            live.add(self.run_id)
            events.append("create_source" if self.ordinal == 0 else "create_target")

        def remaining(self, maximum):
            return cloud._CloudOwnedRun.remaining(self, maximum)

        def write_file(self, path, content):
            path.write_bytes(content)

        def docker(self, *args, **kwargs):
            assert args[0] == "exec" and args[4] == public.CLUSTER_DUMP_COMMAND
            events.append("native_pg_dumpall")
            return base64.b64encode(raw).decode()

        def command(self, argv, **kwargs):
            if "--file=-" in argv:
                if self.ordinal == 0:
                    events.append("native_source_seed")
                if fault == ("source_timeout" if self.ordinal == 0 else "target_timeout"):
                    clock[0] = self.deadline - 90
                    self.remaining(1)
                payload = os.read(kwargs["stdin_fd"], 65536)
                if self.ordinal == 1:
                    assert payload == raw  # No skipped CREATE ROLE or rewritten bytes.
                    events.append("native_psql_restore")
                    return subprocess.CompletedProcess(
                        argv,
                        3 if fault in {"sql_error", "both"} else 0,
                        "",
                        "PRIVATE SQL/PASSWORD" if fault in {"sql_error", "both"} else "",
                    )
            return subprocess.CompletedProcess(argv, 0, "", "")

        def cleanup(self):
            self.cleaning = True
            assert self.remaining(90) > 0
            assert self.owner.deadline == self.deadline
            assert self.deadline == min(self.started_at + 300, 1600)
            assert self.deadline <= (1510 if self.ordinal == 0 else 1600)
            events.append("cleanup_source" if self.ordinal == 0 else "cleanup_target")
            if self.ordinal == 1 and fault in {"diagnostic_failure", "diagnostic_truncated", "diagnostic_failure_cleanup"}:
                assert events.index("diagnostic") < events.index("cleanup_target")
            if failed_baseline and self.ordinal == (1 if failed_baseline == "target_initdb_baseline" else 0):
                assert events.index("diagnostic") < len(events) - 1
            if fault == "source_cleanup_delay" and self.ordinal == 0:
                clock[0] = 1511  # Late completion must not spend target's 90s cleanup window.
            if fault == "target_budget_clamped" and self.ordinal == 0:
                clock[0] = 1305  # A late source cleanup must not extend the total deadline.
            failed = (
                fault == "source_cleanup"
                and self.ordinal == 0
                or fault == "baseline_diagnostic_failure_cleanup"
                or fault in {"cleanup", "both", "diagnostic_failure_cleanup"}
                and self.ordinal == 1
            )
            if not failed:
                live.remove(self.run_id)
            return dict(
                complete=not failed,
                errors=["unit_owned_cleanup_failed"] if failed else [],
                resources={},
            )

    def capture(run, *args, **kwargs):
        result = deepcopy(expected)
        if "details" in kwargs:
            kwargs["details"].update(schema=cluster.ORACLE_SCHEMA, globals={"memberships": [
                dict(grantor="source" if run.ordinal == 0 else "observed") for _ in range(40)]})
        if run.ordinal == 1 and fault in {"early_quit", "truncated", "diagnostic_failure", "diagnostic_truncated",
                                         "diagnostic_failure_cleanup"}:
            result["databases"]["cf_cluster_two"]["data"] = "0" * 64
        return result

    formatter = public._public_oracle_diff

    def diagnose(*args, **kwargs):
        events.append("diagnostic")
        if fault in {"diagnostic_failure", "diagnostic_failure_cleanup",
                     "baseline_diagnostic_failure", "baseline_diagnostic_failure_cleanup"}:
            raise RuntimeError("PRIVATE-DIAGNOSTIC-ERROR")
        return formatter(*args, **kwargs)

    def query(run, cid, database, statement):
        if statement != cluster.TASK_SQL.replace("__TASK__", run.bootstrap_role):
            assert statement == public.CLUSTER_READBACK_SQL
            return deepcopy(public.CLUSTER_READBACK_EXPECTED)
        baseline_calls[run.ordinal] += 1
        at_stage = baseline_stages.get((run.ordinal, baseline_calls[run.ordinal]))
        proof = initdb_identity(run.bootstrap_role)
        if at_stage == failed_baseline and failed_baseline is not None:
            proof = pg15_oid_identity(run.bootstrap_role)
            proof["zz_PRIVATE-PROOF-KEY"] = "PRIVATE-PROOF-VALUE"
            if fault == "baseline_diagnostic_truncated":
                proof["bootstrap"] = [None, None]
                proof["memberships"] = [[None] * 7 for _ in range(3)]
        return dict(task=[], initdb=proof)

    monkeypatch.setattr(public, "_PristineFixtureRun", Run)
    monkeypatch.setattr(public, "_prepare_pristine_fixture", lambda *args: None)
    monkeypatch.setattr(retained, "_default_secret", lambda: "public-unit-target-only")
    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "capture", capture)
    monkeypatch.setattr(public, "_public_oracle_diff", diagnose)
    result = public.run_cluster_fixture(runner=lambda *args: pytest.fail("real process"))
    assert "PRIVATE" not in json.dumps(result) and "PASSWORD" not in json.dumps(result)
    if failed_baseline:
        assert result["primary_error"] == {"stage": failed_baseline, "code": "cluster_initdb_memberships_rejected"}
        assert len(constructed) == (2 if failed_baseline == "target_initdb_baseline" else 1)
        assert events.count("cleanup_source") == 1 and "native_psql_restore" not in events
        assert (result["cleanup_error"] is not None) == (fault == "baseline_diagnostic_failure_cleanup")
        assert bool(live) == (fault == "baseline_diagnostic_failure_cleanup")
        report = result["oracle_diff"]
        assert report["stage"] == failed_baseline
        if fault in {"baseline_diagnostic_failure", "baseline_diagnostic_failure_cleanup"}:
            assert report["status"] == "unavailable"

        else:
            assert len(report["differences"]) <= 16 and len(json.dumps(report).encode()) <= 4096
            assert report["truncated"] == (fault == "baseline_diagnostic_truncated")
            assert report["differences"][0] == dict(path="/initdb/bootstrap/0", kind="type",
                expected_type="integer", observed_type="null" if report["truncated"] else "string")
            if not report["truncated"]:
                assert {r["path"] for r in report["differences"] if r["kind"] == "type"} == {
                    "/initdb/bootstrap/0", *{"/initdb/memberships/" + str(row) + "/" + str(field)
                        for row in range(3) for field in (0, 2, 4)}}
        if failed_baseline == "source_initdb_baseline":
            assert "native_source_seed" not in events
        else:
            assert "native_source_seed" in events
        assert baseline_calls == {"source_initdb_baseline": [1, 0], "source_baseline_recheck": [2, 0],
                                  "target_initdb_baseline": [2, 1]}[failed_baseline]
        return
    if fault == "source_cleanup":
        assert len(constructed) == 1 and events.count("cleanup_source") == 1
        assert result["cleanup_error"] and result["primary_error"]
        return
    if fault in {"source_timeout", "source_cleanup_delay"}:
        assert len(constructed) == 1 and events.count("cleanup_source") == 1 and not live
        assert result["primary_error"]["code"] == "cloud_deadline_exhausted"
        assert result["cleanup"]["complete"] and result["cleanup_error"] is None
        return
    assert len(constructed) == 2
    assert (
        events.index("cleanup_source")
        < events.index("create_target")
    )
    if fault != "target_timeout":
        assert events.index("create_target") < events.index("native_psql_restore")
    assert constructed[0].bootstrap_role != constructed[1].bootstrap_role
    if fault and fault != "target_budget_clamped":
        assert result["status"] == "blocked"
        if fault in {"sql_error", "both"}:
            assert result["primary_error"]["code"] == "cluster_native_psql_failed"
        elif fault in {"early_quit", "truncated", "diagnostic_failure", "diagnostic_truncated", "diagnostic_failure_cleanup"}:
            assert result["primary_error"]["code"] == "cluster_independent_oracle_mismatch"
        elif fault == "target_timeout":
            assert result["primary_error"]["code"] == "cloud_deadline_exhausted" and not live
        assert (result["cleanup_error"] is not None) == (fault in {"cleanup", "both", "diagnostic_failure_cleanup"})
        if fault in {"diagnostic_failure", "diagnostic_failure_cleanup"}:
            assert result["oracle_diff"]["status"] == "unavailable"
        if fault == "diagnostic_truncated":
            assert result["oracle_diff"]["truncated"] and not live
            assert len(result["oracle_diff"]["differences"]) == 16
            assert len(json.dumps(result["oracle_diff"]).encode()) <= 4096
    else:
        assert result["status"] == "public_cluster_fixture_observed_not_qualified"
        assert result["primary_error"] is result["cleanup_error"] is None and not live


def test_pristine_settings_oracle_is_not_vendor_preload_config():
    assert "shared_preload_libraries=''" in cluster.bootstrap(ROLE, cloud.LAYOUT_GUARD)
    assert "config_file" in cluster.SETTINGS_SQL and "hba_file" in cluster.SETTINGS_SQL
    assert "source /usr/local/bin/docker-entrypoint.sh" in cluster.bootstrap(
        ROLE, cloud.LAYOUT_GUARD
    )
    assert str(public.MAX_BYTES) != str(
        5 * 1024**3
    )  # Public micro cap is never the private decode cap.


def test_bound_public_plan_is_fixed_pure_and_separate_from_v2(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("plan attempted a resource, file, private admission or process")
    monkeypatch.setattr(cloud._CloudOwnedRun, "_init_owned", forbidden)
    monkeypatch.setattr(retained.subprocess, "Popen", forbidden)
    monkeypatch.setattr(cloud, "admit", forbidden)
    output = io.StringIO()
    assert public.entry(["--plan-bound-cluster-script"], stdout=output) == 0
    plan = json.loads(output.getvalue())
    old = public.cluster_preparation()
    assert plan["contract_schema"] == cluster.BOUND_CONTRACT_SCHEMA and plan["source_capture"] is True
    assert plan["public_limits"] == old["public_limits"]
    assert plan["dump_command_sha256"] == cloud.fingerprint(public.BOUND_CLUSTER_DUMP_COMMAND) != old["dump_command_sha256"]
    assert plan["pg_net_database"] == public.CLUSTER_DATABASES[0]
    assert "pg_dumpall --clean --if-exists " in public.BOUND_CLUSTER_DUMP_COMMAND
    assert "--clean" not in public.CLUSTER_DUMP_COMMAND
    assert plan["source_bootstrap"] == "supabase_admin" != plan["target_bootstrap"]
    assert plan["locale"] == "en_US.UTF-8" and len(plan["extensions"]) == 7
    assert old["contract_schema"] == cluster.CONTRACT_SCHEMA
    assert "COSTFLOW-PUBLIC-FAKE" not in output.getvalue()
    for role, key in ((public.BOUND_SOURCE_BOOTSTRAP, "source_startup"), (ROLE, "target_startup")):
        body = public._bound_bootstrap(role)
        assert body.startswith("set -euo pipefail\nexport PATH=/usr/local/bin:/usr/bin:/bin")
        assert f'test "$POSTGRES_USER" = {role}' in body and "--locale=en_US.UTF-8" in body
        assert "shared_preload_libraries=pg_net " in body and "session_preload_libraries=supautils " in body
        assert "-c pg_net.database_name=cf_cluster_one " in body
        assert "privileged_extensions_superuser=supabase_admin" in body
        assert plan[key]["bootstrap_sha256"] == public.hashlib.sha256(body.encode()).hexdigest()
        assert plan[key]["startup_sha256"] != old[key]["startup_sha256"]
        for name, digest in public.BOUND_HOOKS.items():
            assert digest in body and public.BOUND_HOOK_ROOT + "/" + name in body
        assert all(word not in body for word in ("chmod", "chown", "getkey", "pgsodium.getkey", "pg_net/after-create"))
    assert "create_secret(" not in public.BOUND_VAULT_SQL and "decrypted_secrets" not in public.BOUND_VAULT_SQL
    assert all(name in public.BOUND_VAULT_SQL for name in ("nonce", "created_at", "updated_at", "key_id"))
    assert "CREATE ROLE supabase_admin" not in public.BOUND_GLOBAL_SEED
    assert "CREATE SCHEMA extensions AUTHORIZATION supabase_admin" in public.BOUND_GLOBAL_SEED
    assert dict((name, schema) for name, _, schema in public.BOUND_EXTENSIONS) == {
        "pg_graphql": "graphql", "supabase_vault": "vault",
        **dict.fromkeys(("pg_net", "pg_stat_statements", "pgcrypto", "pgjwt", "uuid-ossp"), "extensions")}
    for rejected in (public.CLUSTER_SOURCE_BOOTSTRAP, "other_public_source"):
        with pytest.raises(retained.RestoreFailure, match="fixture_bootstrap_rejected"):
            public._bound_bootstrap(rejected)
    with pytest.raises(retained.RestoreFailure):
        cluster.bootstrap(public.BOUND_SOURCE_BOOTSTRAP, cloud.LAYOUT_GUARD)
    assert cloud.ACCEPTED_ADMISSION_SHA256 is None
    with pytest.raises(SystemExit):
        public.entry(["--run-fixed-public-bound-cluster-fixture", "--sql", "SELECT 1"], stdout=io.StringIO())
    output = io.StringIO()
    assert public.entry(["--run-fixed-public-bound-cluster-fixture", "--run-fixed-public-cluster-fixture"], stdout=output) == 2
    assert json.loads(output.getvalue())["primary_error"]["code"] == "fixture_mode_rejected"


@pytest.mark.parametrize("fault", [None, "owner", "version", "schema", "acl", "settings", "source_metadata",
                                   "hook_acl", "noop_acl", "target_sql", "both", "source_cleanup", "dump_output", "output",
                                   "source_identity", "source_membership", "bound_baseline",
                                   "oracle_diagnostic_failure", "oracle_diagnostic_failure_cleanup",
                                   "schema_owner", "schema_acl", "default_acl", "conditions",
                                   "catalog_projection_failure", "catalog_projection_failure_cleanup",
                                   "postgres_acl_missing", "postgres_settings_missing", "legacy_special_metadata_missing", "target_baseline"])
def test_bound_public_native_flow_uses_real_v3_oracles_and_existing_owned_backend(
    public_simulation, monkeypatch, fault
):
    # The actual owned backend, baseline, capture, validate and restore run;
    # only OS/Docker/query results and native pg_dump hashes are simulated.
    events, runs, manifests = [], [], []
    original_init = public._BoundFixtureRun.__init__
    original_capture = cluster.capture
    raw = b"-- fixed offline native public v3 script\nSELECT 1;\n"
    raw_sha = public.hashlib.sha256(raw).hexdigest()
    noop = [False]
    source_baselines = [0]
    target_baselines = [0]
    metadata = {name: dict(oracle()["databases"]["postgres"]["metadata"],
        owner=public.BOUND_SOURCE_BOOTSTRAP if name in ("postgres", "template1") else "cf_owner",
        is_template=name == "template1", collate="en_US.UTF-8", ctype="en_US.UTF-8")
        for name in ("postgres", "template1", *public.CLUSTER_DATABASES)}
    for name in ("postgres", public.CLUSTER_DATABASES[1]):
        meta = metadata[name]
        meta.update(acl=[meta["owner"] + "=CTc/" + meta["owner"], "cf_reader=c/" + meta["owner"]],
            settings=[[None, ["app.settings.jwt_secret=COSTFLOW-PUBLIC-FAKE-JWT-DO-NOT-USE",
                              "app.settings.jwt_aud=COSTFLOW-PUBLIC-FAKE-AUDIENCE"]]])

    def init(run, role, *, runner=None):
        assert runner is None
        original_init(run, role, runner=runner)
        runs.append(run)
        assert run.limits["pg_memory_bytes"] == 768 * cloud.MIB and run.limits["pids"] == 64
        assert run.limits["pgdata_bytes"] == 512 * cloud.MIB and run.limits["disk_reserve_bytes"] == 4 * 1024**3
        assert run.limits["total_seconds"] == 300 and run.limits["cleanup_seconds"] == 90
        assert run.bootstrap_role == role in (public.BOUND_SOURCE_BOOTSTRAP, ROLE)
        assert f'test "$POSTGRES_USER" = {role}\n' in run.bootstrap

    class Docker(shared_tests.PublicDocker):
        def __call__(self, argv, **kwargs):
            args = argv[5:]
            if args[:2] == ["volume", "create"]:
                assert not self.volumes and not self.containers, "source not fully destroyed before fresh target"
                events.append("new_cluster")
            if args[0] == "exec" and "/bin/bash" in args:
                assert public.BOUND_CLUSTER_DUMP_COMMAND in args
                events.append("native_dumpall")
                if fault == "source_cleanup":
                    self.failure = "container_remove"
                return self.result(argv, "x" * 65536 if fault == "dump_output" else base64.b64encode(raw).decode())
            if "psql" in args:
                if "--file=-" in args:
                    target = "--username=" + ROLE in args
                    payload = os.read(kwargs["stdin"], 65536)
                    if target:
                        if "target_restore" not in events:
                            assert payload == raw
                            events.append("target_restore")
                            if fault in {"target_sql", "both"}:
                                self.failure = "container_remove" if fault == "both" else None
                                return self.result(argv, code=3, stderr="PRIVATE-ERROR")
                            if fault in {"oracle_diagnostic_failure_cleanup", "catalog_projection_failure_cleanup"}:
                                self.failure = "container_remove"
                        else:
                            assert payload == public.BOUND_EXTENSION_SQL.encode()
                            noop[0] = True
                            events.append("target_noop")
                    elif "CREATE EXTENSION" in payload.decode():
                        assert payload == (public.BOUND_EXTENSION_SQL + public.BOUND_VAULT_SQL).encode()
                        assert b"CREATE ROLE" not in payload
                        events.append("source_extensions")
                    else:
                        assert b"ALTER ROLE" not in payload
                        assert b"CREATE ROLE supabase_admin" not in payload
                return self.result(argv)
            return super().__call__(argv, **kwargs)

    docker = Docker()

    def query(run, cid, database, statement):
        target = run.bootstrap_role == ROLE
        if statement == cluster.SETTINGS_SQL:
            assert "POSTGRES_USER=" + run.bootstrap_role in (run.directory / "postgres.env").read_text().splitlines()
            return ["/var/lib/postgresql/data", "/var/lib/postgresql/data/postgresql.conf",
                    "/var/lib/postgresql/data/pg_hba.conf", "pg_net", "", "/run/postgresql"]
        if statement == public.BOUND_SETTINGS_SQL:
            return ["supautils", ",".join(row[0] for row in public.BOUND_EXTENSIONS), "supabase_admin", public.BOUND_HOOK_ROOT, public.BOUND_PG_NET_DATABASE]
        if statement == public.CLUSTER_READBACK_SQL:
            return deepcopy(public.CLUSTER_READBACK_EXPECTED)
        if statement == public.BOUND_READBACK_SQL:
            result = deepcopy(public.BOUND_READBACK_EXPECTED)
            if fault == "hook_acl":
                result["hook_acls"][0] = False
            return result
        if statement == cluster.DATABASE_SQL:
            result = deepcopy(metadata)
            if target and fault == "settings" or not target and fault == "source_metadata":
                result["postgres"]["settings"][0][1][0] += "CHANGED"
            if target and fault in {"postgres_acl_missing", "legacy_special_metadata_missing"}:
                result["postgres"]["acl"] = None
            if target and fault in {"postgres_settings_missing", "legacy_special_metadata_missing"}:
                result["postgres"]["settings"] = []
            return result
        if statement.startswith(cluster.GLOBAL_SQL.split("__TASK__")[0]):
            assert statement == cluster.GLOBAL_SQL.replace("__TASK__", ROLE if target else "")
            result = global_observation(run.bootstrap_role)
            result["roles"] += [[name, False] for name in [public.BOUND_SOURCE_BOOTSTRAP, "cf_reader", "cf_member"]]
            return result
        if statement == cluster.TASK_SQL.replace("__TASK__", run.bootstrap_role):
            proof = initdb_identity(run.bootstrap_role)
            if not target:
                source_baselines[0] += 1
                if fault == "source_identity":
                    proof["bootstrap"][1] = public.CLUSTER_SOURCE_BOOTSTRAP
                elif fault == "source_membership":
                    proof["memberships"][0][4] = "10"
            else:
                target_baselines[0] += 1
            changed = (not target and fault == "bound_baseline" and source_baselines[0] == 3
                       or target and fault == "target_baseline" and target_baselines[0] == 2)
            return dict(task=[True] if changed else [], initdb=proof)
        assert statement == cluster.CATALOG_SQL
        result = dict(schemas=[["vault", "supabase_admin", ["postgres=U/supabase_admin"]]],
            extensions=[[*row, False, ["vault.secrets"] if row[0] == "supabase_vault" else None,
                         [""] if row[0] == "supabase_vault" else None] for row in public.BOUND_READBACK_EXPECTED["extensions"]],
            default_acls=[["cf_owner", "public", "r", ["cf_reader=r/cf_owner"]]])
        if target:
            if fault in {"owner", "version", "schema"}:
                result["extensions"][0][{"owner": 2, "version": 1, "schema": 3}[fault]] = {
                    "owner": ROLE, "version": "1.3", "schema": "extensions"}[fault]
            elif fault in {"oracle_diagnostic_failure", "oracle_diagnostic_failure_cleanup",
                           "catalog_projection_failure", "catalog_projection_failure_cleanup"}:
                result["extensions"][0][2] = "wrong"
            if fault == "acl" or fault == "noop_acl" and noop[0]:
                result["schemas"] = [["vault", "supabase_admin", ["wrong=U/supabase_admin"]]]
            if database == "postgres":
                if fault == "schema_owner":
                    result["schemas"][0][1] = ROLE
                elif fault == "schema_acl":
                    result["schemas"][0][2] = ["PRIVATE-SCHEMA-ACL"]
                elif fault == "default_acl":
                    result["default_acls"][0][3] = ["PRIVATE-DEFAULT-ACL"]
                elif fault == "conditions":
                    next(row for row in result["extensions"] if row[0] == "supabase_vault")[6] = ["PRIVATE-CONDITION"]
        return result

    def capture(run, cid, excluded, **kwargs):
        assert "details" not in kwargs
        assert kwargs["manifest"]["decoded_sha256"] == raw_sha
        if run.bootstrap_role != ROLE:
            assert run.bootstrap_role == public.BOUND_SOURCE_BOOTSTRAP == "supabase_admin"
            assert kwargs["source"] is True and events[-1] == "native_dumpall"
            assert kwargs["manifest"]["bootstrap"] == {"oid": 10, "name": "supabase_admin"}
            manifests.append(deepcopy(kwargs["manifest"]))
        else:
            assert "source" not in kwargs and "target_restore" in events
        return original_capture(run, cid, excluded, **kwargs)

    monkeypatch.setattr(public._BoundFixtureRun, "__init__", init)
    monkeypatch.setattr(cloud, "controller_limits", lambda: None)
    monkeypatch.setattr(cloud, "client_limits", lambda timeout: None)
    monkeypatch.setattr(retained, "_diagnostic_run", lambda argv, **kw: docker(argv, stdin=kw["stdin_fd"]))
    monkeypatch.setattr(cloud.os, "statvfs", lambda path: SimpleNamespace(f_bavail=8 * 1024**3, f_frsize=1, f_favail=20000))
    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "capture", capture)
    monkeypatch.setattr(cluster, "native_hash", lambda *args: "a" * 64)
    monkeypatch.setattr(cluster, "sql", lambda *args: "a" * 32)
    if fault in {"oracle_diagnostic_failure", "oracle_diagnostic_failure_cleanup"}:
        def broken(*args, **kwargs):
            raise ValueError("PRIVATE-DIAGNOSTIC-ERROR")
        monkeypatch.setattr(public, "_public_oracle_diff", broken)
    elif fault in {"catalog_projection_failure", "catalog_projection_failure_cleanup"}:
        def broken(*args, **kwargs):
            raise ValueError("PRIVATE-PROJECTION-ERROR")
        monkeypatch.setattr(public, "_public_catalog_projection", broken)
    class Output(io.StringIO):
        def write(self, value):
            if fault == "output":
                assert not docker.volumes and not docker.containers and not list(public_simulation.iterdir())
                raise BrokenPipeError("offline bounded v3 output failure after cleanup")
            return super().write(value)

    output = Output()
    if fault == "output":
        with pytest.raises(BrokenPipeError):
            public.entry(["--run-fixed-public-bound-cluster-fixture"], stdout=output)
        assert len(runs) == 2 and noop[0]
        return
    code = public.entry(["--run-fixed-public-bound-cluster-fixture"], stdout=output)
    result = json.loads(output.getvalue())
    assert code == (2 if fault else 0), result.get("primary_error")
    assert all(s not in output.getvalue() for s in ("COSTFLOW-PUBLIC-FAKE", "PRIVATE", "secret="))
    assert cloud.ACCEPTED_ADMISSION_SHA256 is None
    assert len(runs) == (1 if fault in {"source_metadata", "hook_acl", "source_cleanup", "dump_output",
                                      "source_identity", "source_membership", "bound_baseline"} else 2)
    if not fault:
        assert result["source_manifest"] == manifests[0] and result["artifact"]["sha256"] == raw_sha
        assert result["clusters"][1]["extension_if_not_exists_preserved_oracles"] is True
        assert events == ["new_cluster", "source_extensions", "native_dumpall", "new_cluster", "target_restore", "target_noop"]
    elif fault in {"owner", "version", "schema", "acl", "settings", "noop_acl",
                   "oracle_diagnostic_failure", "oracle_diagnostic_failure_cleanup", "schema_owner", "schema_acl", "default_acl", "conditions",
                   "catalog_projection_failure", "catalog_projection_failure_cleanup", "postgres_acl_missing", "postgres_settings_missing", "legacy_special_metadata_missing"}:
        assert result["primary_error"]["code"] == "cluster_independent_oracle_mismatch"
        assert result["primary_error"]["stage"] == ("target_extension_noop" if fault == "noop_acl" else "target_restore")
        report = result["oracle_diff"]
        if fault.startswith(("oracle_diagnostic", "catalog_projection")):
            assert report["status"] == "unavailable" and "PRIVATE" not in json.dumps(report)
        else:
            assert report["status"] == "different" and not report["truncated"]
            field = ("/metadata/acl" if fault == "postgres_acl_missing" else "/metadata/settings/sha256"
                     if fault in {"settings", "postgres_settings_missing", "legacy_special_metadata_missing"} else "/catalog")
            row = next(row for row in report["differences"] if row["path"] == "/databases/postgres" + field)
            assert row["expected_sha256"] != row["actual_sha256"]
            assert cluster.SHA.fullmatch(row["expected_sha256"]) and cluster.SHA.fullmatch(row["actual_sha256"])
            if fault == "legacy_special_metadata_missing":
                assert {row["path"] for row in report["differences"]} == {
                    "/databases/postgres/metadata/acl", "/databases/postgres/metadata/settings/keys",
                    "/databases/postgres/metadata/settings/sha256"}
                assert len(report["differences"]) == 3
            expected_paths = {
                "owner": "/extensions/pg_graphql/owner/value", "version": "/extensions/pg_graphql/version/value",
                "schema": "/extensions/pg_graphql/schema/value", "schema_owner": "/schemas/vault/owner/value",
                "acl": "/schemas/vault/acl/sha256", "noop_acl": "/schemas/vault/acl/sha256",
                "schema_acl": "/schemas/vault/acl/sha256", "default_acl": "/default_acls/0/acl/sha256",
                "conditions": "/extensions/supabase_vault/conditions/sha256"}
            if fault in expected_paths:
                row = next(row for row in report["differences"] if row["path"] == "/databases/postgres/catalog_details" + expected_paths[fault])
                if fault in {"owner", "schema_owner"}:
                    assert row["expected_value"] == "supabase_admin" and row["actual_value"] == ROLE
                elif fault in {"version", "schema"}:
                    assert row["expected_value"] in {"1.5.11", "graphql"} and row["actual_value"] in {"1.3", "extensions"}
    elif fault in {"target_sql", "both"}:
        assert result["primary_error"]["code"] == "cluster_native_psql_failed"
    elif fault in {"source_identity", "source_membership"}:
        assert result["primary_error"] == {"code": "cluster_initdb_memberships_rejected", "stage": "source_initdb_baseline"}
        assert events == ["new_cluster"]
    elif fault == "bound_baseline":
        assert result["primary_error"] == {"code": "cluster_fixture_source_baseline_changed", "stage": "source_capture"}
        assert source_baselines[0] == 3 and "target_restore" not in events
    elif fault == "target_baseline":
        assert result["primary_error"] == {"code": "cluster_initdb_baseline_changed", "stage": "target_restore"}
        assert target_baselines[0] == 2 and "target_noop" not in events
    cleanup_failed = fault in {"both", "source_cleanup", "oracle_diagnostic_failure_cleanup", "catalog_projection_failure_cleanup"}
    assert result["cleanup"]["complete"] == (not cleanup_failed)
    assert (result["cleanup_error"] is not None) == cleanup_failed
    if not cleanup_failed:
        assert not docker.volumes and not docker.containers and not list(public_simulation.iterdir())


@pytest.mark.parametrize("change", [None, "bootstrap_oid", "bootstrap_name", "json_oid_string", "extra", "missing",
    *[(row, field) for row in range(3) for field in range(7)]])
def test_bound_source_baseline_is_exact_fixed_identity_then_matches_manifest_proof(monkeypatch, change):
    run = SimpleNamespace(bootstrap_role=public.BOUND_SOURCE_BOOTSTRAP, pg_id="a" * 64)
    proof = initdb_identity("supabase_admin")
    if change == "bootstrap_oid":
        proof["bootstrap"][0] = 11
    elif change == "bootstrap_name":
        proof["bootstrap"][1] = ROLE
    elif change == "json_oid_string":
        proof = pg15_oid_identity("supabase_admin")
    elif change == "extra":
        proof["memberships"].append(deepcopy(proof["memberships"][0]))
    elif change == "missing":
        proof["memberships"].pop()
    elif isinstance(change, tuple):
        row, field = change
        value = proof["memberships"][row][field]
        proof["memberships"][row][field] = not value if type(value) is bool else value + 1 if type(value) is int else value + "_changed"
    calls, diagnostics = [], []

    def sql(run, cid, db, statement):
        calls.append((db, statement))
        assert statement == cluster.SYSTEM_SQL and db in ("postgres", "template1")
        return "a" * 32

    def query(run, cid, db, statement):
        assert statement == cluster.TASK_SQL.replace("__TASK__", "supabase_admin")
        return dict(task=[], initdb=deepcopy(proof))

    monkeypatch.setattr(cluster, "sql", sql)
    monkeypatch.setattr(cluster, "query", query)
    if change is not None:
        with pytest.raises(retained.RestoreFailure, match="cluster_initdb_memberships_rejected"):
            public._bound_source_baseline(run, diagnostics=lambda *args: diagnostics.append(args))
        assert len(diagnostics) == 1
        return
    before = public._bound_source_baseline(run)
    assert before == cluster.baseline(run, run.pg_id, source=bound_contract()["source_manifest"])
    assert before["schema"] == cluster.SOURCE_BASELINE_SCHEMA
    with pytest.raises(retained.RestoreFailure):
        cluster.baseline(run, run.pg_id)  # Target proof still rejects the non-cf_restore name.
    assert all(db != "template0" for db, _ in calls)


@pytest.mark.parametrize("mode", ["success", "stderr", "stdout", "both", "large", "unicode", "formatter_error"])
def test_fixed_public_seed_failure_diagnostics_are_bounded_and_do_not_replace_primary(tmp_path, monkeypatch, mode):
    run = public._BoundFixtureRun.__new__(public._BoundFixtureRun)
    run.directory, run.pg_id, run.bootstrap_role = tmp_path, "a" * 64, "supabase_admin"
    run.startup_observer = SimpleNamespace(redactions=("UNIT-EPHEMERAL-PASSWORD",))
    run.write_file = lambda path, raw: path.write_bytes(raw)
    run.remaining = lambda maximum: maximum
    stderr = "psql:<stdin>:4: ERROR: fixed public extension diagnostic\n"
    stdout = "fixed public progress\n"
    if mode == "stderr":
        stdout = ""
    elif mode == "stdout":
        stderr = ""
    elif mode == "large":
        stderr += "E" * 12000
        stdout += "O" * 12000
    elif mode == "unicode":
        stderr += "\x1b[31m错误\x1b[0m " * 3000
        stdout += "输出" * 3000
    if mode == "both":
        stderr += " UNIT-EPHEMERAL-PASSWORD password=FAKE-PRIVATE-UNIT-VALUE /fake/private/path"

    def command(argv, **kwargs):
        assert argv[-2:] == ["--set=VERBOSITY=default", "--file=-"]
        assert "--set=VERBOSITY=sqlstate" in argv and "--set=SHOW_CONTEXT=never" in argv
        assert "--set=ECHO=none" in argv and "--set=ON_ERROR_STOP=1" in argv
        assert kwargs["timeout"] == 30
        assert os.read(kwargs["stdin_fd"], 65536) == (public.BOUND_EXTENSION_SQL + public.BOUND_VAULT_SQL).encode()
        return subprocess.CompletedProcess(argv, 0 if mode == "success" else 3, stdout, stderr)

    run.command = command
    if mode == "formatter_error":
        def broken(*args, **kwargs):
            raise ValueError("PRIVATE-FORMATTER-ERROR")
        monkeypatch.setattr(cloud, "_startup_excerpt", broken)
    report = {}
    if mode == "success":
        public._public_cluster_seed(run, "postgres", public.BOUND_EXTENSION_SQL + public.BOUND_VAULT_SQL, 3, failure_report=report)
        assert report == {}
        return
    with pytest.raises(retained.RestoreFailure, match="^cluster_fixture_seed_failed$"):
        public._public_cluster_seed(run, "postgres", public.BOUND_EXTENSION_SQL + public.BOUND_VAULT_SQL, 3, failure_report=report)
    record = report["seed_failure"]
    assert record["seed_index"] == 3 and record["database"] == "postgres" and record["returncode"] == 3
    assert len(record["stderr"].encode()) + len(record["stdout"].encode()) <= 4096
    assert record["status"] == ("unavailable" if mode == "formatter_error" else "captured")
    assert all(word not in json.dumps(record) for word in ("UNIT-EPHEMERAL-PASSWORD", "FAKE-PRIVATE-UNIT-VALUE", "PRIVATE-FORMATTER-ERROR", "/fake/private/path"))
    if mode not in {"stdout", "formatter_error"}:
        assert "psql:<stdin>:4: ERROR: fixed public extension diagnostic" in record["stderr"]
    assert record["truncated"] == (mode in {"large", "unicode"})


@pytest.mark.parametrize("change", ["private", "sql", "database", "index", "bool_index", "report"])
def test_public_seed_diagnostics_reject_private_or_uncompiled_inputs_before_any_io(change):
    run = (cloud.CloudDockerRun if change == "private" else public._BoundFixtureRun).__new__(
        cloud.CloudDockerRun if change == "private" else public._BoundFixtureRun)
    database, text, index, report = "postgres", public.BOUND_EXTENSION_SQL + public.BOUND_VAULT_SQL, 3, {}
    if change == "sql":
        text = "SELECT 'PRIVATE-RAW-SQL-SENTINEL';"
    elif change == "database":
        database = "private_database"
    elif change == "index":
        index = 99
    elif change == "bool_index":
        index = True
    elif change == "report":
        report = []
    with pytest.raises(retained.RestoreFailure, match="^fixture_seed_scope_rejected$"):
        public._public_cluster_seed(run, database, text, index, failure_report=report)
    assert not report  # Uninitialized instances have no directory or command: no IO could occur.


@pytest.mark.parametrize("fault", ["normal", "cleanup", "formatter", "output"])
def test_public_seed_diagnostics_survive_owned_cleanup_and_preserve_both_errors(public_simulation, monkeypatch, fault):
    finished, seeds = [], []
    original_finish = cloud._finish_owned_result

    class Docker(shared_tests.PublicDocker):
        def __call__(self, argv, **kwargs):
            args = argv[5:]
            if "psql" in args:
                assert "--file=-" in args
                payload = os.read(kwargs["stdin"], 65536)
                seeds.append(payload)
                if payload == (public.BOUND_EXTENSION_SQL + public.BOUND_VAULT_SQL).encode():
                    self.failure = "container_remove" if fault == "cleanup" else None
                    return self.result(argv, "fixed public output\n", code=3,
                        stderr="psql:<stdin>:4: ERROR: fixed public extension failure\n")
                return self.result(argv)
            return super().__call__(argv, **kwargs)

    docker = Docker()

    def query(run, cid, db, statement):
        if statement == cluster.SETTINGS_SQL:
            return ["/var/lib/postgresql/data", "/var/lib/postgresql/data/postgresql.conf",
                    "/var/lib/postgresql/data/pg_hba.conf", "pg_net", "", "/run/postgresql"]
        if statement == public.BOUND_SETTINGS_SQL:
            return ["supautils", ",".join(row[0] for row in public.BOUND_EXTENSIONS), "supabase_admin", public.BOUND_HOOK_ROOT, public.BOUND_PG_NET_DATABASE]
        if statement == cluster.TASK_SQL.replace("__TASK__", "supabase_admin"):
            return dict(task=[], initdb=initdb_identity("supabase_admin"))
        assert statement == public.CLUSTER_READBACK_SQL
        return deepcopy(public.CLUSTER_READBACK_EXPECTED)

    def finish(run, result):
        assert result["primary_error"] == {"stage": "source_extensions", "code": "cluster_fixture_seed_failed"}
        assert result["seed_failure"]["seed_index"] == 3
        finished.append(True)
        original_finish(run, result)

    monkeypatch.setattr(cloud, "_finish_owned_result", finish)
    monkeypatch.setattr(cloud, "controller_limits", lambda: None)
    monkeypatch.setattr(cloud, "client_limits", lambda timeout: None)
    monkeypatch.setattr(retained, "_diagnostic_run", lambda argv, **kw: docker(argv, stdin=kw["stdin_fd"]))
    monkeypatch.setattr(cloud.os, "statvfs", lambda path: SimpleNamespace(f_bavail=8 * 1024**3, f_frsize=1, f_favail=20000))
    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "sql", lambda *args: "a" * 32)
    if fault == "formatter":
        def broken(*args, **kwargs):
            raise RuntimeError("PRIVATE-FORMATTER-ERROR")
        monkeypatch.setattr(cloud, "_startup_excerpt", broken)

    class Output(io.StringIO):
        def write(self, value):
            assert finished == [True]
            if fault != "cleanup":
                assert not docker.containers and not docker.volumes and not list(public_simulation.iterdir())
            if fault == "output":
                raise BrokenPipeError("offline public diagnostic output failure after cleanup")
            return super().write(value)

    output = Output()
    if fault == "output":
        with pytest.raises(BrokenPipeError):
            public.entry(["--run-fixed-public-bound-cluster-fixture"], stdout=output)
    else:
        assert public.entry(["--run-fixed-public-bound-cluster-fixture"], stdout=output) == 2
        result = json.loads(output.getvalue())
        assert result["primary_error"] == {"stage": "source_extensions", "code": "cluster_fixture_seed_failed"}
        assert result["cleanup"]["complete"] == (fault != "cleanup")
        assert (result["cleanup_error"] is not None) == (fault == "cleanup")
        assert result["seed_failure"]["returncode"] == 3 and result["seed_failure"]["database"] == "postgres"
        assert result["seed_failure"]["status"] == ("unavailable" if fault == "formatter" else "captured")
        assert "PRIVATE-FORMATTER-ERROR" not in output.getvalue()
        assert result["clusters"] == [] and "artifact" not in result and "source_manifest" not in result
    assert len(seeds) == 4 and finished == [True]
    assert seeds[0] == public.BOUND_GLOBAL_SEED.encode()
    assert all(f"CREATE SCHEMA {name} AUTHORIZATION supabase_admin;".encode() in seeds[0]
               for name in ("extensions", "graphql", "vault"))
    assert seeds[-1] == (public.BOUND_EXTENSION_SQL + public.BOUND_VAULT_SQL).encode()
    assert cloud.ACCEPTED_ADMISSION_SHA256 is None


packet = shared_tests.packet
simulation = shared_tests.simulation


@pytest.mark.parametrize("fault", [None, "sql_error", "early_quit"])
@pytest.mark.parametrize("bound", [False, True])
def test_v3_private_branch_uses_same_owned_backend_and_requires_oracle(
    simulation, packet, monkeypatch, fault, bound
):
    import hashlib

    payload = (
        b"-- PostgreSQL database cluster dump\n\\q\n"
        if fault == "early_quit"
        else b"-- native public unit script\nSELECT 1;\n"
    )
    request = deepcopy(packet)
    options = bound_contract() if bound else contract()
    options["oracle"]["databases"]["app_one"]["metadata"]["comment"] = "PRIVATE-ORACLE-UNIT-SENTINEL"
    options["oracle_source_sha256"] = hashlib.sha256(payload).hexdigest()
    if bound:
        options["source_manifest"]["decoded_sha256"] = options["oracle_source_sha256"]
        options["source_manifest"]["database_metadata_sha256"] = {
            name: cluster.digest(item["metadata"]) for name, item in options["oracle"]["databases"].items()}
        options["provenance_sha256"] = cluster.digest(options["source_manifest"])
    request.update(
        schema="costflow.cloud_disk_restore_request.v3",
        cluster=options,
        decoded_sha256=options["oracle_source_sha256"],
        runtime_startup_sha256=cloud._runtime_identity(profile="pristine", bootstrap_role=ROLE,
            bootstrap_locale=cluster.target_locale(options))[
            "startup_sha256"
        ],
    )
    request["resource"]["decoded_bytes"] = len(payload)
    proof = shared_tests.admission(request)
    proof["schema"] = "costflow.cloud_disk_restore_admission.v3"
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", cloud.fingerprint(proof))
    directory = cloud.INPUT_ROOT / cloud.fingerprint(request)
    directory.mkdir(mode=0o700)
    monkeypatch.setattr(
        cloud.CloudDockerRun,
        "decode",
        lambda run: run.write_file(run.directory / "decoded.dump", payload),
    )
    monkeypatch.setattr(cloud._FixedPGRun, "_check_defaults", lambda run: None)
    monkeypatch.setattr(
        cluster, "baseline", lambda *args: {"system": "unchanged", "task": "unchanged"}
    )
    observed = deepcopy(options["oracle"])
    if fault == "early_quit":
        observed["databases"]["app_two"]["catalog"] = "0" * 64
    def capture(*args, **kwargs):
        assert kwargs == ({"manifest": options["source_manifest"]} if bound else {})
        return observed

    monkeypatch.setattr(cluster, "capture", capture)

    class Docker(shared_tests.FakeDocker):
        def __call__(self, argv, **kwargs):
            if "psql" in argv and "--file=-" in argv:
                self.calls.append(argv[5:])
                assert os.read(kwargs["stdin"], 65536) == payload
                return self.result(
                    argv,
                    code=3 if fault == "sql_error" else 0,
                    stderr="PRIVATE SQL" if fault == "sql_error" else "",
                )
            if "psql" in argv and "--command" in argv and argv[-1].startswith("ALTER DATABASE"):
                self.calls.append(argv[5:])
                return self.result(argv)
            return super().__call__(argv, **kwargs)

    docker = Docker()
    result = cloud.execute(request, proof, apply=True, runner=docker)
    assert result["cleanup"]["complete"] and not docker.containers and not docker.volumes
    assert "PRIVATE SQL" not in json.dumps(result)
    assert "PRIVATE-ORACLE-UNIT-SENTINEL" not in json.dumps(result) and "oracle_diff" not in result
    if fault:
        assert result["status"] == "blocked"
        assert result["primary_error"]["code"] == (
            "cluster_native_psql_failed"
            if fault == "sql_error"
            else "cluster_independent_oracle_mismatch"
        )
    else:
        assert result["status"] == "bounded_cluster_script_readback_completed_not_qualified"
        assert result["readback"]["independent_oracles_matched"]
    pg = next(
        a for a in docker.calls if a[0] == "create" and docker.flags(a, "--name")[0].endswith("-pg")
    )
    assert "costflow-pristine-bootstrap" in pg
    assert ("--locale=en_US.UTF-8" in " ".join(pg)) is bound


@pytest.mark.parametrize("field", ["globals", "schema", "data", "catalog", "settings", "acl_count", "comment"])
def test_public_bound_diff_keeps_exact_field_paths_and_safe_expected_actual_digests(field):
    left = deepcopy(bound_contract()["oracle"])
    if field == "globals":
        a, key, path = left, "globals", "/globals"
    elif field in {"schema", "data", "catalog"}:
        a, key, path = left["databases"]["postgres"], field, "/databases/postgres/" + field
    elif field == "settings":
        a, key, path = left["databases"]["postgres"]["metadata"]["settings"], "sha256", "/databases/postgres/metadata/settings/sha256"
    elif field == "acl_count":
        a, key, path = left["databases"]["postgres"]["metadata"]["acl"], "entries", "/databases/postgres/metadata/acl/entries"
    else:
        a, key, path = left["databases"]["postgres"]["metadata"], "comment", "/databases/postgres/metadata/comment"
    a[key] = 4 if field == "acl_count" else "a" * 64
    right = deepcopy(left)
    b = right
    for component in path.split("/")[1:-1]:
        b = b[component]
    b[key] = 5 if field == "acl_count" else "b" * 64
    report = public._public_oracle_diff(left, right, bound=True)
    assert report["status"] == "different" and not report["truncated"]
    row, = report["differences"]
    assert row["path"] == path
    if field in {"acl_count", "comment"}:
        assert row["expected_sha256"] == cluster.digest(a[key]) and row["actual_sha256"] == cluster.digest(b[key])
    else:
        assert row["expected_sha256"] == "a" * 64 and row["actual_sha256"] == "b" * 64
    assert public._public_oracle_diff(left, right)["status"] == "unavailable"


def test_public_bound_diff_is_bounded_and_never_exports_projection_values_or_unknown_keys():
    left = dict(schema=cluster.BOUND_ORACLE_SCHEMA, roles=["PRIVATE-EXPECTED-ROLE"] * 40,
                globals="a" * 64, databases={})
    right = dict(schema=cluster.BOUND_ORACLE_SCHEMA, roles=["PRIVATE-ACTUAL-ROLE"] * 40,
                 globals="b" * 64, databases={})
    report = public._public_oracle_diff(left, right, bound=True)
    assert report["status"] == "different" and report["truncated"]
    assert 0 < len(report["differences"]) <= 16 and len(json.dumps(report, sort_keys=True).encode()) <= 4096
    assert "PRIVATE" not in json.dumps(report)
    left["databases"] = {"PRIVATE-KEY": "PRIVATE-EXPECTED-SETTING-VALUE"}
    right["databases"] = {"PRIVATE-KEY": "PRIVATE-ACTUAL-SETTING-VALUE"}
    left["roles"] = right["roles"] = []
    report = public._public_oracle_diff(left, right, bound=True)
    assert any(row["path"].endswith("/unexpected_key") for row in report["differences"])
    assert "PRIVATE" not in json.dumps(report)


@pytest.mark.parametrize("caller", ["public_source", "public_target", "private", "public_observer_failure", "public_observer_mutation"])
def test_same_capture_public_observer_receives_only_protected_v3_projection_without_extra_queries(monkeypatch, caller):
    value = bound_contract()
    expected = value["oracle"]
    for before, after in zip(("app_one", "app_two"), public.CLUSTER_DATABASES, strict=True):
        expected["databases"][after] = expected["databases"].pop(before)
    manifest = value["source_manifest"]
    manifest["database_metadata_sha256"] = {db: cluster.digest(item["metadata"]) for db, item in expected["databases"].items()}
    source = caller == "public_source"
    run = ScriptRun() if caller == "private" else public._BoundFixtureRun.__new__(public._BoundFixtureRun)
    run.bootstrap_role = "supabase_admin" if source else ROLE
    if caller != "private":
        run._public_bound_oracle = {"unavailable": True}
    queries, hashes = [], []

    def query(run, cid, db, statement):
        queries.append(statement)
        if statement == cluster.GLOBAL_SQL.replace("__TASK__", "" if source else ROLE):
            observation = global_observation(run.bootstrap_role)
            observation["roles"].append(["supabase_admin", True, "PRIVATE-ROLE-CONFIG-SENTINEL"])
            return observation
        if statement == cluster.DATABASE_SQL:
            return {db: dict(item["metadata"], acl=["cf_owner=CTc/cf_owner", "=c/cf_owner", "cf_reader=c/cf_owner", "cf_member=c/cf_owner"],
                settings=[[None, ["search_path=public, extensions", "app.settings.jwt_secret=UNIT-SETTING-PRIVATE-SENTINEL"]]])
                for db, item in expected["databases"].items()}
        assert statement == cluster.CATALOG_SQL
        return dict(schemas=[], extensions=[[*row, False, None, None] for row in public.BOUND_READBACK_EXPECTED["extensions"]], default_acls=[])

    def native_hash(*args):
        hashes.append(args)
        return "a" * 64

    if caller == "public_observer_failure":
        def broken(value, **kwargs):
            raise ValueError("PRIVATE-OBSERVER-ERROR")
        run._observe_public_bound_oracle = broken
    elif caller == "public_observer_mutation":
        def mutate(value, **kwargs):
            value["globals"] = "f" * 64
            value["databases"].clear()
            kwargs["catalogs"].clear()
        run._observe_public_bound_oracle = mutate
    monkeypatch.setattr(cluster, "query", query)
    monkeypatch.setattr(cluster, "native_hash", native_hash)
    observed = cluster.capture(run, "a" * 64, ROLE, manifest=manifest, source=source)
    assert observed["schema"] == cluster.BOUND_ORACLE_SCHEMA and len(queries) == 6 and len(hashes) == 8
    assert "PRIVATE" not in json.dumps(observed)
    if caller == "private":
        assert not hasattr(run, "_public_bound_oracle") and not hasattr(run, "_observe_public_bound_oracle")
    elif caller in {"public_observer_failure", "public_observer_mutation"}:
        assert run._public_bound_oracle == {"unavailable": True}
        assert set(observed["databases"]) == {"postgres", "template1", *public.CLUSTER_DATABASES}
        assert observed["globals"] != "f" * 64
    else:
        projected = deepcopy(run._public_bound_oracle)
        for item in projected["databases"].values():
            details = item.pop("catalog_details")
            assert set(details["extensions"]) == {row[0] for row in public.BOUND_EXTENSIONS}
            assert "PRIVATE" not in json.dumps(details)
        assert projected == observed and run._public_bound_oracle is not observed
    with pytest.raises(retained.RestoreFailure, match="cluster_private_details_forbidden"):
        cluster.capture(run, "a" * 64, ROLE, manifest=manifest, source=source, details={})


@pytest.mark.parametrize("invalid", ["scope", "bytes", "raw_globals", "raw_catalog", "raw_settings"])
def test_fixed_public_bound_observation_rejects_oversize_scope_or_raw_details(invalid):
    run = public._BoundFixtureRun.__new__(public._BoundFixtureRun)
    run.bootstrap_role = "supabase_admin"
    observed = deepcopy(bound_contract()["oracle"])
    for before, after in zip(("app_one", "app_two"), public.CLUSTER_DATABASES, strict=True):
        observed["databases"][after] = observed["databases"].pop(before)
    if invalid == "scope":
        observed["databases"]["other_database"] = observed["databases"].pop("postgres")
    elif invalid == "bytes":
        observed["databases"]["postgres"]["metadata"]["comment"] = "PUBLIC-LARGE-COMMENT" * 5000
    elif invalid == "raw_globals":
        observed["globals"] = {"roles": [["PRIVATE-ROLE-CONFIG"]]}
    elif invalid == "raw_catalog":
        observed["databases"]["postgres"]["catalog"] = {"extensions": [["pgcrypto", "PRIVATE-DETAIL"]]}
    else:
        observed["databases"]["postgres"]["metadata"]["settings"] = [[None, ["app.secret=PRIVATE-SETTING"]]]
    run._observe_public_bound_oracle(observed)
    assert run._public_bound_oracle == {"unavailable": True}


def test_actual_private_class_still_has_no_public_observer_and_rejects_callbacks_before_io(monkeypatch):
    run = cloud.CloudDockerRun.__new__(cloud.CloudDockerRun)
    run.bootstrap_role = ROLE
    assert not hasattr(run, "_observe_public_bound_oracle") and not hasattr(run, "_public_bound_oracle")
    value = bound_contract()
    def forbidden(*args, **kwargs):
        pytest.fail("private diagnostic attempted SQL or a callback")
    run.command = forbidden
    monkeypatch.setattr(cluster, "query", forbidden)
    with pytest.raises(retained.RestoreFailure, match="cluster_private_details_forbidden"):
        cluster.capture(run, "a" * 64, ROLE, manifest=value["source_manifest"], details={})
    with pytest.raises(retained.RestoreFailure, match="cluster_private_details_forbidden"):
        cluster.restore(run, "a" * 64, -1, value["oracle"], {}, manifest=value["source_manifest"], oracle_diagnostics=forbidden)


@pytest.mark.parametrize("field", ["extension_owner", "version", "extension_schema", "schema_owner", "schema_acl", "default_acl", "conditions", "config_tables"])
def test_public_catalog_diff_identifies_fixed_extension_schema_and_acl_fields_without_raw_contents(field):
    raw = dict(extensions=[["pgcrypto", "1.3", "supabase_admin", "extensions", True, ["public.config"], [""]]],
               schemas=[["vault", "supabase_admin", ["postgres=U/supabase_admin"]]],
               default_acls=[["cf_owner", "public", "r", ["cf_reader=r/cf_owner"]]])
    altered = deepcopy(raw)
    paths = {"extension_owner": "/extensions/pgcrypto/owner/value", "version": "/extensions/pgcrypto/version/value",
             "extension_schema": "/extensions/pgcrypto/schema/value", "schema_owner": "/schemas/vault/owner/value",
             "schema_acl": "/schemas/vault/acl/sha256", "default_acl": "/default_acls/0/acl/sha256",
             "conditions": "/extensions/pgcrypto/conditions/sha256", "config_tables": "/extensions/pgcrypto/config_tables/entries"}
    if field in {"extension_owner", "version", "extension_schema"}:
        altered["extensions"][0][{"extension_owner": 2, "version": 1, "extension_schema": 3}[field]] = {
            "extension_owner": ROLE, "version": "1.1", "extension_schema": "public"}[field]
    elif field == "schema_owner":
        altered["schemas"][0][1] = ROLE
    elif field == "schema_acl":
        altered["schemas"][0][2] = ["PRIVATE-ACL-GRANTOR-AND-PRIVILEGES"]
    elif field == "default_acl":
        altered["default_acls"][0][3] = ["PRIVATE-DEFAULT-ACL"]
    elif field == "conditions":
        altered["extensions"][0][6] = ["PRIVATE-CONDITION-SQL"]
    else:
        altered["extensions"][0][5].append("PRIVATE-CONFIG-TABLE")
    left, right = deepcopy(bound_contract()["oracle"]), deepcopy(bound_contract()["oracle"])
    for value, catalog in ((left, raw), (right, altered)):
        value["databases"]["postgres"]["catalog"] = cluster.digest(catalog)
        value["databases"]["postgres"]["catalog_details"] = public._public_catalog_projection(catalog)
    report = public._public_oracle_diff(left, right, bound=True)
    row = next(row for row in report["differences"] if row["path"] == "/databases/postgres/catalog_details" + paths[field])
    if field in {"extension_owner", "schema_owner"}:
        assert row["expected_value"] == "supabase_admin" and row["actual_value"] == ROLE
    elif field == "version":
        assert row["expected_value"] == "1.3" and row["actual_value"] == "1.1"
    elif field == "extension_schema":
        assert row["expected_value"] == "extensions" and row["actual_value"] == "public"
    elif field == "config_tables":
        assert row["expected_value"] == 1 and row["actual_value"] == 2
    else:
        assert row["expected_sha256"] != row["actual_sha256"] and "expected_value" not in row and "actual_value" not in row
    assert "PRIVATE" not in json.dumps(report) and not report["truncated"]
    assert len(report["differences"]) <= 16 and len(json.dumps(report, sort_keys=True).encode()) <= 4096


def test_public_catalog_projection_maps_unknown_names_to_unknown_and_digests_only():
    raw = dict(extensions=[["PRIVATE-EXTENSION", "PRIVATE-VERSION", "PRIVATE-OWNER", "PRIVATE-SCHEMA", False,
                            ["PRIVATE-CONFIG"], ["PRIVATE-CONDITION"]]],
               schemas=[["PRIVATE-SCHEMA", "PRIVATE-OWNER", ["PRIVATE-ACL"]]],
               default_acls=[["PRIVATE-OWNER", "PRIVATE-SCHEMA", "PRIVATE-TYPE", ["PRIVATE-DEFAULT-ACL"]]])
    observed = public._public_catalog_projection(raw)
    assert observed["extensions"] == observed["schemas"] == {}
    assert observed["unknown_extensions"][0]["name"] == {"value": "unknown", "sha256": cluster.digest("PRIVATE-EXTENSION")}
    assert observed["unknown_schemas"][0]["owner"] == {"value": "unknown", "sha256": cluster.digest("PRIVATE-OWNER")}
    assert observed["unknown_extensions"][0]["conditions"] == {"entries": 1, "is_null": False, "sha256": cluster.digest(["PRIVATE-CONDITION"])}
    assert "PRIVATE" not in json.dumps(observed)
    changed = deepcopy(raw)
    changed["extensions"][0][0] = "PRIVATE-OTHER-EXTENSION"
    left, right = deepcopy(bound_contract()["oracle"]), deepcopy(bound_contract()["oracle"])
    left["databases"]["postgres"]["catalog_details"] = observed
    right["databases"]["postgres"]["catalog_details"] = public._public_catalog_projection(changed)
    report = public._public_oracle_diff(left, right, bound=True)
    row, = report["differences"]
    assert row["path"] == "/databases/postgres/catalog_details/unknown_extensions/0/name/sha256"
    assert row["expected_sha256"] == cluster.digest("PRIVATE-EXTENSION")
    assert row["actual_sha256"] == cluster.digest("PRIVATE-OTHER-EXTENSION")
    assert "PRIVATE" not in json.dumps(report)


@pytest.mark.parametrize("bad", ["extra_keys", "wrong_row_shape", "too_many_rows"])
def test_public_catalog_projection_rejects_non_catalog_or_unbounded_inputs(bad):
    raw = dict(extensions=[], schemas=[], default_acls=[])
    if bad == "extra_keys":
        raw["settings"] = "PRIVATE-SETTING"
    elif bad == "wrong_row_shape":
        raw["extensions"] = [["pgcrypto", "1.3", "supabase_admin", "extensions"]]
    else:
        raw["schemas"] = [["vault", "supabase_admin", None]] * 129
    with pytest.raises(retained.RestoreFailure, match="fixture_public_catalog_rejected"):
        public._public_catalog_projection(raw)


def test_public_catalog_diff_keeps_actionable_owner_values_within_existing_total_bounds():
    raw = dict(extensions=[[*row[:2], "supabase_admin", row[2], False, None, None] for row in public.BOUND_EXTENSIONS],
               schemas=[], default_acls=[])
    changed = deepcopy(raw)
    for row in changed["extensions"]:
        row[2] = ROLE
    left, right = deepcopy(bound_contract()["oracle"]), deepcopy(bound_contract()["oracle"])
    for value, catalog in ((left, raw), (right, changed)):
        for before, after in zip(("app_one", "app_two"), public.CLUSTER_DATABASES, strict=True):
            value["databases"][after] = value["databases"].pop(before)
        for item in value["databases"].values():
            item["catalog"] = cluster.digest(catalog)
            item["catalog_details"] = public._public_catalog_projection(catalog)
    report = public._public_oracle_diff(left, right, bound=True)
    assert report["status"] == "different" and report["truncated"]
    assert 0 < len(report["differences"]) <= 16 and len(json.dumps(report, sort_keys=True).encode()) <= 4096
    assert any(row.get("expected_value") == "supabase_admin" and row.get("actual_value") == ROLE
               and "/catalog_details/extensions/" in row["path"] for row in report["differences"])


@pytest.mark.parametrize("role", ["supabase_admin", ROLE])
@pytest.mark.parametrize("worker_database", ["cf_cluster_one", "postgres", "template1", "cf_cluster_two"])
def test_fixed_clean_profile_requires_exact_late_created_worker_database_before_restore(monkeypatch, role, worker_database):
    run = public._BoundFixtureRun.__new__(public._BoundFixtureRun)
    run.bootstrap_role, run.pg_id = role, "a" * 64
    calls = []
    def query(run, cid, db, statement):
        calls.append((db, statement))
        assert db == "postgres"
        if statement == cluster.SETTINGS_SQL:
            return ["/var/lib/postgresql/data", "/var/lib/postgresql/data/postgresql.conf",
                    "/var/lib/postgresql/data/pg_hba.conf", "pg_net", "", "/run/postgresql"]
        assert statement == public.BOUND_SETTINGS_SQL
        return ["supautils", ",".join(name for name, _, _ in public.BOUND_EXTENSIONS),
                "supabase_admin", public.BOUND_HOOK_ROOT, worker_database]
    monkeypatch.setattr(cluster, "query", query)
    if worker_database == "cf_cluster_one":
        run._check_defaults()
    else:
        with pytest.raises(retained.RestoreFailure, match="cluster_bound_settings_rejected"):
            run._check_defaults()
    assert len(calls) == 2 and "pg_net.database_name" in calls[-1][1]


def test_clean_dump_selection_stays_public_v3_and_uses_unchanged_native_restore_entry(tmp_path, monkeypatch):
    import shlex
    command = public.BOUND_CLUSTER_DUMP_COMMAND
    tokens = shlex.split(command)
    assert tokens.count("--clean") == tokens.count("--if-exists") == 1
    assert all(flag in tokens for flag in ("--no-role-passwords", "--no-tablespaces", "--quote-all-identifiers"))
    assert "--clean" not in shlex.split(public.CLUSTER_DUMP_COMMAND)
    assert all(part not in command for part in ("sed ", "awk ", "grep ", "pg_restore", "--use-list", "--no-acl", "--no-owner"))
    # A representative native stream, not generated/executed PostgreSQL output.
    # It exercises transport of DROP/reconnect commands without SQL rewriting.
    raw = (b'DROP DATABASE IF EXISTS "cf_cluster_one";\nDROP DATABASE IF EXISTS "cf_cluster_two";\n'
           b"UPDATE pg_catalog.pg_database SET datistemplate = false WHERE datname = 'template1';\n"
           b'DROP DATABASE "template1";\nCREATE DATABASE "template1" WITH TEMPLATE = template0;\n'
           b'\\connect template1\nCREATE DATABASE "cf_cluster_one" WITH TEMPLATE = template0;\n'
           b'\\connect cf_cluster_one\nCREATE DATABASE "cf_cluster_two" WITH TEMPLATE = template0;\n'
           b'\\connect cf_cluster_two\nDROP DATABASE "postgres";\n'
           b'CREATE DATABASE "postgres" WITH TEMPLATE = template0;\n\\connect postgres\n')
    run = ScriptRun()
    value = bound_contract()
    original = run.command
    def dispatch(argv, **kwargs):
        if "--file=-" in argv:
            assert "--dbname=postgres" in argv and "--set=ON_ERROR_STOP=1" in argv
            assert os.read(kwargs["stdin_fd"], len(raw) + 1) == raw
            run.calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, "", "")
        return original(argv, **kwargs)
    run.command = dispatch
    monkeypatch.setattr(cluster, "baseline", lambda *args: run.before)
    monkeypatch.setattr(cluster, "capture", lambda *args, **kwargs: value["oracle"])
    path = tmp_path / "offline-clean.sql"
    path.write_bytes(raw)
    with path.open("rb") as stream:
        result = cluster.restore(run, "a" * 64, stream.fileno(), value["oracle"], run.before, manifest=value["source_manifest"])
    assert result["original_script_unmodified"] and result["independent_oracles_matched"]
    assert all("DROP DATABASE" not in str(argv) for argv, _ in run.calls)
    assert path.read_bytes() == raw and cloud.ACCEPTED_ADMISSION_SHA256 is None
