import ast
import asyncio
import inspect
import textwrap
from copy import deepcopy
from types import SimpleNamespace

import pytest

from business_api import original_form_capture_cache as cache
from business_api.original_form_source_state import SCHEMA, _state, progress_source_proof


def identities():
    return [{"record_key": str(i), "source_record_id": "id" + str(i), "request_no": "R" + str(i),
             "source_xmin": "10", "input_version": "v" + str(i)} for i in range(3)]


@pytest.mark.parametrize("change", ["selected", "unselected", "duplicate_request", "delete", "insert"])
def test_complete_compact_proof_detects_changes_without_collection_revision(change):
    rows = identities()
    before, remainder = _state(rows, 4, {"0"})
    changed = deepcopy(rows)
    if change in {"selected", "unselected"}:
        changed[0 if change == "selected" else 2]["input_version"] = "new-input"
    elif change == "duplicate_request":
        changed[2]["request_no"] = "R0"
    elif change == "delete":
        changed.pop()
    else:
        changed.append(changed[-1] | {"record_key": "3"})
    after, remaining = _state(changed, 4, {"0"})
    assert before != after
    if change == "unselected":
        assert remainder != remaining


def test_owned_receipt_chain_accepts_audit_only_and_rejects_unrelated_revision():
    proof, _ = _state(identities(), 4, {"0"})
    state = {"schema": SCHEMA, "before": proof, "after": proof, "record_keys": ["0"], "run_id": "run"}
    result = {"business_changed": False, "revision": 4, "authoritative_readback": {"original_form_refresh": state}}
    progress = {"scope": {"source_proof": proof}, "chunks": [{"run_id": "run", "record_keys": ["0"], "result": result}]}
    assert progress_source_proof(progress) == proof
    state["after"] = proof | {"revision": 5}
    result["revision"] = 5
    with pytest.raises(ValueError, match="receipt_chain_changed"):
        progress_source_proof(progress)


def test_capture_decodes_selected_records_and_advances_only_owned_proof(monkeypatch):
    owner = ("local", "user", "session", "speed_lark")
    before = {"input_hash": "before"}
    bound = [{"source_identity": ["speed_lark", str(i)], "record": "minimal" * 50} for i in range(501)]
    key = cache.put_capture(owner, before, bound)
    calls = []
    real_decode = cache.gzip.decompress
    def decode(value):
        calls.append(len(value))
        return real_decode(value)
    monkeypatch.setattr(cache.gzip, "decompress", decode)
    selected = asyncio.run(asyncio.to_thread(cache.get_capture, key, owner, before,
                                             [["speed_lark", "1"], ["speed_lark", "500"]]))
    assert len(selected) == 2 and len(calls) == 2
    after = {"input_hash": "after"}
    cache.advance_capture(key, owner, before, after)
    assert cache.get_capture(key, owner, after, [["speed_lark", "1"]])
    with pytest.raises(ValueError, match="source_changed"):
        cache.get_capture(key, owner, before, [["speed_lark", "1"]])
    with pytest.raises(ValueError, match="source_changed"):
        cache.advance_capture(key, owner, before, {"input_hash": "foreign"})


def test_ramp_response_keeps_its_own_readback_without_original_form_variables():
    from business_api.impact import ImpactGraph
    from business_api.models import SourceImportResponse, SourceMetaRecord
    from business_api.postgres_repository import PostgresBusinessRepository
    tree = ast.parse(textwrap.dedent(inspect.getsource(PostgresBusinessRepository._import_ramp_source)))
    assert not any(isinstance(node, ast.Name) and node.id.startswith("original_form_") for node in ast.walk(tree))
    construction = next(node for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "response" for target in node.targets))
    readback = {"retained_ramp_readback": True}
    values = dict(SourceImportResponse=SourceImportResponse, next_revision=4,
        body=SimpleNamespace(source_kind="source_rows", rows_skipped=0), SOURCE_RAMP="ramp",
        source_batch_id="batch", rows_imported=1,
        source_meta=SourceMetaRecord(source_key="ramp", updated_at=1, status="done", detail="", excel_path=""),
        operation_id="op", diagnostics_id="diag", impact=ImpactGraph().resolve("import", "source_rows"),
        queued_jobs=[], business_changed=False, receipt_status="audit_only", receipt={"retained": True},
        authoritative_readback=readback)
    exec(compile(ast.Module(body=[construction], type_ignores=[]), "retained Ramp response", "exec"), values)
    assert values["response"].source_key == "ramp"
    assert values["response"].authoritative_readback == readback
    assert values["response"].original_form_record_keys == []
