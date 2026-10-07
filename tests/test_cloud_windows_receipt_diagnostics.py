"""Exact receipt refusals with tiny synthetic bytes; no network/native/product execution."""
import hashlib
import io
import json
import zipfile

import pytest
from test_cloud_windows_payload_functional import READBACK_SECRET

from scripts import cloud_windows_acceptance as qa

pytest_plugins = ["test_cloud_windows_payload_functional"]

# Independent expected catalogue. Public aliases are metadata, never receipt values.
ROLES = {
    "approval": "approval.json", "authority": "authority.json", "context": "context.json",
    "normalized_input": "normalized-input.json", "private_diagnostic": "private-diagnostic.json",
    "readback": "readback.json", "request_policy": "request-policy.json", "request": "request.json",
    "result": "result.json", "root_result": "root-result.json", "supervisor": "supervisor.json",
    "synthetic_profile": "synthetic-profile.json", "unsigned_manifest": "unsigned-manifest.json",
}
FIXED = [
    ("RB01-01", "receipt_set"), ("RB01-02", "receipt_set"), ("RB01-03", "receipt_set"),
    ("RB05-01", "readback"), ("RB05-02", "unsigned_manifest"), ("RB05-03", "normalized_input"),
    ("RB05-04", "request_policy"), ("RB05-05", "result"), ("RB05-06", "request"),
    ("RB05-07", "readback"), ("RB05-08", "result"), ("RB05-09", "approval"),
    ("RB05-10", "approval"), ("RB05-11", "result"), ("RB05-12", "result"),
    ("RB05-13", "result"), ("RB05-14", "result"), ("RB05-15", "result"),
    ("RB05-16", "request_policy"), ("RB05-17", "unsigned_manifest"),
    ("RB05-18", "normalized_input"), ("RB05-19", "readback"),
    *[(f"RB06-{index:02}", "readback") for index in range(1, 8)],
    ("RB06-08", "root_result"), ("RB06-09", "root_result"), ("RB06-10", "supervisor"),
]
CASES = FIXED + [(check, role) for check in ("RB02-01", "RB02-02", "RB03-01", "RB04-01", "RB04-02") for role in ROLES]


