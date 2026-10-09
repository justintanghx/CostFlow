"""Pure V6/V7 metadata contracts; no producer main, network or payload execution."""

from __future__ import annotations

import ast
import copy
import json
import types
from pathlib import Path

import pytest
from test_generic_producer import BASE, BATCH, CODE, blob
from test_generic_producer import product as product

from scripts.generic_producer import producer as p

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
OLD_HASH = "9e9f0fd4775fcb516d3559c6f0b18255aba0672974de49a720c4255bcd85ceac"
NEW_HASH = "b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0"


@pytest.fixture(scope="module")
def v6():
    raw = (FIXTURES / "generic-producer-v6-source.txt").read_bytes()
    policy = json.loads((FIXTURES / "generic-producer-v6-policy.json").read_bytes())
    assert p.sha(raw) == policy["code_files"]["scripts/generic_producer/producer.py"]
    module = types.ModuleType("costflow_v6_offline_contract")
    module.__file__ = str(ROOT / "scripts/generic_producer/producer.py")
    exec(compile(raw, module.__file__, "exec"), module.__dict__)
    assert module.REF == "costflow-unsigned-generic-v6"
    return module


def old_proof(proof):
    value = copy.deepcopy(proof)
    raw = (FIXTURES / "generic-producer-v6-ci.yml").read_bytes()
    assert p.sha(raw) == OLD_HASH
    value["required_ci"][0]["runs"][0]["workflow"] = blob(p.CI, raw)
    return value


def rejection(call):
    with pytest.raises(ValueError) as caught:
        call()
    return caught.value.code


def test_only_two_producer_constants_and_preparation_policy_change(v6):
    def retained(raw):
        tree = ast.parse(raw)
        tree.body = [node for node in tree.body if not (
            isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"REF", "CI_RULE"})]
        return ast.dump(tree)

    assert retained((FIXTURES / "generic-producer-v6-source.txt").read_bytes()) == retained(
        (ROOT / "scripts/generic_producer/producer.py").read_bytes())
    old_policy_raw = (FIXTURES / "generic-producer-v6-policy.json").read_bytes()
    assert p.sha(old_policy_raw) == "bf3bcde41741e546dc0a756ded1fb8dc710ef0521681c0ba1f49158c2dd296f6"
    old = json.loads(old_policy_raw)
    expected = copy.deepcopy(old)
    expected.update(enabled=False, ref=p.REF, authorizations=dict.fromkeys(p.AUTHORIZATIONS, False))
    expected["required_ci"]["workflow_sha256"] = NEW_HASH
    expected["code_files"]["scripts/generic_producer/producer.py"] = p.sha(
        (ROOT / "scripts/generic_producer/producer.py").read_bytes())
    assert p.load(ROOT / p.POLICY_PATH) == expected == p.policy_template()
    assert {key: value for key, value in v6.CI_RULE.items() if key != "workflow_sha256"} == {
        key: value for key, value in p.CI_RULE.items() if key != "workflow_sha256"}


def test_exact_new_bytes_are_accepted_and_actual_v6_rejects_them(product, v6):
    _, _, proof, locks, binding = product
    source = proof["source_commit"]["sha"]
    assert p.source_profile(proof, locks, BASE, source) == binding["profile"]
    assert v6.source_profile(old_proof(proof), locks, BASE, source) == binding["profile"]
    assert rejection(lambda: v6.source_profile(proof, locks, BASE, source)) == "FIXED_SOURCE_WORKFLOW_CHANGED"
    changed = copy.deepcopy(proof)
    changed["required_ci"][0]["runs"][0]["workflow"] = blob(
        p.CI, (FIXTURES / "generic-product-retained-ci.yml").read_bytes() + b"# drift\n")
    assert rejection(lambda: p.source_profile(changed, locks, BASE, source)) == "FIXED_SOURCE_WORKFLOW_CHANGED"


@pytest.mark.parametrize("change", [
    "run_source", "proof_source", "cross_run", "job_source", "attempt_two",
    "job_attempt_two", "missing_job", "duplicate_job", "failed_job", "skipped_job",
    "cancelled_job", "failed_run", "diagnostic_run", "stitched_runs", "tree",
])
def test_original_ci_rejections_keep_their_codes(product, v6, change):
    _, _, original, locks, _ = product
    proof = copy.deepcopy(original)
    item = proof["required_ci"][0]["runs"][0]
    jobs = item["jobs"]["jobs"]
    if change == "run_source":
        item["run"]["head_sha"] = "a" * 40
    elif change == "proof_source":
        proof["source_commit"]["sha"] = "a" * 40
    elif change == "cross_run":
        jobs[0]["run_id"] += 1
    elif change == "job_source":
        jobs[0]["head_sha"] = "a" * 40
    elif change == "attempt_two":
        item["run"]["run_attempt"] = 2
    elif change == "job_attempt_two":
        jobs[0]["run_attempt"] = 2
    elif change == "missing_job":
        jobs.pop()
        item["jobs"]["total_count"] -= 1
    elif change == "duplicate_job":
        jobs[-1]["name"] = jobs[0]["name"]
    elif change.endswith("_job"):
        jobs[0]["conclusion"] = {"failed_job": "failure", "skipped_job": "skipped",
                                 "cancelled_job": "cancelled"}[change]
    elif change == "failed_run":
        item["run"]["conclusion"] = "failure"
    elif change == "diagnostic_run":
        item["run"]["path"] = ".github/workflows/ci-diagnostics.yml"
    elif change == "stitched_runs":
        proof["required_ci"][0]["runs"].append(copy.deepcopy(item))
    else:
        proof["source_commit"]["tree"]["sha"] = "invalid-tree"
    source = original["source_commit"]["sha"]
    new_code = rejection(lambda: p.source_profile(proof, locks, BASE, source))
    assert rejection(lambda: v6.source_profile(old_proof(proof), locks, BASE, source)) == new_code


