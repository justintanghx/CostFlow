"""Owner-local fixed entry installation. Check reads registration; Install is explicit.

No secret values, token creation, grants, workflow dispatch, CI or release calls.
Package is offline. All API paths are fixed to the Signing repository on github.com.
"""

from __future__ import annotations

import argparse
import ast
import base64
import copy
import datetime as dt
import email.utils
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_fixed_signing_installation as carrier

REPO = "justintanghx/CostFlow-Signing"
PREFIX = "repos/" + REPO
TAG = "costflow-signing-fixed-v1"
REBIND_TAG = "costflow-signing-fixed-v5"
PRESERVED_TAGS = tuple("costflow-signing-fixed-v" + str(n) for n in range(1, 5))
WORKFLOW = carrier.WORKFLOW
VARIABLES = ("COSTFLOW_FIXED_WORKFLOW_SHA", "COSTFLOW_FIXED_AUTHORITY_JSON",
             "COSTFLOW_FIXED_AUTHORITY_SHA256", "COSTFLOW_FIXED_AUTHORIZATION_BATCH")
SECRETS = {"COSTFLOW_FIXED_SOURCE_READ_TOKEN", "COSTFLOW_SIGNING_LEAF_PFX_B64",
           "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD"}
Error = carrier.PackageError
require = carrier.require
encoded = carrier.encoded
sha256 = carrier.sha256


def object_id(kind, data):
    return hashlib.sha1(kind.encode() + b" " + str(len(data)).encode() + b"\0" + data).hexdigest()


def tree_id(entries):
    """Reconstruct a Git tree from full recursive leaf metadata; preserve other files."""
    root = {}
    for path, entry in entries.items():
        require(isinstance(path, str) and not path.startswith("/") and "\0" not in path
                and all(part not in {"", ".", ".."} for part in path.split("/")), "INSTALL_PATH")
        node = root
        parts = path.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            require(isinstance(node, dict), "INSTALL_TREE_COLLISION")
        require(parts[-1] not in node, "INSTALL_TREE_COLLISION")
        require(entry["mode"] in {"100644", "100755", "120000", "160000"}
                and re.fullmatch(r"[0-9a-f]{40}", entry["sha"]), "INSTALL_TREE_ENTRY")
        node[parts[-1]] = (entry["mode"], entry["sha"])

    def walk(node):
        rows = []
        for name, item in node.items():
            mode, oid = ("40000", walk(item)) if isinstance(item, dict) else item
            rows.append((name.encode() + (b"/" if mode == "40000" else b""),
                         mode.encode() + b" " + name.encode() + b"\0" + bytes.fromhex(oid)))
        return object_id("tree", b"".join(data for _, data in sorted(rows)))
    return walk(root)