def encode(value):
    return json.dumps(value, sort_keys=True).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def mutate(entry, check, role, monkeypatch, *, change_documents=None):
    """Rebind only fake byte indexes, preserving all preceding synthetic predicates."""
    binding = entry.binding
    if check.startswith("RB01"):
        if check == "RB01-01":
            binding["success_receipts_canonical_sha256"] = "0" * 64
        elif check == "RB01-02":
            binding["success_receipts_total_bytes"] += 1
        else:
            binding["transport"]["inner_success_receipt_names"] = []
        return
    with zipfile.ZipFile(entry.archive) as outer, zipfile.ZipFile(io.BytesIO(outer.read("costflow-fixed-result.zip"))) as inner:
        docs = {name: json.loads(inner.read(name)) for name in qa.PAYLOAD_QA_RECEIPTS}
        payload = {name: inner.read(name) for name in inner.namelist() if name.startswith("payload/")}
    name = ROLES[role]
    if check == "RB04-01":
        docs[name] = [READBACK_SECRET]
    elif check == "RB04-02":
        docs[name]["schema"] = READBACK_SECRET
    elif check in {f"RB05-{index:02}" for index in range(1, 6)}:
        docs[name]["source"] = {"private_body": READBACK_SECRET}
    elif check == "RB05-06":
        docs[name]["private_body"] = READBACK_SECRET
    elif check.startswith("RB05"):
        fields = {
            "RB05-07": "unsigned_manifest_sha256", "RB05-08": "unsigned_manifest_sha256",
            "RB05-09": "internal_manifest_sha256", "RB05-10": "payload_inventory_sha256",
            "RB05-11": "readback_sha256", "RB05-12": "approval_sha256", "RB05-13": "succeeded",
            "RB05-14": "release_qualified", "RB05-15": "promotion_allowed", "RB05-16": "signer",
            "RB05-17": "sign_targets", "RB05-18": "sign_targets", "RB05-19": "verification_policy",
        }
        docs[name][fields[check]] = READBACK_SECRET
    elif check == "RB06-01":
        docs[name]["signatures"] = {"private_body": READBACK_SECRET}
    elif check == "RB06-02":
        docs[name]["signatures"] = []
    elif check in {"RB06-03", "RB06-04", "RB06-05"}:
        field = {"RB06-03": "path", "RB06-04": "signer", "RB06-05": "internal_verification"}[check]
        docs[name]["signatures"][0][field] = READBACK_SECRET
    elif check in {"RB06-06", "RB06-07"}:
        field = "verified" if check == "RB06-06" else "authority_certificate_sha256"
        docs[name]["signatures"][0]["timestamp"][field] = READBACK_SECRET
    elif check in {"RB06-08", "RB06-09", "RB06-10"}:
        field = {"RB06-08": "passed", "RB06-09": "cleanup_confirmed", "RB06-10": "cleanup_qualified"}[check]
        docs[name][field] = READBACK_SECRET
    if change_documents is not None:
        change_documents(docs)
    unsigned_sha = sha(encode(docs["unsigned-manifest.json"]))
    for target, field, skip in (("readback.json", "unsigned_manifest_sha256", "RB05-07"),
                              ("result.json", "unsigned_manifest_sha256", "RB05-08"),
                              ("approval.json", "internal_manifest_sha256", "RB05-09")):
        if isinstance(docs[target], dict) and check != skip:
            docs[target][field] = unsigned_sha
    for target, field, skip in (("readback.json", "readback_sha256", "RB05-11"),
                              ("approval.json", "approval_sha256", "RB05-12")):
        if isinstance(docs["result.json"], dict) and check != skip:
            docs["result.json"][field] = sha(encode(docs[target]))
    raw = {name: encode(value) for name, value in docs.items()}
    if check == "duplicate-json":
        raw[name] = b'{"private":"PRIVATE_API_BODY","private":"PRIVATE_RECEIPT_BODY"}'
    elif check == "missing-field":
        del docs["readback.json"]["source"]
        raw["readback.json"] = encode(docs["readback.json"])
    elif check == "wrong-signature-shape":
        docs["readback.json"]["signatures"] = [READBACK_SECRET]
        raw["readback.json"] = encode(docs["readback.json"])
        docs["result.json"]["readback_sha256"] = sha(raw["readback.json"])
        raw["result.json"] = encode(docs["result.json"])
    index = {name: (len(data), sha(data), qa.PAYLOAD_QA_RECEIPTS[name][2]) for name, data in raw.items()}
    monkeypatch.setattr(qa, "PAYLOAD_QA_RECEIPTS", index)
    rows = [{"path": "receipts/success/" + name, "bytes": size, "sha256": hashed}
            for name, (size, hashed, _schema) in index.items()]
    binding["success_receipts_canonical_sha256"] = qa.payload_canonical_sha256(rows)
    binding["success_receipts_total_bytes"] = sum(row["bytes"] for row in rows)
    if check == "RB02-01":
        del raw[name]
    elif check == "RB02-02":
        raw[name] += b" "
    elif check == "RB03-01":
        raw[name] = b"x" + raw[name][1:]
    inner_raw = io.BytesIO()
    with zipfile.ZipFile(inner_raw, "w") as inner:
        for filename, data in {**raw, **payload}.items():
            inner.writestr(filename, data)
    binding["transport"]["inner_archive_bytes"] = len(inner_raw.getvalue())
    binding["transport"]["inner_archive_sha256"] = sha(inner_raw.getvalue())
    with zipfile.ZipFile(entry.archive, "w") as outer:
        outer.writestr("costflow-fixed-result.zip", inner_raw.getvalue())
    binding["artifact"]["archive_bytes"] = entry.archive.stat().st_size
    binding["artifact"]["verified_download_sha256"] = sha(entry.archive.read_bytes())