@pytest.mark.parametrize("status,conclusion", [("completed", "failure"), ("in_progress", None)])
def test_actual_reader_never_falls_back_to_older_green(product, v6, status, conclusion):
    _, files, original, _, _ = product
    source = original["source_commit"]["sha"]
    for module, ci_bytes in ((p, (FIXTURES / "generic-product-retained-ci.yml").read_bytes()),
                             (v6, (FIXTURES / "generic-producer-v6-ci.yml").read_bytes())):
        newest = copy.deepcopy(original["required_ci"][0]["runs"][0]["run"])
        newest.update(id=400, status=status, conclusion=conclusion)
        older = copy.deepcopy(original["required_ci"][0]["runs"][0]["run"])
        requested = []
        reader = object.__new__(module.Reader)

        def get(endpoint, newest=newest, older=older):
            if endpoint == "git/commits/" + source:
                return original["source_commit"]
            assert endpoint == "actions/workflows/ci.yml/runs?head_sha=" + source + "&per_page=20&page=1"
            return {"total_count": 2, "workflow_runs": [newest, older]}

        def collection(endpoint, name, requested=requested):
            requested.append(endpoint)
            assert name == "jobs" and endpoint == "actions/runs/400/attempts/1/jobs"
            rows = copy.deepcopy(original["required_ci"][0]["runs"][0]["jobs"])
            for job in rows["jobs"]:
                job["run_id"] = 400
            return rows

        def file(path, commit, ci_bytes=ci_bytes):
            assert commit == (CODE if path == p.WORKFLOW else source)
            raw = ci_bytes if path == p.CI else (ROOT / p.WORKFLOW).read_bytes() if path == p.WORKFLOW else files[path]
            return blob(path, raw)

        reader.get, reader.collection, reader.file = get, collection, file
        proof, locks = reader.source_proof(source, CODE)
        assert proof["required_ci"][0]["runs"][0]["run"]["id"] == 400
        assert requested == ["actions/runs/400/attempts/1/jobs"]
        assert rejection(lambda module=module, proof=proof, locks=locks: module.source_profile(
            proof, locks, BASE, source)) == "FIXED_SOURCE_RUN_IDENTITY"


@pytest.mark.parametrize("change", [None, "id", "name", "run", "source", "ref", "digest", "expired", "size", "extra"])
def test_original_artifact_identity_contract_is_retained(v6, change):
    current = {"id": 100, "head_sha": CODE, "head_branch": p.REF}
    uploaded = {"artifact_id": "200", "artifact_sha256": "d" * 64}
    measurement = dict.fromkeys(("manifest_sha256", "inventory_sha256", "inner_transport_sha256"), "e" * 64)
    request = {"source_commit": "a" * 40, "authorization_batch": BATCH}
    artifact = {"id": 200, "name": p.ARTIFACT, "expired": False, "size_in_bytes": 1,
                "digest": "sha256:" + uploaded["artifact_sha256"],
                "workflow_run": {"id": 100, "head_sha": CODE, "head_branch": p.REF}}
    artifacts = {"pages_complete": True, "total_count": 1, "artifacts": [artifact]}
    if change == "id":
        artifact["id"] += 1
    elif change == "name":
        artifact["name"] = "diagnostic-artifact"
    elif change in {"run", "source", "ref"}:
        key = {"run": "id", "source": "head_sha", "ref": "head_branch"}[change]
        artifact["workflow_run"][key] = 101 if change == "run" else "wrong-identity"
    elif change == "digest":
        artifact["digest"] = "sha256:" + "f" * 64
    elif change == "expired":
        artifact["expired"] = True
    elif change == "size":
        artifact["size_in_bytes"] = p.LIMITS["transport_bytes"] + 1
    elif change == "extra":
        artifacts["artifacts"].append(copy.deepcopy(artifact))
        artifacts["total_count"] = 2
    args = artifacts, uploaded, measurement, request, current
    if change is None:
        result = p.verify_artifact_readback(*args)
        assert result == v6.verify_artifact_readback(*args)
        assert result["source_commit"] == request["source_commit"]
        assert result["original_artifact_api_readback"] is True
        assert all(result[name] is False for name in p.FALSE)
    else:
        assert rejection(lambda: p.verify_artifact_readback(*args)) == rejection(
            lambda: v6.verify_artifact_readback(*args))


def test_disabled_candidate_stops_before_authority_and_control_io(monkeypatch):
    policy = p.load(ROOT / p.POLICY_PATH)

    def refused(*args):
        raise AssertionError("disabled candidate reached control IO")

    monkeypatch.setattr(p, "verify_control_files", refused)
    monkeypatch.setattr(p, "verify_preimport_code", refused)
    request = {"source_commit": "a" * 40, "authorization_batch": BATCH}
    assert rejection(lambda: p.verify_authority(policy, {}, request, {}, platform="win32")) == "GENERIC_EXECUTION_DISABLED"
