"""Offline API-proof contracts, with real archived Git bytes as data samples.

Run/CI observations here are synthetic. They demonstrate the verifier's data
path, never assert that these historical snapshots passed actual CI or signing.
"""

import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest

from scripts.fixed_signing_runtime import source_contract as source

ROOT = Path(__file__).resolve().parents[1]
BASE = json.loads((ROOT / "scripts/fixed_signing_runtime/cloud_signing_policy.json").read_text())
SAMPLES = json.loads((ROOT / "tests/fixtures/fixed-signing-source-samples.json").read_text())
PRODUCER_PATH = ".github/workflows/cloud-unsigned-product.yml"
CI_PATH = ".github/workflows/ci.yml"
SHA_A = "a" * 40
SHA_B = "b" * 40


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob(path, data):
    return {
        "path": path,
        "type": "file",
        "encoding": "base64",
        "size": len(data),
        "sha": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(),
        "content": base64.b64encode(data).decode() + "\n",
    }


def git_bytes(commit, path):
    # Recorded Git objects make this test independent of checkout depth.
    if path in {PRODUCER_PATH, CI_PATH}:
        file = SAMPLES["producer_workflow" if path == PRODUCER_PATH else "ci_workflow"]
    else:
        sample = next(sample for sample in SAMPLES["samples"] if sample["commit"] == commit)
        file = next(file for file in sample["source_files"] if file["path"] == path)
    return source._git_bytes(file, path)


def run(commit, *, identity=100, workflow=PRODUCER_PATH):
    return {
        "id": identity,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "head_sha": commit,
        "head_commit": {"id": commit},
        "head_branch": "cloud/source-candidate",
        "event": "push",
        "path": workflow,
        "repository": {"full_name": source.REPOSITORY, "fork": False},
        "head_repository": {"full_name": source.REPOSITORY, "fork": False},
        "actor": {"login": "justintanghx"},
        "triggering_actor": {"login": "justintanghx"},
    }


@pytest.fixture
def sample():
    producer = git_bytes(source.LEGACY["source_commit"], PRODUCER_PATH)
    ci = git_bytes(source.LEGACY["source_commit"], CI_PATH)
    common = {
        "branches": [],
        "branch_prefixes": ["cloud/source-"],
        "events": ["push"],
        "actors": ["justintanghx"],
    }
    policy = {
        "producer_policy": {
            **common,
            "workflow_path": PRODUCER_PATH,
            "workflow_sha256": sha(producer),
            "artifact_name": "costflow-unsigned-product",
        },
        "required_ci": [
            {
                **common,
                "workflow_path": CI_PATH,
                "workflow_sha256": sha(ci),
                "required_job_names": ["windows-checks"],
            }
        ],
    }
    request = {
        "source_commit": SHA_A,
        "build_run_id": "100",
        "artifact_id": "200",
        "artifact_sha256": "1" * 64,
        "manifest_sha256": "2" * 64,
        "inventory_sha256": "3" * 64,
    }
    data = {
        ".python-version": b"3.13.7\r\n",
        "costflow/__init__.py": b'__version__ = "2.4.8-rc.1"\r\n',
        "requirements/cloud-locks.json": b'{"python":"3.13.7","sha256":{"requirements.txt":"first"}}\r\n',
        "CostFlow.spec": b"raise RuntimeError('untrusted first recipe must not execute')\r\n",
        "scripts/cloud_dev.py": b"raise RuntimeError('untrusted source must not execute')\r\n",
    }
    ci_run = run(SHA_A, identity=300, workflow=CI_PATH)
    job = {
        "id": 301,
        "name": "windows-checks",
        "run_id": 300,
        "run_attempt": 1,
        "head_sha": SHA_A,
        "status": "completed",
        "conclusion": "success",
    }
    proof = {
        "schema": source.PROOF_SCHEMA,
        "source_commit": {"sha": SHA_A, "tree": {"sha": SHA_B}},
        "source_files": [blob(path, value) for path, value in data.items()],
        "producer_workflow": blob(PRODUCER_PATH, producer),
        "required_ci": [
            {
                "workflow_path": CI_PATH,
                "runs": [
                    {
                        "run": ci_run,
                        "workflow": blob(CI_PATH, ci),
                        "jobs": {"attempt": 1, "total_count": 1, "jobs": [job]},
                    }
                ],
            }
        ],
    }
    return (
        request,
        policy,
        run(SHA_A),
        proof,
        {"authorization_batch": "e" * 64, "execution_scope": {"mode": "standing", "artifacts": []}},
    )


def derive(sample):
    request, policy, producer, proof, authority = sample
    return source.derive_profile(BASE, request, policy, producer, proof, authority)