@pytest.mark.parametrize("check,role", CASES)
def test_each_predicate_and_role_has_exact_safe_entry_summary_stdout(readback_entry, monkeypatch, check, role):
    entry = readback_entry
    mutate(entry, check, role, monkeypatch)
    result, report = entry.run()
    public = {"checkpoint": "receipt-binding", "failure_code": f"receipt-binding-{check.lower()}-{role}-rejected"}
    assert result["payload_readback_diagnostic"] == report["payload_readback_diagnostic"] == public
    assert report["stages"]["owner_binding"] == report["stages"]["cleanup"] == "passed"
    assert report["stages"]["payload_readback"] == "blocked"
    assert not (entry.output / "intake").exists()
    assert all(report["stages"][stage] == "not-executed" for stage in (
        "pack_readback", "candidate_first_install", "ordinary_setup_upgrade", "shipping_update_now"))
    path = entry.output / "reports/summary.json"
    with pytest.raises(RuntimeError, match="Exact diagnostic entry and original block required"):
        qa.check_shipping_observed_summary(path, qa.digest(path), {"commit": "a" * 40, "tree": "b" * 40}, 1)


def test_catalogue_covers_all_37_checks_and_97_fixed_codes():
    assert len(set(check for check, _ in CASES)) == 37 and len(CASES) == 97
    assert qa.PAYLOAD_RECEIPT_ROLES == {name: role for role, name in ROLES.items()}
    assert qa.PAYLOAD_RECEIPT_FAILURE_CODES == {f"receipt-binding-{check.lower()}-{role}-rejected" for check, role in CASES}


@pytest.mark.parametrize("kind", ["broad", "foreign", "subclass", "code-swap", "role-swap", "check-swap", "deleted-role", "deleted-check", "sensitive", "boolean", "list", "dict"])
def test_unknown_or_tampered_error_tuple_never_maps_arbitrary_metadata(kind):
    error = qa.PayloadReadbackError("receipt-binding", READBACK_SECRET, receipt_check="RB05-01", receipt_role="readback")
    if kind == "broad":
        error = qa.PayloadReadbackError("receipt-binding", READBACK_SECRET)
        error.failure_code = "receipt-binding-rb05-01-readback-rejected"
    elif kind == "foreign":
        error = RuntimeError(READBACK_SECRET)
        error.checkpoint = "receipt-binding"
        error.failure_code = "receipt-binding-rb05-01-readback-rejected"
    elif kind == "subclass":
        error = type("PRIVATE_EXCEPTION_NAME", (qa.PayloadReadbackError,), {})(
            "receipt-binding", READBACK_SECRET, receipt_check="RB05-01", receipt_role="readback")
    elif kind == "code-swap":
        error.failure_code = "receipt-binding-rb05-02-unsigned_manifest-rejected"
    elif kind == "role-swap":
        error.receipt_role = "unsigned_manifest"
    elif kind == "check-swap":
        error.receipt_check = "RB05-02"
    elif kind.startswith("deleted-"):
        del error.__dict__["receipt_" + kind.removeprefix("deleted-")]
    else:
        error.receipt_role = {"sensitive": READBACK_SECRET, "boolean": False, "list": [READBACK_SECRET], "dict": {"private": READBACK_SECRET}}[kind]
    error.raw_receipt = error.api_body = READBACK_SECRET
    state = qa.PayloadReadbackDiagnostic()
    state.advance("receipt-binding")
    state.failed(error)
    assert state.public("blocked") == {"checkpoint": "receipt-binding", "failure_code": "operation-failed"}


@pytest.mark.parametrize("change", ["duplicate-json", "missing-field", "wrong-signature-shape"])
def test_unmapped_real_parser_or_shape_failure_is_safe_operation_failed(readback_entry, monkeypatch, change):
    mutate(readback_entry, change, "readback", monkeypatch)
    result, _ = readback_entry.run()
    assert result["payload_readback_diagnostic"] == {"checkpoint": "receipt-binding", "failure_code": "operation-failed"}


