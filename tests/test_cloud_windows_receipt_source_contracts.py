"""Producer-contract synthetic source probes; no real receipt/hash reconstruction."""
import ast
import copy
import json
import socket
import subprocess
from types import SimpleNamespace

import pytest
from test_cloud_windows_payload_functional import READBACK_SECRET
from test_cloud_windows_receipt_diagnostics import mutate

from scripts import cloud_windows_acceptance as qa

pytest_plugins = ["test_cloud_windows_payload_functional"]

# Owner browser readback of immutable Signing babb3fda, not raw controller bytes:
# cloud_fixed_signing_runtime.py:344-350/484-489 -> exact commit/tree source;
# cloud_fixed_signing.py:246-250 -> exact keys, lowercase40hex, request.commit.
# Runtime source_contract.py:539-545 and runtime.py:526-529/846-847,
# Invoke-PreparedSigning.ps1:653-659/706-722 -> complete five-field source.
ROLES = {
    "readback": ("RB05-01", "readback.json"),
    "unsigned_manifest": ("RB05-02", "unsigned-manifest.json"),
    "normalized_input": ("RB05-03", "normalized-input.json"),
    "request_policy": ("RB05-04", "request-policy.json"),
    "result": ("RB05-05", "result.json"),
}
FULL_KEYS = ("commit", "tree", "release_version", "python", "lock_manifest_sha256")
CASE_ROWS = []
for role in ROLES:
    keys = ("commit", "tree") if role == "normalized_input" else FULL_KEYS
    CASE_ROWS += [(role, "extra", None), (role, "missing-source", None), (role, "wrong-role-shape", None)]
    CASE_ROWS += [(role, "source-type", value) for value in (None, False, 0, READBACK_SECRET, [])]
    for key in keys:
        CASE_ROWS += [(role, "missing-key", key), (role, "value-drift", key)]
        CASE_ROWS += [(role, "value-type", (key, value)) for value in (None, False, 0, [], {})]
    if role == "normalized_input":
        CASE_ROWS += [(role, "hex-format", (key, value)) for key in keys
                      for value in ("A" * 40, "g" * 40, "a" * 39, "a" * 41, "a" * 40 + "\n")]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("Offline source contracts must not connect"))


def projected_source(binding, role):
    if role == "normalized_input":
        # Literal original producer expression, synthetic binding input only.
        source = binding["source"]
        return {key: source[key] for key in ("commit", "tree")}
    return copy.deepcopy(binding["source"])


def test_original_v7_guard_rejects_producer_shape_and_fixed_prepare_accepts(synthetic_intake, tmp_path):
    binding, archive, baseline = synthetic_intake()
    old_source = subprocess.check_output(["git", "show", "803086143880fc86c70a45ff360202067dacf42b:scripts/cloud_windows_acceptance.py"],
                                         cwd=qa.cloud_dev.ROOT)
    old_tree = ast.parse(old_source)
    original = next(node for node in old_tree.body if isinstance(node, ast.FunctionDef) and node.name == "prepare_payload_context")
    namespace = qa.__dict__.copy()  # Already fake byte index; do not import/execute original controller.
    exec(compile(ast.Module(body=[original], type_ignores=[]), "<frozen-v7-prepare>", "exec"), namespace)
    old_progress = qa.PayloadReadbackDiagnostic()
    old_target = tmp_path / "original-refusal"
    with pytest.raises(qa.PayloadReadbackError) as error:
        namespace["prepare_payload_context"](binding, archive, old_target, *baseline,
            started=qa.time.monotonic(), readback_diagnostic=old_progress)
    old_progress.failed(error.value)
    assert old_progress.public("blocked") == {
        "checkpoint": "receipt-binding", "failure_code": "receipt-binding-rb05-03-normalized_input-rejected"}
    assert not old_target.exists()
    new_progress = qa.PayloadReadbackDiagnostic()
    context = qa.prepare_payload_context(binding, archive, tmp_path / "fixed-preparation", *baseline,
        started=qa.time.monotonic(), readback_diagnostic=new_progress)
    assert len(context["inventory"]) == 3 and new_progress.checkpoint == "baseline"
    assert context["payload"].joinpath("CostFlow.exe").read_bytes() == b"synthetic signed main"
    # No native trust, CMS, pack, installation or GUI is part of preparation.


@pytest.mark.parametrize("role", ROLES)
def test_each_role_accepts_only_its_producer_source_shape(synthetic_intake, tmp_path, monkeypatch, role):
    binding, archive, baseline = synthetic_intake()
    entry = SimpleNamespace(binding=binding, archive=archive)
    _, name = ROLES[role]
    def change(docs):
        docs[name]["source"] = projected_source(binding, role)
    mutate(entry, "valid-source", role, monkeypatch, change_documents=change)
    context = qa.prepare_payload_context(binding, archive, tmp_path / "accepted-fake-preparation", *baseline,
        started=qa.time.monotonic())
    assert len(context["inventory"]) == 3
    assert len(projected_source(binding, role)) == (2 if role == "normalized_input" else 5)


@pytest.mark.parametrize("role,change,detail", CASE_ROWS)
def test_each_role_refuses_extra_missing_type_and_value_drift_at_safe_entry(readback_entry, monkeypatch, role, change, detail):
    entry = readback_entry
    check, name = ROLES[role]
    def change_docs(docs):
        value = projected_source(entry.binding, role)
        if change == "extra":
            value["unapproved"] = READBACK_SECRET
        elif change == "missing-source":
            del docs[name]["source"]
            return
        elif change == "missing-key":
            del value[detail]
        elif change == "value-drift":
            value[detail] = "0" * (40 if detail in {"commit", "tree"} else 64) if detail in {"commit", "tree", "lock_manifest_sha256"} else READBACK_SECRET
        elif change == "source-type":
            value = copy.deepcopy(detail)
        elif change in {"value-type", "hex-format"}:
            key, replacement = detail
            value[key] = copy.deepcopy(replacement)
        elif change == "wrong-role-shape":
            value = copy.deepcopy(entry.binding["source"]) if role == "normalized_input" else projected_source(entry.binding, "normalized_input")
        docs[name]["source"] = value
    mutate(entry, check, role, monkeypatch, change_documents=change_docs)
    result, report = entry.run()  # Real main/writer/safe-validator/stdout; fake hashes only.
    code = "operation-failed" if change == "missing-source" and role != "normalized_input" else f"receipt-binding-{check.lower()}-{role}-rejected"
    assert result["payload_readback_diagnostic"] == {"checkpoint": "receipt-binding", "failure_code": code}
    assert report["stages"]["owner_binding"] == report["stages"]["cleanup"] == "passed"
    assert report["stages"]["payload_readback"] == "blocked"
    assert not (entry.output / "intake").exists()
    assert report["stages"]["pack_readback"] == report["stages"]["shipping_update_now"] == "not-executed"
    path = entry.output / "reports/summary.json"
    with pytest.raises(RuntimeError, match="Exact diagnostic entry and original block required"):
        qa.check_shipping_observed_summary(path, qa.digest(path), {"commit": "a" * 40, "tree": "b" * 40}, 1)
    assert READBACK_SECRET not in json.dumps(report)