def test_job_optional_attempt_missing_uses_fixed_reader_attempt_proof(sample):
    sample[3]["required_ci"][0]["runs"][0]["jobs"]["jobs"][0].pop("run_attempt")
    assert derive(sample)["source"]["commit"] == SHA_A


@pytest.mark.parametrize("attempt", [False, True, 2])
def test_job_attempt_endpoint_proof_requires_typed_integer_one(sample, attempt):
    sample[3]["required_ci"][0]["runs"][0]["jobs"]["attempt"] = attempt
    with pytest.raises(source.gate.PreparationError):
        derive(sample)


@pytest.mark.parametrize("attempt", [True, 2])
def test_optional_job_attempt_if_present_requires_typed_integer_one(sample, attempt):
    sample[3]["required_ci"][0]["runs"][0]["jobs"]["jobs"][0]["run_attempt"] = attempt
    with pytest.raises(source.gate.PreparationError):
        derive(sample)


def test_two_future_source_snapshots_derive_data_without_running_recipes(sample):
    before = copy.deepcopy(sample)
    first = derive(sample)
    second_sample = copy.deepcopy(sample)
    request, _, producer, proof, _ = second_sample
    request["source_commit"] = "c" * 40
    producer["head_sha"] = producer["head_commit"]["id"] = request["source_commit"]
    proof["source_commit"] = {"sha": request["source_commit"], "tree": {"sha": "d" * 40}}
    for item in proof["required_ci"][0]["runs"]:
        item["run"]["head_sha"] = item["run"]["head_commit"]["id"] = request["source_commit"]
        item["jobs"]["jobs"][0]["head_sha"] = request["source_commit"]
    updates = {
        "costflow/__init__.py": b'__version__ = "2.4.9"\n',
        "requirements/cloud-locks.json": b'{"python":"3.13.7","sha256":{"requirements.txt":"second"}}',
        "CostFlow.spec": b"raise RuntimeError('second recipe must not execute')",
        "scripts/cloud_dev.py": b"raise RuntimeError('second source must not execute')",
    }
    proof["source_files"] = [
        blob(file["path"], updates[file["path"]]) if file["path"] in updates else file
        for file in proof["source_files"]
    ]
    second = derive(second_sample)
    assert first["source"]["release_version"] == "2.4.8-rc.1"
    assert second["source"]["release_version"] == "2.4.9"
    assert first["source"] != second["source"]
    assert first["recipe_sha256"] != second["recipe_sha256"]
    for result in (first, second):
        assert {k: v for k, v in result.items() if k not in {"source", "recipe_sha256"}} == {
            k: v for k, v in BASE.items() if k not in {"source", "recipe_sha256"}
        }
    assert sample == before