INVALID = [
    {"checkpoint": "receipt-binding", "failure_code": "receipt-binding-rejected"},
    {"checkpoint": "cms", "failure_code": "receipt-binding-rb05-01-readback-rejected"},
    {"checkpoint": "receipt-binding", "failure_code": "receipt-binding-rb05-01-request-rejected"},
    {"checkpoint": "receipt-binding", "failure_code": "receipt-binding-rb99-01-readback-rejected"},
    {"checkpoint": "receipt-binding", "failure_code": READBACK_SECRET},
    {"checkpoint": "receipt-binding", "failure_code": [READBACK_SECRET]},
    {"checkpoint": "receipt-binding", "failure_code": {"api": READBACK_SECRET}},
    {"checkpoint": "receipt-binding", "failure_code": False},
    {"checkpoint": "receipt-binding", "failure_code": None},
    {"checkpoint": "receipt-binding", "failure_code": "operation-failed", "receipt_role": READBACK_SECRET},
]


@pytest.mark.parametrize("value", INVALID)
def test_writer_and_both_validators_refuse_unfixed_or_sensitive_receipt_projection(observed_receipt, tmp_path, value):
    output = tmp_path / "refused.json"
    with pytest.raises(RuntimeError):
        qa.write_functional_summary(output, {"commit": "a" * 40, "tree": "b" * 40},
            {"owner_binding_sha256": "c" * 64}, {"payload_readback": "blocked"}, [], payload_readback=value)
    assert not output.exists()
    path, source = observed_receipt
    report = json.loads(path.read_bytes())
    report["stages"]["payload_readback"] = "blocked"
    report["payload_readback_diagnostic"] = value
    path.write_bytes(encode(report))
    for checker in (qa.check_safe_functional_summary, qa.check_shipping_observed_summary):
        args = (path, qa.digest(path), source) + ((1,) if checker is qa.check_shipping_observed_summary else ())
        with pytest.raises(RuntimeError, match="Public payload readback"):
            checker(*args)


@pytest.mark.parametrize("field", ["checkpoint", "failure_code", "receipt_check", "receipt_role"])
@pytest.mark.parametrize("subclass", [False, True])
def test_arbitrary_comparators_are_not_called_by_failure_mapper(field, subclass):
    class Comparator:
        def __eq__(self, _other):
            pytest.fail("Untrusted equality must not run")

        def __ne__(self, _other):
            pytest.fail("Untrusted inequality must not run")

        def __hash__(self):
            pytest.fail("Untrusted hashing must not run")

    class StringComparator(str, Comparator):
        __eq__ = Comparator.__eq__
        __ne__ = Comparator.__ne__
        __hash__ = Comparator.__hash__

    error = qa.PayloadReadbackError("receipt-binding", READBACK_SECRET, receipt_check="RB05-01", receipt_role="readback")
    error.__dict__[field] = StringComparator("receipt-binding") if subclass else Comparator()
    state = qa.PayloadReadbackDiagnostic()
    state.advance("receipt-binding")
    state.failed(error)
    assert state.public("blocked")["failure_code"] == "operation-failed"


def test_custom_attribute_dictionary_does_not_execute_untrusted_get():
    class Attributes(dict):
        def get(self, *_args):
            pytest.fail("Untrusted attribute getter must not run")

    error = qa.PayloadReadbackError("receipt-binding", READBACK_SECRET, receipt_check="RB05-01", receipt_role="readback")
    error.__dict__ = Attributes(error.__dict__)
    state = qa.PayloadReadbackDiagnostic()
    state.advance("receipt-binding")
    state.failed(error)
    assert state.public("blocked")["failure_code"] == "operation-failed"


@pytest.mark.parametrize("checkpoint,check,role", [
    ("receipt-binding", "RB05-01", "request"),
    ("receipt-binding", "RB99-01", "readback"),
    ("receipt-binding", READBACK_SECRET, "readback"),
    ("receipt-binding", "RB05-01", READBACK_SECRET),
    ("receipt-binding", None, "readback"),
    ("receipt-binding", "RB05-01", None),
    ("cms", "RB05-01", "readback"),
])
def test_constructor_refuses_nonfixed_check_role_pairs(checkpoint, check, role):
    with pytest.raises(RuntimeError, match="Unknown receipt predicate or role"):
        qa.PayloadReadbackError(checkpoint, READBACK_SECRET, receipt_check=check, receipt_role=role)
