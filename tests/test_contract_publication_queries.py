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


def test_original_reader_cases(tmp_path):
    import shutil
    import subprocess

    from components.contract_reader.unpack import materialize, verify

    checkout = Path(__file__).resolve().parents[1]
    root = materialize(tmp_path / "reader")
    assert verify(root)["compiled_calls"] > 0
    suite = root / "tests/contract_original_reader_cases.py"
    shutil.copyfile(checkout / "tests" / suite.name, suite)
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import pytest; "
        "sys.exit(pytest.main(['--noconftest', '-p', 'no:cacheprovider', '-q', sys.argv[2]]))"
    )
    run = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(root), str(suite)],
        cwd=root, capture_output=True, text=True, timeout=180,
    )
    assert run.returncode == 0, run.stdout + run.stderr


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
