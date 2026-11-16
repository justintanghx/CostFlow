"""Pure transport tests; do not claim actual SQL/PG integration."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import contract_publication_queries as query
from contract_production_sessions import quote_parameter


def test_typed_keys_preserve_semantics():
    assert query.parameter_key(True) != query.parameter_key(1)
    assert query.parameter_key(False) != query.parameter_key(0)
    assert query.parameter_key([]) != query.parameter_key("")
    assert query.parameter_key(["b", "a", "b"]) == ("text_array", ("b", "a", "b"))
    assert hash(query.parameter_keys((True, ["a", "a"], 1)))


def test_fixed_encoding():
    assert query.encode_parameter([]) == "ARRAY[]::text[]"
    assert query.encode_parameter(True) == "TRUE"
    assert query.encode_parameter(False) == "FALSE"
    assert query.encode_parameter(123) == "123::bigint"
    values = ["引号'", "\\", "x'); SELECT 1; --", "a\nb"]
    assert query.encode_parameter(values) == "ARRAY[" + ",".join(quote_parameter(x) for x in values) + "]::text[]"
    for value in values:
        assert query.encode_parameter(value) == quote_parameter(value)


@pytest.mark.parametrize("value", [None, 1.0, -1, 2**63, b"secret", [["a"]], [True], ("a",), object(), "x\x00y"])
def test_invalid_values(value):
    with pytest.raises(ValueError):
        query.parameter_key(value)


def test_bounds():
    for value in ["x" * 65537, ["a"] * 10001, ["x" * 65536] * 17]:
        with pytest.raises(ValueError):
            query.parameter_key(value)
    with pytest.raises(ValueError):
        query.parameter_keys(tuple("a" for _ in range(33)))


def test_bytea_specific_column_only():
    rows = [{"payload_gzip": "\\x1f8b00FF", "other": "\\x1234"}]
    restored = query.restore_published_bytea(rows)
    assert restored == [{"payload_gzip": b"\x1f\x8b\x00\xff", "other": "\\x1234"}]
    assert rows[0]["payload_gzip"] == "\\x1f8b00FF"
    assert query.restore_published_bytea([]) == []


@pytest.mark.parametrize("value", [None, b"raw", "", "\\x", "\\x0", "\\xgg", "0x00", "\\x00\n"])
def test_invalid_bytea(value):
    with pytest.raises(ValueError):
        query.restore_published_bytea([{"payload_gzip": value}])


def test_source_record_bigint_array_is_distinct_and_bounded():
    assert query.encode_parameter([1, 9223372036854775807]) == "ARRAY[1::bigint,9223372036854775807::bigint]::bigint[]"
    assert query.parameter_key([1]) != query.parameter_key(["1"])
    for value in ([1, "2"], [1, True], [-1], [2**63]):
        with pytest.raises(ValueError):
            query.parameter_key(value)


def test_catalog_matches_original_active_catalog_call_and_rejects_changes():
    import inspect

    from business_api.postgres_read_models import PostgresReadModelProvider

    catalog = query._compile_calls(query.verify_original_sources())
    seen = []

    def runner(sql, params):
        frame = inspect.currentframe().f_back
        seen.append(query._match_original_pair(catalog, frame, sql, params))
        with pytest.raises(ValueError):
            query._match_original_pair(catalog, frame, sql + " ", params)
        with pytest.raises(ValueError):
            query._match_original_pair(catalog, frame, sql, ("other-org",))
        return []

    provider = PostgresReadModelProvider("", org_id="local", query_runner=runner)
    assert provider.active_project_ids() == ()
    assert seen == [("active_project_ids", 3579)]
    with pytest.raises(ValueError):
        query._match_original_pair(catalog, inspect.currentframe(), "select 1", ())


class _Observed(BaseException):
    pass


@pytest.mark.parametrize("method,args,kwargs,site", [
    ("project_input_coverage", (), {"project_ids": ("S0047",)}, ("project_input_coverage", 209)),
    ("_project_financial_snapshot_rows", ((),), {}, ("_project_financial_snapshot_rows", 1146)),
    ("_project_financial_snapshot_rows", (("S0047",),), {}, ("_project_financial_snapshot_rows", 1146)),
    ("_custom_columns", ("cost_summary",), {}, ("_custom_columns", 3923)),
    ("_custom_columns", ("cost_summary",), {"include_deleted": True}, ("_custom_columns", 3923)),
    ("_custom_cell_values", ("cost_summary",), {"row_keys": ("row",), "column_keys": ("column",)}, ("_custom_cell_values", 3945)),
    ("_hidden_columns", ("owner", "cost_summary"), {}, ("_hidden_columns", 3964)),
    ("_revision_map", (["key"],), {}, ("_revision_map", 4059)),
    ("scope_status_flow_identity", (), {"scope_key": "S0047", "authorized_project_ids": ("S0047",)}, ("scope_status_flow_identity", 1807)),
])
def test_original_summary_call_expansion(method, args, kwargs, site):
    import inspect

    from business_api.postgres_read_models import PostgresReadModelProvider

    catalog = query._compile_calls(query.verify_original_sources())

    def runner(sql, params):
        assert query._match_original_pair(catalog, inspect.currentframe().f_back, sql, params) == site
        query._render_read(sql, params)
        raise _Observed

    provider = PostgresReadModelProvider("", org_id="local", query_runner=runner)
    with pytest.raises(_Observed):
        getattr(provider, method)(*args, **kwargs)


def test_original_deferred_global_and_status_stages():
    import inspect

    from business_api.deferred_project_publication import read_project_input_status

    catalog = query._compile_calls(query.verify_original_sources())
    seen = []

    def runner(sql, params):
        site = query._match_original_pair(catalog, inspect.currentframe().f_back, sql, params)
        seen.append(site)
        query._render_read(sql, params)
        if site == ("global_financial_repair_required", 201):
            assert params == ("local", "local")
            return [{"required": False}]
        assert site == ("read_project_input_statuses", 88)
        assert params[0] is False and params[2:] == ("local", ["S0047"], "local", ["S0047"])
        raise _Observed

    with pytest.raises(_Observed):
        read_project_input_status(runner, org_id="local", project_id="S0047")
    assert len(seen) == 2


def test_original_published_target_is_exact_not_eager_branch():
    import inspect

    from business_api.project_runtime_outputs import _published_rows

    catalog = query._compile_calls(query.verify_original_sources())

    def runner(sql, params):
        query._match_original_pair(catalog, inspect.currentframe().f_back, sql, params)
        assert params[0:3] == ("local", ["S0047"], "project_facts")
        assert params[-1] == "a" * 64
        raise _Observed

    with pytest.raises(_Observed):
        _published_rows(runner, org_id="local", project_ids=("S0047",), full=False, encoded=True, input_target="a" * 64)
    with pytest.raises(ValueError, match="Unregistered"):
        _published_rows(runner, org_id="local", project_ids=("S0047",), full=False, encoded=True)


@pytest.mark.parametrize("mode", ["eager", "deferred_v1"])
def test_original_full_async_summary_with_fake_database_rows(monkeypatch, mode):
    """Real async builder/threadpool/provider, fake DB rows only; no PG proof."""
    import asyncio
    import inspect

    from business_api.models import UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.runtime_snapshot_builder import _runtime_complete_snapshot_payload
    from costflow.services.financial_contract import METRIC_FIELDS

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", mode)
    catalog = query._compile_calls(query.verify_original_sources())
    seen = []

    def runner(sql, params):
        site = query._match_original_pair(catalog, inspect.currentframe().f_back, sql, params)
        seen.append((site, query.parameter_keys(params)))
        query._render_read(sql, params)
        name, line = site
        if name == "active_project_ids":
            return [{"project_id": "S0047"}, {"project_id": "other"}]
        if name == "_project_financial_snapshot_rows":
            projects = ["S0047", "other"] if params == ("local", "local") else ["S0047"]
            return [{"project_id": project, "output_revision": 10, "generated_at": "2026-11-16T00:00:00Z",
                     "row_count": 2, "content_hash": "a" * 64,
                     "values": {**{key: 0 for key in METRIC_FIELDS.values()},
                                "summary_project_id": project, "summary_project_name": project,
                                "summary_project_type": "", "summary_cost_owner": "",
                                "summary_latest_progress": "", "summary_area_type": "building_area",
                                "financial_output_revision": 10, "summary_area": 0,
                                "summary_budget_unit_metric": 0, "summary_dynamic_unit_metric": 0,
                                "summary_paid_dynamic_ratio": 0, "summary_pending_cost_note": ""}}
                    for project in projects]
        if name == "cost_summary":
            assert params == (["S0047", "other"], "local", "local")
            return [{"project_id": project, "revision": 1} for project in params[0]]
        if name == "project_input_coverage" and line == 219:
            return [{"enabled": True}]
        if name == "project_input_coverage" and line == 376:
            return [{"pending_count": 0}]
        if name == "scope_status_flow_identity":
            return [{"output_revision": 10, "flow_count": 0}]
        if name == "_flow_scope_generation":
            return [{"project_id": "S0047", "revision": 10, "generated_at": "2026-11-16T00:00:00Z"}]
        return []

    provider = PostgresReadModelProvider("", org_id="local", query_runner=runner, query_runner_trust_jsonb=True)
    payload = asyncio.run(_runtime_complete_snapshot_payload(
        provider, view_key="cost_summary", scope_key="S0047",
        user=UserContext(user_id="owner", org_id="local", role="admin"),
        project_ids=("S0047",), preferences={}))
    assert payload["state"] == "ready" and payload["complete"] is True, payload.get("missing_requirements")
    assert payload["projection_revision"] == "cost_summary:10"
    sites = {site for site, _ in seen}
    assert ("project_input_coverage", 237) in sites
    assert ("scope_status_flow_identity", 1807) in sites
    assert (("_flow_scope_generation", 1942) in sites) == (mode == "eager")
    assert ("empty_flow_coverage.py", "candidate") not in sites


@pytest.mark.parametrize("expression", ["fetchall('select 1', ())", "self._request('select 1')", "(x := 1)", "open('x')"])
def test_no_side_effects_in_recomputed_arguments(expression):
    import ast

    with pytest.raises(ValueError):
        query._pure_arguments([ast.parse(expression, mode="eval").body])


@pytest.mark.parametrize("readonly,bound,status", [(False, True, 0), (True, False, 0), (True, True, 2)])
def test_fixed_operation_rejects_maintenance_recovery_and_active_transaction(readonly, bound, status):
    import asyncio
    from types import SimpleNamespace

    from contract_production_sessions import ExistingPsqlSession

    session = ExistingPsqlSession.__new__(ExistingPsqlSession)
    identity = {"org_id": "local", "user_id": "owner"}
    session.read_only = readonly
    session._publication_identity = identity if bound else None
    session.info = SimpleNamespace(transaction_status=status)
    with pytest.raises(ValueError, match="idle runtime"):
        asyncio.run(session.read_contract_export_inputs(identity, {}, {}))


def test_fixed_operation_rechecks_full_receipt_in_new_snapshot(monkeypatch):
    import asyncio
    from contextlib import contextmanager
    from types import SimpleNamespace

    import contract_transition_readback as readback
    from contract_production_sessions import ExistingPsqlSession

    identity = {"org_id": "local", "user_id": "owner"}
    receipt = {"receipt": {"audit_id": "original"}, "source_hash": "a" * 64}
    session = ExistingPsqlSession.__new__(ExistingPsqlSession)
    session.read_only = True
    session._publication_mode = "eager"
    session._publication_identity = identity
    session.info = SimpleNamespace(transaction_status=0)
    events = []
    session.register_contract_publication = lambda *a: events.append("registered_original_receipt")

    @contextmanager
    def transaction(*, read_only):
        assert read_only and session.info.transaction_status == 0
        session.info.transaction_status = 2
        events.append("new_ro_snapshot")
        try:
            yield
        finally:
            session.info.transaction_status = 0
            events.append("rollback")

    session.transaction = transaction
    session.execute = lambda sql: SimpleNamespace(fetchall=lambda: [{"readonly": "on", "isolation": "repeatable read"}])
    monkeypatch.setattr(readback, "read_receipt", lambda *a, **kw: {**receipt, "source_hash": "b" * 64})
    with pytest.raises(ValueError, match="receipt changed"):
        asyncio.run(session.read_contract_export_inputs(identity, receipt, {}))
    assert events == ["registered_original_receipt", "new_ro_snapshot", "rollback"]


@pytest.mark.parametrize("rows,mode", [([], "eager"), (["BUSINESS_PROJECT_PUBLICATION_MODE=eager"], "eager"), (["BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1"], "deferred_v1")])
def test_exact_original_mode_semantics(rows, mode, monkeypatch):
    assert query.api_publication_mode({"Env": rows}) == mode
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", mode)
    assert query.verify_reader_mode(mode) == mode
    with pytest.raises(ValueError):
        query.verify_reader_mode("eager" if mode == "deferred_v1" else "deferred_v1")


@pytest.mark.parametrize("rows", [["BUSINESS_PROJECT_PUBLICATION_MODE="], ["BUSINESS_PROJECT_PUBLICATION_MODE=EAGER"], ["BUSINESS_PROJECT_PUBLICATION_MODE= eager"], ["BUSINESS_PROJECT_PUBLICATION_MODE=eager"] * 2])
def test_invalid_or_duplicate_mode_rejected(rows):
    with pytest.raises(ValueError):
        query.api_publication_mode({"Env": rows})


def test_original_target_runtime_really_preserves_mode():
    import copy

    import image_only_controller as controller

    d = {"Config": {"Env": [key + "=" + value for key, value in zip(controller.ENV_KEYS, controller.SOURCE, strict=True)],
                    "Labels": dict(zip(controller.LABEL_KEYS, controller.SOURCE, strict=True))}, "HostConfig": {}}
    d["Config"]["Env"].append("BUSINESS_PROJECT_PUBLICATION_MODE=eager")
    changed = copy.deepcopy(d)
    changed["Config"]["Env"][-1] = "BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1"
    assert controller.target_runtime(d) != controller.target_runtime(changed)


@pytest.mark.parametrize("mode", ["eager", "deferred_v1"])
def test_preflight_binds_exact_current_runtime_without_probe(monkeypatch, mode):
    from types import SimpleNamespace

    import contract_transition_export as export
    from image_only_controller import fingerprint

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", mode)
    current = {"State": {"Running": True}, "Image": "old", "Config": {
        "Env": ["BUSINESS_PROJECT_PUBLICATION_MODE=" + mode]}, "HostConfig": {}}
    io = SimpleNamespace(guard=lambda owner: None, inspect=lambda name: current,
                         cfg={"managed_names": ["api"]}, plan={"current_image": "old", "runtime_sha256": {
                             "api": fingerprint({"config": current["Config"], "host": current["HostConfig"]})}})
    assert export._bind_reader_mode(io, object()) == mode
    assert io.contract_publication_mode == mode
    current["Config"]["Env"] = ["BUSINESS_PROJECT_PUBLICATION_MODE=" + ("eager" if mode == "deferred_v1" else "deferred_v1")]
    with pytest.raises(ValueError, match="configuration differs"):
        export._bind_reader_mode(io, object())


def test_changed_original_tree_is_rejected_before_read(monkeypatch):
    monkeypatch.setattr(query, "ORIGINAL_TREE_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="source tree changed"):
        query.verify_original_sources()


def test_fixed_reader_uses_single_line_jsonb_framing():
    sql = query._render_read('select %s::text as text_value', ('first\nsecond',))
    assert sql.startswith("select coalesce(jsonb_agg(__contract_row),'[]'::jsonb) from (")
    assert 'json_agg(' not in sql


def test_fixed_json_columns_restore_only_original_json_loader_types():
    from decimal import Decimal

    from psycopg.types.json import JsonbLoader
    raw = b'{"n":1.2500,"whole":1234567890123456789,"flag":true,"nested":[0.125,"{\\"n\\":2.5}"]}'
    import json
    value = json.loads(raw, parse_float=Decimal)
    counts = {}
    rows = query.restore_fixed_json_columns(
        [{'values': value, 'sql_numeric': Decimal('1.2500'), 'raw_json': '{"n":2.5}'}],
        ('_project_financial_snapshot_rows', 1146), counts)
    assert rows[0]['values'] == JsonbLoader(3802).load(raw)
    assert type(rows[0]['values']['n']) is float
    assert type(rows[0]['sql_numeric']) is Decimal
    assert rows[0]['raw_json'] == '{"n":2.5}'
    assert counts == {'_project_financial_snapshot_rows:1146/values/<nested>:Decimal': 2}
    assert type(value['n']) is Decimal  # Do not mutate the raw response.


@pytest.mark.parametrize('bad', ['NaN', 'Infinity', '-Infinity', '1e10000'])
def test_fixed_json_nonfinite_rejected(bad):
    from decimal import Decimal
    with pytest.raises(ValueError):
        query.restore_fixed_json_columns([{'values': {'nested': [Decimal(bad)]}}],
                                         ('_project_financial_snapshot_rows', 1146), {})


def test_unknown_json_column_and_family_cannot_gain_coercion():
    with pytest.raises(ValueError, match='Unreviewed nested'):
        query.restore_fixed_json_columns([{'unknown': {'n': 1}}], ('cost_summary', 991), {})
    with pytest.raises(ValueError, match='family'):
        query.restore_fixed_json_columns([{'values': {}}], ('caller_injected', 1), {})
    with pytest.raises(ValueError, match='Unexpected fixed JSON'):
        query.restore_fixed_json_columns([{'values': {'n': object()}}],
                                         ('_project_financial_snapshot_rows', 1146), {})
