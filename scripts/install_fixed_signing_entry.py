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
import hashlib
import json
import re
import subprocess
import sys
import urllib.parse
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_fixed_signing_installation as carrier

REPO = "justintanghx/CostFlow-Signing"
PREFIX = "repos/" + REPO
TAG = "costflow-signing-fixed-v1"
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


class Gh:
    """Owner's existing gh authentication. Never echo stderr or request credentials."""
    def call(self, method, suffix, body=None, missing=False):
        require((suffix == "" or suffix.startswith("/")) and ".." not in suffix and "#" not in suffix, "INSTALL_API_PATH")
        args = ["gh", "api", "--hostname", "github.com", "--method", method,
                "-H", "Accept: application/vnd.github+json", "-H", "X-GitHub-Api-Version: 2026-03-10",
                PREFIX + suffix]
        if body is not None:
            args += ["--input", "-"]
        result = subprocess.run(args, input=None if body is None else encoded(body), capture_output=True,
                                check=False, timeout=45)
        if result.returncode != 0:
            # gh puts the public numeric HTTP status on stderr; never return its contents.
            if missing and re.search(rb"\(HTTP 404\)", result.stderr):
                return None
            raise Error("INSTALL_OWNER_GH_READ_OR_WRITE_FAILED")
        return {} if not result.stdout.strip() else carrier._json(result.stdout)


def registration(api):
    repo = api.call("GET", "")
    require(repo["full_name"] == REPO and repo["private"] is True and repo["owner"]["login"] == "justintanghx",
            "INSTALL_DESTINATION_IDENTITY")
    branch = repo["default_branch"]
    require(isinstance(branch, str) and branch and ".." not in branch, "INSTALL_DEFAULT_BRANCH")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Package", "Check", "Install"), default="Check")
    parser.add_argument("--package", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--tree")
    parser.add_argument("--artifact-id")
    parser.add_argument("--authorization-batch")
    parser.add_argument("--owner-available-weighted-minutes", type=int)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    args = parser.parse_args()
    try:
        if args.mode == "Package":
            require(all((args.repo, args.commit, args.tree)), "INSTALL_PACKAGE_ARGUMENTS")
            result = package(args.repo, args.commit, args.tree, args.output)
        else:
            require(args.package is not None and re.fullmatch(r"[0-9a-f]{64}", args.manifest_sha256 or ""), "INSTALL_PACKAGE_ARGUMENTS")
            if args.mode == "Check":
                require(all((args.artifact_id, args.authorization_batch, args.owner_available_weighted_minutes)), "INSTALL_CHECK_ARGUMENTS")
                result = check(Gh(), args.package, args.manifest_sha256, args.output, args.artifact_id,
                               args.authorization_batch, args.owner_available_weighted_minutes,
                               dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
            else:
                require(args.plan is not None and re.fullmatch(r"[0-9a-f]{64}", args.plan_sha256 or ""), "INSTALL_PLAN_ARGUMENTS")
                result = install(Gh(), args.package, args.manifest_sha256, args.plan, args.plan_sha256, args.output)
        print(json.dumps({"mode": args.mode, "output": str(args.output), "native_qualified": False,
                          "candidate": result.get("candidate", result.get("source"))}, sort_keys=True))
        return 0
    except (Error, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        code = str(error) if isinstance(error, Error) and re.fullmatch(r"INSTALL[A-Z0-9_]{1,90}", str(error)) else "INSTALLATION_CHECK_OR_WRITE_STOP"
        print(json.dumps({"status": "blocked", "native_qualified": False, "reason_code": code}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