@pytest.mark.parametrize(
    "commit,version",
    [
        ("e7a82530ea6c2cbd1a886192da50636cb5bc23d9", "2.4.6"),
        (source.LEGACY["source_commit"], "2.4.7-rc.1"),
    ],
)
def test_real_archived_git_source_bytes_use_same_data_path(sample, commit, version):
    request, _, producer, proof, _ = sample
    request["source_commit"] = commit
    producer["head_sha"] = producer["head_commit"]["id"] = commit
    tree = next(sample["tree"] for sample in SAMPLES["samples"] if sample["commit"] == commit)
    proof["source_commit"] = {"sha": commit, "tree": {"sha": tree}}
    proof["source_files"] = [
        blob(path, git_bytes(commit, path)) for path in sorted(source.SOURCE_PATHS)
    ]
    item = proof["required_ci"][0]["runs"][0]
    item["run"]["head_sha"] = item["run"]["head_commit"]["id"] = commit
    item["jobs"]["jobs"][0]["head_sha"] = commit
    result = derive(sample)
    assert result["source"]["release_version"] == version
    assert result["source"]["tree"] == tree
    assert result["recipe_sha256"]["scripts/cloud_dev.py"] == sha(
        git_bytes(commit, "scripts/cloud_dev.py")
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "ci_other_commit",
        "producer_other_commit",
        "producer_code",
        "ci_code",
        "ci_skipped",
        "ci_missing_job",
        "ci_duplicate_job",
        "ci_cancelled",
        "ci_rerun",
        "ci_fork",
        "producer_fork",
        "ci_other_actor",
        "producer_other_actor",
        "ci_wrong_branch",
        "producer_wrong_branch",
        "ci_wrong_event",
        "producer_wrong_event",
        "ci_partial_jobs",
        "ci_wrong_job_run",
        "ci_wrong_job_sha",
        "ci_wrong_job_attempt",
        "ci_missing_workflow",
        "blob_sha",
        "blob_size",
        "blob_bad64",
        "file_missing",
        "file_extra_signing_code",
        "commit_tree_shape",
        "proof_extra",
        "python_changed",
        "version_duplicate",
    ],
)
def test_untrusted_provenance_or_source_cannot_open_route(sample, mutation):
    _, _, producer, proof, _ = sample
    ci = proof["required_ci"][0]["runs"][0]
    job = ci["jobs"]["jobs"][0]
    if mutation == "ci_other_commit":
        ci["run"]["head_sha"] = "f" * 40
    elif mutation == "producer_other_commit":
        producer["head_sha"] = "f" * 40
    elif mutation == "producer_code":
        proof["producer_workflow"] = blob(PRODUCER_PATH, b"changed execution code")
    elif mutation == "ci_code":
        ci["workflow"] = blob(CI_PATH, b"changed execution code")
    elif mutation == "ci_skipped":
        job["conclusion"] = "skipped"
    elif mutation == "ci_missing_job":
        job["name"] = "irrelevant"
    elif mutation == "ci_duplicate_job":
        ci["jobs"]["jobs"].append({**job, "id": 302})
        ci["jobs"]["total_count"] = 2
    elif mutation == "ci_cancelled":
        ci["run"]["conclusion"] = "cancelled"
    elif mutation == "ci_rerun":
        ci["run"]["run_attempt"] = 2
    elif mutation == "ci_fork":
        ci["run"]["head_repository"]["fork"] = True
    elif mutation == "producer_fork":
        producer["head_repository"]["fork"] = True
    elif mutation == "ci_other_actor":
        ci["run"]["triggering_actor"]["login"] = "someone-else"
    elif mutation == "producer_other_actor":
        producer["actor"]["login"] = "someone-else"
    elif mutation == "ci_wrong_branch":
        ci["run"]["head_branch"] = "feature/arbitrary"
    elif mutation == "producer_wrong_branch":
        producer["head_branch"] = "feature/arbitrary"
    elif mutation == "ci_wrong_event":
        ci["run"]["event"] = "pull_request_target"
    elif mutation == "producer_wrong_event":
        producer["event"] = "pull_request_target"
    elif mutation == "ci_partial_jobs":
        ci["jobs"]["total_count"] = 2
    elif mutation == "ci_wrong_job_run":
        job["run_id"] = 999
    elif mutation == "ci_wrong_job_sha":
        job["head_sha"] = "f" * 40
    elif mutation == "ci_wrong_job_attempt":
        job["run_attempt"] = 2
    elif mutation == "ci_missing_workflow":
        proof["required_ci"] = []
    elif mutation == "blob_sha":
        proof["source_files"][0]["sha"] = "f" * 40
    elif mutation == "blob_size":
        proof["source_files"][0]["size"] += 1
    elif mutation == "blob_bad64":
        proof["source_files"][0]["content"] = "@@@"
    elif mutation == "file_missing":
        proof["source_files"].pop()
    elif mutation == "file_extra_signing_code":
        proof["source_files"].append(blob("scripts/Invoke-PreparedSigning.ps1", b"changed signer"))
    elif mutation == "commit_tree_shape":
        proof["source_commit"]["tree"]["url"] = "https://untrusted.invalid"
    elif mutation == "proof_extra":
        proof["signing_code"] = "f" * 40
    elif mutation == "python_changed":
        proof["source_files"][0] = blob(".python-version", b"3.14.0")
    elif mutation == "version_duplicate":
        proof["source_files"][1] = blob(
            "costflow/__init__.py", b'__version__ = "2.4.8"\n__version__ = "2.4.9"'
        )
    with pytest.raises(source.gate.PreparationError):
        derive(sample)


def legacy_sample(sample):
    request, _, producer, proof, authority = sample
    request.update(
        {
            key: source.LEGACY[key]
            for key in ("artifact_id", "build_run_id", "artifact_sha256", "source_commit")
        }
    )
    producer.update(
        id=int(source.LEGACY["build_run_id"]), head_sha=source.LEGACY["producer_commit"]
    )
    producer["head_commit"]["id"] = source.LEGACY["producer_commit"]
    proof["source_commit"] = {
        "sha": source.LEGACY["source_commit"],
        "tree": {"sha": source.LEGACY["source_tree"]},
    }
    proof["source_files"] = [
        blob(path, git_bytes(source.LEGACY["source_commit"], path))
        for path in sorted(source.SOURCE_PATHS)
    ]
    proof["required_ci"] = []
    proof["producer_workflow"] = blob(
        PRODUCER_PATH, (ROOT / "tests/fixtures/fixed-signing-original-producer.yml").read_bytes()
    )
    authority["execution_scope"] = {
        "mode": "acceptance-only",
        "artifacts": [source.LEGACY["artifact_id"]],
    }
    return sample


