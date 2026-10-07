"""One authorized fixed QA branch dispatch, using frozen published materials.

Preparation is offline and credential-free. Apply requires an existing API
credential and a real fresh owner budget. No POST is retried or resumed. A single
fsynced journal records intent before each POST; interrupted attempts are only
eligible for read-only observation. This coordinator does not qualify release.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import math
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

try:
    from scripts import cloud_dev, cloud_release_assets, cloud_shipping_admission
except ImportError:
    import cloud_dev
    import cloud_release_assets
    import cloud_shipping_admission

REPO = "justintanghx/CostFlow-Signing"
ROOT = f"/repos/{REPO}"
SOURCE_ROOT = "/repos/justintanghx/CostFlow"
MATERIAL_COMMIT = "41792446b23cf23bd4696b4ec96ab0a2f719d332"
MATERIAL_TREE = "6286fe1f1ad428659217f418347f115a5506dde1"
PLAN_SHA256 = "0669e73341791a11b6f6aa7d72bcf9e243f70a26a024f52a963e8117ba7978ab"
TEMPLATE_SHA256 = "62812d141decf472030fc88c87a3e45491263cc0a9fc8346f84758c0c3135bff"
BASE_COMMIT = "181cc0703fece4a6dbe187c068a3945497b437bc"
BASE_TREE = "7e41ee01d2d6cf33d8513e2038b8bdfe5fd8d9ae"
PREPARED_PATH = ".github/workflows/cloud-signing-prepared.yml"
FIXED_PATH = ".github/workflows/cloud-signing-fixed.yml"
WORKFLOW_ID = 373900761
TAG = "qa-shipping-observed-unqualified-20261006-v1"
TAG_REF = "refs/tags/" + TAG
OWNER = "justintanghx"
OWNER_ID = 278867284
CONFIRM = "INSTALL ONE ISOLATED QA TAG AND DISPATCH ONCE"
SCHEMA = "costflow.shipping_observation_coordinator.v1"
MAX_BODY = 8 * 1024 * 1024
POST_PATHS = {ROOT + suffix for suffix in ("/git/blobs", "/git/trees", "/git/commits", "/git/refs", f"/actions/workflows/{WORKFLOW_ID}/dispatches")}
STAGES = ("blob", "tree", "commit", "tag", "dispatch")
ACTIVE = ("queued", "in_progress", "waiting", "requested", "pending")


class Blocked(RuntimeError):
    """Fixed diagnostic code only; do not attach provider text or credentials."""


class ApiFailure(Blocked):
    def __init__(self, status=None):
        super().__init__("api")
        self.status = status if type(status) is int and 100 <= status <= 599 else None


def require(condition, code):
    if not condition:
        raise Blocked(code)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def git_blob_sha(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False).hexdigest()


def full_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def decode_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "json")
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: require(False, "json"))
    except (ValueError, UnicodeError, TypeError):
        raise Blocked("json") from None


class GitHubApi:
    """Normal API adapter; opaque existing Bearer value and proxy are preserved."""

    def __init__(self, token, transport=None):
        require(isinstance(token, str) and bool(token), "credential-unavailable")
        self._token = token  # No prefix/format inspection, stripping or proxy changes.
        self._transport = transport if transport is not None else cloud_release_assets.HttpTransport()

    def request(self, method, path, body=None, allowed=(200,)):
        require(method in {"GET", "POST"} and (path in {"/user", ROOT} or path.startswith(ROOT + "/") or path.startswith(SOURCE_ROOT + "/")), "api-path")
        require(".." not in path and "#" not in path and "\\" not in path, "api-path")
        require(method != "POST" or path in POST_PATHS, "api-path")
        require("/secrets" not in path and "/environments" not in path, "api-path")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
                   "Authorization": "Bearer " + self._token, "Cache-Control": "no-cache"}
        data = None if body is None else json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
        if data is not None:
            headers["Content-Type"] = "application/json"
        response, status = None, None
        try:
            response = self._transport.request(method, "https://api.github.com" + path, headers, 30, data)
            status = response.status
            if type(status) is not int or status not in allowed:
                raise ApiFailure(status)
            links = getattr(response, "headers", {}).get("Link", "")
            require(not re.search(r'\brel\s*=\s*"?next\b', links), "api-pagination")
            raw = response.read(MAX_BODY + 1)
            require(len(raw) <= MAX_BODY, "api-size")
            value = decode_json(raw) if raw else None
            return status, value
        except ApiFailure:
            raise
        except Exception:
            raise ApiFailure(status) from None
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    raise ApiFailure(status) from None


@dataclass(frozen=True)
class Prepared:
    source_commit: str
    source_tree: str
    plan: dict
    template: bytes

    def source_check(self):
        try:
            cloud_dev.check_source(self.source_commit, self.source_tree, "1")
        except Exception:
            raise Blocked("source") from None


def prepare(source_commit, source_tree):
    """Complete setup/review this offline preparation before obtaining a budget."""
    root = cloud_dev.ROOT / "scripts/qa/shipping-observation"
    try:
        plan_raw = (root / "install-plan.json").read_bytes()
        template = (root / "signing-shipping-observed-unqualified.yml").read_bytes()
    except OSError:
        raise Blocked("material") from None
    require(sha256(plan_raw) == PLAN_SHA256 and sha256(template) == TEMPLATE_SHA256, "material")
    plan = decode_json(plan_raw)
    require(plan["template"]["registered_workflow_id"] == WORKFLOW_ID and plan["template"]["destination_path"] == PREPARED_PATH and plan["template"]["new_tag"] == TAG, "material")
    result = Prepared(source_commit, source_tree, plan, template)
    result.source_check()
    return result


def budget_value(raw, now, plan):
    require(isinstance(raw, bytes) and len(raw) <= 8192, "budget")
    value = decode_json(raw)
    expected = dict(plan["resource_admission_required_schema"])
    expected.update(official_billable_usd=0, official_budget_usd=0, official_stop_usage="Yes",
                    unledgered_conservative_reserve_units_kept=252.7, this_observation_units_reserved_once=40)
    require(isinstance(value, dict) and set(value) == set(expected), "budget")
    for key, required in expected.items():
        if key in {"checked_utc", "fresh_free_units_remaining", "artifact_existing_bytes"}:
            continue
        if key.endswith("_usd"):
            require(type(value[key]) in {int, float} and math.isfinite(value[key]) and value[key] == required == 0, "budget")
            continue
        require(type(value[key]) is type(required) and value[key] == required, "budget")
    free = value["fresh_free_units_remaining"]
    require(type(free) in {int, float} and math.isfinite(free) and free >= 40 + 252.7, "budget")
    used = value["artifact_existing_bytes"]
    require(type(used) is int and used >= 0 and used + 2097152 <= 486539264, "budget")
    checked = value["checked_utc"]
    require(isinstance(checked, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", checked) is not None, "budget")
    try:
        age = (now - dt.datetime.fromisoformat(checked.replace("Z", "+00:00"))).total_seconds()
    except ValueError:
        raise Blocked("budget") from None
    require(0 <= age <= 300, "budget-age")
    require(now < dt.datetime.fromisoformat(plan["frozen_existing_inputs"]["artifact"]["expiry_utc"].replace("Z", "+00:00")), "artifact-expired")
    return value


def render(prepared, budget):
    # Preserve actual UTC/values; compact encoding avoids YAML newline folding.
    text = json.dumps(budget, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    digest = sha256(text.encode())
    raw = prepared.template.replace(b"__C_FRESH_RESOURCE_ADMISSION_JSON__", text.replace("'", "''").encode()).replace(b"__C_FROZEN_RESOURCE_ADMISSION_SHA256__", digest.encode())
    workflow = yaml.load(raw, Loader=yaml.BaseLoader)
    admission = workflow["jobs"]["observed_unqualified"]["steps"][0]["env"]
    require(admission["RESOURCE_ADMISSION_JSON"] == text and admission["RESOURCE_ADMISSION_SHA256"] == digest, "template-budget")
    return raw, digest


class Journal:
    """One exclusive persistent receipt; no mutation resume after interruption."""

    def __init__(self, path, state):
        self.path = self.literal_path(path)
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError:
            raise Blocked("journal-exists-or-unavailable") from None
        self.identity = self.file_identity(os.fstat(self.fd))
        self.state = state
        try:
            self.save()
        except Exception:
            os.close(self.fd)
            raise

    @classmethod
    def read_only_resume(cls, path):
        result = cls.__new__(cls)
        result.path = cls.literal_path(path)
        before = os.stat(result.path, follow_symlinks=False)
        require(stat.S_ISREG(before.st_mode), "journal")
        result.fd = os.open(result.path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            held = os.fstat(result.fd)
            result.identity = cls.file_identity(held)
            require(stat.S_ISREG(held.st_mode) and result.identity == cls.file_identity(before) == cls.file_identity(os.stat(result.path, follow_symlinks=False)), "journal")
            raw = os.read(result.fd, 65537)
            require(len(raw) <= 65536, "journal")
            result.state = decode_json(raw)
        except Exception:
            os.close(result.fd)
            raise
        return result

    @staticmethod
    def literal_path(path):
        require(Path(path).is_absolute() and ".." not in Path(path).parts and not str(path).startswith(("\\\\", "//")), "journal")
        literal = Path(path).absolute()
        require(literal.parent.is_dir() and not any(p.is_symlink() or p.is_junction() for p in (literal, *literal.parents)), "journal")
        require(not literal.resolve().is_relative_to(cloud_dev.ROOT.resolve()), "journal")
        return literal

    @staticmethod
    def file_identity(info):
        return info.st_dev, info.st_ino

    def save(self):
        require(self.file_identity(os.stat(self.path, follow_symlinks=False)) == self.file_identity(os.fstat(self.fd)) == self.identity, "journal")
        raw = (json.dumps(self.state, sort_keys=True, allow_nan=False) + "\n").encode()
        os.lseek(self.fd, 0, os.SEEK_SET)
        with os.fdopen(os.dup(self.fd), "wb", closefd=True) as out:
            out.write(raw)
            out.flush()
        os.ftruncate(self.fd, len(raw))
        os.fsync(self.fd)

    def close(self):
        os.close(self.fd)


class Clock:
    @staticmethod
    def now():
        return dt.datetime.now(dt.UTC)

    monotonic = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)


def initial_state(prepared):
    return {"schema": SCHEMA, "status": "prepared", "stage": "preflight", "posts_attempted": [],
            "posts_confirmed": [], "uncertain_post": None, "run_id": None, "installed_commit": None,
            "installed_tree": None, "installed_blob": None, "workflow_conclusion": None,
            "source_commit": prepared.source_commit, "source_tree": prepared.source_tree,
            "material_commit": MATERIAL_COMMIT, "template_sha256": TEMPLATE_SHA256,
            "tag": TAG, "workflow_id": WORKFLOW_ID, "main_and_old_refs_unchanged": False,
            "observed_goal_workflow_succeeded": False, "functional_passed": False,
            "formal_trust_acceptance_qualified": False, "release_qualified": False}


def tree_entries(value, expected_sha):
    require(isinstance(value, dict) and value.get("sha") == expected_sha and value.get("truncated") is False and isinstance(value.get("tree"), list), "tree")
    result = {}
    for row in value["tree"]:
        path = row.get("path")
        require(isinstance(path, str) and path and not path.startswith("/") and ".." not in path.split("/") and path not in result and full_sha(row.get("sha")), "tree")
        result[path] = (row.get("mode"), row.get("type"), row["sha"])
    return result


def blob_content(value, expected_sha):
    require(isinstance(value, dict) and value.get("sha") == expected_sha and value.get("encoding") == "base64" and type(value.get("size")) is int, "blob")
    try:
        raw = base64.b64decode("".join(value["content"].split()), validate=True)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Blocked("blob") from None
    require(len(raw) == value["size"] and git_blob_sha(raw) == expected_sha, "blob")
    return raw


class Coordinator:
    ref_name = TAG
    ref_full = TAG_REF
    forbidden_ref = None

    def __init__(self, prepared, budget_raw, api, journal, clock=None):
        self.prepared, self.raw, self.api, self.journal = prepared, budget_raw, api, journal
        self.clock = clock if clock is not None else Clock()
        self.deadline = self.clock.monotonic() + 1500
        self.state = journal.state
        self.refs = None

    def get(self, suffix, *, root=ROOT, allowed=(200,)):
        require(self.clock.monotonic() < self.deadline, "deadline")
        _, value = self.api.request("GET", root + suffix, allowed=allowed)
        require(self.clock.monotonic() < self.deadline, "deadline")
        return value

    def refs_snapshot(self):
        value = self.get("/git/matching-refs/")
        require(isinstance(value, list) and len(value) < 10000, "refs")
        refs = {}
        for row in value:
            ref, obj = row.get("ref"), row.get("object", {})
            require(isinstance(ref, str) and ref.startswith("refs/") and ref not in refs and full_sha(obj.get("sha")) and obj.get("type") in {"commit", "tag", "tree", "blob"}, "refs")
            refs[ref] = (obj["type"], obj["sha"])
        require(refs.get("refs/heads/main") == ("commit", BASE_COMMIT), "main-drift")
        return refs

    def check_refs(self, tag=False):
        self.state["main_and_old_refs_unchanged"] = False
        current = self.refs_snapshot()
        require(self.forbidden_ref is None or self.forbidden_ref not in current, "refs-drift")
        if tag:
            require(current.pop(self.ref_full, None) == ("commit", self.state["installed_commit"]), "refs-drift")
        require(sha256(json.dumps(current, sort_keys=True).encode()) == self.state["old_refs_sha256"], "refs-drift")
        self.state["main_and_old_refs_unchanged"] = True

    def empty_runs(self, query):
        value = self.get("/actions/runs?per_page=100&page=1&" + query)
        require(isinstance(value, dict) and type(value.get("total_count")) is int and value["total_count"] == 0 and value.get("workflow_runs") == [], "existing-runs")

    def registration(self):
        repo = self.get("")
        require(repo.get("full_name") == REPO and repo.get("default_branch") == "main" and repo.get("owner", {}).get("id") == OWNER_ID, "repository")
        inventory = self.get("/actions/workflows?per_page=100&page=1")
        require(type(inventory.get("total_count")) is int and inventory["total_count"] == 2 and len(inventory.get("workflows", [])) == 2, "workflows")
        expected = {(374600393, FIXED_PATH, "active"), (WORKFLOW_ID, PREPARED_PATH, "active")}
        require(all(type(w.get("id")) is int for w in inventory["workflows"]), "workflows")
        require({(w.get("id"), w.get("path"), w.get("state")) for w in inventory["workflows"]} == expected, "workflows")
        workflow = self.get(f"/actions/workflows/{WORKFLOW_ID}")
        require(type(workflow.get("id")) is int and (workflow["id"], workflow.get("path"), workflow.get("state")) == (WORKFLOW_ID, PREPARED_PATH, "active"), "registration")

    def preflight(self):
        self.prepared.source_check()
        budget = budget_value(self.raw, self.clock.now(), self.prepared.plan)
        self.rendered, self.admission_hash = render(self.prepared, budget)
        self.state.update(budget_raw_sha256=sha256(self.raw), admission_sha256=self.admission_hash,
                          checked_utc=budget["checked_utc"], rendered_workflow_sha256=sha256(self.rendered))
        actor = self.get("", root="/user")
        require(type(actor.get("id")) is int and actor["id"] == OWNER_ID and actor.get("login") == OWNER, "actor")
        self.registration()
        for commit, tree in [(MATERIAL_COMMIT, MATERIAL_TREE), (self.prepared.source_commit, self.prepared.source_tree), (self.prepared.plan["controls"]["commit"], self.prepared.plan["controls"]["tree"])]:
            value = self.get("/git/commits/" + commit, root=SOURCE_ROOT)
            require(value.get("sha") == commit and value.get("tree", {}).get("sha") == tree, "remote-source")
        base = self.get("/git/commits/" + BASE_COMMIT)
        require(base.get("sha") == BASE_COMMIT and base.get("tree", {}).get("sha") == BASE_TREE, "base")
        self.base_entries = tree_entries(self.get("/git/trees/" + BASE_TREE + "?recursive=1"), BASE_TREE)
        paths = {p for p in self.base_entries if p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml"))}
        require(paths == {FIXED_PATH, PREPARED_PATH}, "workflow-closure")
        for path in sorted(paths):
            mode, kind, sha = self.base_entries[path]
            require(mode == "100644" and kind == "blob", "workflow-closure")
            raw = blob_content(self.get("/git/blobs/" + sha), sha)
            workflow = yaml.load(raw, Loader=yaml.BaseLoader)
            events = workflow.get("on") if isinstance(workflow, dict) else None
            require(events == "workflow_dispatch" or isinstance(events, dict) and set(events) == {"workflow_dispatch"}, "workflow-closure")
            if path == PREPARED_PATH:
                jobs = workflow.get("jobs", {})
                guards = [str(j.get("if", "")).strip().removeprefix("${{").removesuffix("}}").strip() for j in jobs.values()]
                require(bool(guards) and all((g == "false" or g.startswith("false &&")) and "||" not in g for g in guards), "prepared-guard")
        self.refs = self.refs_snapshot()
        require(TAG_REF not in self.refs, "tag-exists")
        self.state["old_refs_sha256"] = sha256(json.dumps(self.refs, sort_keys=True).encode())
        self.empty_runs("branch=" + TAG)
        for status in ACTIVE:
            self.empty_runs("status=" + status)
        artifact = self.get("/actions/artifacts/11406935685")
        frozen = self.prepared.plan["frozen_existing_inputs"]["artifact"]
        require(type(artifact.get("id")) is int and artifact["id"] == frozen["artifact_id"] and artifact.get("expired") is False and artifact.get("expires_at") == frozen["expiry_utc"] and artifact.get("name") == frozen["artifact_name"], "artifact")
        self.journal.save()

    def gate(self, tag=False):
        self.prepared.source_check()
        budget_value(self.raw, self.clock.now(), self.prepared.plan)
        self.check_refs(tag)
        require(self.clock.monotonic() < self.deadline, "deadline")
        # The GET itself can consume the remaining resource age.
        budget_value(self.raw, self.clock.now(), self.prepared.plan)

    def post(self, stage, path, body, allowed=(201,)):
        require(stage in STAGES and stage not in self.state["posts_attempted"], "post-already-attempted")
        self.gate(tag=stage == "dispatch")
        self.state["stage"] = stage
        self.state["posts_attempted"].append(stage)
        self.state["uncertain_post"] = stage
        self.journal.save()  # Durable intent BEFORE sending anything.
        require(self.clock.monotonic() < self.deadline, "deadline")
        budget_value(self.raw, self.clock.now(), self.prepared.plan)
        status, value = self.api.request("POST", ROOT + path, body, allowed=allowed)
        require(self.clock.monotonic() < self.deadline, "deadline")
        return status, value

    def confirmed(self, stage):
        self.state["posts_confirmed"].append(stage)
        self.state["uncertain_post"] = None
        self.journal.save()

    def install(self):
        expected_blob = git_blob_sha(self.rendered)
        _, blob = self.post("blob", "/git/blobs", {"content": base64.b64encode(self.rendered).decode(), "encoding": "base64"})
        require(blob.get("sha") == expected_blob, "blob")
        require(blob_content(self.get("/git/blobs/" + expected_blob), expected_blob) == self.rendered, "blob")
        self.state["installed_blob"] = expected_blob
        self.confirmed("blob")
        _, tree = self.post("tree", "/git/trees", {"base_tree": BASE_TREE, "tree": [{"path": PREPARED_PATH, "mode": "100644", "type": "blob", "sha": expected_blob}]})
        tree_sha = tree.get("sha")
        require(full_sha(tree_sha), "tree")
        entries = tree_entries(self.get("/git/trees/" + tree_sha + "?recursive=1"), tree_sha)
        require(set(entries) == set(self.base_entries) and entries[PREPARED_PATH] == ("100644", "blob", expected_blob), "tree")
        for path in entries:
            if path in {".github", ".github/workflows"}:
                require(entries[path][:2] == self.base_entries[path][:2] == ("040000", "tree"), "tree")
            elif path != PREPARED_PATH:
                require(entries[path] == self.base_entries[path], "tree")
        self.state["installed_tree"] = tree_sha
        self.confirmed("tree")
        _, commit = self.post("commit", "/git/commits", {"message": "Prepare one isolated shipping observation QA entry", "tree": tree_sha, "parents": [BASE_COMMIT]})
        commit_sha = commit.get("sha")
        require(full_sha(commit_sha), "commit")
        value = self.get("/git/commits/" + commit_sha)
        require(value.get("sha") == commit_sha and value.get("tree", {}).get("sha") == tree_sha and [p.get("sha") for p in value.get("parents", [])] == [BASE_COMMIT], "commit")
        self.state["installed_commit"] = commit_sha
        self.confirmed("commit")
        _, ref = self.post("tag", "/git/refs", {"ref": TAG_REF, "sha": commit_sha})
        require(ref.get("ref") == TAG_REF and ref.get("object", {}).get("type") == "commit" and ref["object"].get("sha") == commit_sha, "tag")
        value = self.get("/git/ref/tags/" + TAG)
        require(value.get("ref") == TAG_REF and value.get("object", {}).get("type") == "commit" and value["object"].get("sha") == commit_sha, "tag")
        self.check_refs(tag=True)
        self.confirmed("tag")

    def dispatch(self):
        self.registration()
        self.empty_runs("branch=" + self.ref_name)
        for status in ACTIVE:
            self.empty_runs("status=" + status)
        self.state["dispatch_started_utc"] = self.clock.now().isoformat()
        try:
            status, value = self.post("dispatch", f"/actions/workflows/{WORKFLOW_ID}/dispatches", {"ref": self.ref_name, "inputs": self.dispatch_inputs()}, allowed=(200, 204))
            if status == 200:
                run_id = value.get("workflow_run_id")
                require(type(run_id) is int and run_id > 0 and value.get("run_url") == "https://api.github.com" + ROOT + f"/actions/runs/{run_id}" and value.get("html_url") == f"https://github.com/{REPO}/actions/runs/{run_id}", "dispatch-response")
                self.state["run_id"] = run_id
                self.confirmed("dispatch")
            self.state["dispatch_http_status"] = status
        except (ApiFailure, Blocked) as error:
            if "dispatch" not in self.state["posts_attempted"]:
                raise
            if isinstance(error, ApiFailure):
                self.state["dispatch_http_status"] = error.status
                if error.status in {400, 401, 403, 404, 409, 422}:
                    self.state["dispatch_definitively_rejected"] = True
                    self.state["uncertain_post"] = None
                    raise
            # Outcome may be unknown. Only GET discovery/observation follows.
            self.state["status"] = "uncertain"
            self.journal.save()
        self.observe()

    def dispatch_inputs(self):
        return {}

    def check_run(self, run):
        require(type(run.get("id")) is int and run["id"] > 0 and type(run.get("workflow_id")) is int and run["workflow_id"] == WORKFLOW_ID and type(run.get("run_attempt")) is int and run["run_attempt"] == 1 and run.get("head_sha") == self.state["installed_commit"] and run.get("head_branch") == self.ref_name and run.get("event") == "workflow_dispatch" and run.get("path") in {PREPARED_PATH, PREPARED_PATH + "@" + self.ref_full}, "run-identity")
        for actor in (run.get("actor", {}), run.get("triggering_actor", {})):
            require(type(actor.get("id")) is int and actor["id"] == OWNER_ID and actor.get("login") == OWNER, "run-identity")
        for repo in (run.get("repository", {}), run.get("head_repository", {})):
            require(repo.get("full_name") == REPO, "run-identity")
        try:
            created = dt.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
            started = dt.datetime.fromisoformat(self.state["dispatch_started_utc"])
            require(created >= started - dt.timedelta(seconds=1), "run-identity")
        except (KeyError, ValueError, TypeError):
            raise Blocked("run-identity") from None
        require(self.state["run_id"] in {None, run["id"]}, "run-switch")

    def observe(self):
        self.state["stage"] = "observe"
        self.state["observed_goal_workflow_succeeded"] = False
        while self.clock.monotonic() < self.deadline:
            self.check_refs(tag=True)
            listing = self.get(f"/actions/workflows/{WORKFLOW_ID}/runs?head_sha={self.state['installed_commit']}&event=workflow_dispatch&per_page=100&page=1")
            require(type(listing.get("total_count")) is int and listing["total_count"] == len(listing.get("workflow_runs", [])) and listing["total_count"] <= 1, "ambiguous-runs")
            if listing["total_count"] == 0:
                if self.state["run_id"] is not None:
                    # The returned run ID remains fixed while the list index catches up.
                    self.check_run(self.get(f"/actions/runs/{self.state['run_id']}"))
                self.clock.sleep(10)
                continue
            run = listing["workflow_runs"][0]
            self.check_run(run)
            self.state["run_id"] = run["id"]
            run = self.get(f"/actions/runs/{run['id']}")
            self.check_run(run)
            require(run.get("status") in {*ACTIVE, "completed"}, "run-status")
            self.state["status"] = "observing"
            self.journal.save()
            if run["status"] == "completed":
                jobs = self.get(f"/actions/runs/{run['id']}/attempts/1/jobs?per_page=100&page=1")
                require(type(jobs.get("total_count")) is int and jobs["total_count"] == 1 and len(jobs.get("jobs", [])) == 1, "jobs")
                job = jobs["jobs"][0]
                require(type(job.get("run_id")) is int and job["run_id"] == run["id"] and job.get("name") == "observed_unqualified" and job.get("status") == "completed" and "windows-2025" in job.get("labels", []), "jobs")
                steps = job.get("steps", [])
                checks = {s.get("name"): s.get("conclusion") for s in steps}
                goal = checks.get("Check observed diagnostic goal without changing functional acceptance") == "success"
                safe = checks.get("Select the one bounded generated safe summary") == "success"
                diagnostic = checks.get("Shipping observation; functional result remains unqualified") == "success"
                conclusion = run.get("conclusion")
                require(conclusion in {"success", "failure", "cancelled", "timed_out", "action_required", "neutral", "skipped", "stale"}, "run-status")
                final = self.get(f"/actions/workflows/{WORKFLOW_ID}/runs?head_sha={self.state['installed_commit']}&event=workflow_dispatch&per_page=100&page=1")
                require(type(final.get("total_count")) is int and final["total_count"] == 1 and len(final.get("workflow_runs", [])) == 1, "ambiguous-runs")
                self.check_run(final["workflow_runs"][0])
                require(final["workflow_runs"][0].get("status") == "completed" and final["workflow_runs"][0].get("conclusion") == conclusion, "run-status")
                self.check_refs(tag=True)
                self.state.update(status="completed", workflow_conclusion=conclusion,
                                  observed_goal_workflow_succeeded=conclusion == job.get("conclusion") == "success" and diagnostic and goal and safe and self.extra_observation_gate(checks))
                if "dispatch" not in self.state["posts_confirmed"]:
                    self.confirmed("dispatch")  # Unique run proves uncertain dispatch accepted.
                self.journal.save()
                return
            self.clock.sleep(10)
        raise Blocked("observation-deadline")

    def extra_observation_gate(self, checks):
        return True


def coordinate(prepared, budget_raw, api, receipt, *, confirmed=False, clock=None):
    state = initial_state(prepared)
    journal = Journal(receipt, state)
    try:
        require(confirmed is True, "approval")
        worker = Coordinator(prepared, budget_raw, api, journal, clock)
        worker.preflight()
        worker.install()
        worker.dispatch()
    except Exception as error:
        state["status"] = "uncertain" if state["uncertain_post"] else "blocked"
        state["failure"] = str(error) if isinstance(error, Blocked) else "operation"
        if isinstance(error, ApiFailure):
            state["http_status"] = error.status
        journal.save()
    finally:
        journal.close()
    return state


def resume_observation(prepared, api, receipt, *, clock=None):
    """A stopped process can only GET; never create objects/ref or dispatch again."""
    prepared.source_check()
    journal = Journal.read_only_resume(receipt)
    try:
        state = validate_resume_state(journal.state, prepared)
        journal.state = state
        worker = Coordinator(prepared, b"", api, journal, clock)
        try:
            worker.observe()
        except Exception as error:
            state["status"] = "uncertain" if state.get("uncertain_post") else "blocked"
            state["failure"] = str(error) if isinstance(error, Blocked) else "operation"
            journal.save()
    finally:
        journal.close()
    return state


def validate_resume_state(value, prepared, *, expected_state=None, stages=STAGES, extra_hashes=(), extra_failures=()):
    """Validate every stored public field before any GET, save or stdout."""
    base = initial_state(prepared) if expected_state is None else expected_state
    hashes = {"budget_raw_sha256", "admission_sha256", "rendered_workflow_sha256", "old_refs_sha256", *extra_hashes}
    required = set(base) | hashes | {"checked_utc", "dispatch_started_utc"}
    optional = {"failure", "http_status", "dispatch_http_status", "dispatch_definitively_rejected"}
    require(isinstance(value, dict) and required <= set(value) <= required | optional, "journal")
    ref_keys = {"tag"} if "tag" in base else {"ref_type", "ref_name", "ref"}
    for key in {"schema", "source_commit", "source_tree", "material_commit", "template_sha256", "workflow_id"} | ref_keys:
        require(type(value[key]) is type(base[key]) and value[key] == base[key], "journal")
    for key in {"installed_commit", "installed_tree", "installed_blob"}:
        require(full_sha(value[key]), "journal")
    for key in hashes:
        require(isinstance(value[key], str) and re.fullmatch(r"[0-9a-f]{64}", value[key]) is not None, "journal")
    require(value["posts_attempted"] == list(stages) and isinstance(value["posts_confirmed"], list) and value["posts_confirmed"] == list(stages)[:len(value["posts_confirmed"])], "journal")
    require(value["run_id"] is None or type(value["run_id"]) is int and value["run_id"] > 0, "journal")
    require(value["uncertain_post"] in {None, "dispatch"} and value["stage"] in {"dispatch", "observe"} and value["status"] in {"prepared", "uncertain", "blocked", "observing", "completed"}, "journal")
    require(value["workflow_conclusion"] in {None, "success", "failure", "cancelled", "timed_out", "action_required", "neutral", "skipped", "stale"}, "journal")
    for key in {"main_and_old_refs_unchanged", "observed_goal_workflow_succeeded", "functional_passed", "formal_trust_acceptance_qualified", "release_qualified"}:
        require(type(value[key]) is bool, "journal")
    require(all(value[k] is False for k in ("functional_passed", "formal_trust_acceptance_qualified", "release_qualified")), "journal")
    for key in {"http_status", "dispatch_http_status"} & set(value):
        require(value[key] is None or type(value[key]) is int and 100 <= value[key] <= 599, "journal")
    require(value.get("dispatch_http_status") not in {400, 401, 403, 404, 409, 422}, "dispatch-rejected")
    require("dispatch_definitively_rejected" not in value or value["dispatch_definitively_rejected"] is False, "dispatch-rejected")
    if "failure" in value:
        require(value["failure"] in {"api", "operation", "deadline", "observation-deadline", "refs-drift", "main-drift", "run-identity", "run-switch", "run-disappeared", "run-status", "jobs", "ambiguous-runs", "dispatch-response", *extra_failures}, "journal")
    require(isinstance(value["checked_utc"], str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value["checked_utc"]) is not None, "journal")
    require(isinstance(value["dispatch_started_utc"], str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?\+00:00", value["dispatch_started_utc"]) is not None, "journal")
    try:
        checked = dt.datetime.fromisoformat(value["checked_utc"].replace("Z", "+00:00"))
        started = dt.datetime.fromisoformat(value["dispatch_started_utc"])
        require(0 <= (started - checked).total_seconds() <= 300, "journal")
    except ValueError:
        raise Blocked("journal") from None
    result = dict(value)
    result.pop("failure", None)
    result.pop("http_status", None)
    return result


STATIC_PLAN_SHA256 = "6882e0ee98d3c37c2983c795b041eecc1d1c93707a2645b29bd3017a7ab7d109"
STATIC_TEMPLATE_SHA256 = "60420f310742427f9307afe0d758fad8c75c3f8985429539e09e9a4ed2d4734c"
BRANCH = "qa-shipping-observed-unqualified-20261007-v10"
BRANCH_REF = "refs/heads/" + BRANCH
DISPATCH_CONFIRM = "DISPATCH ONE INSTALLED QA BRANCH ONCE"
DISPATCH_SCHEMA = "costflow.shipping_observation_dispatch.v2"


def prepare_static(source_commit, source_tree):
    root = cloud_dev.ROOT / "scripts/qa/shipping-observation"
    try:
        plan_raw = (root / "dispatch-plan.json").read_bytes()
        template = (root / "signing-shipping-dispatch-only.yml").read_bytes()
        engine = (cloud_dev.ROOT / "scripts/cloud_shipping_admission.py").read_bytes()
    except OSError:
        raise Blocked("material") from None
    require(sha256(plan_raw) == STATIC_PLAN_SHA256 and sha256(template) == STATIC_TEMPLATE_SHA256, "material")
    plan = decode_json(plan_raw)
    require(sha256(engine) == plan["admission_engine"]["sha256"], "material")
    require(plan["schema"] == "costflow.shipping_observation_dispatch_plan.v2"
            and plan["template"]["registered_workflow_id"] == WORKFLOW_ID and plan["template"]["destination_path"] == PREPARED_PATH
            and plan["template"]["ref_type"] == "branch" and plan["template"]["ref_name"] == BRANCH
            and plan["template"]["ref"] == BRANCH_REF, "material")
    workflow = yaml.load(template, Loader=yaml.BaseLoader)
    names = set(plan["dispatch_inputs"])
    require(names == {"resource_admission_json", "resource_admission_sha256"}
            and workflow["on"] == {"workflow_dispatch": {"inputs": {n: {"required": "true", "type": "string"} for n in names}}}, "material")
    gate = workflow["jobs"]["observed_unqualified"]["steps"][0]
    require(gate["env"]["RESOURCE_ADMISSION_JSON"] == "${{ inputs.resource_admission_json }}"
            and gate["env"]["RESOURCE_ADMISSION_SHA256"] == "${{ inputs.resource_admission_sha256 }}"
            and decode_json(gate["env"]["COSTFLOW_ADMISSION_POLICY_JSON"]) == plan["admission_policy"], "material")
    embedded = re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", gate["run"])
    require(embedded is not None and base64.b64decode(embedded[1], validate=True) == engine
            and "${{" not in gate["run"], "material")
    prepared = Prepared(source_commit, source_tree, plan, template)
    prepared.source_check()
    return prepared


def static_budget_value(raw, now, prepared):
    try:
        return cloud_shipping_admission.validate(raw, now, prepared.plan["admission_policy"])
    except cloud_shipping_admission.AdmissionError as error:
        raise Blocked(str(error)) from None


def dispatch_state(prepared):
    state = initial_state(prepared)
    state.pop("tag")
    state.update(schema=DISPATCH_SCHEMA, material_commit=prepared.source_commit,
                 template_sha256=STATIC_TEMPLATE_SHA256, ref_type="branch", ref_name=BRANCH, ref=BRANCH_REF)
    return state


def installation_value(raw, prepared):
    require(isinstance(raw, bytes) and len(raw) <= 8192, "installation")
    value = decode_json(raw)
    expected = {"schema": "costflow.shipping_observation_installation.v2", "repository": REPO,
                "workflow_id": WORKFLOW_ID, "ref_type": "branch", "ref_name": BRANCH, "ref": BRANCH_REF,
                "base_commit": BASE_COMMIT, "base_tree": BASE_TREE,
                "source_commit": prepared.source_commit, "source_tree": prepared.source_tree,
                "template_sha256": STATIC_TEMPLATE_SHA256, "owner_reviewed": True,
                "input_registration_one_attempt_approved": True}
    variable = {"installed_commit", "installed_tree", "installed_blob", "old_refs_sha256"}
    require(isinstance(value, dict) and set(value) == set(expected) | variable, "installation")
    for key, expected_value in expected.items():
        require(type(value[key]) is type(expected_value) and value[key] == expected_value, "installation")
    require(all(full_sha(value[k]) for k in variable - {"old_refs_sha256"})
            and re.fullmatch(r"[0-9a-f]{64}", str(value["old_refs_sha256"]))
            and value["installed_blob"] == git_blob_sha(prepared.template), "installation")
    return value


class ControlApi:
    """Actions/Metadata control; Git requests and every other POST are refused."""

    def __init__(self, api):
        self.api = api

    def request(self, method, path, body=None, allowed=(200,)):
        require(method == "POST" and path == ROOT + f"/actions/workflows/{WORKFLOW_ID}/dispatches"
                or method == "GET" and (path in {"/user", ROOT} or path.startswith(ROOT + "/actions/")), "control-api-path")
        return self.api.request(method, path, body, allowed=allowed)


class ReadOnlyPreflightApi:
    """Explicit Contents-read prerequisite; never grants permission or writes Git."""

    def __init__(self, api):
        self.api = api

    def request(self, method, path, body=None, allowed=(200,)):
        require(method == "GET" and body is None and path.startswith(ROOT + "/git/"), "git-read-path")
        try:
            return self.api.request(method, path, allowed=allowed)
        except ApiFailure as error:
            failure = ApiFailure(error.status)
            failure.args = ("git-read-unavailable",)
            raise failure from None


class DispatchCoordinator(Coordinator):
    ref_name = BRANCH
    ref_full = BRANCH_REF
    forbidden_ref = "refs/tags/" + BRANCH

    def __init__(self, prepared, budget_raw, api, journal, clock=None, *, git_api):
        require(isinstance(git_api, ReadOnlyPreflightApi), "git-read-adapter-required")
        super().__init__(prepared, budget_raw, ControlApi(api), journal, clock)
        self.git_api = git_api

    def get(self, suffix, *, root=ROOT, allowed=(200,)):
        if root == ROOT and suffix.startswith("/git/"):
            require(self.clock.monotonic() < self.deadline, "deadline")
            _, value = self.git_api.request("GET", root + suffix, allowed=allowed)
            require(self.clock.monotonic() < self.deadline, "deadline")
            return value
        return super().get(suffix, root=root, allowed=allowed)

    def preflight(self):
        self.prepared.source_check()
        budget = static_budget_value(self.raw, self.clock.now(), self.prepared)
        self.state.update(budget_raw_sha256=sha256(self.raw), admission_sha256=sha256(self.raw),
                          checked_utc=budget["checked_utc"], rendered_workflow_sha256=STATIC_TEMPLATE_SHA256,
                          admission_ledger_sha256=sha256(json.dumps(budget["reservation_ledger"], sort_keys=True, separators=(",", ":")).encode()))
        actor = self.get("", root="/user")
        require(type(actor.get("id")) is int and actor["id"] == OWNER_ID and actor.get("login") == OWNER, "actor")
        self.registration()
        base = self.get("/git/commits/" + BASE_COMMIT)
        require(base.get("sha") == BASE_COMMIT and base.get("tree", {}).get("sha") == BASE_TREE, "base")
        original = tree_entries(self.get("/git/trees/" + BASE_TREE + "?recursive=1"), BASE_TREE)
        paths = {p for p in original if p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml"))}
        require(paths == {FIXED_PATH, PREPARED_PATH}, "workflow-closure")
        for path in sorted(paths):
            mode, kind, sha = original[path]
            require((mode, kind) == ("100644", "blob"), "workflow-closure")
            workflow = yaml.load(blob_content(self.get("/git/blobs/" + sha), sha), Loader=yaml.BaseLoader)
            events = workflow.get("on") if isinstance(workflow, dict) else None
            require(events == "workflow_dispatch" or isinstance(events, dict) and set(events) == {"workflow_dispatch"}, "workflow-closure")
            if path == PREPARED_PATH:
                guards = [str(j.get("if", "")).strip().removeprefix("${{").removesuffix("}}").strip() for j in workflow.get("jobs", {}).values()]
                require(guards and all((g == "false" or g.startswith("false &&")) and "||" not in g for g in guards), "prepared-guard")
        commit = self.get("/git/commits/" + self.state["installed_commit"])
        require(commit.get("sha") == self.state["installed_commit"] and commit.get("tree", {}).get("sha") == self.state["installed_tree"]
                and [p.get("sha") for p in commit.get("parents", [])] == [BASE_COMMIT], "installation")
        installed = tree_entries(self.get("/git/trees/" + self.state["installed_tree"] + "?recursive=1"), self.state["installed_tree"])
        require(set(installed) == set(original) and installed[PREPARED_PATH] == ("100644", "blob", self.state["installed_blob"]), "installation")
        for path in original:
            if path in {".github", ".github/workflows"}:
                require(installed[path][:2] == original[path][:2] == ("040000", "tree"), "installation")
            elif path != PREPARED_PATH:
                require(installed[path] == original[path], "installation")
        require(blob_content(self.get("/git/blobs/" + self.state["installed_blob"]), self.state["installed_blob"]) == self.prepared.template, "installation")
        self.check_refs(tag=True)  # Always live; the owner binding cannot replace this GET.
        self.empty_runs("branch=" + BRANCH)
        for status in ACTIVE:
            self.empty_runs("status=" + status)
        artifact = self.get("/actions/artifacts/11406935685")
        frozen = self.prepared.plan["frozen_existing_inputs"]["artifact"]
        require(type(artifact.get("id")) is int and artifact["id"] == frozen["artifact_id"] and artifact.get("expired") is False
                and artifact.get("expires_at") == frozen["expiry_utc"] and artifact.get("name") == frozen["artifact_name"], "artifact")
        self.journal.save()

    def install(self):
        raise Blocked("owner-installation-required")

    def gate(self, tag=False):
        self.prepared.source_check()
        static_budget_value(self.raw, self.clock.now(), self.prepared)
        self.check_refs(tag=True)
        require(self.clock.monotonic() < self.deadline, "deadline")
        static_budget_value(self.raw, self.clock.now(), self.prepared)

    def post(self, stage, path, body, allowed=(200, 204)):
        require(stage == "dispatch" and path == f"/actions/workflows/{WORKFLOW_ID}/dispatches"
                and not self.state["posts_attempted"], "post-already-attempted")
        self.gate(tag=True)
        self.state.update(stage="dispatch", uncertain_post="dispatch")
        self.state["posts_attempted"].append("dispatch")
        self.journal.save()
        require(self.clock.monotonic() < self.deadline, "deadline")
        static_budget_value(self.raw, self.clock.now(), self.prepared)
        result = self.api.request("POST", ROOT + path, body, allowed=allowed)
        require(self.clock.monotonic() < self.deadline, "deadline")
        return result

    def dispatch_inputs(self):
        return {"resource_admission_json": self.raw.decode("utf-8"), "resource_admission_sha256": sha256(self.raw)}

    def extra_observation_gate(self, checks):
        return checks.get("Original clock and externally reviewed free resource admission") == "success"


def dispatch_installed(prepared, budget_raw, installation_raw, api, receipt, *, git_api, confirmed=False, clock=None):
    state = dispatch_state(prepared)
    journal = Journal(receipt, state)
    try:
        require(confirmed is True, "approval")
        binding = installation_value(installation_raw, prepared)
        state.update({k: binding[k] for k in {"installed_commit", "installed_tree", "installed_blob", "old_refs_sha256"}})
        worker = DispatchCoordinator(prepared, budget_raw, api, journal, clock, git_api=git_api)
        worker.preflight()
        worker.dispatch()
    except Exception as error:
        state["status"] = "uncertain" if state["uncertain_post"] else "blocked"
        state["failure"] = str(error) if isinstance(error, Blocked) else "operation"
        if isinstance(error, ApiFailure):
            state["http_status"] = error.status
        journal.save()
    finally:
        journal.close()
    return state


def resume_dispatch(prepared, api, receipt, *, git_api, clock=None):
    prepared.source_check()
    journal = Journal.read_only_resume(receipt)
    try:
        state = validate_resume_state(journal.state, prepared, expected_state=dispatch_state(prepared),
                                      stages=("dispatch",), extra_hashes=("admission_ledger_sha256",),
                                      extra_failures=("git-read-unavailable",))
        journal.state = state
        worker = DispatchCoordinator(prepared, b"", api, journal, clock, git_api=git_api)
        try:
            worker.observe()
        except Exception as error:
            state["status"] = "uncertain" if state["uncertain_post"] else "blocked"
            state["failure"] = str(error) if isinstance(error, Blocked) else "operation"
            journal.save()
    finally:
        journal.close()
    return state


def static_main(args):
    prepared = prepare_static(args.source_commit, args.source_tree)
    if not args.apply and not args.observe_only:
        state = dispatch_state(prepared)
        state.update(offline_prepared=True, network_requests=0, ready_for_fresh_budget=False,
                     prerequisites=["owner static installation and binding", "live Signing Contents-read preflight",
                                    "owner approval of unproven branch input registration", "fresh official usage and reservation ledger",
                                    "existing runner Python >=3.11 for standalone first-step admission"])
        return state
    require(args.receipt is not None and not (args.apply and args.observe_only), "approval")
    if args.observe_only:
        api = GitHubApi(os.environ.get("GITHUB_TOKEN"))
        return resume_dispatch(prepared, api, args.receipt, git_api=ReadOnlyPreflightApi(api))
    require(args.confirm == DISPATCH_CONFIRM and args.installation is not None and args.budget is not None, "approval")
    with args.installation.open("rb") as source:
        binding = source.read(8193)
    installation_value(binding, prepared)
    with args.budget.open("rb") as source:
        raw = source.read(8193)
    static_budget_value(raw, Clock.now(), prepared)
    # No additional credential is discovered; current Actions-only tokens fail Git GET closed.
    api = GitHubApi(os.environ.get("GITHUB_TOKEN"))
    return dispatch_installed(prepared, raw, binding, api, args.receipt,
                              git_api=ReadOnlyPreflightApi(api), confirmed=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--budget", type=Path)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--confirm")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--observe-only", action="store_true")
    parser.add_argument("--dispatch-only", action="store_true")
    parser.add_argument("--installation", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.dispatch_only:
            result = static_main(args)
            print(json.dumps(result, sort_keys=True))
            return 0 if result.get("offline_prepared") or result["status"] == "completed" and result["observed_goal_workflow_succeeded"] else 1
        require(not args.apply, "owner-installation-required-use-dispatch-only")
        require(not args.observe_only, "legacy-tag-observation-retired-use-dispatch-only")
        prepared = prepare(args.source_commit, args.source_tree)
        if args.observe_only:
            require(not args.apply and args.receipt is not None, "approval")
            result = resume_observation(prepared, GitHubApi(os.environ.get("GITHUB_TOKEN")), args.receipt)
            print(json.dumps(result, sort_keys=True))
            return 0 if result["status"] == "completed" and result["observed_goal_workflow_succeeded"] else 1
        if not args.apply:
            result = initial_state(prepared)
            result.update(ready_for_fresh_budget=False, legacy_apply_retired=True, use_dispatch_only=True,
                          network_requests=0, budget_fields=list(prepared.plan["resource_admission_required_schema"]) + ["official_billable_usd", "official_budget_usd", "official_stop_usage", "unledgered_conservative_reserve_units_kept", "this_observation_units_reserved_once"])
            print(json.dumps(result, sort_keys=True))
            return 0
        require(args.confirm == CONFIRM and args.budget is not None and args.receipt is not None, "approval")
        with args.budget.open("rb") as source:
            raw = source.read(8193)
        budget_value(raw, Clock.now(), prepared.plan)
        # No environment credential access until all offline gates pass.
        api = GitHubApi(os.environ.get("GITHUB_TOKEN"))
        result = coordinate(prepared, raw, api, args.receipt, confirmed=True)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "completed" and result["observed_goal_workflow_succeeded"] else 1
    except Exception as error:
        print(json.dumps({"schema": DISPATCH_SCHEMA if args.dispatch_only else SCHEMA, "status": "blocked",
                          "failure": str(error) if isinstance(error, Blocked) else "operation",
                          "functional_passed": False, "formal_trust_acceptance_qualified": False, "release_qualified": False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