def commit_identity(tree, parent, date):
    parsed = dt.datetime.strptime(date, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    identity = f"CostFlow owner <justintanghx@users.noreply.github.com> {int(parsed.timestamp())} +0000"
    message = "Install reviewed fixed internal signing entry\n"
    raw = f"tree {tree}\nparent {parent}\nauthor {identity}\ncommitter {identity}\n\n{message}".encode()
    person = {"name": "CostFlow owner", "email": "justintanghx@users.noreply.github.com", "date": date}
    return object_id("commit", raw), {"tree": tree, "parents": [parent], "message": message,
                                       "author": person, "committer": person}


def new_directory(path):
    carrier._ordinary_path(path)
    require(not path.exists() and path.parent.is_dir(), "INSTALL_OUTPUT_EXISTS_OR_PARENT")
    path.mkdir(mode=0o700)


def write(path, data):
    with path.open("xb") as stream:
        path.chmod(0o600)
        stream.write(data)


def package(repo, commit, tree, output):
    """Exact 37-file enabled overlay; original CostFlow workflow stays disabled."""
    carrier._ordinary_path(repo)
    carrier._ordinary_path(output)
    require(repo.is_dir() and not output.is_relative_to(repo.resolve()), "INSTALL_OUTPUT_INSIDE_SOURCE")
    require(Path(carrier._git(repo, "rev-parse", "--show-toplevel").decode().strip()).resolve() == repo.resolve(),
            "INSTALL_REPOSITORY_ROOT")
    require(re.fullmatch(r"[0-9a-f]{40}", commit or "") and re.fullmatch(r"[0-9a-f]{40}", tree or ""), "INSTALL_EXACT_SOURCE_ID")
    require(carrier._git(repo, "rev-parse", "HEAD").decode().strip() == commit
            and carrier._git(repo, "rev-parse", "HEAD^{tree}").decode().strip() == tree
            and carrier._git(repo, "status", "--porcelain=v1", "--untracked-files=all") == b"", "INSTALL_SOURCE_STALE_OR_DIRTY")
    new_directory(output)
    carrier.build_package(repo, commit, tree, output / "disabled-carrier")
    files = {name: carrier._blob(repo, commit, name) for name in sorted(carrier.FILES)}
    files[WORKFLOW] = carrier._blob(repo, commit, "scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml")
    policy = carrier._json(files["scripts/cloud_fixed_signing_policy.json"])
    policy["execution_enabled"] = True
    policy["authorizations"] = dict.fromkeys(policy["authorizations"], True)
    files["scripts/cloud_fixed_signing_policy.json"] = encoded(policy)
    require(b"false && github.repository" not in files[WORKFLOW]
            and b"timeout-minutes: 30" in files[WORKFLOW], "INSTALL_ENABLED_TEMPLATE")
    manifest = {"schema": "costflow.fixed_signing_enabled_candidate.v1", "source": {"commit": commit, "tree": tree},
                "repository": REPO, "tag": TAG, "native_qualified": False,
                "files": [{"path": p, "bytes": len(data), "sha256": sha256(data),
                           "git_blob": object_id("blob", data), "mode": "100644"} for p, data in files.items()]}
    with zipfile.ZipFile(output / "fixed-signing-enabled.zip", "x", compression=zipfile.ZIP_STORED) as archive:
        for path, data in files.items():
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    (output / "fixed-signing-enabled.zip").chmod(0o600)
    manifest["archive_sha256"] = sha256((output / "fixed-signing-enabled.zip").read_bytes())
    write(output / "candidate-manifest.json", encoded(manifest))
    return manifest


def read_package(path, expected):
    carrier._ordinary_path(path)
    raw = (path / "candidate-manifest.json").read_bytes()
    require(sha256(raw) == expected, "INSTALL_MANIFEST_HASH")
    manifest = carrier._json(raw)
    require(manifest["schema"] == "costflow.fixed_signing_enabled_candidate.v1" and manifest["repository"] == REPO
            and manifest["tag"] == TAG and manifest["native_qualified"] is False, "INSTALL_MANIFEST_SCOPE")
    archive = (path / "fixed-signing-enabled.zip").read_bytes()
    require(sha256(archive) == manifest["archive_sha256"], "INSTALL_ARCHIVE_HASH")
    import io
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        require(len(zipped.infolist()) == len(carrier.FILES) and set(zipped.namelist()) == set(carrier.FILES), "INSTALL_37_FILES")
        files = {name: zipped.read(name) for name in sorted(carrier.FILES)}
    require(len(manifest["files"]) == len(files) and {r["path"] for r in manifest["files"]} == set(files), "INSTALL_MANIFEST_FILES")
    for row in manifest["files"]:
        data = files[row["path"]]
        require(row == {"path": row["path"], "bytes": len(data), "sha256": sha256(data),
                        "git_blob": object_id("blob", data), "mode": "100644"}, "INSTALL_PAYLOAD_HASH")
    return manifest, files


class GhError(Error):
    """Only fixed codes and locally constructed public API metadata escape."""
    def __init__(self, code, diagnostic):
        super().__init__(code)
        self.diagnostic = diagnostic


class Gh:
    """Existing owner gh authentication; two retries only for classified transient GETs.

    HTTP headers and stderr stay private. Writes, unknown CLI failures, 401/403/404,
    malformed responses and unclassified process timeouts never retry. A scheduling
    header requiring more than 60 seconds stops rather than retrying too early.
    """
    def __init__(self, mode="Check"):
        self.mode = mode if mode in {"Check", "Install", "RebindRead", "RebindTag", "RebindVariables"} else "Owner"
        self.sequence = 0
        self.last_api = None

    @staticmethod
    def endpoint(suffix):
        literals = {"": "repository", "/actions/workflows?per_page=100": "workflow-inventory",
                    "/actions/secrets?per_page=100": "secret-name-inventory",
                    "/git/ref/tags/" + TAG: "fixed-tag", "/git/blobs": "create-blob",
                    "/git/trees": "create-tree", "/git/commits": "create-commit",
                    "/actions/variables": "create-variable", "/git/refs": "create-ref"}
        literals.update({"/actions/variables/" + name: "fixed-variable" for name in VARIABLES})
        literals.update({"/git/ref/tags/" + name: "fixed-tag" for name in (*PRESERVED_TAGS, REBIND_TAG)})
        literals.update({"/actions/runs?status=" + state + "&per_page=100": "active-run-inventory"
                         for state in ("queued", "in_progress", "waiting", "requested", "pending")})
        if suffix in literals:
            return PREFIX + suffix, literals[suffix]
        for pattern, stage in ((r"/git/ref/heads/[A-Za-z0-9_%./-]+", "default-branch-ref"),
                               (r"/git/refs/heads/[A-Za-z0-9_%./-]+", "update-default-branch"),
                               (r"/git/commits/[0-9a-f]{40}", "base-commit"),
                               (r"/git/trees/[0-9a-f]{40}\?recursive=1", "base-tree"),
                               (r"/git/blobs/[0-9a-f]{40}", "workflow-or-attributes-blob")):
            if re.fullmatch(pattern, suffix):
                return PREFIX + suffix, stage
        return PREFIX + "/<unsupported>", "unsupported-endpoint"

    @staticmethod
    def status(raw, stderr):
        match = re.match(rb"HTTP/[12](?:\.[0-9]+)? ([1-5][0-9]{2})(?:[ \r\n]|$)", raw)
        reported = {int(value) for value in re.findall(rb"\(HTTP ([1-5][0-9]{2})\)", stderr)}
        return int(match[1]) if match else next(iter(reported), None) if len(reported) <= 1 else None

    @staticmethod
    def response(raw, stderr):
        """Parse gh's captured --include framing, not its private body or error text."""
        match = re.match(rb"HTTP/[12](?:\.[0-9]+)? ([1-5][0-9]{2})[^\r\n]*\r?\n", raw)
        status, headers, payload = None, {}, raw
        if match:
            status = int(match[1])
            separator = re.search(rb"\r?\n\r?\n", raw)
            if separator is None or separator.end() < match.end() or separator.start() > 65536:
                raise Error("INSTALL_API_RESPONSE_HEADERS")
            for line in raw[match.end():separator.start()].splitlines():
                name, colon, value = line.partition(b":")
                if not colon:
                    raise Error("INSTALL_API_RESPONSE_HEADERS")
                name = name.lower()
                if name in {b"retry-after", b"x-ratelimit-remaining", b"x-ratelimit-reset"}:
                    if name in headers or len(value) > 128:
                        headers[b"invalid-schedule"] = True
                    else:
                        headers[name] = value.strip()
            payload = raw[separator.end():]
        elif raw.startswith(b"HTTP/"):
            raise Error("INSTALL_API_RESPONSE_HEADERS")
        reported = {int(value) for value in re.findall(rb"\(HTTP ([1-5][0-9]{2})\)", stderr)}
        if len(reported) > 1 or status is not None and reported and reported != {status}:
            raise Error("INSTALL_API_RESPONSE_HEADERS")
        return status if status is not None else next(iter(reported), None), headers, payload

    @staticmethod
    def transport(stderr):
        # Require a Go HTTP error envelope on the fixed API host. Auth/config prose
        # or a word inside arbitrary stderr cannot establish transient transport.
        match = re.fullmatch(rb'(?:gh: )?(?:Get|Post|Patch|Put|Delete|Head) "https://api\.github\.com/[^"\r\n]*": ([^\r\n]+)', stderr.strip())
        if match is None:
            return "cli-failure-unclassified", False
        message = match[1]
        if re.fullmatch(rb"(?:dial|read|write) tcp [^\r\n]+: (?:i/o timeout|connection reset by peer|wsarecv: An existing connection was forcibly closed by the remote host\.)", message):
            return "transport-tcp-transient", True
        if message in {b"EOF", b"unexpected EOF", b"net/http: TLS handshake timeout",
                       b"context deadline exceeded", b"context deadline exceeded (Client.Timeout exceeded while awaiting headers)",
                       b"net/http: request canceled (Client.Timeout exceeded while awaiting headers)"}:
            return "transport-http-transient", True
        return "transport-unclassified", False

    @staticmethod
    def retry_delay(status, headers, attempt):
        require(not headers.get(b"invalid-schedule"), "INSTALL_API_RETRY_SCHEDULE")
        delay = 60 * 2 ** (attempt - 1) if status == 429 else 2 ** (attempt - 1)
        value = headers.get(b"retry-after")
        if value is not None:
            if re.fullmatch(rb"[0-9]+", value):
                delay = max(2 ** (attempt - 1), int(value))
            else:
                try:
                    date = email.utils.parsedate_to_datetime(value.decode("ascii"))
                    require(date.utcoffset() is not None, "INSTALL_API_RETRY_SCHEDULE")
                    delay = max(2 ** (attempt - 1), date.timestamp() - time.time())
                except (ValueError, TypeError, OverflowError) as error:
                    raise Error("INSTALL_API_RETRY_SCHEDULE") from error
        if headers.get(b"x-ratelimit-remaining") == b"0":
            reset = headers.get(b"x-ratelimit-reset", b"")
            require(re.fullmatch(rb"[0-9]+", reset), "INSTALL_API_RETRY_SCHEDULE")
            delay = max(delay, int(reset) - time.time())
        require(delay <= 60, "INSTALL_API_RETRY_WAIT_LIMIT")
        return delay

    def call(self, method, suffix, body=None, missing=False):
        self.sequence += 1
        endpoint, stage = self.endpoint(suffix)
        diagnostic = {"stage": self.mode + "." + stage, "method": method if method in {"GET", "POST", "PATCH"} else "unsupported",
                      "endpoint": endpoint, "sequence": self.sequence, "attempt": 1,
                      "http_status": None, "exit_code": None, "category": "request-validation"}
        def fail(code, category):
            diagnostic["category"] = category
            self.last_api = diagnostic.copy()
            raise GhError(code, diagnostic.copy())
        if method not in {"GET", "POST", "PATCH"} or not ((suffix == "" or suffix.startswith("/")) and ".." not in suffix and "#" not in suffix):
            fail("INSTALL_API_PATH", "request-scope-invalid")
        if method == "GET" and body is not None:
            fail("INSTALL_API_PATH", "get-body-forbidden")
        if stage == "unsupported-endpoint":
            fail("INSTALL_API_PATH", "endpoint-forbidden")
        if self.mode in {"RebindRead", "RebindTag", "RebindVariables"} and method != "GET":
            allowed = (self.mode == "RebindTag" and method == "POST"
                       and suffix in {"/git/blobs", "/git/trees", "/git/commits", "/git/refs"})
            allowed |= (self.mode == "RebindVariables" and method == "PATCH"
                        and suffix in {"/actions/variables/" + name for name in VARIABLES})
            if not allowed:
                fail("INSTALL_REBIND_WRITE_SCOPE", "write-forbidden")
            if suffix == "/git/refs" and (not isinstance(body, dict)
                    or set(body) != {"ref", "sha"} or body["ref"] != "refs/tags/" + REBIND_TAG
                    or not re.fullmatch(r"[0-9a-f]{40}", body.get("sha", ""))):
                fail("INSTALL_REBIND_WRITE_SCOPE", "ref-forbidden")
            if method == "PATCH" and (not isinstance(body, dict) or set(body) != {"name", "value"}
                    or body["name"] != suffix.rsplit("/", 1)[1] or type(body["value"]) is not str
                    or not 0 < len(body["value"].encode()) <= 8192):
                fail("INSTALL_REBIND_WRITE_SCOPE", "variable-body-forbidden")
        args = ["gh", "api", "--hostname", "github.com", "--method", method, "--include",
                "-H", "Accept: application/vnd.github+json", "-H", "X-GitHub-Api-Version: 2026-03-10", PREFIX + suffix]
        try:
            request = None if body is None else encoded(body)
        except (ValueError, TypeError):
            fail("INSTALL_API_REQUEST_JSON", "request-json-invalid")
        if body is not None:
            args += ["--input", "-"]
        env = os.environ.copy()
        env.pop("GH_DEBUG", None)
        for attempt in range(1, 4 if method == "GET" else 2):
            diagnostic.update(attempt=attempt, http_status=None, exit_code=None)
            try:
                result = subprocess.run(args, input=request, capture_output=True, check=False, timeout=45, env=env)
            except subprocess.TimeoutExpired as error:
                diagnostic["http_status"] = self.status(error.output or b"", error.stderr or b"")
                fail("INSTALL_API_PROCESS_TIMEOUT", "process-timeout-unclassified")
            except OSError:
                fail("INSTALL_API_PROCESS_START", "process-start-failed")
            except subprocess.SubprocessError:
                fail("INSTALL_API_PROCESS_FAILURE", "process-failed")
            diagnostic["exit_code"] = result.returncode
            diagnostic["http_status"] = self.status(result.stdout, result.stderr)
            try:
                status, headers, payload = self.response(result.stdout, result.stderr)
            except Error as error:
                fail(str(error), "response-headers-invalid")
            diagnostic["http_status"] = status
            if status == 404 and missing:
                diagnostic["category"] = "expected-missing"
                self.last_api = diagnostic.copy()
                return None
            if result.returncode == 0 and status is not None and 200 <= status < 300:
                if not payload.strip() and method != "GET":
                    value = {}
                else:
                    if not payload.strip():
                        fail("INSTALL_API_EMPTY_RESPONSE", "response-empty")
                    try:
                        value = carrier._json(payload)
                    except Error as error:
                        fail(str(error), "response-json-invalid")
                    except (ValueError, TypeError):
                        fail("INSTALL_API_JSON_RESPONSE", "response-json-invalid")
                diagnostic["category"] = "success"
                self.last_api = diagnostic.copy()
                return value
            if result.returncode == 0 and status is None:
                fail("INSTALL_API_RESPONSE_HEADERS", "response-status-missing")
            category, transient = self.transport(result.stderr)
            if result.returncode != 1:
                category, transient = "cli-failure-unclassified", False
            elif status is not None and 200 <= status < 300 and result.stderr.strip() in {b"EOF", b"unexpected EOF"}:
                category, transient = "transport-response-truncated", True
            if status is not None and status >= 300:
                category, transient = "http-error", status == 429 or 500 <= status <= 599
            diagnostic["category"] = category
            if method != "GET" or not transient or attempt == 3:
                fail("INSTALL_OWNER_GH_READ_OR_WRITE_FAILED", category)
            try:
                delay = self.retry_delay(status, headers, attempt)
            except Error as error:
                fail(str(error), "retry-schedule-blocked")
            self.last_api = diagnostic.copy()
            print(json.dumps({"status": "retrying-read", "api": diagnostic, "retry_delay_seconds": delay}, sort_keys=True), file=sys.stderr, flush=True)
            try:
                time.sleep(delay)
            except (OSError, ValueError):
                fail("INSTALL_API_RETRY_WAIT_INTERRUPTED", "retry-wait-failed")


def registration(api, *, require_main=False):
    repo = api.call("GET", "")
    require(repo["full_name"] == REPO and repo["private"] is True and repo["owner"]["login"] == "justintanghx",
            "INSTALL_DESTINATION_IDENTITY")
    branch = repo["default_branch"]
    require(isinstance(branch, str) and branch and ".." not in branch, "INSTALL_DEFAULT_BRANCH")
    require(not require_main or branch == "main", "INSTALL_REBIND_DEFAULT_BRANCH")
    ref = api.call("GET", "/git/ref/heads/" + urllib.parse.quote(branch, safe=""))
    parent = ref["object"]["sha"]
    commit = api.call("GET", "/git/commits/" + parent)
    tree = api.call("GET", "/git/trees/" + commit["tree"]["sha"] + "?recursive=1")
    require(tree.get("truncated") is False and len(tree["tree"]) <= 100000, "INSTALL_TREE_TRUNCATED")
    entries = {row["path"]: {"mode": row["mode"], "sha": row["sha"]} for row in tree["tree"] if row["type"] != "tree"}
    require(len(entries) == sum(row["type"] != "tree" for row in tree["tree"])
            and tree_id(entries) == commit["tree"]["sha"], "INSTALL_BASE_TREE_HASH")
    workflows = api.call("GET", "/actions/workflows?per_page=100")
    require(workflows["total_count"] == len(workflows["workflows"]) <= 100, "INSTALL_WORKFLOW_INVENTORY")
    workflow_rows = sorted([{"id": r["id"], "path": r["path"], "state": r["state"]} for r in workflows["workflows"]], key=lambda r: r["id"])
    variables = {name: api.call("GET", "/actions/variables/" + name, missing=True) for name in VARIABLES}
    variables = {name: None if row is None else row["value"] for name, row in variables.items()}
    secrets = api.call("GET", "/actions/secrets?per_page=100")
    require(secrets["total_count"] == len(secrets["secrets"]) <= 100, "INSTALL_SECRET_NAME_INVENTORY")
    present = sorted(SECRETS.intersection(row["name"] for row in secrets["secrets"]))
    tag = api.call("GET", "/git/ref/tags/" + TAG, missing=True)
    return {"repository_id": repo["id"], "default_branch": branch, "parent": parent,
            "tree": commit["tree"]["sha"], "entries": entries, "workflows": workflow_rows,
            "variables": variables, "required_secret_names_present": present,
            "tag": None if tag is None else {key: tag["object"][key] for key in ("type", "sha")}}


def api_blob(api, oid):
    value = api.call("GET", "/git/blobs/" + oid)
    require(value["sha"] == oid and value["encoding"] == "base64" and value["size"] <= 1024 * 1024,
            "INSTALL_BASE_BLOB_METADATA")
    raw = base64.b64decode(value["content"].replace("\n", ""), validate=True)
    require(len(raw) == value["size"] and object_id("blob", raw) == oid, "INSTALL_BASE_BLOB_HASH")
    return raw


def merge_attributes(existing, candidate):
    """Keep all existing rules; append only missing, nonconflicting reviewed rules."""
    rows = {}
    for line in existing.decode("utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            tokens = stripped.split()
            require(len(tokens) >= 2, "INSTALL_ATTRIBUTES_UNSUPPORTED")
            rows[tokens[0]] = tokens[1:]
    additions = []
    for line in candidate.decode("utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            tokens = stripped.split()
            if tokens[0] in rows:
                require(rows[tokens[0]] == tokens[1:], "INSTALL_ATTRIBUTES_BASELINE_CONFLICT")
            else:
                additions.append(line)
                rows[tokens[0]] = tokens[1:]
    return existing if not additions else existing.rstrip(b"\r\n") + b"\n" + "\n".join(additions).encode() + b"\n"


def guard_existing_triggers(api, baseline):
    for row in baseline["workflows"]:
        if row["state"] != "active":
            continue
        require(row["path"] in baseline["entries"], "INSTALL_WORKFLOW_NOT_IN_BASE_TREE")
        text = api_blob(api, baseline["entries"][row["path"]]["sha"]).decode("utf-8")
        # Intentionally accept a narrow canonical YAML subset, not a permissive
        # event-key regex. Unknown/quoted/merged/flow keys fail closed. This also
        # rejects duplicate or escaped root 'on' keys without a YAML dependency.
        root_keys = []
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#") or line.startswith(" "):
                continue
            match = re.fullmatch(r"(name|run-name|permissions|concurrency|jobs|defaults|env|'on'|\"on\"|on):.*", line)
            require(match is not None and "\t" not in line, "INSTALL_EXISTING_TRIGGER_UNREVIEWED")
            root_keys.append(match[1].strip("'\""))
        require(len(root_keys) == len(set(root_keys)) and root_keys.count("on") == 1,
                "INSTALL_EXISTING_TRIGGER_UNREVIEWED")
        matches = list(re.finditer(r"(?m)^(?:'on'|\"on\"|on):[ ]*\n((?:[ ].*\n|\n)*)", text))
        require(len(matches) == 1, "INSTALL_EXISTING_TRIGGER_UNREVIEWED")
        event_lines = [line for line in matches[0][1].splitlines() if line.strip() and not line.lstrip().startswith("#")]
        require(event_lines and event_lines[0].strip() == "workflow_dispatch:"
                and event_lines[0].startswith("  workflow_dispatch:")
                and all(line.startswith("    ") and "\t" not in line for line in event_lines[1:]),
                "INSTALL_EXISTING_NONMANUAL_TRIGGER_STOP")


def guard_import_closure(baseline, files):
    """Preserved files must not replace reviewed namespace/import/startup code."""
    names = {"scripts", "fixed_signing_runtime", "costflow", "sitecustomize", "usercustomize"}
    names.update(sys.stdlib_module_names)  # Includes known transitive standard imports.
    # The installed signer runs 3.13.7 even when owner controls run 3.14.4.
    # 3.14 removed this transitive zipfile/bz2/lzma module from its catalog.
    names.add("_compression")
    provided = {path for path in files if path.endswith(".py")}
    seen = {}
    for path in set(baseline["entries"]) | set(files):
        folded = path.casefold()
        require(folded not in seen or seen[folded] == path, "INSTALL_WINDOWS_CASE_PATH_COLLISION")
        seen[folded] = path
    for path in provided:
        if Path(path).stem != "__init__":
            names.add(Path(path).stem)
        for node in ast.walk(ast.parse(files[path])):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module.split(".")[0])
    roots = ("", "scripts/", "scripts/fixed_signing_runtime/")
    namespace_initializers = {"scripts/__init__", "scripts/fixed_signing_runtime/__init__"}
    names = {name.casefold() for name in names}
    regular_packages = {source.rsplit("/", 1)[0].casefold() for source in provided if source.endswith("/__init__.py")}
    for path, entry in baseline["entries"].items():
        if path in files:
            continue  # Exact reviewed overlay replaces these source blobs.
        path = path.casefold()
        if entry["mode"] == "120000":
            for root in roots:
                if path.startswith(root):
                    relative = path[len(root):]
                    require("/" in relative or relative not in names | {"__pycache__"}, "INSTALL_IMPORT_DIRECTORY_SYMLINK")
            for source in provided:
                parent, source_name = source.casefold().rsplit("/", 1)
                require(path not in {parent + "/__pycache__", parent + "/" + source_name[:-3]},
                        "INSTALL_REVIEWED_PACKAGE_OR_CACHE_SYMLINK")
        filename = path.rsplit("/", 1)[-1]
        if not filename.endswith((".py", ".pyc", ".pyd", ".so")):
            continue
        module = filename.split(".")[0]
        for root in roots:
            if not path.startswith(root):
                continue
            relative = path[len(root):]
            parts = relative.split("/")
            # FileFinder chooses an existing reviewed regular package before a
            # bare module in the same root (e.g. legacy CostFlow.py launcher).
            direct = len(parts) == 1 and module in names and root + module not in regular_packages
            package_init = len(parts) == 2 and parts[0] in names and module == "__init__"
            cached = len(parts) == 2 and parts[0] == "__pycache__" and module in names and filename.endswith(".pyc")
            require(not (direct or package_init or cached), "INSTALL_IMPORT_CLOSURE_SHADOW")
        require(path.rsplit(".", 1)[0] not in namespace_initializers
                and not any(path.startswith(base + ".") for base in namespace_initializers), "INSTALL_NAMESPACE_INITIALIZER")
        # Package modules supplied by the closure can also be replaced by a
        # native loader alias or an unchecked hash-based bytecode cache.
        for source in provided:
            parent, source_name = source.casefold().rsplit("/", 1)
            stem = source_name[:-3]
            require(not (path.startswith(parent + "/__pycache__/") and module == stem and filename.endswith(".pyc"))
                    and not (path.rsplit("/", 1)[0] == parent and module == stem)
                    and not (path.rsplit("/", 1)[0] == parent + "/" + stem and module == "__init__"),
                    "INSTALL_REVIEWED_MODULE_LOADER_ALIAS")


def authority(files, identity, batch, artifact, baseline_hash, capacity_minutes):
    packet = carrier._json(files["scripts/cloud_fixed_signing_authority.json"])
    require(packet["enabled"] is False and not packet["workflow_sha"], "INSTALL_BOUND_DRAFT")
    permission = {"schema": "costflow.owner_approved_fixed_acceptance.v1", "approved": True,
                  "baseline_sha256": baseline_hash, "implementation": identity, "authorization_batch": batch,
                  "artifact_id": artifact, "aggregate_seconds": 2100, "signing_seconds": 1800,
                  "duplicate_seconds": 300, "native_qualified": False}
    native_hash = sha256(encoded(permission))
    packet.update(enabled=True, policy_sha256=sha256(files["scripts/cloud_fixed_signing_policy.json"]),
                  workflow_sha=identity["commit"], implementation=identity,
                  authorization_batch=batch, native_rehearsal_authorization_sha256=native_hash)
    packet["execution_scope"]["artifacts"] = [artifact]
    template = packet["approval_template"]
    for key in ("custody", "signing", "confirmation"):
        template[key]["approved"] = True
    template["signing"]["native_rehearsal_sha256"] = native_hash
    template["custody"]["access_review"]["credential_custody"]["owner_attestation_sha256"] = sha256(encoded(permission))
    budget = {"schema": "costflow.owner_zero_spend_allocation.v1", "owner_attested_available_weighted_minutes": capacity_minutes,
              "allocation_weighted_minutes": 70, "max_incremental_usd": 0, "batch": batch,
              "basis": "owner-current-capacity-attestation", "provider_billing_readback": False}
    template["signing"]["zero_spend_sha256"] = sha256(encoded(budget))
    raw = encoded(packet)
    require(len(raw) <= 8192, "INSTALL_AUTHORITY_VARIABLE_CAP")
    return packet, permission, budget, {VARIABLES[0]: identity["commit"], VARIABLES[1]: raw.decode(),
                                      VARIABLES[2]: sha256(raw), VARIABLES[3]: batch}


def check(api, package_path, manifest_hash, output, artifact, batch, capacity_minutes, date):
    manifest, files = read_package(package_path, manifest_hash)
    require(re.fullmatch(r"[1-9][0-9]{0,18}", artifact) and int(artifact) <= 2**63 - 1
            and re.fullmatch(r"[0-9a-f]{64}", batch), "INSTALL_REQUEST_SCOPE")
    require(type(capacity_minutes) is int and capacity_minutes >= 70, "INSTALL_ZERO_SPEND_CAPACITY")
    baseline = registration(api)
    require(baseline["tag"] is None and all(value is None for value in baseline["variables"].values())
            and not any(row["path"] == WORKFLOW for row in baseline["workflows"]), "INSTALL_ALREADY_REGISTERED_STOP")
    require(set(baseline["required_secret_names_present"]) == SECRETS, "INSTALL_OWNER_SECRET_NAMES_MISSING")
    guard_import_closure(baseline, files)
    guard_existing_triggers(api, baseline)
    entries = copy.deepcopy(baseline["entries"])
    overlays = {}
    for path, data in list(files.items()):
        # Preserve existing LF/binary policy rather than silently dropping unrelated attributes.
        if path.endswith(".gitattributes") and path in entries:
            require(entries[path]["mode"] == "100644", "INSTALL_ATTRIBUTES_BASE_MODE")
            if entries[path]["sha"] != object_id("blob", data):
                data = merge_attributes(api_blob(api, entries[path]["sha"]), data)
                files[path] = data
                overlays[path] = base64.b64encode(data).decode()
        require(not any(old.startswith(path + "/") or path.startswith(old + "/") for old in entries), "INSTALL_PATH_PREFIX_CONFLICT")
        entries[path] = {"mode": "100644", "sha": object_id("blob", data)}
    target_tree = tree_id(entries)
    target_commit, commit_body = commit_identity(target_tree, baseline["parent"], date)
    identity = {"commit": target_commit, "tree": target_tree}
    packet, permission, budget, variables = authority(files, identity, batch, artifact, sha256(encoded(baseline)), capacity_minutes)
    plan = {"schema": "costflow.fixed_signing_owner_installation_plan.v1", "manifest_sha256": manifest_hash,
            "baseline": baseline, "candidate": identity, "commit_body": commit_body, "variables": variables,
            "attribute_overlays": overlays,
            "native_qualified": False, "dispatch_requested": False,
            "overwrites": [{"path": p, "previous": baseline["entries"].get(p), "candidate": entries[p]} for p in files]}
    new_directory(output)
    for name, value in {"installation-plan.json": plan, "authority.json": packet,
                        "native-permission.json": permission, "zero-spend-allocation.json": budget}.items():
        write(output / name, encoded(value))
    write(output / "policy.json", files["scripts/cloud_fixed_signing_policy.json"])
    write(output / "installation-manifest.json", encoded({"schema": "costflow.fixed_signing_baseline_bound_files.v1",
          "candidate": identity, "native_qualified": False,
          "files": [{"path": path, "bytes": len(data), "sha256": sha256(data), "git_blob": object_id("blob", data),
                     "mode": "100644"} for path, data in files.items()]}))
    return plan


def unchanged(api, expected):
    require(registration(api) == expected, "INSTALL_REGISTRATION_DRIFT_STOP")


def install(api, package_path, manifest_hash, plan_path, plan_hash, output):
    _, files = read_package(package_path, manifest_hash)
    plan_raw = plan_path.read_bytes()
    require(sha256(plan_raw) == plan_hash, "INSTALL_REVIEWED_PLAN_HASH")
    plan = carrier._json(plan_raw)
    require(plan["schema"] == "costflow.fixed_signing_owner_installation_plan.v1"
            and plan["manifest_sha256"] == manifest_hash and plan["native_qualified"] is False,
            "INSTALL_PLAN_SCOPE")
    baseline = copy.deepcopy(plan["baseline"])
    unchanged(api, baseline)
    guard_import_closure(baseline, files)
    guard_existing_triggers(api, baseline)
    for path, content in plan["attribute_overlays"].items():
        require(path in files and path.endswith(".gitattributes"), "INSTALL_OVERLAY_SCOPE")
        merged = merge_attributes(api_blob(api, baseline["entries"][path]["sha"]), files[path])
        require(base64.b64decode(content, validate=True) == merged, "INSTALL_OVERLAY_HASH")
        files[path] = merged
    expected_entries = copy.deepcopy(baseline["entries"])
    expected_entries.update({p: {"mode": "100644", "sha": object_id("blob", data)} for p, data in files.items()})
    require(tree_id(expected_entries) == plan["candidate"]["tree"]
            and plan["commit_body"]["parents"] == [baseline["parent"]]
            and plan["commit_body"]["tree"] == plan["candidate"]["tree"], "INSTALL_PLAN_TREE_OR_PARENT")
    new_directory(output)
    # Inert Git objects do not install/enable an entry. No blind retry of a write.
    rows = []
    for path, data in files.items():
        blob = api.call("POST", "/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})
        require(blob["sha"] == object_id("blob", data), "INSTALL_REMOTE_BLOB_HASH")
        rows.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    tree = api.call("POST", "/git/trees", {"base_tree": baseline["tree"], "tree": rows})
    require(tree["sha"] == plan["candidate"]["tree"], "INSTALL_REMOTE_TREE_HASH")
    commit = api.call("POST", "/git/commits", plan["commit_body"])
    require(commit["sha"] == plan["candidate"]["commit"] and commit["tree"]["sha"] == tree["sha"], "INSTALL_REMOTE_COMMIT_HASH")
    write(output / "inert-object-readback.json", encoded({"candidate": plan["candidate"], "ref_changed": False}))
    # Variables first, immutable tag second, default-branch registration last.
    for name in VARIABLES:
        unchanged(api, baseline)
        api.call("POST", "/actions/variables", {"name": name, "value": plan["variables"][name]})
        baseline["variables"][name] = plan["variables"][name]
        unchanged(api, baseline)
        write(output / (name + ".readback.json"), encoded({"name": name, "sha256": sha256(name.encode() + b"\0" + plan["variables"][name].encode())}))
    unchanged(api, baseline)
    api.call("POST", "/git/refs", {"ref": "refs/tags/" + TAG, "sha": plan["candidate"]["commit"]})
    baseline["tag"] = {"type": "commit", "sha": plan["candidate"]["commit"]}
    unchanged(api, baseline)
    api.call("PATCH", "/git/refs/heads/" + urllib.parse.quote(baseline["default_branch"], safe=""),
             {"sha": plan["candidate"]["commit"], "force": False})
    final = registration(api)
    require(final["parent"] == plan["candidate"]["commit"] and final["tree"] == plan["candidate"]["tree"]
            and final["tag"] == baseline["tag"] and final["variables"] == plan["variables"]
            and final["repository_id"] == baseline["repository_id"]
            and final["default_branch"] == baseline["default_branch"]
            and final["entries"] == expected_entries
            and final["required_secret_names_present"] == baseline["required_secret_names_present"], "INSTALL_FINAL_READBACK")
    existing = [row for row in final["workflows"] if row["path"] != WORKFLOW]
    target = [row for row in final["workflows"] if row["path"] == WORKFLOW]
    require(existing == baseline["workflows"] and len(target) == 1 and target[0]["state"] == "active", "INSTALL_WORKFLOW_REGISTRATION_READBACK")
    receipt = {"schema": "costflow.fixed_signing_installed_readback.v1", "candidate": plan["candidate"],
               "tag": TAG, "workflow": target[0], "authority_sha256": plan["variables"][VARIABLES[2]],
               "authorization_batch": plan["variables"][VARIABLES[3]], "native_qualified": False,
               "dispatch_requested": False, "baseline_sha256": sha256(encoded(plan["baseline"]))}
    write(output / "installed-readback.json", encoded(receipt))
    return receipt


def control_rebind_package(repo, output, *, ci_workflow_sha256=None):
    """Freeze the reviewed v2 producer/v5 receiver as offline bytes and objects.

    No ref, registration, authority variable, secret, dispatch or API write. The
    enabled bytes are installation proposals; all checked-out policies stay off.
    """
    base = "0bb4555127f4db8ab82198854c7610a0b2261a2f"
    # Keep historical packets reproducible; an explicit reviewed CI digest
    # freezes a new packet without rewriting any earlier proposal or ref.
    ci_sha = ci_workflow_sha256 if ci_workflow_sha256 is not None else "417acbb1db3b2aac807a9ca9ce6646ee5bf87201fbdfbdb2f23de88d72f7498f"
    require(re.fullmatch(r"[0-9a-f]{64}", ci_sha or ""), "INSTALL_REBIND_CI_HASH")
    ci_jobs = ["windows-a", "windows-b", "windows-c", "postgres-server",
               "postgres-publication", "postgres-coverage"]
    producer_ref, signing_ref = "costflow-unsigned-generic-v2", "costflow-signing-fixed-v5"
    carrier._ordinary_path(repo)
    require(carrier._git(repo, "status", "--porcelain=v1", "--untracked-files=all") == b"",
            "INSTALL_REBIND_SOURCE_DIRTY")
    refs_before = carrier._git(repo, "show-ref")
    new_directory(output)

    def original(path):
        return carrier._blob(repo, base, path)

    def replace_once(raw, before, after):
        require(raw.count(before) == 1, "INSTALL_REBIND_EXACT_BASE")
        return raw.replace(before, after, 1)

    source_path = "scripts/fixed_signing_runtime/source_contract.py"
    gate_path = "scripts/fixed_signing_runtime/release_signing_preflight.py"
    source = replace_once(original(source_path), b'GENERIC_PRODUCER_BRANCH = "costflow-unsigned-generic-v1"',
                          ('GENERIC_PRODUCER_BRANCH = "' + producer_ref + '"').encode())
    source = replace_once(source, b'CI_JOBS = ["windows-checks", "postgres-linux", "postgres-coverage"]',
                          ("CI_JOBS = " + json.dumps(ci_jobs)).encode())
    gate = replace_once(original(gate_path), b'"refs/tags/costflow-signing-fixed-v2"},',
                        b'"refs/tags/costflow-signing-fixed-v2",\n                             "refs/tags/costflow-signing-fixed-v3",\n                             "refs/tags/costflow-signing-fixed-v4",\n                             "refs/tags/costflow-signing-fixed-v5"},')
    producer_path = "scripts/generic_producer/producer.py"
    policy_path = "scripts/generic_producer/policy.json"
    workflow_path = ".github/workflows/cloud-unsigned-generic.yml"
    code = replace_once(original(producer_path), b'REF = "costflow-unsigned-generic-v1"',
                        ('REF = "' + producer_ref + '"').encode())
    old_policy = carrier._json(original(policy_path))
    code = replace_once(code, old_policy["required_ci"]["workflow_sha256"].encode(), ci_sha.encode())
    code = replace_once(code, b'"required_job_names": ["windows-checks", "postgres-linux", "postgres-coverage"]',
                        ('"required_job_names": ' + json.dumps(ci_jobs)).encode())
    workflow = original(workflow_path).replace(b"costflow-unsigned-generic-v1", producer_ref.encode())
    require(b"false &&" not in workflow and b"timeout-minutes: 40" in workflow,
            "INSTALL_REBIND_PRODUCER_TEMPLATE")
    overlays = {producer_path: code, source_path: source, gate_path: gate, workflow_path: workflow}
    policy = copy.deepcopy(old_policy)
    policy["ref"] = producer_ref
    policy["required_ci"]["workflow_sha256"] = ci_sha
    policy["required_ci"]["required_job_names"] = ci_jobs
    for path in policy["code_files"]:
        policy["code_files"][path] = sha256(overlays.get(path, original(path)))
    canonical = json.dumps(policy, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    overlays[policy_path] = canonical + b"\n"
    index = output / "producer.index"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}

    def git(*args, raw=None, task_env=env):
        result = subprocess.run(["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
                                input=raw, capture_output=True, timeout=30, env=task_env)
        require(result.returncode == 0, "INSTALL_REBIND_GIT_OBJECT")
        return result.stdout

    git("read-tree", base)
    for path, raw in overlays.items():
        oid = git("hash-object", "-w", "--stdin", raw=raw).decode().strip()
        git("update-index", "--index-info", raw=f"100644 {oid}\t{path}\n".encode())
    tree = git("write-tree").decode().strip()
    freeze_env = {**env, "GIT_AUTHOR_NAME": "CostFlow Owner Preparation",
                  "GIT_AUTHOR_EMAIL": "owner-preparation@example.invalid",
                  "GIT_COMMITTER_NAME": "CostFlow Owner Preparation",
                  "GIT_COMMITTER_EMAIL": "owner-preparation@example.invalid",
                  "GIT_AUTHOR_DATE": "2026-10-05T07:00:00+00:00",
                  "GIT_COMMITTER_DATE": "2026-10-05T07:00:00+00:00"}
    commit = git("commit-tree", tree, "-p", base, task_env=freeze_env,
                 raw=b"[skip ci] Freeze reviewed producer v2 CI and receiver route bindings\n").decode().strip()
    write(output / "producer.objects.pack", git("pack-objects", "--stdout", "--revs",
                                               raw=f"{commit}\n^{base}\n".encode()))
    write(output / "producer.commit.raw", git("cat-file", "commit", commit))
    producer_identity = {"commit": commit, "tree": tree}
    files = {path: original(path) for path in sorted(carrier.FILES)}
    files[WORKFLOW] = original("scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml")
    for path in (WORKFLOW, "scripts/Get-CostFlowFixedSigningMetadata.ps1",
                 "scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1"):
        require(b"refs/tags/costflow-signing-fixed-v1" in files[path], "INSTALL_REBIND_SIGNING_BASE")
        files[path] = files[path].replace(b"refs/tags/costflow-signing-fixed-v1", ("refs/tags/" + signing_ref).encode())
    files["scripts/cloud_fixed_signing.py"] = replace_once(files["scripts/cloud_fixed_signing.py"],
        b'REF = "costflow-signing-fixed-v1"', ('REF = "' + signing_ref + '"').encode())
    files[source_path], files[gate_path] = source, gate
    signing_policy = carrier._json(files["scripts/cloud_fixed_signing_policy.json"])
    signing_policy.update(ref=signing_ref, execution_enabled=True)
    signing_policy["authorizations"] = dict.fromkeys(signing_policy["authorizations"], True)
    signing_policy["producer_policy"].update(code_commit=commit, workflow_sha256=sha256(workflow), branches=[producer_ref])
    signing_policy["required_ci"][0]["workflow_sha256"] = ci_sha
    signing_policy["required_ci"][0]["required_job_names"] = ci_jobs
    files["scripts/cloud_fixed_signing_policy.json"] = encoded(signing_policy)
    source_map = carrier._json(files["scripts/fixed_signing_runtime/source-map.json"])
    for name in ("Invoke-CostFlowCurrentUserRoot.ps1", "release_signing_preflight.py"):
        source_map["files"][name]["adapted_sha256"] = sha256(files["scripts/fixed_signing_runtime/" + name])
    source_map["files"]["Invoke-CostFlowCurrentUserRoot.ps1"].update(
        policy_path_only_since_a471=False, reviewed_fixed_v5_ref_substitution=True)
    source_map["python_predicates"]["verify_owner_authority"]["reviewed_added_routes"] = [
        "refs/tags/costflow-signing-fixed-v2", "refs/tags/costflow-signing-fixed-v3", "refs/tags/costflow-signing-fixed-v4", "refs/tags/" + signing_ref]
    files["scripts/fixed_signing_runtime/source-map.json"] = (json.dumps(source_map, indent=2) + "\n").encode()

    def rows(values):
        return [{"path": path, "bytes": len(raw), "sha256": sha256(raw),
                 "git_blob": object_id("blob", raw), "mode": "100644"} for path, raw in sorted(values.items())]

    def archive(name, values):
        with zipfile.ZipFile(output / name, "x", compression=zipfile.ZIP_STORED) as zipped:
            for path, raw in sorted(values.items()):
                member = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
                member.create_system, member.external_attr = 3, 0o100644 << 16
                zipped.writestr(member, raw)
        (output / name).chmod(0o600)
        return {"path": name, "bytes": (output / name).stat().st_size,
                "sha256": sha256((output / name).read_bytes())}

    manifest = {"schema": "costflow.two_sided_control_rebind.v1", "ci_workflow_sha256": ci_sha,
        "ci_required_job_names": ci_jobs, "ci_max_weighted_minutes": 270,
        "ci_report_reservation_bytes": 55 * 1024 * 1024,
        "source": {"commit": base, "tree": carrier._git(repo, "rev-parse", base + "^{tree}").decode().strip()},
        "producer": {"identity": producer_identity, "ref": producer_ref,
            "workflow_sha256": sha256(workflow), "policy_canonical_sha256": sha256(canonical),
            "policy_raw_sha256": sha256(overlays[policy_path]), "code_files": policy["code_files"],
            "overlays": rows(overlays), "archive": archive("producer-overlays.zip", overlays),
            "objects_pack_sha256": sha256((output / "producer.objects.pack").read_bytes())},
        "signing": {"ref": signing_ref, "workflow_sha256": sha256(files[WORKFLOW]),
            "policy_sha256": sha256(files["scripts/cloud_fixed_signing_policy.json"]),
            "member_count": len(files), "files": rows(files), "archive": archive("signing-complete37.zip", files),
            "implementation": "compute from fresh owner Signing baseline while preserving unrelated entries"},
        "preserved_refs": ["costflow-unsigned-generic-v1", "costflow-signing-fixed-v1", "costflow-signing-fixed-v2", "costflow-signing-fixed-v3", "costflow-signing-fixed-v4"],
        "refs_written": False, "api_calls": 0, "dispatch_requested": False,
        "native_qualified": False, "authority_is_bound": False,
        "owner_steps": ["read fresh current owner registration, all37 blobs, old tags, variables, history and billing",
            "import and read back exact producer objects; create absent v2 tag without force; preserve v1",
            "compute Signing v5 commit/tree from current parent and exact37 bytes; create absent v5 tag; preserve v1/v2/v3/v4 and default branch",
            "use current approved batch and billing proof to bind producer authority to this identity/policy/workflow",
            "after exact product full CI passes, dispatch producer v2 once and read original six input identities",
            "bind Signing authority/native permission/budget to real v5 identity and actual producer artifact",
            "run actual controller/runtime/sharedpreflight checks, read all variables and exact37 bytes back",
            "dispatch Signing v5 once only after every exact check passes"]}
    known = {}
    for name in ("fixed-result-v2-update-complete-20261004/proposed-complete-overlay-manifest.json",
                 "fixed-workflow-serial-fix-20261004/serial-candidate-manifest.json"):
        previous = carrier._json(carrier._blob(repo, base, "docs/signing-owner-approval/" + name))
        for row in previous["candidate_files"]:
            known.setdefault(row["path"], set()).add(row["sha256"])
    previous_policy = copy.deepcopy(signing_policy)
    previous_policy["ref"] = "costflow-signing-fixed-v2"
    previous_policy["producer_policy"].update(code_commit=base,
        workflow_sha256=sha256(original(workflow_path)), branches=["costflow-unsigned-generic-v1"])
    previous_policy["required_ci"][0]["workflow_sha256"] = old_policy["required_ci"]["workflow_sha256"]
    # The installed baseline still requires the historical three CI jobs.
    # New candidate job names must not expand its known-byte allowlist.
    previous_policy["required_ci"][0]["required_job_names"] = old_policy["required_ci"]["required_job_names"]
    known["scripts/cloud_fixed_signing_policy.json"].add(sha256(encoded(previous_policy)))
    manifest["signing"]["reviewed_baseline_sha256"] = {path: sorted(values) for path, values in sorted(known.items())}
    old_map = carrier._json(original("scripts/fixed_signing_runtime/source-map.json"))
    old_map["files"]["Invoke-CostFlowCurrentUserRoot.ps1"].update(
        adapted_sha256=sha256(original("scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1").replace(
            b"refs/tags/costflow-signing-fixed-v1", b"refs/tags/costflow-signing-fixed-v2")),
        policy_path_only_since_a471=False, reviewed_fixed_v2_ref_substitution=True)
    manifest["signing"]["reviewed_v2_source_map_canonical_sha256"] = sha256(encoded(old_map))
    write(output / "control-rebind-manifest.json", encoded(manifest))
    require(carrier._git(repo, "show-ref") == refs_before, "INSTALL_REBIND_REF_WRITE")
    return manifest


def control_rebind_plan(package_path, manifest_hash, baseline_path, baseline_hash,
                        baseline_archive, output, batch, billing_hash, capacity, artifact=None):
    """Bind exact Git/authority operation data to an owner-read baseline; no IO to GitHub."""
    raw = (package_path / "control-rebind-manifest.json").read_bytes()
    require(sha256(raw) == manifest_hash, "INSTALL_REBIND_MANIFEST_HASH")
    manifest = carrier._json(raw)
    require(manifest["schema"] == "costflow.two_sided_control_rebind.v1"
            and manifest["signing"]["ref"] == "costflow-signing-fixed-v5", "INSTALL_REBIND_SCOPE")
    raw_baseline = baseline_path.read_bytes()
    require(sha256(raw_baseline) == baseline_hash, "INSTALL_REBIND_BASELINE_HASH")
    baseline = carrier._json(raw_baseline)
    require(tree_id(baseline["entries"]) == baseline["tree"]
            and baseline.get("installation_plan_eligible") is not False
            and baseline["new_tag"] is None
            and set(baseline["preserved_tags"]) == {"costflow-signing-fixed-v1", "costflow-signing-fixed-v2", "costflow-signing-fixed-v3", "costflow-signing-fixed-v4"}
            and all(row["type"] == "commit" and re.fullmatch(r"[0-9a-f]{40}", row["sha"])
                    for row in baseline["preserved_tags"].values()), "INSTALL_REBIND_BASELINE_SCOPE")
    registered = [row for row in baseline["workflows"] if row["path"] == WORKFLOW]
    require(len(registered) == 1 and registered[0]["state"] == "active", "INSTALL_REBIND_EXISTING_REGISTRATION")
    require(re.fullmatch(r"[0-9a-f]{64}", batch or "") and re.fullmatch(r"[0-9a-f]{64}", billing_hash or "")
            and type(capacity) is int and capacity >= 420, "INSTALL_REBIND_RESOURCE_INPUT")
    baseline_files = {}
    with zipfile.ZipFile(baseline_archive) as zipped:
        require(set(zipped.namelist()) == set(carrier.FILES) and len(zipped.infolist()) == 37,
                "INSTALL_REBIND_BASELINE_37")
        for member in zipped.infolist():
            require(not member.is_dir() and member.file_size <= 1024 * 1024
                    and member.external_attr >> 16 in {0, 0o100644}, "INSTALL_REBIND_BASELINE_FILE")
            content = zipped.read(member)
            baseline_files[member.filename] = content
            entry = baseline["entries"][member.filename]
            require(entry == {"mode": "100644", "sha": object_id("blob", content)}, "INSTALL_REBIND_BASELINE_BLOB")
    require(carrier._json(baseline_files["scripts/cloud_fixed_signing_policy.json"])["ref"]
            == "costflow-signing-fixed-v4"
            and b'REF = "costflow-signing-fixed-v4"' in baseline_files["scripts/cloud_fixed_signing.py"]
            and all(b"refs/tags/costflow-signing-fixed-v4" in baseline_files[path]
                    for path in (WORKFLOW, "scripts/Get-CostFlowFixedSigningMetadata.ps1",
                                 "scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1")),
            "INSTALL_REBIND_CURRENT_V4_CONTROL_SCOPE")
    baseline_map = carrier._json(baseline_files["scripts/fixed_signing_runtime/source-map.json"])
    require(all(baseline_map["files"][name]["adapted_sha256"] == sha256(
                    baseline_files["scripts/fixed_signing_runtime/" + name])
                for name in ("Invoke-CostFlowCurrentUserRoot.ps1", "release_signing_preflight.py")),
            "INSTALL_REBIND_BASELINE_SOURCE_MAP_HASH")
    normalized = {}
    for path, content in baseline_files.items():
        content = content.replace(b"costflow-signing-fixed-v4", b"costflow-signing-fixed-v2")
        content = content.replace(b"costflow-signing-fixed-v3", b"costflow-signing-fixed-v2")
        if path == "scripts/fixed_signing_runtime/release_signing_preflight.py":
            # Normalize only the reviewed closed historical route-set. Other
            # predicates must still equal the qualified v2 bytes below.
            content = baseline_files[path]
            old_routes = b'"refs/tags/costflow-signing-fixed-v2"},'
            forms = [old_routes] + [
                b'"refs/tags/costflow-signing-fixed-v2"' + b''.join(
                    b',\n                             "refs/tags/costflow-signing-fixed-v' + str(n).encode() + b'"'
                    for n in versions) + b'},'
                for versions in ((3,), (4,), (3, 4))]
            matches = [form for form in forms if form in content]
            require(len(matches) == 1 and content.count(matches[0]) == 1,
                    "INSTALL_REBIND_UNREVIEWED_BASELINE_ROUTES")
            content = content.replace(matches[0], old_routes, 1)
        if path == "scripts/cloud_fixed_signing_policy.json":
            content = encoded(carrier._json(content))
        normalized[path] = content
    for path, content in normalized.items():
        if path == "scripts/fixed_signing_runtime/source-map.json":
            value = carrier._json(content)
            root_row = value["files"]["Invoke-CostFlowCurrentUserRoot.ps1"]
            root_row["adapted_sha256"] = sha256(normalized["scripts/fixed_signing_runtime/Invoke-CostFlowCurrentUserRoot.ps1"])
            root_row.pop("reviewed_fixed_v3_ref_substitution", None)
            root_row.pop("reviewed_fixed_v4_ref_substitution", None)
            root_row.update(policy_path_only_since_a471=False, reviewed_fixed_v2_ref_substitution=True)
            value["files"]["release_signing_preflight.py"]["adapted_sha256"] = sha256(
                normalized["scripts/fixed_signing_runtime/release_signing_preflight.py"])
            predicate = value["python_predicates"]["verify_owner_authority"]
            predicate.pop("reviewed_added_routes", None)
            predicate["reviewed_added_route"] = "refs/tags/costflow-signing-fixed-v2"
            require(sha256(encoded(value)) == manifest["signing"]["reviewed_v2_source_map_canonical_sha256"],
                    "INSTALL_REBIND_UNREVIEWED_SOURCE_MAP")
        else:
            require(sha256(content) in manifest["signing"]["reviewed_baseline_sha256"][path],
                    "INSTALL_REBIND_UNREVIEWED_BASELINE_FILE")
    archive = package_path / manifest["signing"]["archive"]["path"]
    require(sha256(archive.read_bytes()) == manifest["signing"]["archive"]["sha256"], "INSTALL_REBIND_ARCHIVE_HASH")
    with zipfile.ZipFile(archive) as zipped:
        require(set(zipped.namelist()) == set(carrier.FILES) and len(zipped.infolist()) == 37, "INSTALL_REBIND_37")
        files = {path: zipped.read(path) for path in carrier.FILES}
    for row in manifest["signing"]["files"]:
        content = files[row["path"]]
        require(row == {"path": row["path"], "bytes": len(content), "sha256": sha256(content),
                        "git_blob": object_id("blob", content), "mode": "100644"}, "INSTALL_REBIND_FILE_HASH")
    guard_import_closure(baseline, files)
    for path in files:
        require(not any(old.startswith(path + "/") or path.startswith(old + "/") for old in baseline["entries"]),
                "INSTALL_REBIND_PATH_PREFIX_CONFLICT")
    entries = copy.deepcopy(baseline["entries"])
    entries.update({path: {"mode": "100644", "sha": object_id("blob", content)} for path, content in files.items()})
    tree = tree_id(entries)
    commit, body = commit_identity(tree, baseline["parent"], dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    identity = {"commit": commit, "tree": tree}
    producer = manifest["producer"]
    producer_authority = {"schema": "costflow.generic_unsigned_producer_authority.v1", "enabled": True,
        "implementation": producer["identity"], "policy_sha256": producer["policy_canonical_sha256"],
        "workflow_sha256": producer["workflow_sha256"], "billing_evidence_sha256": billing_hash,
        "authorization_batch": batch}
    plan = {"schema": "costflow.owner_two_sided_rebind_plan.v1", "manifest_sha256": manifest_hash,
        "baseline_sha256": baseline_hash, "baseline": baseline, "candidate": identity, "commit_body": body,
        "tree_body": {"base_tree": baseline["tree"], "tree": [{"path": path, "mode": "100644",
            "type": "blob", "sha": object_id("blob", content)} for path, content in sorted(files.items())]},
        "tag_body": {"ref": "refs/tags/" + manifest["signing"]["ref"], "sha": commit},
        "default_branch_must_remain": baseline["parent"], "reuse_existing_workflow_registration": True,
        "producer_authority": producer_authority,
        "owner_available_weighted_minutes": capacity,
        "reserved_weighted_minutes": {"ci": 270, "producer": 80, "signing": 70, "total": 420},
        "preserve_tags": baseline["preserved_tags"], "authority_bound_to_artifact": artifact is not None,
        "api_calls": 0, "dispatch_requested": False, "native_qualified": False}
    new_directory(output)
    write(output / "producer-authority.json", encoded(producer_authority))
    if artifact is not None:
        require(re.fullmatch(r"[1-9][0-9]{0,18}", artifact) and int(artifact) <= 2**63 - 1,
                "INSTALL_REBIND_ARTIFACT_INPUT")
        packet, permission, budget, variables = authority(files, identity, batch, artifact, baseline_hash, capacity)
        # Preserve already owner-approved PFX/profile/custody data; version changes
        # do not establish new credential custody or expand the signing scope.
        existing = carrier._json(baseline["variables"][VARIABLES[1]].encode())
        require(existing["enabled"] is True and all(existing["approval_template"][key]["approved"] is True
                for key in ("custody", "signing", "confirmation")), "INSTALL_REBIND_OWNER_AUTHORITY")
        for key in ("custody", "confirmation"):
            packet["approval_template"][key] = copy.deepcopy(existing["approval_template"][key])
        variables[VARIABLES[1]] = encoded(packet).decode()
        variables[VARIABLES[2]] = sha256(encoded(packet))
        plan["variables"] = variables
        for name, value in {"authority": packet, "native-permission": permission, "zero-spend-allocation": budget}.items():
            write(output / (name + ".json"), encoded(value))
    write(output / "owner-rebind-plan.json", encoded(plan))
    return plan


def control_rebind_authority(package_path, plan_path, plan_hash, output, artifact):
    """Bind a later real artifact to the already-frozen Signing implementation."""
    raw = plan_path.read_bytes()
    require(sha256(raw) == plan_hash, "INSTALL_REBIND_PLAN_HASH")
    plan = carrier._json(raw)
    require(plan["schema"] == "costflow.owner_two_sided_rebind_plan.v1"
            and re.fullmatch(r"[1-9][0-9]{0,18}", artifact or "")
            and int(artifact) <= 2**63 - 1, "INSTALL_REBIND_AUTHORITY_SCOPE")
    manifest_raw = (package_path / "control-rebind-manifest.json").read_bytes()
    require(sha256(manifest_raw) == plan["manifest_sha256"], "INSTALL_REBIND_MANIFEST_HASH")
    manifest = carrier._json(manifest_raw)
    identity = plan["candidate"]
    expected_commit, expected_body = commit_identity(identity["tree"], plan["baseline"]["parent"],
                                                     plan["commit_body"]["author"]["date"])
    require(expected_commit == identity["commit"] and expected_body == plan["commit_body"]
            and plan["tag_body"] == {"ref": "refs/tags/costflow-signing-fixed-v5", "sha": identity["commit"]},
            "INSTALL_REBIND_FROZEN_IDENTITY")
    archive = package_path / manifest["signing"]["archive"]["path"]
    require(sha256(archive.read_bytes()) == manifest["signing"]["archive"]["sha256"], "INSTALL_REBIND_ARCHIVE_HASH")
    with zipfile.ZipFile(archive) as zipped:
        files = {path: zipped.read(path) for path in carrier.FILES}
    packet, permission, budget, variables = authority(files, identity,
        plan["producer_authority"]["authorization_batch"], artifact, plan["baseline_sha256"],
        plan["owner_available_weighted_minutes"])
    existing = carrier._json(plan["baseline"]["variables"][VARIABLES[1]].encode())
    require(existing["enabled"] is True and all(existing["approval_template"][key]["approved"] is True
            for key in ("custody", "signing", "confirmation")), "INSTALL_REBIND_OWNER_AUTHORITY")
    for key in ("custody", "confirmation"):
        packet["approval_template"][key] = copy.deepcopy(existing["approval_template"][key])
    variables[VARIABLES[1]] = encoded(packet).decode()
    variables[VARIABLES[2]] = sha256(encoded(packet))
    require(len(encoded(packet)) <= 8192, "INSTALL_AUTHORITY_VARIABLE_CAP")
    new_directory(output)
    for name, value in {"authority": packet, "native-permission": permission, "zero-spend-allocation": budget,
                        "variables": variables, "request-binding": {"implementation": identity,
                        "artifact_id": artifact, "new_tag": manifest["signing"]["ref"],
                        "policy_sha256": manifest["signing"]["policy_sha256"],
                        "native_qualified": False, "api_calls": 0, "dispatch_requested": False}}.items():
        write(output / (name + ".json"), encoded(value))
    return {"candidate": identity, "authority_sha256": variables[VARIABLES[2]]}


def rebind_registration(api):
    """Fresh owner reads, including exact public-variable bytes; never Secret values."""
    baseline = registration(api, require_main=True)
    baseline.pop("tag")
    tags = {}
    for name in PRESERVED_TAGS:
        value = api.call("GET", "/git/ref/tags/" + name)
        tags[name] = {key: value["object"][key] for key in ("type", "sha")}
    new_tag = api.call("GET", "/git/ref/tags/" + REBIND_TAG, missing=True)
    baseline.update(preserved_tags=tags, new_tag=None if new_tag is None else {
        key: new_tag["object"][key] for key in ("type", "sha")})
    require(all(row["type"] == "commit" and re.fullmatch(r"[0-9a-f]{40}", row["sha"])
                for row in tags.values()) and tags[PRESERVED_TAGS[-1]]["sha"] == baseline["parent"],
            "INSTALL_REBIND_PRESERVED_TAGS")
    require(baseline["required_secret_names_present"] == sorted(SECRETS), "INSTALL_REBIND_SECRET_NAMES")
    for state in ("queued", "in_progress", "waiting", "requested", "pending"):
        runs = api.call("GET", "/actions/runs?status=" + state + "&per_page=100")
        require(runs["total_count"] == 0 and runs["workflow_runs"] == [], "INSTALL_REBIND_ACTIVE_RUNS")
    baseline["active_runs"] = []
    require(all(type(value) is str and 0 < len(value.encode()) <= 8192
                for value in baseline["variables"].values()), "INSTALL_REBIND_EXISTING_VARIABLES")
    return baseline


def validate_rebind_baseline(baseline):
    variables = baseline["variables"]
    authority_raw = variables[VARIABLES[1]].encode()
    old = carrier._json(authority_raw)
    require(sha256(authority_raw) == variables[VARIABLES[2]]
            and variables[VARIABLES[0]] == old["workflow_sha"] == baseline["parent"]
            and old["implementation"] == {"commit": baseline["parent"], "tree": baseline["tree"]}
            and old["authorization_batch"] == variables[VARIABLES[3]]
            and old["schema"] == "costflow.fixed_signing_authority.v1" and old["enabled"] is True,
            "INSTALL_REBIND_BASELINE_VARIABLE_BINDING")
    require(all(old["approval_template"][key]["approved"] is True
                for key in ("custody", "signing", "confirmation")), "INSTALL_REBIND_OWNER_AUTHORITY")
    return old


def control_rebind_read(api, output, *, inspect_existing=False):
    """Owner-only read route producing the complete input for the offline v5 plan."""
    baseline = rebind_registration(api)
    if not inspect_existing:
        require(baseline["new_tag"] is None, "INSTALL_REBIND_TAG_EXISTS")
        validate_rebind_baseline(baseline)
    guard_existing_triggers(api, baseline)
    files = {}
    for path in sorted(carrier.FILES):
        entry = baseline["entries"][path]
        require(entry["mode"] == "100644", "INSTALL_REBIND_BASELINE_FILE")
        files[path] = api_blob(api, entry["sha"])
    require(rebind_registration(api) == baseline, "INSTALL_REBIND_BASELINE_CHANGED")
    if inspect_existing:
        baseline["installation_plan_eligible"] = False
    new_directory(output)
    write(output / "baseline.json", encoded(baseline))
    with zipfile.ZipFile(output / "owner-baseline37.zip", "x", compression=zipfile.ZIP_STORED) as zipped:
        for path, raw in files.items():
            member = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system, member.external_attr = 3, 0o100644 << 16
            zipped.writestr(member, raw)
    (output / "owner-baseline37.zip").chmod(0o600)
    result = {"baseline_sha256": sha256(encoded(baseline)),
              "archive_sha256": sha256((output / "owner-baseline37.zip").read_bytes()),
              "observed_at": dt.datetime.now(dt.UTC).isoformat(), "original_controlled_blobs": 37,
              "controlled_blobs_source": "unchanged main", "installation_plan_eligible": not inspect_existing,
              "public_variable_sha256": {name: sha256(value.encode())
                                         for name, value in baseline["variables"].items()},
              "writes": 0, "dispatch_requested": False, "native_qualified": False}
    write(output / "readback.json", encoded(result))
    return result


def rebind_material(package_path, manifest_hash, plan_path, plan_hash):
    for path in (package_path, package_path / "control-rebind-manifest.json",
                 package_path / "signing-complete37.zip", plan_path):
        carrier._ordinary_path(path)
    raw = plan_path.read_bytes()
    require(sha256(raw) == plan_hash, "INSTALL_REBIND_PLAN_HASH")
    plan = carrier._json(raw)
    manifest_raw = (package_path / "control-rebind-manifest.json").read_bytes()
    require(sha256(manifest_raw) == manifest_hash == plan["manifest_sha256"], "INSTALL_REBIND_MANIFEST_HASH")
    manifest = carrier._json(manifest_raw)
    require(plan["schema"] == "costflow.owner_two_sided_rebind_plan.v1"
            and manifest["schema"] == "costflow.two_sided_control_rebind.v1"
            and manifest["signing"]["ref"] == REBIND_TAG
            and manifest["signing"]["archive"]["path"] == "signing-complete37.zip"
            and plan["default_branch_must_remain"] == plan["baseline"]["parent"]
            and plan["reuse_existing_workflow_registration"] is True
            and plan["baseline"]["new_tag"] is None
            and plan["baseline"].get("installation_plan_eligible") is not False
            and plan["baseline"]["default_branch"] == "main"
            and plan["preserve_tags"] == plan["baseline"]["preserved_tags"]
            and set(plan["preserve_tags"]) == set(PRESERVED_TAGS), "INSTALL_REBIND_SCOPE")
    validate_rebind_baseline(plan["baseline"])
    batch = plan["producer_authority"]["authorization_batch"]
    billing = plan["producer_authority"]["billing_evidence_sha256"]
    producer = manifest["producer"]
    require(type(plan["owner_available_weighted_minutes"]) is int
            and plan["owner_available_weighted_minutes"] >= 420
            and re.fullmatch(r"[0-9a-f]{64}", batch or "") and re.fullmatch(r"[0-9a-f]{64}", billing or "")
            and plan["reserved_weighted_minutes"] == {"ci": 270, "producer": 80, "signing": 70, "total": 420}
            and plan["producer_authority"] == {"schema": "costflow.generic_unsigned_producer_authority.v1",
                "enabled": True, "implementation": producer["identity"],
                "policy_sha256": producer["policy_canonical_sha256"], "workflow_sha256": producer["workflow_sha256"],
                "billing_evidence_sha256": billing, "authorization_batch": batch}, "INSTALL_REBIND_RESOURCE_INPUT")
    require(plan["producer_authority"]["authorization_batch"] != plan["baseline"]["variables"][VARIABLES[3]],
            "INSTALL_REBIND_CONSUMED_BATCH")
    archive = package_path / "signing-complete37.zip"
    require(sha256(archive.read_bytes()) == manifest["signing"]["archive"]["sha256"], "INSTALL_REBIND_ARCHIVE_HASH")
    with zipfile.ZipFile(archive) as zipped:
        require(len(zipped.infolist()) == 37 and set(zipped.namelist()) == set(carrier.FILES)
                and all(not row.is_dir() and row.file_size <= 1024 * 1024
                        and row.external_attr >> 16 == 0o100644 for row in zipped.infolist()), "INSTALL_REBIND_37")
        files = {path: zipped.read(path) for path in sorted(carrier.FILES)}
    rows = [{"path": path, "bytes": len(raw), "sha256": sha256(raw),
             "git_blob": object_id("blob", raw), "mode": "100644"} for path, raw in files.items()]
    require(manifest["signing"]["files"] == rows, "INSTALL_REBIND_FILE_HASH")
    guard_import_closure(plan["baseline"], files)
    entries = copy.deepcopy(plan["baseline"]["entries"])
    entries.update({path: {"mode": "100644", "sha": object_id("blob", raw)} for path, raw in files.items()})
    tree = tree_id(entries)
    commit, body = commit_identity(tree, plan["baseline"]["parent"], plan["commit_body"]["author"]["date"])
    require(plan["candidate"] == {"commit": commit, "tree": tree} and plan["commit_body"] == body
            and plan["tag_body"] == {"ref": "refs/tags/" + REBIND_TAG, "sha": commit}
            and plan["tree_body"] == {"base_tree": plan["baseline"]["tree"], "tree": [
                {"path": path, "mode": "100644", "type": "blob", "sha": object_id("blob", raw)}
                for path, raw in files.items()]}, "INSTALL_REBIND_FROZEN_IDENTITY")
    return plan, files, entries


def rebind_same(api, expected):
    require(rebind_registration(api) == expected, "INSTALL_REBIND_BASELINE_CHANGED")


def control_rebind_requests(package_path, manifest_hash, plan_path, plan_hash, output,
                            authority_path=None, variables_hash=None):
    """Portable exact bodies for existing owner-native API tools; no authentication or writes."""
    plan, files, entries = rebind_material(package_path, manifest_hash, plan_path, plan_hash)
    requests = [{"method": "POST", "endpoint": PREFIX + "/git/blobs",
                 "body": {"encoding": "base64", "content": base64.b64encode(raw).decode()},
                 "expected_sha": entries[path]["sha"], "path": path} for path, raw in files.items()]
    requests += [{"method": "POST", "endpoint": PREFIX + endpoint,
                  "body": plan[key], "expected_sha": plan["candidate"][identity]}
                 for endpoint, key, identity in (("/git/trees", "tree_body", "tree"),
                                                ("/git/commits", "commit_body", "commit"),
                                                ("/git/refs", "tag_body", "commit"))]
    result = {"schema": "costflow.owner_v5_installation_requests.v1", "repository": REPO,
              "plan_sha256": plan_hash, "baseline": plan["baseline"], "requests": requests,
              "before_each_request": "fresh RebindRead-equivalent registration must equal the saved baseline; zero active runs",
              "before_tag": "read candidate commit/full recursive tree and all37 original blobs back before creating absent tag",
              "after_tag": "only new_tag may differ; main, v1-v4, registrations, public variables and Secret names remain exact",
              "api_calls": 0, "dispatch_requested": False, "native_qualified": False}
    if authority_path is not None:
        variables, artifact = rebind_exact_variables(plan, files, authority_path, variables_hash)
        result["artifact_id"] = artifact
        result["variable_requests"] = [{"method": "PATCH", "endpoint": PREFIX + "/actions/variables/" + name,
            "body": {"name": name, "value": variables[name]}, "expected_value_sha256": sha256(variables[name].encode())}
            for name in (VARIABLES[0], VARIABLES[3], VARIABLES[1], VARIABLES[2])]
        result["before_variable_requests"] = "tag already read back at frozen identity; fresh baseline plus that tag; compare after each PATCH"
    new_directory(output)
    write(output / "installation-requests.json", encoded(result))
    return {"candidate": plan["candidate"], "requests": len(requests), "api_calls": 0}


def rebind_candidate_readback(api, plan, files, entries):
    commit = api.call("GET", "/git/commits/" + plan["candidate"]["commit"])
    require(commit["sha"] == plan["candidate"]["commit"] and commit["tree"]["sha"] == plan["candidate"]["tree"]
            and [row["sha"] for row in commit["parents"]] == [plan["baseline"]["parent"]],
            "INSTALL_REBIND_COMMIT_READBACK")
    tree = api.call("GET", "/git/trees/" + plan["candidate"]["tree"] + "?recursive=1")
    leaves = [row for row in tree["tree"] if row["type"] != "tree"]
    actual = {row["path"]: {key: row[key] for key in ("mode", "sha")} for row in leaves}
    require(tree.get("truncated") is False and len(actual) == len(leaves) and actual == entries
            and tree_id(actual) == plan["candidate"]["tree"], "INSTALL_REBIND_TREE_READBACK")
    for path, raw in files.items():
        require(api_blob(api, entries[path]["sha"]) == raw, "INSTALL_REBIND_37_READBACK")


def control_rebind_tag(api, package_path, manifest_hash, plan_path, plan_hash, output):
    """Explicit owner installation: exact objects and one absent v5 tag, no branch/variable writes."""
    plan, files, entries = rebind_material(package_path, manifest_hash, plan_path, plan_hash)
    rebind_same(api, plan["baseline"])
    guard_existing_triggers(api, plan["baseline"])
    new_directory(output)
    for path, raw in files.items():
        rebind_same(api, plan["baseline"])
        blob = api.call("POST", "/git/blobs", {"encoding": "base64", "content": base64.b64encode(raw).decode()})
        require(blob["sha"] == entries[path]["sha"], "INSTALL_REBIND_BLOB_WRITE")
    rebind_same(api, plan["baseline"])
    tree = api.call("POST", "/git/trees", plan["tree_body"])
    require(tree["sha"] == plan["candidate"]["tree"], "INSTALL_REBIND_TREE_WRITE")
    rebind_same(api, plan["baseline"])
    commit = api.call("POST", "/git/commits", plan["commit_body"])
    require(commit["sha"] == plan["candidate"]["commit"], "INSTALL_REBIND_COMMIT_WRITE")
    rebind_candidate_readback(api, plan, files, entries)
    rebind_same(api, plan["baseline"])
    api.call("POST", "/git/refs", plan["tag_body"])
    expected = copy.deepcopy(plan["baseline"])
    expected["new_tag"] = {"type": "commit", "sha": plan["candidate"]["commit"]}
    rebind_same(api, expected)
    rebind_candidate_readback(api, plan, files, entries)
    rebind_same(api, expected)
    result = {"candidate": plan["candidate"], "default_branch": expected["parent"],
              "preserved_tags": expected["preserved_tags"], "controlled_blobs_read_back": 37,
              "public_variables_changed": False, "dispatch_requested": False, "native_qualified": False}
    write(output / "tag-readback.json", encoded(result))
    return result


def rebind_exact_variables(plan, files, authority_path, variables_hash):
    """Verify the existing offline authority output before either owner transport uses it."""
    for name in ("variables.json", "request-binding.json", "authority.json", "native-permission.json",
                 "zero-spend-allocation.json"):
        carrier._ordinary_path(authority_path / name)
    raw = (authority_path / "variables.json").read_bytes()
    require(sha256(raw) == variables_hash, "INSTALL_REBIND_VARIABLES_HASH")
    variables = carrier._json(raw)
    binding = carrier._json((authority_path / "request-binding.json").read_bytes())
    require(binding["implementation"] == plan["candidate"] and binding["new_tag"] == REBIND_TAG
            and binding["policy_sha256"] == sha256(files["scripts/cloud_fixed_signing_policy.json"]),
            "INSTALL_REBIND_AUTHORITY_SCOPE")
    artifact = binding["artifact_id"]
    require(re.fullmatch(r"[1-9][0-9]{0,18}", artifact or "") and int(artifact) <= 2**63 - 1,
            "INSTALL_REBIND_ARTIFACT_INPUT")
    packet, permission, budget, exact = authority(files, plan["candidate"],
        plan["producer_authority"]["authorization_batch"], artifact, plan["baseline_sha256"],
        plan["owner_available_weighted_minutes"])
    existing = validate_rebind_baseline(plan["baseline"])
    for key in ("custody", "confirmation"):
        packet["approval_template"][key] = copy.deepcopy(existing["approval_template"][key])
    exact[VARIABLES[1]], exact[VARIABLES[2]] = encoded(packet).decode(), sha256(encoded(packet))
    require(variables == exact and set(variables) == set(VARIABLES)
            and (authority_path / "authority.json").read_bytes() == encoded(packet)
            and (authority_path / "native-permission.json").read_bytes() == encoded(permission)
            and (authority_path / "zero-spend-allocation.json").read_bytes() == encoded(budget),
            "INSTALL_REBIND_EXACT_AUTHORITY")
    return variables, artifact


def control_rebind_variables(api, package_path, manifest_hash, plan_path, plan_hash,
                             authority_path, variables_hash, output):
    """Explicit later owner operation; four existing public variables, authority hash last."""
    plan, files, entries = rebind_material(package_path, manifest_hash, plan_path, plan_hash)
    variables, artifact = rebind_exact_variables(plan, files, authority_path, variables_hash)
    expected = copy.deepcopy(plan["baseline"])
    expected["new_tag"] = {"type": "commit", "sha": plan["candidate"]["commit"]}
    rebind_same(api, expected)
    rebind_candidate_readback(api, plan, files, entries)
    new_directory(output)
    # Every intermediate combination fails the authority's exact workflow/batch/hash checks.
    for name in (VARIABLES[0], VARIABLES[3], VARIABLES[1], VARIABLES[2]):
        rebind_same(api, expected)
        api.call("PATCH", "/actions/variables/" + name, {"name": name, "value": variables[name]})
        expected["variables"][name] = variables[name]
        rebind_same(api, expected)
    rebind_candidate_readback(api, plan, files, entries)
    rebind_same(api, expected)
    result = {"candidate": plan["candidate"], "artifact_id": artifact,
              "authority_sha256": variables[VARIABLES[2]], "public_variables_read_back": 4,
              "controlled_blobs_read_back": 37, "dispatch_requested": False, "native_qualified": False}
    write(output / "variables-readback.json", encoded(result))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Package", "Check", "Install", "RebindPackage", "RebindPlan", "RebindAuthority",
                                         "RebindRead", "RebindRequests", "RebindTag", "RebindVariables"), default="Check")
    parser.add_argument("--package", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--ci-workflow-sha256", help="RebindPackage only: exact reviewed CI bytes for a new offline packet")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--tree")
    parser.add_argument("--artifact-id")
    parser.add_argument("--authorization-batch")
    parser.add_argument("--owner-available-weighted-minutes", type=int)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--baseline-sha256")
    parser.add_argument("--baseline-archive", type=Path)
    parser.add_argument("--billing-evidence-sha256")
    parser.add_argument("--authority-directory", type=Path)
    parser.add_argument("--variables-sha256")
    parser.add_argument("--inspect-existing-v5", action="store_true",
                        help="RebindRead only: inspect current public state after an uncertain write; no repair")
    args = parser.parse_args()
    api = None
    try:
        require(not args.inspect_existing_v5 or args.mode == "RebindRead", "INSTALL_REBIND_ARGUMENTS")
        require(args.ci_workflow_sha256 is None or args.mode == "RebindPackage", "INSTALL_REBIND_ARGUMENTS")
        if args.mode == "RebindRequests":
            require(all((args.package, args.manifest_sha256, args.plan, args.plan_sha256)), "INSTALL_REBIND_ARGUMENTS")
            require(bool(args.authority_directory) == bool(args.variables_sha256), "INSTALL_REBIND_ARGUMENTS")
            result = control_rebind_requests(args.package, args.manifest_sha256, args.plan, args.plan_sha256, args.output,
                                            args.authority_directory, args.variables_sha256)
        elif args.mode == "RebindRead":
            api = Gh(args.mode)
            result = control_rebind_read(api, args.output, inspect_existing=args.inspect_existing_v5)
        elif args.mode in {"RebindTag", "RebindVariables"}:
            require(all((args.package, args.manifest_sha256, args.plan, args.plan_sha256)), "INSTALL_REBIND_ARGUMENTS")
            api = Gh(args.mode)
            if args.mode == "RebindTag":
                result = control_rebind_tag(api, args.package, args.manifest_sha256, args.plan, args.plan_sha256, args.output)
            else:
                require(all((args.authority_directory, args.variables_sha256)), "INSTALL_REBIND_ARGUMENTS")
                result = control_rebind_variables(api, args.package, args.manifest_sha256, args.plan, args.plan_sha256,
                    args.authority_directory, args.variables_sha256, args.output)
        elif args.mode == "RebindAuthority":
            require(all((args.package, args.plan, args.plan_sha256, args.artifact_id)), "INSTALL_REBIND_ARGUMENTS")
            result = control_rebind_authority(args.package, args.plan, args.plan_sha256, args.output, args.artifact_id)
        elif args.mode == "RebindPlan":
            require(all((args.package, args.manifest_sha256, args.baseline, args.baseline_sha256,
                         args.baseline_archive, args.authorization_batch, args.billing_evidence_sha256,
                         args.owner_available_weighted_minutes)), "INSTALL_REBIND_ARGUMENTS")
            result = control_rebind_plan(args.package, args.manifest_sha256, args.baseline,
                args.baseline_sha256, args.baseline_archive, args.output, args.authorization_batch,
                args.billing_evidence_sha256, args.owner_available_weighted_minutes, args.artifact_id)
        elif args.mode == "RebindPackage":
            require(args.repo is not None, "INSTALL_PACKAGE_ARGUMENTS")
            result = control_rebind_package(args.repo, args.output, ci_workflow_sha256=args.ci_workflow_sha256)
        elif args.mode == "Package":
            require(all((args.repo, args.commit, args.tree)), "INSTALL_PACKAGE_ARGUMENTS")
            result = package(args.repo, args.commit, args.tree, args.output)
        else:
            require(args.package is not None and re.fullmatch(r"[0-9a-f]{64}", args.manifest_sha256 or ""), "INSTALL_PACKAGE_ARGUMENTS")
            api = Gh(args.mode)
            if args.mode == "Check":
                require(all((args.artifact_id, args.authorization_batch, args.owner_available_weighted_minutes)), "INSTALL_CHECK_ARGUMENTS")
                result = check(api, args.package, args.manifest_sha256, args.output, args.artifact_id,
                               args.authorization_batch, args.owner_available_weighted_minutes,
                               dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
            else:
                require(args.plan is not None and re.fullmatch(r"[0-9a-f]{64}", args.plan_sha256 or ""), "INSTALL_PLAN_ARGUMENTS")
                result = install(api, args.package, args.manifest_sha256, args.plan, args.plan_sha256, args.output)
        print(json.dumps({"mode": args.mode, "output": str(args.output), "native_qualified": False,
                          "candidate": result.get("candidate", result.get("source"))}, sort_keys=True))
        return 0
    except (Error, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        code = str(error) if isinstance(error, Error) and re.fullmatch(r"INSTALL[A-Z0-9_]{1,90}", str(error)) else "INSTALLATION_CHECK_OR_WRITE_STOP"
        result = {"status": "blocked", "native_qualified": False, "reason_code": code}
        if isinstance(error, GhError):
            result["api"] = error.diagnostic
        elif api is not None and api.last_api is not None:
            result["last_api"] = api.last_api
        print(json.dumps(result, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