def test_original_package_new_owner_acceptance_uses_exact_bytes_without_claiming_ci(sample):
    sample = legacy_sample(sample)
    assert source.verification_mode(sample[0], sample[2], sample[4]) == "legacy-original-acceptance"
    assert derive(sample) == BASE


@pytest.mark.parametrize(
    "mutation",
    [
        "standing",
        "two_artifacts",
        "other_artifact",
        "other_build",
        "other_sha",
        "other_source",
        "other_producer",
        "other_tree",
        "other_recipe",
        "false_ci_claim",
        "legacy_code_changed",
        "missing_owner_batch",
    ],
)
def test_legacy_exception_is_not_standing_or_arbitrary_input(sample, mutation):
    request, _, producer, proof, authority = legacy_sample(sample)
    if mutation == "standing":
        authority["execution_scope"]["mode"] = "standing"
    elif mutation == "two_artifacts":
        authority["execution_scope"]["artifacts"].append("201")
    elif mutation == "other_artifact":
        request["artifact_id"] = "201"
    elif mutation == "other_build":
        request["build_run_id"] = "101"
    elif mutation == "other_sha":
        request["artifact_sha256"] = "f" * 64
    elif mutation == "other_source":
        request["source_commit"] = "f" * 40
    elif mutation == "other_producer":
        producer["head_sha"] = "f" * 40
    elif mutation == "other_tree":
        proof["source_commit"]["tree"]["sha"] = "f" * 40
    elif mutation == "other_recipe":
        proof["source_files"] = [
            blob(file["path"], b"changed") if file["path"] == "CostFlow.spec" else file
            for file in proof["source_files"]
        ]
    elif mutation == "false_ci_claim":
        proof["required_ci"] = [{"workflow_path": CI_PATH, "runs": []}]
    elif mutation == "legacy_code_changed":
        proof["producer_workflow"] = blob(PRODUCER_PATH, b"changed legacy workflow")
    elif mutation == "missing_owner_batch":
        authority.pop("authorization_batch")
    with pytest.raises(source.gate.PreparationError):
        derive(sample)


@pytest.mark.parametrize(
    "mutation",
    [
        "empty_ci",
        "duplicate_ci",
        "broad_prefix",
        "empty_branches",
        "wildcard_branch",
        "empty_jobs",
        "extra_producer_field",
        "untrusted_event",
        "invalid_hash",
    ],
)
def test_owner_strategy_requires_bounded_code_and_ci_policy(sample, mutation):
    policy = sample[1]
    if mutation == "empty_ci":
        policy["required_ci"] = []
    elif mutation == "duplicate_ci":
        policy["required_ci"].append(copy.deepcopy(policy["required_ci"][0]))
    elif mutation == "broad_prefix":
        policy["producer_policy"]["branch_prefixes"] = ["/"]
    elif mutation == "empty_branches":
        policy["producer_policy"]["branch_prefixes"] = []
    elif mutation == "wildcard_branch":
        policy["producer_policy"]["branches"] = ["cloud/*"]
    elif mutation == "empty_jobs":
        policy["required_ci"][0]["required_job_names"] = []
    elif mutation == "extra_producer_field":
        policy["producer_policy"]["source_commit"] = "f" * 40
    elif mutation == "untrusted_event":
        policy["producer_policy"]["events"] = ["pull_request_target"]
    elif mutation == "invalid_hash":
        policy["producer_policy"]["workflow_sha256"] = "a" * 40
    with pytest.raises(source.gate.PreparationError):
        source.validate_strategy(policy)


def test_disabled_policy_may_leave_workflow_hashes_blank_and_enabled_may_not(sample):
    policy = sample[1]
    policy["execution_enabled"] = False
    policy["producer_policy"]["workflow_sha256"] = ""
    policy["required_ci"][0]["workflow_sha256"] = ""
    source.validate_strategy(policy)
    policy["execution_enabled"] = True
    with pytest.raises(source.gate.PreparationError):
        source.validate_strategy(policy)


def test_nullable_api_head_commit_keeps_exact_head_sha_binding(sample):
    sample[2]["head_commit"] = None
    sample[3]["required_ci"][0]["runs"][0]["run"]["head_commit"] = None
    assert derive(sample)["source"]["commit"] == sample[0]["source_commit"]
    sample[2]["head_sha"] = "f" * 40
    with pytest.raises(source.gate.PreparationError):
        derive(sample)
