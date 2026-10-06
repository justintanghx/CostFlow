"""Fixed unsigned build controls; product SHA is data, never signing code.

Execution needs a separately installed immutable entry and exact $0 batch
authority. No keys, trust-store operations, dispatch, release or deployment.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from itertools import zip_longest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = "justintanghx/CostFlow"
OWNER = "justintanghx"
REF = "costflow-unsigned-generic-v5"
WORKFLOW = ".github/workflows/cloud-unsigned-generic.yml"
CI = ".github/workflows/ci.yml"
ARTIFACT = "costflow-unsigned-product"
HANDOFF_ARTIFACT = "costflow-unsigned-signing-inputs"
SIGNING_FIELDS = {"source_commit", "build_run_id", "artifact_id", "artifact_sha256",
                  "manifest_sha256", "inventory_sha256"}
POLICY_PATH = "scripts/generic_producer/policy.json"
SOURCE_PATHS = {".python-version", "costflow/__init__.py", "requirements/cloud-locks.json",
                "CostFlow.spec", "scripts/cloud_dev.py"}
LOCK_PATHS = {"requirements.txt", "requirements-dev.txt", "business_api/requirements.txt",
              "requirements/cloud-dev.in", "requirements/cloud-build.in",
              "requirements/cloud-dev.lock", "requirements/cloud-build.lock"}
LIMITS = {"max_jobs": 1, "max_attempts": 1, "job_minutes": 40, "max_weighted_minutes": 80,
          "history_runs": 1000, "api_seconds": 90, "api_json_bytes": 262144,
          "payload_bytes": 1073741824, "package_total_bytes": 805306368,
          "source_archive_bytes": 134217728, "transport_bytes": 209715200,
          "inner_transport_bytes": 209714176, "upload_bytes": 211812352,
          "handoff_bytes": 2097152,
          "failure_receipt_bytes": 131072, "retention_days": 1,
          "pack_calls": 1, "patch_calls": 0, "pack_timeout_seconds": 600,
          "max_incremental_usd": 0}
CI_RULE = {"workflow_path": CI,
           "workflow_sha256": "c32cbfbd5249841e9cf5745206c64e8e8ce2f978f08dd7c7f1e76937de678791",
           "branches": ["main", "master"], "branch_prefixes": ["cloud/generic-product/"],
           "events": ["push", "pull_request"], "actors": [OWNER],
           "required_job_names": ["windows-a", "windows-b", "windows-c", "postgres-server", "postgres-publication", "postgres-coverage"],
           "source_route": "main-or-owner-product-pr-v1"}
AUTHORIZATIONS = {"entry_installation", "unsigned_build_scope", "resource_budget",
                  "retained_history_integrity"}
BUILD_TOOLS = {"pip": "25.2", "setuptools": "80.9.0", "wheel": "0.45.1",
               "pyinstaller": "6.21.0", "pyinstaller-hooks-contrib": "2026.8",
               "altgraph": "0.17.5", "pefile": "2024.8.26", "pywin32-ctypes": "0.2.3"}
CONTROL_FILES = {"scripts/generic_producer/__init__.py", "scripts/generic_producer/producer.py",
                 "scripts/cloud_dev.py", "scripts/cloud_unsigned_product.py",
                 "scripts/cloud_velopack_fixture.py", "scripts/cloud_velopack_tool_lock.json",
                 "scripts/cloud_release_assets.py", "scripts/release_226_feed.py",
                 "scripts/release_signing_preflight.py", "scripts/cloud_signing_policy.json",
                 "scripts/fixed_signing_runtime/source_contract.py",
                 "scripts/fixed_signing_runtime/release_signing_preflight.py",
                 "costflow/__init__.py", "costflow/services/__init__.py",
                 "costflow/services/package_content.py"}
FALSE = {"release_qualified": False, "signing_qualified": False,
         "real_private_values_used": False, "trust_store_changed": False,
         "installer_executed": False, "interactive_application_executed": False,
         "deployment_allowed": False, "signing_allowed": False}


class ProducerError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(condition, code):
    if not condition:
        raise ProducerError("GENERIC_" + code)


def hex_value(value, length=64):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load(path, maximum=4 * 1024 * 1024):
    require(path.is_file() and not path.is_symlink() and not path.is_junction()
            and 0 < path.stat().st_size <= maximum, "PUBLIC_FILE")
    def pairs(rows):
        result = {}
        for key, value in rows:
            require(key not in result, "DUPLICATE_JSON")
            result[key] = value
        return result
    return json.loads(path.read_bytes(), object_pairs_hook=pairs,
                      parse_constant=lambda _: require(False, "NONFINITE_JSON"))


def write_new(path, value):
    raw = encoded(value)
    require(len(raw) <= 4 * 1024 * 1024, "PUBLIC_JSON_CAP")
    with path.open("xb") as output:
        output.write(raw)


def check_request(value):
    require(isinstance(value, dict) and set(value) == {"source_commit", "authorization_batch"}
            and hex_value(value["source_commit"], 40)
            and hex_value(value["authorization_batch"]), "REQUEST_FIELDS")


def check_policy(value):
    require(isinstance(value, dict) and set(value) == {"schema", "enabled", "repository", "owner",
            "workflow_path", "ref", "limits", "code_files", "required_ci", "authorizations"}
            and value["schema"] == "costflow.generic_unsigned_producer_policy.v1"
            and type(value["enabled"]) is bool and value["repository"] == REPOSITORY
            and value["owner"] == OWNER and value["workflow_path"] == WORKFLOW and value["ref"] == REF
            and encoded(value["limits"]) == encoded(LIMITS)
            and value["required_ci"] == CI_RULE
            and set(value["authorizations"]) == AUTHORIZATIONS
            and all(flag is value["enabled"] for flag in value["authorizations"].values()), "POLICY_SCOPE")
    files = value["code_files"]
    require(isinstance(files, dict) and set(files) == CONTROL_FILES
            and all(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_./-]+", name)
                    and ".." not in name and not name.startswith("/")
                    and hex_value(digest) for name, digest in files.items()), "CODE_FILES")


def verify_control_files(policy):
    for name, digest in policy["code_files"].items():
        path = ROOT / name
        require(path.is_file() and not path.is_symlink() and not path.is_junction()
                and not any(p.is_symlink() or p.is_junction() for p in path.parents)
                and sha(path.read_bytes()) == digest, "TRUSTED_CONTROL_BYTES")


def verify_preimport_code(implementation):
    """Reject namespace/cache injection before importing any control module."""
    require(not any((ROOT / name).exists() for name in
            ("scripts/__init__.py", "scripts/fixed_signing_runtime/__init__.py")), "UNPINNED_INITIALIZER")
    directories = {ROOT} | {(ROOT / name).parent for name in CONTROL_FILES}
    require(all(not (directory / "__pycache__").exists() and not any(directory.glob("*.pyc"))
                for directory in directories), "CONTROL_BYTECODE_CACHE")
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
                   "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_PAGER": "cat"}
    deadline = time.monotonic() + 30
    def read(*args):
        remaining = deadline - time.monotonic()
        require(remaining > 0, "CODE_GIT_DEADLINE")
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(["git", "--no-pager", "-c", "credential.helper=", "-c", "core.askPass=",
                    "-c", "core.fsmonitor=false", "-C", str(ROOT), *args], env=environment,
                    stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, timeout=remaining)
            output.seek(0)
            raw = output.read(1024 * 1024 + 1)
        require(result.returncode == 0 and len(raw) <= 1024 * 1024, "CODE_GIT_READ")
        return raw.decode("utf-8").strip()
    require(read("rev-parse", "HEAD") == implementation["commit"]
            and read("rev-parse", "HEAD^{tree}") == implementation["tree"]
            and not read("status", "--porcelain", "--untracked-files=all", "--ignored=matching"), "PREIMPORT_CODE_IDENTITY")


def controls():
    # Called only after the standard-library authority/byte checks. -I keeps
    # candidate cwd/PYTHONPATH off this entry's import path.
    sys.path.insert(0, str(ROOT))
    from scripts import cloud_dev, cloud_unsigned_product
    from scripts.fixed_signing_runtime import source_contract
    return cloud_dev, cloud_unsigned_product, source_contract


def policy_template():
    """Measure disabled public code pins after integration; grant no authority."""
    return {"schema": "costflow.generic_unsigned_producer_policy.v1", "enabled": False,
            "repository": REPOSITORY, "owner": OWNER, "workflow_path": WORKFLOW, "ref": REF,
            "limits": LIMITS, "required_ci": CI_RULE,
            "code_files": {name: sha((ROOT / name).read_bytes()) for name in sorted(CONTROL_FILES)},
            "authorizations": {name: False for name in sorted(AUTHORIZATIONS)}}


def verify_authority(policy, authority, request, context, *, platform=None):
    check_policy(policy)
    check_request(request)
    require(policy["enabled"] is True, "EXECUTION_DISABLED")
    require(isinstance(authority, dict) and set(authority) == {"schema", "enabled", "implementation",
            "policy_sha256", "workflow_sha256", "billing_evidence_sha256", "authorization_batch"}
            and authority["schema"] == "costflow.generic_unsigned_producer_authority.v1"
            and authority["enabled"] is True and authority["authorization_batch"] == request["authorization_batch"]
            and authority["policy_sha256"] == sha(encoded(policy))
            and hex_value(authority["workflow_sha256"])
            and hex_value(authority["billing_evidence_sha256"])
            and isinstance(authority["implementation"], dict)
            and set(authority["implementation"]) == {"commit", "tree"}
            and all(hex_value(v, 40) for v in authority["implementation"].values()), "BATCH_AUTHORITY")
    fixed = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPOSITORY,
             "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/tags/" + REF,
             "GITHUB_ACTOR": OWNER, "GITHUB_TRIGGERING_ACTOR": OWNER, "GITHUB_RUN_ATTEMPT": "1",
             "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted",
             "GITHUB_SHA": authority["implementation"]["commit"],
             "GITHUB_WORKFLOW_SHA": authority["implementation"]["commit"]}
    require(all(context.get(key) == value for key, value in fixed.items())
            and re.fullmatch(r"[1-9][0-9]{0,18}", context.get("GITHUB_RUN_ID", ""))
            and 0 < int(context["GITHUB_RUN_ID"]) <= 2**63 - 1
            and (sys.platform if platform is None else platform) == "win32", "OWNER_WINDOWS_ATTEMPT")
    verify_control_files(policy)
    verify_preimport_code(authority["implementation"])


def run_title(request):
    check_request(request)
    return f"CostFlow generic unsigned batch {request['authorization_batch']} source {request['source_commit']}"


def verify_history(history, current, request, implementation):
    require(isinstance(history, dict) and set(history) == {"pages_complete", "total_count", "workflow_runs"}
            and history["pages_complete"] is True and type(history["total_count"]) is int
            and isinstance(history["workflow_runs"], list)
            and 0 < history["total_count"] == len(history["workflow_runs"]) <= LIMITS["history_runs"], "HISTORY_COMPLETE")
    rows = history["workflow_runs"]
    require(all(isinstance(row, dict) and type(row.get("id")) is int and 0 < row["id"] <= 2**63 - 1
                and isinstance(row.get("display_title"), str) and len(row["display_title"]) <= 200 for row in rows)
            and len({row["id"] for row in rows}) == len(rows), "HISTORY_IDENTITIES")
    prefix = f"CostFlow generic unsigned batch {request['authorization_batch']} "
    matching = [row for row in rows if row["display_title"].startswith(prefix)]
    require(len(matching) == 1 and matching[0]["display_title"] == current.get("display_title") == run_title(request)
            and matching[0]["id"] == current["id"]
            and all(matching[0].get(key) == current.get(key) for key in
                    ("head_sha", "head_branch", "path", "event", "run_attempt")), "BATCH_ALREADY_CONSUMED")
    require(type(current.get("run_attempt")) is int and current["run_attempt"] == 1
            and current.get("path") == WORKFLOW and current.get("event") == "workflow_dispatch"
            and current.get("head_branch") == REF and current.get("head_sha") == implementation["commit"]
            and all(current.get(key, {}).get("full_name") == REPOSITORY
                    and current.get(key, {}).get("fork") is False for key in ("repository", "head_repository"))
            and all(current.get(key, {}).get("login") == OWNER for key in ("actor", "triggering_actor")), "CURRENT_RUN")


def verify_ci_route(run, pull_request, source_sha):
    require(run.get("head_sha") == source_sha, "CI_SOURCE")
    event, branch = run.get("event"), run.get("head_branch")
    if event == "push":
        require(branch in {"main", "master"} and pull_request is None
                and run.get("pull_requests") == [], "CI_PUSH_ROUTE")
        return
    require(event == "pull_request" and isinstance(branch, str)
            and branch.startswith("cloud/generic-product/") and len(branch) > len("cloud/generic-product/")
            and isinstance(pull_request, dict), "CI_PR_ROUTE")
    links = run.get("pull_requests")
    require(isinstance(links, list) and len(links) == 1 and isinstance(links[0], dict)
            and type(links[0].get("number")) is int and 0 < links[0]["number"] <= 2**63 - 1
            and type(pull_request.get("number")) is int and pull_request["number"] == links[0]["number"]
            and pull_request.get("state") == "open" and pull_request.get("merged") is False
            and pull_request.get("user", {}).get("login") == OWNER,
            "CI_PR_IDENTITY")
    head, base = pull_request.get("head", {}), pull_request.get("base", {})
    require(head.get("sha") == source_sha and head.get("ref") == branch
            and base.get("ref") in {"main", "master"}
            and all(isinstance(links[0].get(side), dict) and row.get("ref") == links[0][side].get("ref")
                    and hex_value(row.get("sha"), 40) for side, row in (("head", head), ("base", base)))
            and head["sha"] == links[0]["head"].get("sha")
            and all(row.get("repo", {}).get("full_name") == REPOSITORY
                    and row.get("repo", {}).get("fork") is False for row in (head, base)), "CI_PR_TARGET")


def source_profile(proof, lock_files, base_profile, source_sha, ci_rule=CI_RULE):
    """Use retained byte/blob/run/job predicates; import no product source."""
    _, _, contract = controls()
    contract._proof_shape(proof)
    require(proof["source_commit"]["sha"] == source_sha, "SOURCE_COMMIT")
    checks = proof["required_ci"]
    require(len(checks) == 1 and checks[0].get("workflow_path") == CI
            and isinstance(checks[0].get("runs"), list) and len(checks[0]["runs"]) == 1, "LATEST_CI_ONLY")
    item = checks[0]["runs"][0]
    require(set(item) == {"run", "workflow", "jobs", "pull_request"}, "CI_PROOF_FIELDS")
    verify_ci_route(item["run"], item["pull_request"], source_sha)
    retained = copy.deepcopy(proof)
    del retained["required_ci"][0]["runs"][0]["pull_request"]
    contract._required_ci(retained, {"required_ci": [{key: value for key, value in ci_rule.items()
                                                   if key != "source_route"}]}, source_sha)
    data = {file["path"]: contract._git_bytes(file, file["path"]) for file in proof["source_files"]}
    python = data[".python-version"].decode("utf-8").strip()
    versions = re.findall(r'^\s*__version__\s*=\s*"([^\"]+)"\s*$',
                          data["costflow/__init__.py"].decode("utf-8"), re.MULTILINE)
    require(python == "3.13.7" and len(versions) == 1
            and re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.[1-9][0-9]*)?", versions[0]), "VERSION_PYTHON")
    locks = json.loads(data["requirements/cloud-locks.json"])
    require(isinstance(locks, dict) and locks.get("python") == python
            and isinstance(locks.get("sha256"), dict) and set(locks["sha256"]) == LOCK_PATHS
            and all(hex_value(v) for v in locks["sha256"].values()), "LOCK_MANIFEST")
    require(isinstance(lock_files, list) and len(lock_files) == len(LOCK_PATHS)
            and {file.get("path") for file in lock_files} == LOCK_PATHS, "LOCK_FILE_SET")
    for file in lock_files:
        require(sha(contract._git_bytes(file, file["path"])) == locks["sha256"][file["path"]], "LOCK_BYTES")
    result = copy.deepcopy(base_profile)
    result["source"] = {"commit": source_sha, "tree": proof["source_commit"]["tree"]["sha"],
                        "release_version": versions[0], "python": python,
                        "lock_manifest_sha256": sha(data["requirements/cloud-locks.json"])}
    result["recipe_sha256"] = {name: sha(data[name]) for name in ("CostFlow.spec", "scripts/cloud_dev.py")}
    from scripts import release_signing_preflight as gate
    gate.check_policy(result)
    return result


def metadata_endpoint(suffix):
    """Closed literal endpoint labels; no commit, token, URL or response bytes."""
    if suffix.startswith("git/commits/"):
        endpoint = "COMMIT"
    elif suffix.startswith("actions/workflows/cloud-unsigned-generic.yml/"):
        endpoint = "PRODUCER_HISTORY"
    elif suffix.startswith("actions/workflows/ci.yml/"):
        endpoint = "LATEST_CI"
    elif suffix.startswith("actions/runs/"):
        endpoint = ("CI_JOBS" if "/attempts/1/jobs" in suffix else
                    "ARTIFACTS" if "/artifacts" in suffix else "RUN")
    elif suffix.startswith("pulls/"):
        endpoint = "PR"
    elif suffix.startswith("contents/"):
        path = suffix.removeprefix("contents/").split("?ref=", 1)[0]
        endpoint = {
            CI: "CI_WORKFLOW", WORKFLOW: "PRODUCER_WORKFLOW",
            ".python-version": "PYTHON_VERSION", "costflow/__init__.py": "PRODUCT_VERSION",
            "requirements/cloud-locks.json": "LOCK_MANIFEST", "CostFlow.spec": "BUILD_RECIPE",
            "scripts/cloud_dev.py": "CLOUD_DEV_RECIPE",
            "requirements.txt": "APP_REQUIREMENTS", "requirements-dev.txt": "DEV_REQUIREMENTS",
            "business_api/requirements.txt": "API_REQUIREMENTS",
            "requirements/cloud-dev.in": "DEV_LOCK_INPUT", "requirements/cloud-build.in": "BUILD_LOCK_INPUT",
            "requirements/cloud-dev.lock": "DEV_LOCK_BYTES", "requirements/cloud-build.lock": "BUILD_LOCK_BYTES",
        }.get(path, "UNKNOWN")
    else:
        endpoint = "UNKNOWN"
    return endpoint


def metadata_failure_code(suffix, error):
    """Only fixed endpoint/stage/kind/status labels; never exception text or URL."""
    endpoint = metadata_endpoint(suffix)
    stage_value = getattr(error, "stage", None)
    stage = {"generic-metadata-get": "GET", "generic-metadata-body": "BODY",
             "generic-metadata-decode": "DECODE", "generic-metadata-close": "CLOSE"}.get(
                 stage_value, "UNKNOWN") if isinstance(stage_value, str) else "UNKNOWN"
    kind = getattr(error, "kind", None)
    kind = kind if isinstance(kind, str) else None
    kinds = {"tls": "TLS", "timeout": "TIMEOUT", "wall-timeout": "WALL_TIMEOUT",
             "network": "NETWORK", "transport": "TRANSPORT", "deadline": "DEADLINE",
             "metadata-limit": "METADATA_LIMIT", "metadata-json": "METADATA_JSON",
             "operation": "OPERATION", "response-close": "RESPONSE_CLOSE"}
    if kind == "http":
        status = getattr(error, "http_status", None)
        statuses = {401: "HTTP_401", 403: "HTTP_403", 404: "HTTP_404", 429: "HTTP_429",
                    500: "HTTP_500", 502: "HTTP_502", 503: "HTTP_503", 504: "HTTP_504"}
        label = statuses.get(status, "HTTP_OTHER") if type(status) is int else "HTTP_OTHER"
    else:
        label = kinds.get(kind, "UNKNOWN")
        if label == "UNKNOWN":
            label = {TypeError: "TYPE", KeyError: "KEY", AttributeError: "ATTRIBUTE",
                     ImportError: "IMPORT", ModuleNotFoundError: "IMPORT",
                     ValueError: "VALUE", OSError: "OS", TimeoutError: "TIMEOUT"}.get(
                         type(error), "UNEXPECTED")
    return "GENERIC_API_" + endpoint + "_" + stage + "_" + label


class Reader:
    """Literal same-repository GETs using the existing bounded HTTP mechanics."""
    def __init__(self, token, *, get=None, clock=time.monotonic):
        require(isinstance(token, str) and 0 < len(token) <= 2048 and token.isascii()
                and all(ord(c) >= 33 for c in token), "EPHEMERAL_READ_TOKEN")
        self.token, self.injected, self.clock = token, get, clock
        self.deadline = clock() + LIMITS["api_seconds"]
        self.metadata_call_number = 0

    def get(self, suffix):
        require(self.clock() < self.deadline, "API_DEADLINE")
        allowed = (re.fullmatch(r"git/commits/[0-9a-f]{40}", suffix)
                   or re.fullmatch(r"actions/runs/[1-9][0-9]{0,18}(?:/attempts/1/jobs|/artifacts)?(?:\?per_page=20&page=[1-9][0-9]?)?", suffix)
                   or re.fullmatch(r"pulls/[1-9][0-9]{0,18}", suffix)
                   or re.fullmatch(r"actions/workflows/(?:ci.yml|cloud-unsigned-generic.yml)/runs\?(?:head_sha=[0-9a-f]{40}&)?per_page=20&page=[1-9][0-9]?", suffix)
                   or any(suffix == "contents/" + quote(path, safe="/") + "?ref=" + suffix[-40:]
                          and hex_value(suffix[-40:], 40)
                          for path in SOURCE_PATHS | LOCK_PATHS | {CI, WORKFLOW}))
        require(bool(allowed), "LITERAL_API_ENDPOINT")
        self.metadata_call_number += 1
        diagnostic = {"generic_metadata": metadata_endpoint(suffix), "call": self.metadata_call_number}
        print(encoded({**diagnostic, "state": "start"}).decode(), file=sys.stderr, flush=True)
        if self.injected is not None:
            value = self.injected(suffix)
        else:
            try:
                from scripts import cloud_release_assets as acquisition
                value = acquisition._json_response(acquisition.HttpTransport(),
                        "https://api.github.com/repos/" + REPOSITORY + "/" + suffix,
                        {"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2022-11-28"}, self.deadline,
                        stage="generic-metadata", retries=[])
            except Exception as error:
                code = metadata_failure_code(suffix, error)
                print(encoded({**diagnostic, "state": "failed", "reason_code": code}).decode(), file=sys.stderr, flush=True)
                raise ProducerError(code) from None
        require(isinstance(value, dict) and len(encoded(value)) <= LIMITS["api_json_bytes"]
                and self.clock() < self.deadline, "API_RESPONSE_CAP")
        print(encoded({**diagnostic, "state": "complete"}).decode(), file=sys.stderr, flush=True)
        return value

    def file(self, name, commit):
        value = self.get("contents/" + quote(name, safe="/") + "?ref=" + commit)
        require(all(field in value for field in ("path", "type", "encoding", "size", "sha", "content")), "GIT_FILE")
        return {field: value[field] for field in ("path", "type", "encoding", "size", "sha", "content")}

    def collection(self, suffix, name):
        total, rows = None, []
        for page in range(1, 51):
            value = self.get(suffix + ("&" if "?" in suffix else "?") + f"per_page=20&page={page}")
            count, current = value.get("total_count"), value.get(name)
            require(type(count) is int and 0 <= count <= LIMITS["history_runs"]
                    and isinstance(current, list) and len(current) <= 20
                    and (total is None or total == count), "COLLECTION_CHANGED")
            total = count
            rows.extend(current)
            if len(rows) >= total:
                require(len(rows) == total and all(isinstance(row, dict) and type(row.get("id")) is int
                        and 0 < row["id"] <= 2**63 - 1 for row in rows)
                        and len({row["id"] for row in rows}) == len(rows), "COLLECTION_IDS")
                return {"pages_complete": True, "total_count": total, name: rows}
            require(len(current) == 20, "COLLECTION_INCOMPLETE")
        raise ProducerError("GENERIC_COLLECTION_CAP")

    def source_proof(self, source_sha, code_sha):
        commit = self.get("git/commits/" + source_sha)
        latest = self.get("actions/workflows/ci.yml/runs?head_sha=" + source_sha + "&per_page=20&page=1")
        require(type(latest.get("total_count")) is int and latest["total_count"] > 0
                and isinstance(latest.get("workflow_runs"), list) and 0 < len(latest["workflow_runs"]) <= 20,
                "CI_MISSING")
        run = latest["workflow_runs"][0]  # Never select an older green run.
        require(type(run.get("id")) is int and 0 < run["id"] <= 2**63 - 1
                and hex_value(run.get("head_sha"), 40), "CI_RUN_ID")
        jobs = self.collection(f"actions/runs/{run['id']}/attempts/1/jobs", "jobs")
        pull_request = None
        if run.get("event") == "pull_request":
            links = run.get("pull_requests")
            require(isinstance(links, list) and len(links) == 1 and type(links[0].get("number")) is int
                    and 0 < links[0]["number"] <= 2**63 - 1, "CI_PR_LINK")
            pull_request = self.get(f"pulls/{links[0]['number']}")
        proof = {"schema": "costflow.fixed_source_proof.v1",
                 "source_commit": {"sha": commit.get("sha"), "tree": {"sha": commit.get("tree", {}).get("sha")}},
                 "source_files": [self.file(name, source_sha) for name in sorted(SOURCE_PATHS)],
                 "producer_workflow": self.file(WORKFLOW, code_sha),
                 "required_ci": [{"workflow_path": CI, "runs": [{"run": run,
                     "workflow": self.file(CI, run["head_sha"]), "pull_request": pull_request,
                     "jobs": {"attempt": 1, "total_count": jobs["total_count"], "jobs": jobs["jobs"]}}]}]}
        return proof, [self.file(name, source_sha) for name in sorted(LOCK_PATHS)]


def authenticate(policy, authority, request, context, reader, *, platform=None):
    verify_authority(policy, authority, request, context, platform=platform)
    dev, _, contract = controls()
    implementation = authority["implementation"]
    require(dev.git_preflight(ROOT, "rev-parse", "HEAD", phase="generic.code.commit").strip() == implementation["commit"]
            and dev.git_preflight(ROOT, "rev-parse", "HEAD^{tree}", phase="generic.code.tree").strip() == implementation["tree"]
            and not dev.git_preflight(ROOT, "status", "--porcelain", "--untracked-files=all", phase="generic.code.clean"), "CODE_IDENTITY")
    observed = reader.get("git/commits/" + implementation["commit"])
    require(observed.get("sha") == implementation["commit"]
            and observed.get("tree", {}).get("sha") == implementation["tree"], "CODE_API_IDENTITY")
    current = reader.get("actions/runs/" + context["GITHUB_RUN_ID"])
    verify_history(reader.collection("actions/workflows/cloud-unsigned-generic.yml/runs", "workflow_runs"),
                   current, request, implementation)
    proof, lock_files = reader.source_proof(request["source_commit"], implementation["commit"])
    require(sha(contract._git_bytes(proof["producer_workflow"], WORKFLOW)) == authority["workflow_sha256"]
            == sha((ROOT / WORKFLOW).read_bytes()), "WORKFLOW_BYTES")
    profile = source_profile(proof, lock_files, load(ROOT / "scripts/cloud_signing_policy.json"), request["source_commit"])
    return {"schema": "costflow.generic_unsigned_binding.v1", "request": request,
            "implementation": implementation, "profile": profile, "source_proof": proof,
            "lock_files": lock_files, "product_ci_run_id": proof["required_ci"][0]["runs"][0]["run"]["id"],
            "producer_run_id": current["id"], "producer_workflow_sha256": authority["workflow_sha256"], **FALSE}


def verify_product_checkout(product, binding):
    dev, _, contract = controls()
    profile = binding["profile"]
    require(product.is_dir() and product.resolve() != ROOT and not product.is_symlink() and not product.is_junction(), "PRODUCT_ROOT")
    require(dev.git_preflight(product, "rev-parse", "HEAD", phase="generic.product.commit").strip() == profile["source"]["commit"]
            and dev.git_preflight(product, "rev-parse", "HEAD^{tree}", phase="generic.product.tree").strip() == profile["source"]["tree"]
            and not dev.git_preflight(product, "status", "--porcelain", "--untracked-files=all", phase="generic.product.clean"), "PRODUCT_IDENTITY")
    for file in binding["source_proof"]["source_files"] + binding["lock_files"]:
        path = product / file["path"]
        require(path.is_file() and not path.is_symlink() and not path.is_junction()
                and not any(p.is_symlink() or p.is_junction() for p in path.parents)
                and path.read_bytes() == contract._git_bytes(file, file["path"]), "PRODUCT_PUBLIC_BYTES")


def verify_build_tools(versions=None):
    """Retain literal approved tool versions independently of product changes."""
    for name, version in BUILD_TOOLS.items():
        require((importlib.metadata.version(name) if versions is None else versions.get(name)) == version, "BUILD_TOOL_IDENTITY")
    return dict(BUILD_TOOLS)


def observe_build_tools(venv):
    """Read venv distribution metadata in a bounded, credential-free child."""
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    require(python.is_file(), "BUILD_INTERPRETER")
    code = ("import importlib.metadata,json;print(json.dumps({name:importlib.metadata.version(name) "
            "for name in " + repr(sorted(BUILD_TOOLS)) + "},sort_keys=True))")
    environment = {key: value for key, value in os.environ.items() if key not in
                   {"GITHUB_TOKEN", "GH_TOKEN", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"}}
    with tempfile.TemporaryFile() as output:
        result = subprocess.run([str(python), "-I", "-B", "-c", code], env=environment,
                                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, timeout=30)
        output.seek(0)
        raw = output.read(4097)
    require(result.returncode == 0 and 0 < len(raw) <= 4096, "BUILD_METADATA_CHILD")
    versions = json.loads(raw)
    require(isinstance(versions, dict) and set(versions) == set(BUILD_TOOLS), "BUILD_METADATA_FIELDS")
    return verify_build_tools(versions)


@contextmanager
def product_context(product, binding, recheck, *, observed_tools=None, build_python=None, build_output=None):
    """Adapt existing single-process controls without copying the pack recipe.

    Imports stay in the trusted tree. Only explicit source/version data changes;
    the native profile and vpk lock always come from the trusted control tree.
    All module bindings, cwd, argv and the ephemeral token are restored finally.
    """
    dev, legacy, _ = controls()
    def prepared_policy(commit, tree):
        require({"commit": commit, "tree": tree} == {key: binding["profile"]["source"][key]
                for key in ("commit", "tree")}, "POLICY_SOURCE")
        verify_product_checkout(product, binding)
        return copy.deepcopy(binding["profile"])
    changes = [(dev, "ROOT", product), (dev, "LOCK", product / "requirements/cloud-dev.lock"),
               (dev, "prepare_signing_policy", prepared_policy),
               (legacy, "ROOT", product), (legacy, "VERSION", binding["profile"]["source"]["release_version"]),
               (legacy, "verify_packet", lambda value, context: recheck()),
               (legacy.mechanics, "LOCK_NAME", str(ROOT / "scripts/cloud_velopack_tool_lock.json")),
               (legacy, "LIMITS", {**legacy.LIMITS, "transport_bytes": LIMITS["inner_transport_bytes"]})]
    if observed_tools is not None:
        require(observed_tools == BUILD_TOOLS, "OBSERVED_BUILD_TOOLS")
        def build_version(name):
            require(name == "pyinstaller", "BUILD_METADATA_LOOKUP")
            return observed_tools[name]
        changes.append((legacy, "importlib", SimpleNamespace(metadata=SimpleNamespace(version=build_version))))
    if build_python is not None:
        require(build_output is not None, "BUILD_COMMAND_OUTPUT")
        original_run = dev.run
        def build_run(*arguments, env=None):
            if arguments[:3] == (sys.executable, "-m", "PyInstaller"):
                return original_run(str(build_python), *arguments[1:], env=env)
            require(arguments == (str(build_output / "dist/CostFlow/CostFlow.exe"), "--self-test",
                                  str(build_output / "self-test.txt")), "BUILD_COMMAND_ALLOWLIST")
            return original_run(*arguments, env=env)
        changes.append((dev, "run", build_run))
    saved, cwd, argv = [(module, name, getattr(module, name)) for module, name, _ in changes], Path.cwd(), sys.argv[:]
    credentials = {name: os.environ.pop(name) for name in
                   ("GITHUB_TOKEN", "GH_TOKEN", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")
                   if name in os.environ}
    try:
        for module, name, value in changes:
            setattr(module, name, value)
        os.chdir(product)
        yield dev, legacy
    finally:
        for module, name, value in saved:
            setattr(module, name, value)
        os.chdir(cwd)
        sys.argv = argv
        os.environ.update(credentials)


def measure_transport(transport, source, payload_rows):
    """Emit the existing fixed inventory format and reopen every transport member."""
    from costflow.services.package_content import package_content_digest
    from scripts import release_signing_preflight as gate
    require(0 < transport.stat().st_size <= LIMITS["inner_transport_bytes"], "INNER_TRANSPORT_CAP")
    with zipfile.ZipFile(transport) as archive:
        require(0 < len(archive.infolist()) <= 10007
                and sum(info.file_size for info in archive.infolist()) <= LIMITS["payload_bytes"], "TRANSPORT_INVENTORY_CAP")
        package_content_digest(transport)
        metadata, actual = [], []
        for info in sorted(archive.infolist(), key=lambda row: row.filename):
            with archive.open(info) as member:
                row = {"path": info.filename.removeprefix("payload/"), "bytes": info.file_size,
                       "sha256": hashlib.file_digest(member, "sha256").hexdigest()}
            (actual if info.filename.startswith("payload/") else metadata).append(row)
    # Compare complete rows in literal, case-sensitive POSIX relative path order.
    expected = sorted(payload_rows, key=lambda row: row["path"])
    actual.sort(key=lambda row: row["path"])
    if actual != expected:
        wanted, observed = next((a, b) for a, b in zip_longest(expected, actual) if a != b)

        def descriptor(row):
            if row is None:
                return None
            name = row.get("path")
            relative = gate._inventory_diagnostic(name, "payload_inventory_changed")["relative_path"]
            return {"relative_path": relative if gate._inventory_path_reason(name) is None else None,
                    "bytes": row.get("bytes") if type(row.get("bytes")) is int and 0 <= row["bytes"] <= LIMITS["payload_bytes"] else None,
                    "sha256": row.get("sha256") if hex_value(row.get("sha256")) else None}

        error = ProducerError("GENERIC_PAYLOAD_INVENTORY_CHANGED")
        error.inventory_mismatch = {"expected": descriptor(wanted), "observed": descriptor(observed)}
        raise error
    gate._declared_inventory(actual)
    gate._declared_inventory(metadata, generated=True)
    require({row["path"] for row in metadata} == {"source.zip", "experiment.json", "policy.json",
            "evidence/identity.json", "evidence/unsigned-build.json", "evidence/self-test.txt",
            "package-metadata/[Content_Types].xml"}, "TRANSPORT_METADATA_SET")
    gate.verify_source_archive(source, transport_source(transport))
    normalized = {"schema": "costflow.fixed_signing_inventory.v1",
                  "source": {key: source["source"][key] for key in ("commit", "tree")},
                  "files": actual, "sign_targets": ["CostFlow.exe"], "transport_metadata": metadata}
    return {"manifest": normalized, "manifest_sha256": sha(encoded(normalized)),
            "inventory_sha256": sha(encoded(actual)), "inner_transport_sha256": gate._sha256(transport),
            "inner_transport_bytes": transport.stat().st_size, **FALSE}


def transport_source(transport):
    # Production pack keeps the original source next to the transport; no
    # source extraction or execution is needed for this additional readback.
    source = transport.parent.parent / "source.zip"
    require(source.is_file() and not source.is_symlink() and not source.is_junction(), "SOURCE_ARCHIVE")
    with zipfile.ZipFile(transport) as archive:
        info = archive.getinfo("source.zip")
        require(info.file_size == source.stat().st_size, "SOURCE_ARCHIVE_BYTES")
        with archive.open(info) as member:
            with source.open("rb") as original:
                require(hashlib.file_digest(member, "sha256").hexdigest()
                        == hashlib.file_digest(original, "sha256").hexdigest(), "SOURCE_ARCHIVE_DIGEST")
    return source


def verify_artifact_readback(artifacts, uploaded, measurement, request, current):
    require(isinstance(artifacts, dict) and artifacts.get("pages_complete") is True
            and artifacts.get("total_count") == 1 and isinstance(artifacts.get("artifacts"), list)
            and len(artifacts["artifacts"]) == 1, "ONE_ORIGINAL_ARTIFACT")
    artifact = artifacts["artifacts"][0]
    require(set(uploaded) == {"artifact_id", "artifact_sha256"}
            and re.fullmatch(r"[1-9][0-9]{0,18}", uploaded["artifact_id"])
            and hex_value(uploaded["artifact_sha256"]), "UPLOAD_OUTPUTS")
    require(type(artifact.get("id")) is int and artifact["id"] == int(uploaded["artifact_id"])
            and artifact.get("name") == ARTIFACT and artifact.get("expired") is False
            and type(artifact.get("size_in_bytes")) is int
            and 0 < artifact["size_in_bytes"] <= LIMITS["transport_bytes"]
            and artifact.get("digest") == "sha256:" + uploaded["artifact_sha256"]
            and artifact.get("workflow_run", {}).get("id") == current["id"]
            and artifact["workflow_run"].get("head_sha") == current["head_sha"]
            and artifact["workflow_run"].get("head_branch") == current["head_branch"], "ARTIFACT_API_IDENTITY")
    return {"schema": "costflow.generic_unsigned_handoff.v1", "source_commit": request["source_commit"],
            "build_run_id": str(current["id"]), "artifact_id": uploaded["artifact_id"],
            "artifact_sha256": uploaded["artifact_sha256"],
            "manifest_sha256": measurement["manifest_sha256"], "inventory_sha256": measurement["inventory_sha256"],
            "inner_transport_sha256": measurement["inner_transport_sha256"],
            "original_artifact_api_readback": True, "fixed_signing_request_sent": False, **FALSE}


def handoff_contents(measurement, receipt):
    """The request has exactly six fields; the original transport stays unchanged."""
    manifest = measurement["manifest"]
    require(set(receipt) == SIGNING_FIELDS | set(FALSE) | {"schema", "inner_transport_sha256",
            "original_artifact_api_readback", "fixed_signing_request_sent"}
            and receipt.get("schema") == "costflow.generic_unsigned_handoff.v1"
            and receipt.get("original_artifact_api_readback") is True
            and receipt.get("fixed_signing_request_sent") is False
            and all(receipt.get(name) is False for name in FALSE), "HANDOFF_RECEIPT")
    request = {name: receipt[name] for name in SIGNING_FIELDS}
    require(all(isinstance(request[name], str) and re.fullmatch(r"[1-9][0-9]{0,18}", request[name])
                and int(request[name]) <= 2**63 - 1 for name in ("build_run_id", "artifact_id"))
            and hex_value(request["source_commit"], 40)
            and all(hex_value(request[name]) for name in SIGNING_FIELDS if name.endswith("sha256")), "SIGNING_FIELDS")
    require(set(manifest) == {"schema", "source", "files", "sign_targets", "transport_metadata"}
            and manifest["schema"] == "costflow.fixed_signing_inventory.v1"
            and set(manifest["source"]) == {"commit", "tree"}
            and hex_value(manifest["source"]["tree"], 40)
            and manifest["sign_targets"] == ["CostFlow.exe"]
            and manifest["source"]["commit"] == request["source_commit"]
            and sha(encoded(manifest)) == request["manifest_sha256"] == measurement["manifest_sha256"]
            and sha(encoded(manifest["files"])) == request["inventory_sha256"] == measurement["inventory_sha256"]
            and receipt["inner_transport_sha256"] == measurement["inner_transport_sha256"], "HANDOFF_INVENTORY")
    return {"request.json": encoded(request), "normalized-input.json": encoded(manifest),
            "handoff.json": encoded(receipt)}


def write_handoff(output, measurement, receipt):
    members = handoff_contents(measurement, receipt)
    require(sum(map(len, members.values())) <= LIMITS["handoff_bytes"] - 1024, "HANDOFF_CAP")
    directory = output / "signing-inputs"
    require(not any(path.is_symlink() or path.is_junction() for path in (output, *output.parents)), "HANDOFF_PATH")
    directory.mkdir()
    for name, raw in members.items():
        with (directory / name).open("xb") as stream:
            stream.write(raw)
    verify_handoff_files(directory, measurement, receipt)


def verify_handoff_files(directory, measurement, receipt):
    members = handoff_contents(measurement, receipt)
    require(not any(path.is_symlink() or path.is_junction() for path in (directory, *directory.parents))
            and directory.is_dir() and {path.name for path in directory.iterdir()} == set(members), "HANDOFF_MEMBERS")
    require(sum(map(len, members.values())) <= LIMITS["handoff_bytes"] - 1024, "HANDOFF_CAP")
    for name, expected in members.items():
        path = directory / name
        require(path.is_file() and not path.is_symlink() and not path.is_junction()
                and path.stat().st_size == len(expected) and path.read_bytes() == expected, "HANDOFF_BYTES")


def verify_delivery_readback(artifacts, uploaded, companion, measurement, request, current):
    """The final run retains exactly the original archive and its bounded sidecar."""
    require(isinstance(artifacts, dict) and artifacts.get("pages_complete") is True
            and artifacts.get("total_count") == 2 and isinstance(artifacts.get("artifacts"), list)
            and len(artifacts["artifacts"]) == 2
            and all(isinstance(row, dict) and type(row.get("id")) is int
                    and isinstance(row.get("name"), str) for row in artifacts["artifacts"])
            and {row.get("name") for row in artifacts["artifacts"]} == {ARTIFACT, HANDOFF_ARTIFACT}
            and len({row.get("id") for row in artifacts["artifacts"]}) == 2, "DELIVERY_ARTIFACTS")
    original = next(row for row in artifacts["artifacts"] if row["name"] == ARTIFACT)
    receipt = verify_artifact_readback({"pages_complete": True, "total_count": 1, "artifacts": [original]},
                                      uploaded, measurement, request, current)
    sidecar = next(row for row in artifacts["artifacts"] if row["name"] == HANDOFF_ARTIFACT)
    require(set(companion) == {"artifact_id", "artifact_sha256"}
            and isinstance(companion["artifact_id"], str)
            and re.fullmatch(r"[1-9][0-9]{0,18}", companion["artifact_id"])
            and int(companion["artifact_id"]) <= 2**63 - 1
            and hex_value(companion["artifact_sha256"]), "HANDOFF_UPLOAD_OUTPUTS")
    require(type(sidecar.get("id")) is int and sidecar["id"] == int(companion["artifact_id"])
            and sidecar.get("expired") is False and type(sidecar.get("size_in_bytes")) is int
            and 0 < sidecar["size_in_bytes"] <= LIMITS["handoff_bytes"]
            and sidecar.get("digest") == "sha256:" + companion["artifact_sha256"]
            and sidecar.get("workflow_run", {}).get("id") == current["id"]
            and sidecar["workflow_run"].get("head_sha") == current["head_sha"]
            and sidecar["workflow_run"].get("head_branch") == current["head_branch"], "HANDOFF_ARTIFACT_IDENTITY")
    return {**receipt, "handoff_artifact": {"id": companion["artifact_id"],
            "sha256": companion["artifact_sha256"], "bytes": sidecar["size_in_bytes"]},
            "both_artifacts_api_readback": True, "producer_terminal_success_required": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["template", "inspect", "setup", "build", "package", "readback", "handoff-readback"])
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--venv", type=Path)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.phase == "template":
        print(encoded(policy_template()).decode())
        return 0
    require(args.state is not None, "STATE_REQUIRED")
    policy = load(ROOT / POLICY_PATH)
    check_policy(policy)
    require(policy["enabled"] is True, "EXECUTION_DISABLED")
    request = {"source_commit": os.environ.get("PRODUCT_SOURCE_COMMIT"),
               "authorization_batch": os.environ.get("PRODUCT_AUTHORIZATION_BATCH")}
    authority = json.loads(os.environ.get("GENERIC_PRODUCER_AUTHORITY_JSON", "null"))
    reader = Reader(os.environ.get("GITHUB_TOKEN"))
    binding = authenticate(policy, authority, request, os.environ, reader)
    if args.phase == "inspect":
        write_new(args.state, binding)
        print(encoded({"source": binding["profile"]["source"], "product_ci_run_id": binding["product_ci_run_id"], **FALSE}).decode())
        return 0
    previous = load(args.state)
    require(previous == binding, "BINDING_CHANGED")
    require(args.source_root is not None, "SOURCE_ROOT_REQUIRED")
    product = args.source_root.resolve()
    verify_product_checkout(product, binding)

    def recheck():
        fresh = authenticate(policy, authority, request, os.environ,
                             Reader(reader.token))
        require(fresh == binding, "BINDING_CHANGED")
        verify_product_checkout(product, binding)

    if args.phase in {"readback", "handoff-readback"}:
        require(args.output is not None, "OUTPUT_REQUIRED")
        measurement = load(args.output / "measurement.json")
        # Reopen local bytes, rather than trusting a post-build receipt alone.
        actual = measure_transport(args.output / "public/unsigned-product.zip", binding["profile"], measurement["manifest"]["files"])
        require(actual == measurement, "MEASUREMENT_CHANGED")
        current = reader.get("actions/runs/" + os.environ["GITHUB_RUN_ID"])
        artifacts = reader.collection("actions/runs/" + os.environ["GITHUB_RUN_ID"] + "/artifacts", "artifacts")
        uploaded = {"artifact_id": os.environ.get("UPLOADED_ARTIFACT_ID"), "artifact_sha256": os.environ.get("UPLOADED_ARTIFACT_SHA256")}
        if args.phase == "readback":
            result = verify_artifact_readback(artifacts, uploaded, measurement, request, current)
            write_new(args.output / "handoff.json", result)
            write_handoff(args.output, measurement, result)
        else:
            result = verify_delivery_readback(artifacts, uploaded,
                     {"artifact_id": os.environ.get("HANDOFF_ARTIFACT_ID"), "artifact_sha256": os.environ.get("HANDOFF_ARTIFACT_SHA256")},
                     measurement, request, current)
            prior = load(args.output / "handoff.json")
            verify_handoff_files(args.output / "signing-inputs", measurement, prior)
            require(prior == {name: result[name] for name in prior}, "HANDOFF_CHANGED")
            write_new(args.output / "delivery.json", result)
        print(encoded(result).decode())
        return 0
    observed_tools = None
    if args.phase == "package":
        require(args.build is not None, "BUILD_REQUIRED")
        tools = load(args.build / "build-tools.json", maximum=4096)
        require(tools == {"schema": "costflow.generic_build_tools.v1", "source": binding["profile"]["source"],
                "implementation": binding["implementation"], "observed_before_recipe": True,
                "versions": BUILD_TOOLS}, "BUILD_TOOLS_RECEIPT")
        observed_tools = tools["versions"]
    build_python = None
    if args.phase == "build":
        require(args.venv is not None and args.build is not None, "BUILD_VENV_REQUIRED")
        build_python = args.venv.resolve() / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    with product_context(product, binding, recheck, observed_tools=observed_tools,
                         build_python=build_python, build_output=args.build.resolve() if args.build else None) as (dev, legacy):
        if args.phase == "setup":
            require(args.venv is not None, "VENV_REQUIRED")
            sys.argv = ["trusted-cloud-dev", "setup", "--venv", str(args.venv.resolve())]
            return dev.main()
        if args.phase == "build":
            require(args.build is not None, "BUILD_REQUIRED")
            observed = observe_build_tools(args.venv.resolve())
            sys.argv = ["trusted-cloud-dev", "build-unsigned", "--output", str(args.build.resolve()),
                        "--expected-commit", request["source_commit"], "--expected-tree", binding["profile"]["source"]["tree"], "--attempt", "1"]
            status = dev.main()
            if status == 0:
                write_new(args.build.resolve() / "build-tools.json", {"schema": "costflow.generic_build_tools.v1",
                          "source": binding["profile"]["source"], "implementation": binding["implementation"],
                          "observed_before_recipe": True, "versions": observed})
            return status
        require(args.build is not None and args.output is not None, "BUILD_OUTPUT_REQUIRED")
        output = dev.fresh_output(str(args.output.resolve()))
        result = legacy.package_product({"source": {key: binding["profile"]["source"][key]
                                                   for key in ("commit", "tree")}}, args.build.resolve(), output)
    measurement = measure_transport(output / "public/unsigned-product.zip", binding["profile"], result["payload"])
    write_new(output / "measurement.json", measurement)
    print(encoded({key: measurement[key] for key in ("manifest_sha256", "inventory_sha256", "inner_transport_sha256")} | FALSE).decode())
    return 0


def public_failure(error):
    code = getattr(error, "code", "")
    code = code if isinstance(code, str) and re.fullmatch(r"(?:GENERIC|FIXED_SOURCE)_[A-Z0-9_]{1,80}", code) else "GENERIC_PRODUCER_REJECTED"
    result = {"passed": False, "reason_code": code, **FALSE}
    if isinstance(error, ProducerError) and hasattr(error, "inventory_mismatch"):
        result["inventory_mismatch"] = error.inventory_mismatch
    return result


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(encoded(public_failure(error)).decode())
        raise SystemExit(2) from None
