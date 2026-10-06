"""Verify trusted API observations and derive source pins as bytes-only data.

The fixed reader obtains these observations from literal GitHub endpoints. This
module performs no IO and never imports, evaluates, or runs candidate source.
Producer and required-CI workflow contents are owner-pinned execution code;
product versions, locks and build recipes remain per-source data in the signer.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import re

from scripts.fixed_signing_runtime import release_signing_preflight as gate

REPOSITORY = "justintanghx/CostFlow"
OWNER = "justintanghx"
PROOF_SCHEMA = "costflow.fixed_source_proof.v1"
SOURCE_PATHS = {
    ".python-version",
    "costflow/__init__.py",
    "requirements/cloud-locks.json",
    "CostFlow.spec",
    "scripts/cloud_dev.py",
}
FILE_FIELDS = {"path", "type", "encoding", "size", "sha", "content"}
RULE_FIELDS = {
    "workflow_path",
    "workflow_sha256",
    "branches",
    "branch_prefixes",
    "events",
    "actors",
}
GENERIC_PRODUCER_PATH = ".github/workflows/cloud-unsigned-generic.yml"
GENERIC_PRODUCER_BRANCH = "costflow-unsigned-generic-v4"
CI_SOURCE_ROUTE = "main-or-owner-product-pr-v1"
CI_JOBS = ["windows-a", "windows-b", "windows-c", "postgres-server", "postgres-publication", "postgres-coverage"]
MAX_PROOF_BYTES = 4 * 1024 * 1024
MAX_FILE_BYTES = 1024 * 1024
LEGACY = {
    "artifact_id": "11285802911",
    "build_run_id": "37156911118",
    "artifact_sha256": "05a78616430b876c7d94528705d18a95a352dce34d5e7d2142845aa9657775d0",
    "source_commit": "550d14fbfb4d90867b66c639fff75237c456020d",
    "source_tree": "836b8ae9d03b987b198cbaef4976bde835dd3bcf",
    "producer_commit": "09d0102fc618858f22056721b1a2ae3ac2055b41",
    "workflow_path": ".github/workflows/cloud-unsigned-product.yml",
    "workflow_sha256": "afbd27d27164aa5ad8db72907009301f6cc533f0c17b480eab8787fb944426a7",
}


def require(value: bool, code: str) -> None:
    if not value:
        raise gate.PreparationError(code, code)


def _hex(value: object, length: int = 64) -> bool:
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def _list(values: object, maximum: int = 32) -> bool:
    return (
        isinstance(values, list)
        and len(values) <= maximum
        and all(isinstance(v, str) for v in values)
        and len(set(values)) == len(values)
    )


def _branch(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 120
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", value) is not None
        and ".." not in value
        and "//" not in value
        and "@{" not in value
        and not value.endswith(("/", ".", ".lock"))
        and all(not part.startswith(".") for part in value.split("/"))
    )


def _rule(rule: dict, *, producer: bool = False, enabled: bool = True) -> None:
    require(isinstance(rule, dict), "FIXED_SOURCE_POLICY_FIELDS")
    optional = {"code_commit"} if producer else {"source_route"}
    required = RULE_FIELDS | ({"artifact_name"} if producer else {"required_job_names"})
    require(
        required <= set(rule) <= required | optional, "FIXED_SOURCE_POLICY_FIELDS"
    )
    require(
        isinstance(rule["workflow_path"], str)
        and re.fullmatch(r"\.github/workflows/[A-Za-z0-9_-]{1,100}\.ya?ml", rule["workflow_path"])
        is not None
        and (_hex(rule["workflow_sha256"]) or (not enabled and rule["workflow_sha256"] == "")),
        "FIXED_SOURCE_WORKFLOW_POLICY",
    )
    require(
        _list(rule["branches"])
        and _list(rule["branch_prefixes"])
        and bool(rule["branches"] or rule["branch_prefixes"])
        and all(_branch(branch) for branch in rule["branches"])
        and all(
            isinstance(prefix, str)
            and len(prefix) >= 6
            and "/" in prefix
            and _branch(prefix + "sample")
            for prefix in rule["branch_prefixes"]
        ),
        "FIXED_SOURCE_BRANCH_POLICY",
    )
    require(
        _list(rule["events"])
        and bool(rule["events"])
        and set(rule["events"]) <= {"push", "workflow_dispatch", "pull_request"}
        and _list(rule["actors"])
        and bool(rule["actors"])
        and all(
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}(?:\[bot\])?", value) is not None
            for value in rule["actors"]
        ),
        "FIXED_SOURCE_EVENT_ACTOR_POLICY",
    )
    if producer:
        require(
            rule["artifact_name"] == "costflow-unsigned-product", "FIXED_SOURCE_ARTIFACT_POLICY"
        )
        if "code_commit" in rule:
            require(
                (_hex(rule["code_commit"], 40) or (not enabled and rule["code_commit"] == ""))
                and rule["workflow_path"] == GENERIC_PRODUCER_PATH
                and rule["branches"] == [GENERIC_PRODUCER_BRANCH]
                and rule["branch_prefixes"] == []
                and rule["events"] == ["workflow_dispatch"]
                and rule["actors"] == [OWNER],
                "FIXED_SOURCE_PRODUCER_CODE_POLICY",
            )
    else:
        require(
            _list(rule["required_job_names"])
            and bool(rule["required_job_names"])
            and all(
                0 < len(value) <= 160 and not any(ord(c) < 32 for c in value)
                for value in rule["required_job_names"]
            ),
            "FIXED_SOURCE_REQUIRED_JOBS_POLICY",
        )
        if "source_route" in rule:
            require(
                rule["source_route"] == CI_SOURCE_ROUTE
                and rule["workflow_path"] == ".github/workflows/ci.yml"
                and rule["branches"] == ["main", "master"]
                and rule["branch_prefixes"] == ["cloud/generic-product/"]
                and rule["events"] == ["push", "pull_request"]
                and rule["actors"] == [OWNER]
                and rule["required_job_names"] == CI_JOBS,
                "FIXED_SOURCE_CI_ROUTE_POLICY",
            )


def validate_strategy(policy: dict) -> None:
    """Validate policy subfields; outer authorization validation stays fixed."""
    require(
        isinstance(policy, dict) and "producer_policy" in policy and "required_ci" in policy,
        "FIXED_SOURCE_POLICY_FIELDS",
    )
    enabled = policy.get("execution_enabled", True)
    require(type(enabled) is bool, "FIXED_SOURCE_POLICY_FIELDS")
    _rule(policy["producer_policy"], producer=True, enabled=enabled)
    require(
        isinstance(policy["required_ci"], list) and 0 < len(policy["required_ci"]) <= 16,
        "FIXED_SOURCE_CI_POLICY",
    )
    for rule in policy["required_ci"]:
        _rule(rule, enabled=enabled)
    require(
        len({rule["workflow_path"] for rule in policy["required_ci"]})
        == len(policy["required_ci"]),
        "FIXED_SOURCE_CI_POLICY",
    )


def matches_branch(branch: object, rule: dict) -> bool:
    return _branch(branch) and (
        branch in rule["branches"]
        or any(branch.startswith(prefix) for prefix in rule["branch_prefixes"])
    )


def _completed_run(
    run: dict, rule: dict, expected_sha: str, *, expected_id: str | None = None
) -> None:
    require(
        isinstance(run, dict)
        and type(run.get("id")) is int
        and 0 < run["id"] <= 2**63 - 1
        and (expected_id is None or str(run["id"]) == expected_id)
        and type(run.get("run_attempt")) is int
        and run["run_attempt"] == 1
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and run.get("head_sha") == expected_sha
        and _hex(expected_sha, 40)
        and run.get("path") == rule["workflow_path"]
        and run.get("event") in rule["events"]
        and matches_branch(run.get("head_branch"), rule),
        "FIXED_SOURCE_RUN_IDENTITY",
    )
    for key in ("repository", "head_repository"):
        repository = run.get(key)
        require(
            isinstance(repository, dict)
            and repository.get("full_name") == REPOSITORY
            and repository.get("fork") is False,
            "FIXED_SOURCE_RUN_FORK",
        )
    for key in ("actor", "triggering_actor"):
        actor = run.get(key)
        require(
            isinstance(actor, dict) and actor.get("login") in rule["actors"],
            "FIXED_SOURCE_RUN_ACTOR",
        )
    if run.get("head_commit") is not None:
        require(
            isinstance(run["head_commit"], dict) and run["head_commit"].get("id") == expected_sha,
            "FIXED_SOURCE_RUN_IDENTITY",
        )


def is_legacy_original(request: dict, run: dict, authority: dict) -> bool:
    """The exact original package is reusable only for owner-bounded acceptance."""
    if (
        not isinstance(request, dict)
        or not isinstance(run, dict)
        or not isinstance(authority, dict)
    ):
        return False
    scope = authority.get("execution_scope", {})
    return (
        _hex(authority.get("authorization_batch"))
        and isinstance(scope, dict)
        and scope.get("mode") == "acceptance-only"
        and scope.get("artifacts") == [LEGACY["artifact_id"]]
        and all(
            request.get(key) == LEGACY[key]
            for key in ("artifact_id", "build_run_id", "artifact_sha256", "source_commit")
        )
        and run.get("head_sha") == LEGACY["producer_commit"]
        and run.get("path") == LEGACY["workflow_path"]
    )


def verification_mode(request: dict, run: dict, authority: dict) -> str:
    return (
        "legacy-original-acceptance"
        if is_legacy_original(request, run, authority)
        else "required-ci"
    )


def _git_bytes(file: dict, path: str) -> bytes:
    require(
        isinstance(file, dict)
        and set(file) == FILE_FIELDS
        and file["path"] == path
        and file["type"] == "file"
        and file["encoding"] == "base64"
        and type(file["size"]) is int
        and 0 < file["size"] <= MAX_FILE_BYTES
        and _hex(file["sha"], 40)
        and isinstance(file["content"], str)
        and len(file["content"]) <= 2 * MAX_FILE_BYTES
        and re.fullmatch(r"[A-Za-z0-9+/=\r\n]+", file["content"]) is not None,
        "FIXED_SOURCE_GIT_FILE",
    )
    compact = file["content"].replace("\n", "").replace("\r", "")
    try:
        data = base64.b64decode(compact, validate=True)
    except (ValueError, binascii.Error):
        require(False, "FIXED_SOURCE_GIT_BASE64")
    require(
        len(data) == file["size"]
        and base64.b64encode(data).decode("ascii") == compact
        and hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()
        == file["sha"],
        "FIXED_SOURCE_GIT_BLOB",
    )
    return data


def _workflow(file: dict, rule: dict) -> None:
    data = _git_bytes(file, rule["workflow_path"])
    require(
        hashlib.sha256(data).hexdigest() == rule["workflow_sha256"], "FIXED_SOURCE_WORKFLOW_CHANGED"
    )


def _proof_shape(proof: dict) -> None:
    try:
        size = len(
            json.dumps(proof, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
                "utf-8"
            )
        )
    except (TypeError, ValueError, RecursionError):
        require(False, "FIXED_SOURCE_PROOF_JSON")
    require(
        size <= MAX_PROOF_BYTES
        and isinstance(proof, dict)
        and set(proof)
        == {"schema", "source_commit", "source_files", "producer_workflow", "required_ci"}
        and proof["schema"] == PROOF_SCHEMA,
        "FIXED_SOURCE_PROOF_FIELDS",
    )
    commit = proof["source_commit"]
    require(
        isinstance(commit, dict)
        and set(commit) == {"sha", "tree"}
        and _hex(commit["sha"], 40)
        and isinstance(commit["tree"], dict)
        and set(commit["tree"]) == {"sha"}
        and _hex(commit["tree"]["sha"], 40),
        "FIXED_SOURCE_COMMIT_PROOF",
    )
    require(
        isinstance(proof["source_files"], list)
        and len(proof["source_files"]) == len(SOURCE_PATHS)
        and all(
            isinstance(file, dict) and isinstance(file.get("path"), str)
            for file in proof["source_files"]
        )
        and {file.get("path") for file in proof["source_files"]} == SOURCE_PATHS,
        "FIXED_SOURCE_FILE_SET",
    )
    require(
        isinstance(proof["required_ci"], list) and len(proof["required_ci"]) <= 16,
        "FIXED_SOURCE_CI_PROOF",
    )


def _ci_source_route(run: dict, pull_request: object, rule: dict, source_sha: str) -> None:
    """Authenticate the current owner PR; run summaries alone can be stale."""
    if run["event"] == "push":
        require(
            run["head_branch"] in rule["branches"]
            and pull_request is None
            and run.get("pull_requests") == [],
            "FIXED_SOURCE_CI_PUSH_ROUTE",
        )
        return
    summaries = run.get("pull_requests")
    require(
        run["event"] == "pull_request"
        and run["head_branch"].startswith("cloud/generic-product/")
        and isinstance(summaries, list)
        and len(summaries) == 1
        and isinstance(summaries[0], dict)
        and type(summaries[0].get("number")) is int
        and 0 < summaries[0]["number"] <= 2**63 - 1
        and isinstance(pull_request, dict)
        and type(pull_request.get("number")) is int
        and pull_request["number"] == summaries[0]["number"]
        and pull_request.get("state") == "open"
        and pull_request.get("merged") is False
        and isinstance(pull_request.get("user"), dict)
        and pull_request["user"].get("login") == OWNER,
        "FIXED_SOURCE_CI_PR_ROUTE",
    )
    for side in ("head", "base"):
        current = pull_request.get(side)
        summary = summaries[0].get(side)
        require(
            isinstance(current, dict)
            and isinstance(summary, dict)
            and isinstance(current.get("repo"), dict)
            and current["repo"].get("full_name") == REPOSITORY
            and current["repo"].get("fork") is False
            and current.get("ref") == summary.get("ref")
            and _hex(current.get("sha"), 40),
            "FIXED_SOURCE_CI_PR_REPOSITORY",
        )
    require(
        pull_request["head"]["ref"] == run["head_branch"]
        and pull_request["head"]["sha"] == summaries[0]["head"].get("sha") == source_sha
        and pull_request["base"]["ref"] in rule["branches"],
        "FIXED_SOURCE_CI_PR_CURRENT_HEAD",
    )


def _required_ci(proof: dict, policy: dict, source_sha: str) -> None:
    rows = proof["required_ci"]
    require(
        len(rows) == len(policy["required_ci"])
        and all(
            isinstance(row, dict)
            and set(row) == {"workflow_path", "runs"}
            and isinstance(row["workflow_path"], str)
            for row in rows
        )
        and {row["workflow_path"] for row in rows}
        == {rule["workflow_path"] for rule in policy["required_ci"]},
        "FIXED_SOURCE_CI_PROOF",
    )
    for rule in policy["required_ci"]:
        row = next(row for row in rows if row["workflow_path"] == rule["workflow_path"])
        routed = rule.get("source_route") == CI_SOURCE_ROUTE
        fields = {"run", "workflow", "jobs"} | ({"pull_request"} if routed else set())
        require(
            isinstance(row["runs"], list)
            and 0 < len(row["runs"]) <= (1 if routed else 100)
            and all(
                isinstance(item, dict) and set(item) == fields
                for item in row["runs"]
            ),
            "FIXED_SOURCE_CI_PROOF",
        )
        run_ids = []
        for item in row["runs"]:
            run = item["run"]
            _completed_run(run, rule, source_sha)
            if routed:
                _ci_source_route(run, item["pull_request"], rule, source_sha)
            run_ids.append(run["id"])
            _workflow(item["workflow"], rule)
            jobs = item["jobs"]
            require(
                isinstance(jobs, dict)
                and set(jobs) == {"attempt", "total_count", "jobs"}
                and type(jobs["attempt"]) is int
                and jobs["attempt"] == 1
                and type(jobs["total_count"]) is int
                and 0 < jobs["total_count"] <= 1000
                and isinstance(jobs["jobs"], list)
                and jobs["total_count"] == len(jobs["jobs"])
                and all(isinstance(job, dict) for job in jobs["jobs"]),
                "FIXED_SOURCE_CI_JOBS",
            )
            job_ids = [job.get("id") for job in jobs["jobs"]]
            require(
                all(type(job_id) is int and 0 < job_id <= 2**63 - 1 for job_id in job_ids)
                and len(set(job_ids)) == len(job_ids),
                "FIXED_SOURCE_CI_JOBS",
            )
            for name in rule["required_job_names"]:
                selected = [job for job in jobs["jobs"] if job.get("name") == name]
                require(len(selected) == 1, "FIXED_SOURCE_REQUIRED_JOB")
                job = selected[0]
                require(
                    job.get("status") == "completed"
                    and job.get("conclusion") == "success"
                    and type(job.get("run_id")) is int
                    and job["run_id"] == run["id"]
                    and type(job.get("run_attempt", 1)) is int
                    and job.get("run_attempt", 1) == 1
                    and job.get("head_sha") == source_sha,
                    "FIXED_SOURCE_REQUIRED_JOB",
                )
        require(len(set(run_ids)) == len(run_ids), "FIXED_SOURCE_CI_PROOF")


def derive_profile(
    base_native_profile: dict, request: dict, policy: dict, run: dict, proof: dict, authority: dict
) -> dict:
    """Return request-derived source/recipe pins; every native trust field stays fixed."""
    gate.check_policy(base_native_profile)
    validate_strategy(policy)
    _proof_shape(proof)
    require(
        isinstance(request, dict)
        and set(request)
        == {
            "source_commit",
            "build_run_id",
            "artifact_id",
            "artifact_sha256",
            "manifest_sha256",
            "inventory_sha256",
        }
        and all(
            isinstance(request[key], str)
            and re.fullmatch(r"[1-9][0-9]{0,18}", request[key]) is not None
            and int(request[key]) <= 2**63 - 1
            for key in ("build_run_id", "artifact_id")
        )
        and all(
            _hex(request[key]) for key in ("artifact_sha256", "manifest_sha256", "inventory_sha256")
        )
        and _hex(request.get("source_commit"), 40)
        and proof["source_commit"]["sha"] == request["source_commit"],
        "FIXED_SOURCE_COMMIT_PROOF",
    )
    legacy = is_legacy_original(request, run, authority)
    if legacy:
        legacy_rule = {
            **policy["producer_policy"],
            "workflow_path": LEGACY["workflow_path"],
            "workflow_sha256": LEGACY["workflow_sha256"],
            "branches": [run.get("head_branch")],
            "branch_prefixes": [],
            "events": ["push"],
            "actors": [OWNER],
        }
        _completed_run(
            run, legacy_rule, LEGACY["producer_commit"], expected_id=LEGACY["build_run_id"]
        )
        _workflow(proof["producer_workflow"], legacy_rule)
        require(
            proof["required_ci"] == []
            and proof["source_commit"]["tree"]["sha"] == LEGACY["source_tree"],
            "FIXED_SOURCE_LEGACY_SCOPE",
        )
    else:
        _completed_run(
            run,
            policy["producer_policy"],
            policy["producer_policy"].get("code_commit", request["source_commit"]),
            expected_id=request.get("build_run_id"),
        )
        _workflow(proof["producer_workflow"], policy["producer_policy"])
        _required_ci(proof, policy, request["source_commit"])
    data = {file["path"]: _git_bytes(file, file["path"]) for file in proof["source_files"]}
    try:
        python = data[".python-version"].decode("utf-8").strip()
        initializer = data["costflow/__init__.py"].decode("utf-8")
    except UnicodeDecodeError:
        require(False, "FIXED_SOURCE_TEXT")
    versions = re.findall(r'^\s*__version__\s*=\s*"([^"]+)"\s*$', initializer, re.MULTILINE)
    require(
        python == base_native_profile["source"]["python"] == "3.13.7"
        and len(versions) == 1
        and re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.[1-9][0-9]*)?", versions[0]) is not None,
        "FIXED_SOURCE_VERSION_PYTHON",
    )
    result = copy.deepcopy(base_native_profile)
    result["source"] = {
        "commit": request["source_commit"],
        "tree": proof["source_commit"]["tree"]["sha"],
        "release_version": versions[0],
        "python": python,
        "lock_manifest_sha256": hashlib.sha256(data["requirements/cloud-locks.json"]).hexdigest(),
    }
    result["recipe_sha256"] = {
        path: hashlib.sha256(data[path]).hexdigest()
        for path in ("CostFlow.spec", "scripts/cloud_dev.py")
    }
    if legacy:
        require(
            result["source"] == base_native_profile["source"]
            and result["recipe_sha256"] == base_native_profile["recipe_sha256"],
            "FIXED_SOURCE_LEGACY_BYTES",
        )
    gate.check_policy(result)
    return result
