"""One bounded v5 artifact consumer; no build, input execution, trust or keys."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import struct
import subprocess
import sys
import zipfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from costflow.services.package_content import _safe_member  # noqa: E402
from scripts import release_signing_preflight as gate  # noqa: E402

REF = "refs/heads/cloud/signing-input-inspection-activation-v5"
WORKFLOW = ".github/workflows/cloud-signing-input-inspection.yml"
SOURCE = {"commit": "550d14fbfb4d90867b66c639fff75237c456020d",
          "tree": "836b8ae9d03b987b198cbaef4976bde835dd3bcf"}
PRODUCER = {"run_id": 37156911118, "run_attempt": 1, "event": "push",
            "workflow_commit": "09d0102fc618858f22056721b1a2ae3ac2055b41",
            "workflow_path": ".github/workflows/cloud-unsigned-product.yml",
            "branch": "cloud/unsigned-product-activation-v5"}
ARTIFACT = {"id": 11285802911, "name": "costflow-unsigned-product", "bytes": 196646150,
            "sha256": "05a78616430b876c7d94528705d18a95a352dce34d5e7d2142845aa9657775d0"}
TRANSPORT = {"bytes": 196645996,
             "sha256": "e643ffd2e8b28aca4632747c220923f38075ba79d3da58495dad3eb15d47adf2",
             "members": 3113}
METADATA = {"experiment.json", "policy.json", "evidence/identity.json",
            "evidence/unsigned-build.json", "evidence/self-test.txt",
            "package-metadata/[Content_Types].xml"}
LIMITS = {"job_minutes": 10, "max_weighted_minutes": 20, "max_runs": 1, "max_attempts": 1,
          "payload_bytes": 1073741824, "source_archive_bytes": 134217728,
          "metadata_bytes": 1048576, "experiment_bytes": gate.MAX_JSON,
          "receipt_bytes": 65536, "upload_bytes": 131072,
          "retention_days": 1, "max_incremental_usd": 0}
SDK_PATH = "C:/Program Files (x86)/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe"
FALSE = {"product_acceptance_qualified": False, "release_qualified": False,
         "signing_qualified": False, "timestamp_qualified": False, "cleanup_qualified": False,
         "promotion_allowed": False, "key_operations_performed": False,
         "input_application_executed": False, "trust_store_changed": False}
FILES = {WORKFLOW, "scripts/cloud_signing_input_inspection.py",
         "scripts/Measure-CostFlowSigningSdk.ps1", "scripts/cloud_signing_policy.json",
         "scripts/release_signing_preflight.py", "costflow/__init__.py",
         "costflow/services/package_content.py"}


def require(value, code):
    gate._require(value, code, code)


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, timeout=20).decode().strip()


def packet(root=ROOT):
    require(not git(root, "status", "--porcelain"), "INSPECTION_IMPLEMENTATION_DIRTY")
    return {"schema": "costflow.signing_input_inspection_approval.v1", "enabled": False,
            "repository": gate.REPOSITORY, "owner": "justintanghx",
            "implementation": {"commit": git(root, "rev-parse", "HEAD"),
                               "tree": git(root, "rev-parse", "HEAD^{tree}")},
            "files": {name: gate._sha256(root / name) for name in sorted(FILES)},
            "activation": {"ref": REF, "workflow_path": WORKFLOW}, "limits": LIMITS,
            "input": {"source": SOURCE, "producer": PRODUCER, "artifact": ARTIFACT,
                      "transport": TRANSPORT, "sign_targets": ["CostFlow.exe"]},
            "zero_spend": {"approved": False, "evidence_sha256": ""}}


def verify_allocation(approval, context, history, root=ROOT):
    expected = packet(root)
    expected.update(enabled=True, zero_spend={"approved": True,
                                             "evidence_sha256": approval.get("zero_spend", {}).get("evidence_sha256")})
    require(gate._same(approval, expected)
            and gate._hex(expected["zero_spend"]["evidence_sha256"]), "INSPECTION_ALLOCATION_DIFFERS")
    require(context.get("FROZEN_IMPLEMENTATION_SHA") == expected["implementation"]["commit"]
            and context.get("FROZEN_IMPLEMENTATION_TREE") == expected["implementation"]["tree"],
            "INSPECTION_CHECKOUT_PINS_DIFFER")
    fixed = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": gate.REPOSITORY,
             "GITHUB_EVENT_NAME": "push", "GITHUB_REF": REF, "GITHUB_JOB": "input_inspection",
             "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
             "GITHUB_RUN_ATTEMPT": "1", "RUNNER_OS": "Windows", "RUNNER_ENVIRONMENT": "github-hosted"}
    require(sys.platform == "win32" and all(context.get(k) == v for k, v in fixed.items()),
            "INSPECTION_OWNER_HOSTED_CONTEXT_DIFFERS")
    activation = context.get("GITHUB_SHA")
    require(gate._hex(activation, 40) and context.get("GITHUB_WORKFLOW_SHA") == activation,
            "INSPECTION_ACTIVATION_DIFFERS")
    event_path = Path(context["GITHUB_EVENT_PATH"])
    event = gate._json(event_path, gate._sha256(event_path))
    require(all(gate._same(event.get(k), v) for k, v in {
        "created": True, "deleted": False, "forced": False, "before": "0" * 40,
        "after": activation, "ref": REF}.items()), "INSPECTION_FRESH_PUSH_REQUIRED")
    runs = history.get("workflow_runs")
    require(history.get("total_count") == 1 and isinstance(runs, list) and len(runs) == 1,
            "INSPECTION_ALLOCATION_CONSUMED")
    run = runs[0]
    require(str(run.get("id")) == context.get("GITHUB_RUN_ID") and type(run.get("run_attempt")) is int
            and run["run_attempt"] == 1 and run.get("event") == "push" and run.get("head_sha") == activation
            and run.get("head_branch") == REF.removeprefix("refs/heads/") and run.get("path") == WORKFLOW
            and run.get("actor", {}).get("login") == run.get("triggering_actor", {}).get("login") == "justintanghx",
            "INSPECTION_CURRENT_RUN_DIFFERS")


def verify_provenance(run, artifact, source):
    require(type(run.get("id")) is int and run["id"] == PRODUCER["run_id"]
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1
            and run.get("event") == "push" and run.get("status") == "completed"
            and run.get("conclusion") == "success" and run.get("head_sha") == PRODUCER["workflow_commit"]
            and run.get("head_branch") == PRODUCER["branch"] and run.get("path") == PRODUCER["workflow_path"]
            and run.get("actor", {}).get("login") == run.get("triggering_actor", {}).get("login") == "justintanghx"
            and run.get("repository", {}).get("full_name") == run.get("head_repository", {}).get("full_name") == gate.REPOSITORY
            and run["repository"].get("id") == run["head_repository"].get("id") == 1250301815,
            "INSPECTION_PRODUCER_DIFFERS")
    arun = artifact.get("workflow_run", {})
    require(all(gate._same(artifact.get(k), v) for k, v in {
        "id": ARTIFACT["id"], "name": ARTIFACT["name"], "size_in_bytes": ARTIFACT["bytes"],
        "digest": "sha256:" + ARTIFACT["sha256"], "expired": False}.items())
        and all(gate._same(arun.get(k), v) for k, v in {
            "id": PRODUCER["run_id"], "head_sha": PRODUCER["workflow_commit"],
            "head_branch": PRODUCER["branch"], "repository_id": 1250301815,
            "head_repository_id": 1250301815}.items()), "INSPECTION_ARTIFACT_DIFFERS")
    require(source.get("sha") == SOURCE["commit"] and source.get("tree", {}).get("sha") == SOURCE["tree"],
            "INSPECTION_SOURCE_TREE_DIFFERS")


ZIP_BASENAMES = {"unsigned-product.zip", "source.zip", "CostFlow.exe", "experiment.json", "policy.json",
                 "identity.json", "unsigned-build.json", "self-test.txt", "[Content_Types].xml",
                 "_baked_version.txt", "cacert.pem"}
ZIP_TYPES = {0: "unspecified", stat.S_IFREG: "regular", stat.S_IFDIR: "directory",
             stat.S_IFLNK: "symlink", stat.S_IFIFO: "fifo", stat.S_IFCHR: "char_device",
             stat.S_IFBLK: "block_device", stat.S_IFSOCK: "socket"}
ZIP_FACT_FIELDS = {"archive_kind", "member_category", "safe_basename", "member_relative_path", "member_name_sha256", "member_index",
                   "create_system", "external_attr_hex", "mode_hex", "type_hex", "derived_type",
                   "dos_attributes_hex", "file_size", "compression_method", "flag_bits_hex", "predicate"}


def zip_member_category(name):
    category = "none" if name is None else "other"
    if name == "unsigned-product.zip":
        category = "transport"
    elif name == "source.zip":
        category = "source"
    elif name and name.startswith("payload/"):
        category = "payload"
    elif name and name.startswith("evidence/"):
        category = "evidence"
    elif name in METADATA:
        category = "metadata"
    return category


def public_member_path(name):
    """Locate public build resources only; never export unsafe or private names."""
    if not isinstance(name, str):
        return None
    relative = name.removeprefix("payload/")
    if not (name.startswith("payload/") or name in METADATA | {"source.zip", "unsigned-product.zip"}):
        return None
    if gate._inventory_path_reason(relative) is not None:
        return None
    if private_member(name) and name != "payload/_internal/certifi/cacert.pem":
        return None
    return name


def private_member(name):
    # Path.suffix omits a leading-dot basename; .NET GetExtension does not.
    return Path(name).suffix.casefold() in gate.PRIVATE_SUFFIXES or name.rsplit("/", 1)[-1].casefold() in gate.PRIVATE_SUFFIXES


def zip_facts(kind, row, index, predicate):
    # Public project paths are owner-authorized, bounded and layout-specific.
    # Unsafe/private/normalized names retain only a digest and category.
    name = row.filename if row else None
    relative = public_member_path(name) if row and row.orig_filename == name else None
    basename = name.rsplit("/", 1)[-1] if name else None
    mode = row.external_attr >> 16 if row else None
    file_type = stat.S_IFMT(mode) if row else None
    return {"archive_kind": kind, "member_category": zip_member_category(name),
            "safe_basename": basename if basename in ZIP_BASENAMES and relative is not None else None,
            "member_relative_path": relative,
            "member_name_sha256": digest(name.encode("utf-8", errors="surrogatepass")) if row else None,
            "member_index": index, "create_system": row.create_system if row else None,
            "external_attr_hex": f"0x{row.external_attr:08x}" if row else None,
            "mode_hex": f"0x{mode:04x}" if row else None,
            "type_hex": f"0x{file_type:04x}" if row else None,
            "derived_type": ZIP_TYPES.get(file_type, "unknown") if row else None,
            "dos_attributes_hex": f"0x{row.external_attr & 0xffff:04x}" if row else None,
            "file_size": row.file_size if row and 0 <= row.file_size < 2 ** 63 else None,
            "compression_method": row.compress_type if row else None,
            "flag_bits_hex": f"0x{row.flag_bits:04x}" if row else None, "predicate": predicate}


@contextmanager
def zip_observation(kind, row=None, index=None):
    """Attach bounded facts at the current container/member, preserving the first rejection."""
    try:
        yield
    except Exception as error:
        if not hasattr(error, "public_zip_diagnostic"):
            code = getattr(error, "code", None) or gate._rejection_code(error)
            if isinstance(error, zipfile.BadZipFile):
                code = "INSPECTION_ZIP_READ_FAILED"
            replacement = gate.PreparationError(code, code)
            replacement.public_zip_diagnostic = zip_facts(kind, row, index, code)
            raise replacement from None
        raise


def bounded_zip(path, count, total, kind="unspecified"):
    """Inspect the actual producer's DOS/Unix formats without requiring S_IFREG."""
    with zip_observation(kind):
        gate._ordinary(path)
        with zipfile.ZipFile(path) as z:
            rows = z.infolist()
            require(len(rows) == count, "INSPECTION_ZIP_COUNT")
            names = set()
            unpacked = 0
            for index, row in enumerate(rows):
                with zip_observation(kind, row, index):
                    _safe_member(row)
                    # The producer inventory validates relative resources before
                    # adding this exact layout prefix (240 + 8 characters).
                    name = row.filename.removeprefix("payload/") if kind == "transport" else row.filename
                    reason = gate._inventory_path_reason(name)
                    require(reason is None, "INSPECTION_ZIP_PATH")
                    require(row.filename.casefold() not in names, "INSPECTION_ZIP_DUPLICATE")
                    names.add(row.filename.casefold())
                    require(row.create_system in {0, 3}, "INSPECTION_ZIP_CREATOR_UNSUPPORTED")
                    mode = row.external_attr >> 16
                    file_type = stat.S_IFMT(mode)
                    require(not row.is_dir() and file_type != stat.S_IFDIR, "INSPECTION_ZIP_DIRECTORY")
                    # Unix type is authoritative for creator 3. CPython Windows
                    # write also retains a legacy Unix mode; writestr retains only
                    # permissions. Both are supported, but special-type hints are
                    # refused even with a DOS creator rather than silently ignored.
                    require(file_type in {0, stat.S_IFREG}, "INSPECTION_ZIP_SPECIAL_TYPE")
                    dos = row.external_attr & 0xffff
                    require(not dos & 0x10, "INSPECTION_ZIP_DOS_DIRECTORY")
                    require(not dos & 0x08, "INSPECTION_ZIP_DOS_VOLUME")
                    require(not dos & 0x40, "INSPECTION_ZIP_DOS_DEVICE")
                    require(not dos & 0x400, "INSPECTION_ZIP_DOS_REPARSE")
                    require(dos == 0x80 or not dos & ~0x27, "INSPECTION_ZIP_DOS_ATTRIBUTES_UNSUPPORTED")
                    require(row.file_size >= 0 and (row.file_size > 0 or (kind == "transport" and row.filename.startswith("payload/")
                            and Path(name).suffix.casefold() not in {".exe", ".dll", ".pyd", ".sys"})),
                            "INSPECTION_ZIP_EMPTY_MEMBER")
                    unpacked += row.file_size
                    require(unpacked <= total, "INSPECTION_ZIP_UNPACKED_CAP")
                    require(row.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED},
                            "INSPECTION_ZIP_COMPRESSION_UNSUPPORTED")
                    public_ca = row.filename == "payload/_internal/certifi/cacert.pem"
                    require(not private_member(row.filename) or public_ca,
                            "INSPECTION_PRIVATE_MEMBER")
            return {r.filename: r for r in rows}


def copy_member(z, name, target, cap):
    kind = "outer" if name == "unsigned-product.zip" else "transport"
    with zip_observation(kind):
        info = z.getinfo(name)
        with zip_observation(kind, info, z.infolist().index(info)):
            require(0 < info.file_size <= cap, "INSPECTION_MEMBER_CAP")
            with z.open(info) as src, target.open("xb") as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)
            require(target.stat().st_size == info.file_size, "INSPECTION_MEMBER_LENGTH")


def json_member(z, name):
    with zip_observation("transport"):
        info = z.getinfo(name)
        with zip_observation("transport", info, z.infolist().index(info)):
            cap = LIMITS["experiment_bytes"] if name == "experiment.json" else LIMITS["metadata_bytes"]
            require(0 < info.file_size <= cap, "INSPECTION_METADATA_CAP")
            raw = z.read(name)
            value = json.loads(raw, object_pairs_hook=gate._unique_object, parse_constant=gate._nonfinite_json)
            require(isinstance(value, dict), "INSPECTION_METADATA_OBJECT")
            return value, {"path": name, "bytes": len(raw), "sha256": digest(raw)}


def bytes_member(z, name, cap, predicate):
    with zip_observation("transport"):
        info = z.getinfo(name)
        with zip_observation("transport", info, z.infolist().index(info)):
            require(0 < info.file_size <= cap, predicate)
            return z.read(info)


def unsigned_pe(z):
    """Read only the owned main PE header; never launch a candidate or SDK tool."""
    info = z.getinfo("payload/CostFlow.exe")
    with zip_observation("transport", info, z.infolist().index(info)):
        with z.open(info) as f:
            dos = f.read(64)
            require(len(dos) == 64 and dos[:2] == b"MZ", "INSPECTION_MAIN_PE_DOS")
            offset = struct.unpack_from("<I", dos, 60)[0]
            require(64 <= offset <= 65536 and offset + 264 <= info.file_size, "INSPECTION_MAIN_PE_OFFSET")
            f.seek(offset)
            header = f.read(264)
        require(len(header) == 264 and header[:4] == b"PE\0\0", "INSPECTION_MAIN_PE_SIGNATURE")
        machine, sections, _, _, _, optional, flags = struct.unpack_from("<HHIIIHH", header, 4)
        require(machine == 0x8664 and 0 < sections <= 96 and optional >= 240
                and flags & 2 and not flags & 0x2000 and struct.unpack_from("<H", header, 24)[0] == 0x20B,
                "INSPECTION_MAIN_PE_X64")
        directories = struct.unpack_from("<I", header, 24 + 108)[0]
        require(directories >= 5 and struct.unpack_from("<II", header, 24 + 112 + 32) == (0, 0),
                "INSPECTION_MAIN_ALREADY_SIGNED")
        return {"machine": "x64", "optional_header": "PE32+", "certificate_table_absent": True}


def inspect_archive(outer, scratch, policy):
    gate.check_policy(policy)
    require(policy["source"]["commit"] == SOURCE["commit"] and policy["source"]["tree"] == SOURCE["tree"]
            and policy["source"]["release_version"] == "2.4.7-rc.1", "INSPECTION_POLICY_SOURCE")
    require(outer.stat().st_size == ARTIFACT["bytes"] and gate._sha256(outer) == ARTIFACT["sha256"],
            "INSPECTION_OUTER_BYTES")
    members = bounded_zip(outer, 1, TRANSPORT["bytes"], "outer")
    with zip_observation("outer", next(iter(members.values())), 0):
        require(set(members) == {"unsigned-product.zip"}, "INSPECTION_OUTER_MEMBER")
    require(not scratch.exists(), "INSPECTION_SCRATCH_EXISTS")
    require(not any(p.is_symlink() or p.is_junction() for p in scratch.parents), "INSPECTION_SCRATCH_LINK")
    scratch.mkdir()
    inner = scratch / "unsigned-product.zip"
    with zip_observation("outer"), zipfile.ZipFile(outer) as z:
        copy_member(z, "unsigned-product.zip", inner, TRANSPORT["bytes"])
    require(inner.stat().st_size == TRANSPORT["bytes"] and gate._sha256(inner) == TRANSPORT["sha256"],
            "INSPECTION_TRANSPORT_BYTES")
    infos = bounded_zip(inner, TRANSPORT["members"], LIMITS["payload_bytes"]
                        + LIMITS["source_archive_bytes"] + (len(METADATA) - 1) * LIMITS["metadata_bytes"]
                        + LIMITS["experiment_bytes"], "transport")
    with zip_observation("transport"), zipfile.ZipFile(inner) as z:
        experiment, exp_row = json_member(z, "experiment.json")
        actual_policy, policy_row = json_member(z, "policy.json")
        require(gate._same(actual_policy, policy), "INSPECTION_TRANSPORT_POLICY")
        require(experiment.get("schema") == "costflow.unsigned_product_result.v1"
                and experiment.get("passed") is True and experiment.get("source") == SOURCE
                and experiment.get("version") == "2.4.7-rc.1" and experiment.get("product_code_used") is True
                and experiment.get("self_test_executed") is True,
                "INSPECTION_EXPERIMENT_IDENTITY")
        require(all(experiment.get(k) is False for k in (
            "release_qualified", "signed_qualified", "real_signing_qualified", "product_acceptance_qualified",
            "inno_full_setup_qualified", "installer_executed", "trust_store_changed", "key_operations_performed",
            "signing_allowed", "signing_intake_eligible", "production_changed")), "INSPECTION_EXPERIMENT_SCOPE")
        build = experiment.get("build", {})
        require(all(gate._same(build.get(k), v) for k, v in {
            "repository": gate.REPOSITORY, "event": "push", "workflow_commit": PRODUCER["workflow_commit"],
            "actor": "justintanghx", "run_id": str(PRODUCER["run_id"]), "run_attempt": 1,
            "python": "3.13.7"}.items()), "INSPECTION_BUILD_IDENTITY")
        rows = experiment.get("payload")
        declared = gate._declared_inventory(rows)
        require(sum(r["bytes"] for r in rows) <= LIMITS["payload_bytes"], "INSPECTION_PAYLOAD_CAP")
        require(set(infos) == {"payload/" + name for name in declared} | METADATA | {"source.zip"},
                "INSPECTION_MEMBER_COVERAGE")
        identity, identity_row = json_member(z, "evidence/identity.json")
        unsigned, unsigned_row = json_member(z, "evidence/unsigned-build.json")
        selftest = bytes_member(z, "evidence/self-test.txt", LIMITS["metadata_bytes"], "INSPECTION_SELFTEST_CAP")
        selftest_row = {"path": "evidence/self-test.txt", "bytes": len(selftest), "sha256": digest(selftest)}
        require(all(gate._same(identity.get(k), v) for k, v in {
            "head": SOURCE["commit"], "tree": SOURCE["tree"], "dirty": False, "release_qualified": False,
            "command": "build-unsigned", "platform": "win32", "python": "3.13.7"}.items()),
            "INSPECTION_ORIGINAL_SOURCE")
        main = declared.get("CostFlow.exe")
        require(main is not None and unsigned.get("schema") == "costflow.unsigned_build.v1"
                and unsigned.get("source") == SOURCE and unsigned.get("release_qualified") is False
                and unsigned.get("self_test_sha256") == digest(selftest)
                and selftest.splitlines() and selftest.splitlines()[-1] == b"SELFTEST_OK"
                and b"SELFTEST_FAILED" not in selftest
                and unsigned.get("executable") == {"name": "CostFlow.exe", "bytes": main["bytes"], "sha256": main["sha256"]},
                "INSPECTION_ORIGINAL_BUILD_SELFTEST")
        require(bytes_member(z, "payload/_internal/_baked_version.txt", 128,
                             "INSPECTION_BAKED_VERSION").strip() == b"2.4.7-rc.1", "INSPECTION_BAKED_VERSION")
        source = scratch / "source.zip"
        copy_member(z, "source.zip", source, LIMITS["source_archive_bytes"])
        # Git source archives retain the shared directory/empty-source semantics.
        with zip_observation("source"):
            gate.verify_source_archive(policy, source)
        additions = [exp_row, policy_row, identity_row, unsigned_row, selftest_row,
                     {"path": "source.zip", "bytes": source.stat().st_size, "sha256": gate._sha256(source)}]
        xml = "package-metadata/[Content_Types].xml"
        raw = bytes_member(z, xml, LIMITS["metadata_bytes"], "INSPECTION_XML_CAP")
        additions.append({"path": xml, "bytes": len(raw), "sha256": digest(raw)})
        ca = "payload/_internal/certifi/cacert.pem"
        if ca in infos:
            ca_dir = scratch / "_internal/certifi"
            ca_dir.mkdir(parents=True)
            ca_path = ca_dir / "cacert.pem"
            copy_member(z, ca, ca_path, gate.MAX_JSON)
            gate._ordinary(ca_path, public_ca_bundle=True)
        pe = unsigned_pe(z)
    # Shared checker reopens every CRC/hash and preserves all ZIP security rules.
    with zip_observation("transport"):
        readback_diagnostic = {}
        try:
            gate.verify_packaged_tree({"files": rows}, inner, "transport", additions,
                                      diagnostics=readback_diagnostic)
        except Exception:
            index = readback_diagnostic.get("member_index")
            info = list(infos.values())[index] if type(index) is int and 0 <= index < len(infos) else None
            with zip_observation("transport", info, index if info is not None else None):
                raise
    require(gate._sha256(outer) == ARTIFACT["sha256"] and gate._sha256(inner) == TRANSPORT["sha256"],
            "INSPECTION_ARCHIVE_CHANGED")
    manifest = {"schema": "costflow.internal_test_signing_input.v1", "scope": "existing-v5-internal-test-only",
                "source": policy["source"], "recipe_sha256": policy["recipe_sha256"],
                "producer": PRODUCER, "artifact": {**ARTIFACT, "transport": TRANSPORT},
                "source_archive": {"bytes": source.stat().st_size, "sha256": gate._sha256(source)},
                "files": sorted(rows, key=lambda r: r["path"]), "sign_targets": ["CostFlow.exe"],
                "original_evidence": [identity_row, unsigned_row, selftest_row], "qualification": FALSE}
    return manifest, {**main, "pe": pe}


def sdk_organization(der_hex):
    """Decode only the bounded public DN's organization RDN; display text is not identity."""
    require(isinstance(der_hex, str) and 0 < len(der_hex) <= 4096
            and len(der_hex) % 2 == 0 and re.fullmatch("[0-9a-f]+", der_hex), "SDK_SUBJECT_DER_REQUIRED")
    raw = bytes.fromhex(der_hex)

    def item(data, at):
        require(at + 2 <= len(data), "SDK_SUBJECT_DER_TRUNCATED")
        tag, length = data[at:at + 2]
        start = at + 2
        if length & 128:
            count = length & 127
            require(1 <= count <= 2 and start + count <= len(data)
                    and data[start] != 0, "SDK_SUBJECT_DER_LENGTH")
            length = int.from_bytes(data[start:start + count], "big")
            require(length >= 128, "SDK_SUBJECT_DER_LENGTH")
            start += count
        require(start + length <= len(data), "SDK_SUBJECT_DER_TRUNCATED")
        return tag, data[start:start + length], start + length

    tag, name, end = item(raw, 0)
    require(tag == 0x30 and end == len(raw), "SDK_SUBJECT_DER_NAME")
    organizations = []
    at = 0
    while at < len(name):
        tag, rdn, at = item(name, at)
        require(tag == 0x31 and rdn, "SDK_SUBJECT_DER_RDN")
        cursor = 0
        while cursor < len(rdn):
            tag, attribute, cursor = item(rdn, cursor)
            require(tag == 0x30, "SDK_SUBJECT_DER_ATTRIBUTE")
            tag, oid, offset = item(attribute, 0)
            require(tag == 6, "SDK_SUBJECT_DER_OID")
            tag, value, finish = item(attribute, offset)
            require(finish == len(attribute), "SDK_SUBJECT_DER_ATTRIBUTE")
            if oid == b"\x55\x04\x0a":
                require(tag in {12, 19, 20, 30}, "SDK_SUBJECT_DER_STRING")
                organizations.append(value.decode({12: "utf-8", 19: "ascii", 20: "latin1", 30: "utf-16-be"}[tag]))
    require(organizations == ["Microsoft Corporation"], "SDK_MICROSOFT_ORGANIZATION_REQUIRED")
    return organizations[0]


def verify_sdk(value):
    fields = {"schema", "path", "bytes", "sha256_before", "sha256_after", "status", "signature_type",
              "subject", "issuer", "thumbprint", "certificate_sha256", "code_signing_eku",
              "file_version", "product_version", "machine", "image_os", "image_version",
              "subject_der_hex", "organization", "organization_count"}
    require(set(value) == fields and value["schema"] == "costflow.signing_sdk_observation.v1"
            and value["path"] == SDK_PATH and type(value["bytes"]) is int and 0 < value["bytes"] <= 16777216
            and gate._hex(value["sha256_before"]) and value["sha256_before"] == value["sha256_after"]
            and value["status"] == "Valid" and value["signature_type"] in {"Authenticode", "Catalog"}
            and isinstance(value["subject"], str)
            and value["organization"] == sdk_organization(value["subject_der_hex"])
            and type(value["organization_count"]) is int and value["organization_count"] == 1
            and value["code_signing_eku"] is True
            and gate._hex(value["certificate_sha256"]) and value["machine"] == "x64"
            and isinstance(value["thumbprint"], str) and re.fullmatch(r"[0-9A-F]{40}", value["thumbprint"])
            and all(isinstance(value[k], str) and 0 < len(value[k]) <= 512 for k in
                    ("subject", "issuer", "file_version", "product_version", "image_os", "image_version"))
            and re.fullmatch(r"10\.0\.26100\.[0-9]{1,5}", value["product_version"])
            and int(value["product_version"].rsplit(".", 1)[1]) <= 65535,
            "INSPECTION_MICROSOFT_SDK_DIFFERS")
    return value


def write_receipt(path, value):
    raw = encoded(value)
    require(len(raw) <= LIMITS["receipt_bytes"], "INSPECTION_RECEIPT_CAP")
    with path.open("xb") as f:
        f.write(raw)
    require(gate._sha256(path) == digest(raw), "INSPECTION_RECEIPT_CHANGED")


def diagnostic(stage, error=None, predicate=None):
    code = predicate or (gate._rejection_code(error) if error else "INSPECTION_STAGE_PASSED")
    if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9_]{1,80}", code):
        code = "INSPECTION_UNEXPECTED_EXCEPTION"
    name = type(error).__module__ + "." + type(error).__qualname__ if error else None
    if name and not re.fullmatch(r"[A-Za-z0-9_.]{1,256}", name):
        name = "UnknownException"
    def integer(value):
        return value if type(value) is int and -(2 ** 31) <= value < 2 ** 31 else None
    return {"stage": stage, "predicate": code, "exception_type": name,
            "hresult": integer(getattr(error, "hresult", None)),
            "os_error_code": integer(getattr(error, "winerror", getattr(error, "errno", None))),
            "subprocess_exit_code": integer(getattr(error, "returncode", None)), "exit_code": 1 if error else 0}


def failed_result(stage, error):
    result = {"schema": "costflow.internal_test_input_inspection.v1", "passed": False,
            "internal_input_inspection_ready": False, "failure_code": diagnostic(stage, error)["predicate"],
            "diagnostic": diagnostic(stage, error), **FALSE}
    facts = getattr(error, "public_zip_diagnostic", None)
    if facts is not None:
        verify_zip_facts(facts, result["failure_code"])
        result["zip_rejection"] = facts
    return result


def verify_zip_facts(value, predicate):
    require(isinstance(value, dict) and set(value) == ZIP_FACT_FIELDS
            and value["archive_kind"] in {"outer", "transport", "source", "unspecified"}
            and value["member_category"] in {"none", "other", "transport", "source", "payload", "evidence", "metadata"}
            and (value["safe_basename"] is None or value["safe_basename"] in ZIP_BASENAMES)
            and (value["member_name_sha256"] is None or gate._hex(value["member_name_sha256"]))
            and value["predicate"] == predicate
            and re.fullmatch(r"[A-Z0-9_]{1,80}", predicate), "INSPECTION_ZIP_DIAGNOSTIC_FIELDS")
    name = value["member_relative_path"]
    require(name is None or public_member_path(name) == name
            and value["member_name_sha256"] == digest(name.encode("utf-8"))
            and value["member_category"] == zip_member_category(name)
            and (value["safe_basename"] is None or value["safe_basename"] == name.rsplit("/", 1)[-1]),
            "INSPECTION_ZIP_DIAGNOSTIC_FIELDS")
    for key, cap in (("member_index", gate.MAX_FILES), ("create_system", 255), ("file_size", 2 ** 63 - 1),
                     ("compression_method", 65535)):
        require(value[key] is None or type(value[key]) is int and 0 <= value[key] <= cap,
                "INSPECTION_ZIP_DIAGNOSTIC_FIELDS")
    for key, width in (("external_attr_hex", 8), ("mode_hex", 4), ("type_hex", 4),
                       ("dos_attributes_hex", 4), ("flag_bits_hex", 4)):
        require(value[key] is None or isinstance(value[key], str)
                and re.fullmatch(rf"0x[0-9a-f]{{{width}}}", value[key]), "INSPECTION_ZIP_DIAGNOSTIC_FIELDS")
    require(value["derived_type"] is None or value["derived_type"] in {*ZIP_TYPES.values(), "unknown"},
            "INSPECTION_ZIP_DIAGNOSTIC_FIELDS")
    if value["create_system"] is None:
        require(value["member_category"] == "none" and all(value[k] is None for k in
                ZIP_FACT_FIELDS - {"archive_kind", "member_category", "predicate"}), "INSPECTION_ZIP_DIAGNOSTIC_FIELDS")
    else:
        require(value["member_category"] != "none" and value["member_name_sha256"] is not None
                and all(value[k] is not None for k in ("external_attr_hex", "mode_hex", "type_hex",
                    "derived_type", "dos_attributes_hex", "compression_method", "flag_bits_hex")),
                "INSPECTION_ZIP_DIAGNOSTIC_FIELDS")
        attr = int(value["external_attr_hex"], 16)
        file_type = stat.S_IFMT(attr >> 16)
        require(value["mode_hex"] == f"0x{attr >> 16:04x}" and value["type_hex"] == f"0x{file_type:04x}"
                and value["derived_type"] == ZIP_TYPES.get(file_type, "unknown")
                and value["dos_attributes_hex"] == f"0x{attr & 0xffff:04x}", "INSPECTION_ZIP_DIAGNOSTIC_FIELDS")


def read_stage_receipt(path, kind, approval, context):
    """Reject arbitrary fields and stale identities before anything reaches the small bundle."""
    try:
        alternate = path.with_name(path.name + ".failure.json")
        if alternate.exists():
            path = alternate
        gate._ordinary(path)
        require(0 < path.stat().st_size <= 32768, "INSPECTION_STAGE_RECEIPT_CAP")
        value = gate._json(path, gate._sha256(path))
        if kind == "input":
            allowed = {"schema", "passed", "internal_input_inspection_ready", "scope", "approval_sha256",
                       "implementation", "consumer", "producer", "artifact", "source", "source_archive",
                       "internal_manifest_sha256", "payload_inventory_sha256", "payload_files", "payload_bytes",
                       "sign_targets", "original_evidence", "api_record_sha256", "diagnostic", "failure_code",
                       "receipt_write_diagnostic", "zip_rejection", *FALSE}
            require(set(value) <= allowed and value.get("schema") == "costflow.internal_test_input_inspection.v1"
                    and type(value.get("passed")) is bool
                    and value.get("internal_input_inspection_ready") is False
                    and all(value.get(k) is False for k in FALSE), "INSPECTION_INPUT_RECEIPT_FIELDS")
            if not value["passed"]:
                require(set(value) <= {"schema", "passed", "internal_input_inspection_ready", "failure_code",
                                      "diagnostic", "receipt_write_diagnostic", "zip_rejection", *FALSE},
                        "INSPECTION_INPUT_FAILURE_FIELDS")
            else:
                require("zip_rejection" not in value, "INSPECTION_INPUT_RECEIPT_FIELDS")
        else:
            require(set(value) <= {"schema", "passed", "tool", "diagnostic", "cleanup_diagnostic",
                    "receipt_write_diagnostic", "consumer", "implementation", "key_operations_performed",
                    "input_application_executed", "trust_store_changed"}
                    and value.get("schema") == "costflow.signing_sdk_receipt.v1"
                    and type(value.get("passed")) is bool
                    and all(value.get(k) is False for k in
                            ("key_operations_performed", "input_application_executed", "trust_store_changed")),
                    "INSPECTION_SDK_RECEIPT_FIELDS")
            tool = value.get("tool")
            allowed_tool = {"schema", "path", "bytes", "sha256_before", "sha256_after", "status", "signature_type",
                            "subject", "issuer", "thumbprint", "certificate_sha256", "code_signing_eku", "file_version",
                            "product_version", "machine", "image_os", "image_version", "subject_der_hex",
                            "organization", "organization_count"}
            require(isinstance(tool, dict) and set(tool) <= allowed_tool and tool.get("path") == SDK_PATH,
                    "INSPECTION_SDK_PUBLIC_FIELDS")
            require(all(item is None or type(item) in {int, bool} or
                        (isinstance(item, str) and len(item) <= (4096 if key == "subject_der_hex" else 512))
                        for key, item in tool.items()), "INSPECTION_SDK_PUBLIC_FIELDS")
        for key in ("diagnostic", "cleanup_diagnostic", "receipt_write_diagnostic"):
            record = value.get(key)
            if record is not None:
                require(isinstance(record, dict) and set(record) <= {"stage", "predicate", "exception_type",
                        "hresult", "exit_code", "os_error_code", "subprocess_exit_code"}
                        and re.fullmatch(r"[a-z0-9-]{1,64}", record.get("stage", ""))
                        and re.fullmatch(r"[A-Z0-9_]{1,80}", record.get("predicate", ""))
                        and (record.get("exception_type") is None or
                             re.fullmatch(r"[A-Za-z0-9_.+]{1,256}", record["exception_type"]))
                        and all(record.get(k) is None or type(record[k]) is int for k in
                                ("hresult", "exit_code", "os_error_code", "subprocess_exit_code")),
                        "INSPECTION_DIAGNOSTIC_FIELDS")
        if kind == "input" and not value["passed"]:
            require(isinstance(value.get("failure_code"), str)
                    and re.fullmatch(r"[A-Z0-9_]{1,80}", value["failure_code"])
                    and value["failure_code"] == value.get("diagnostic", {}).get("predicate"),
                    "INSPECTION_FAILURE_CODE_REJECTED")
            if "zip_rejection" in value:
                verify_zip_facts(value["zip_rejection"], value["failure_code"])
        if value["passed"]:
            require(gate._same(value.get("implementation"), approval["implementation"]) and gate._same(value.get("consumer"), {
                "run_id": context["GITHUB_RUN_ID"], "workflow_sha": context["GITHUB_WORKFLOW_SHA"]}),
                "INSPECTION_STAGE_RECEIPT_IDENTITY")
            if kind == "sdk":
                verify_sdk(value["tool"])
            else:
                require(value.get("approval_sha256") == context["FROZEN_APPROVAL_SHA256"]
                        and gate._same(value.get("producer"), PRODUCER)
                        and gate._same(value.get("artifact"), {**ARTIFACT, "transport": TRANSPORT})
                        and gate._same(value.get("source"), gate._json(ROOT / "scripts/cloud_signing_policy.json",
                                       approval["files"]["scripts/cloud_signing_policy.json"])["source"])
                        and gate._hex(value.get("internal_manifest_sha256"))
                        and gate._hex(value.get("payload_inventory_sha256")), "INSPECTION_INPUT_RECEIPT_IDENTITY")
                require(value.get("scope") == "existing-v5-internal-test-only"
                        and type(value.get("payload_files")) is int
                        and value["payload_files"] == TRANSPORT["members"] - len(METADATA) - 1
                        and type(value.get("payload_bytes")) is int and 0 < value["payload_bytes"] <= LIMITS["payload_bytes"],
                        "INSPECTION_INPUT_RECEIPT_COUNTS")
                targets = value.get("sign_targets")
                require(isinstance(targets, list) and len(targets) == 1 and set(targets[0]) == {"path", "bytes", "sha256", "pe"}
                        and targets[0]["path"] == "CostFlow.exe" and type(targets[0]["bytes"]) is int
                        and targets[0]["bytes"] > 0 and gate._hex(targets[0]["sha256"])
                        and gate._same(targets[0]["pe"], {"machine": "x64", "optional_header": "PE32+", "certificate_table_absent": True}),
                        "INSPECTION_INPUT_RECEIPT_PE")
                original = value.get("original_evidence")
                require(isinstance(original, list) and len(original) == 3
                        and {row.get("path") for row in original} == {"evidence/identity.json", "evidence/unsigned-build.json", "evidence/self-test.txt"}
                        and all(set(row) == {"path", "bytes", "sha256"} and type(row["bytes"]) is int
                                and 0 < row["bytes"] <= LIMITS["metadata_bytes"] and gate._hex(row["sha256"]) for row in original),
                        "INSPECTION_INPUT_RECEIPT_EVIDENCE")
                source_archive = value.get("source_archive")
                require(isinstance(source_archive, dict) and set(source_archive) == {"bytes", "sha256"}
                        and type(source_archive["bytes"]) is int and 0 < source_archive["bytes"] <= LIMITS["source_archive_bytes"]
                        and gate._hex(source_archive["sha256"]), "INSPECTION_INPUT_RECEIPT_SOURCE")
                snapshots = value.get("api_record_sha256")
                require(isinstance(snapshots, dict) and set(snapshots) == {"run", "artifact", "source", "history"}
                        and all(gate._hex(h) for h in snapshots.values()), "INSPECTION_INPUT_RECEIPT_API")
        return value
    except Exception as error:
        return failed_result(kind + "-result-read", error)


def combine_receipts(args, approval, context):
    outcomes = gate._json(args.outcomes, gate._sha256(args.outcomes))
    require(set(outcomes) == {"pins", "authorization", "implementation", "python", "api", "preflight",
                             "download", "input", "sdk"}
            and all(v in {"success", "failure", "skipped", "cancelled"} for v in outcomes.values()),
            "INSPECTION_STEP_OUTCOMES_REQUIRED")
    input_result = read_stage_receipt(args.input_receipt, "input", approval, context)
    sdk_result = read_stage_receipt(args.sdk, "sdk", approval, context)
    ready = (input_result["passed"] is True and sdk_result["passed"] is True
             and all(v == "success" for v in outcomes.values()))
    return {"schema": "costflow.input_consumer_result.v1", "passed": ready,
            "internal_input_inspection_ready": ready, "implementation": approval["implementation"],
            "approval_sha256": context["FROZEN_APPROVAL_SHA256"], "input": input_result, "sdk": sdk_result,
            "step_outcomes": outcomes, **FALSE}


def main(argv=None):
    class PublicParser(argparse.ArgumentParser):
        def error(self, message):
            require(False, "INSPECTION_ARGUMENTS_REJECTED")

    args = argparse.Namespace(receipt=None)
    stage = "arguments"
    try:
        parser = PublicParser(description=__doc__)
        parser.add_argument("mode", choices=["packet", "preflight", "inspect", "combine"])
        parser.add_argument("--approval", type=Path)
        parser.add_argument("--approval-sha256")
        parser.add_argument("--api-root", type=Path)
        parser.add_argument("--outer", type=Path)
        parser.add_argument("--scratch", type=Path)
        parser.add_argument("--sdk", type=Path)
        parser.add_argument("--receipt", type=Path)
        parser.add_argument("--input-receipt", type=Path)
        parser.add_argument("--outcomes", type=Path)
        args = parser.parse_args(argv)
        if args.mode == "packet":
            stage = "packet"
            print(json.dumps(packet(), indent=2))
            return 0
        stage = "approval"
        approval = gate._json(args.approval, args.approval_sha256)
        stage = "api-records"
        records = {name: gate._json(args.api_root / (name + ".json"), gate._sha256(args.api_root / (name + ".json")))
                   for name in ("run", "artifact", "source", "history")}
        stage = "allocation"
        verify_allocation(approval, os.environ, records["history"])
        stage = "provenance"
        verify_provenance(records["run"], records["artifact"], records["source"])
        stage = "private-env"
        require(not any(name in os.environ for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD")),
                "INSPECTION_PRIVATE_ENV_REFUSED")
        if args.mode == "preflight":
            print('{"preflight_passed":true,"signing_allowed":false}')
            return 0
        if args.mode == "combine":
            stage = "combine"
            result = combine_receipts(args, approval, os.environ)
            stage = "combined-receipt"
            write_receipt(args.receipt, result)
            print(json.dumps({"combined_receipt_sha256": digest(encoded(result))}, separators=(",", ":")))
            return 0 if result["passed"] else 1
        stage = "policy"
        policy_path = ROOT / "scripts/cloud_signing_policy.json"
        policy = gate._json(policy_path, approval["files"]["scripts/cloud_signing_policy.json"])
        stage = "archive"
        manifest, target = inspect_archive(args.outer, args.scratch, policy)
        manifest_raw = encoded(manifest)
        stage = "manifest-write"
        with (args.scratch / "internal-input.json").open("xb") as output:
            output.write(manifest_raw)
        receipt = {"schema": "costflow.internal_test_input_inspection.v1", "passed": True,
                   "internal_input_inspection_ready": False, "scope": manifest["scope"],
                   "approval_sha256": args.approval_sha256, "implementation": approval["implementation"],
                   "consumer": {"run_id": os.environ["GITHUB_RUN_ID"], "workflow_sha": os.environ["GITHUB_WORKFLOW_SHA"]},
                   "producer": PRODUCER, "artifact": manifest["artifact"], "source": manifest["source"],
                   "source_archive": manifest["source_archive"], "internal_manifest_sha256": digest(manifest_raw),
                   "payload_inventory_sha256": digest(encoded(manifest["files"])), "payload_files": len(manifest["files"]),
                   "payload_bytes": sum(r["bytes"] for r in manifest["files"]), "sign_targets": [target],
                   "original_evidence": manifest["original_evidence"],
                   "api_record_sha256": {k: gate._sha256(args.api_root / (k + ".json")) for k in records},
                   "diagnostic": diagnostic("complete", predicate="INSPECTION_INPUT_PASSED"), **FALSE}
        stage = "input-receipt"
        write_receipt(args.receipt, receipt)
        print('{"input_inspection_passed":true,"signing_allowed":false}')
        return 0
    except Exception as error:
        result = failed_result(stage, error)
        # Print a fixed public record first: a failing receipt writer must not hide the cause.
        print(encoded(result).decode().strip())
        if args.receipt:
            try:
                path = args.receipt
                if path.exists():
                    path = path.with_name(path.name + ".failure.json")
                write_receipt(path, result)
            except Exception as write_error:
                result["receipt_write_diagnostic"] = diagnostic("receipt-write", write_error,
                                                                 "INSPECTION_RECEIPT_WRITE_FAILED")
                print(encoded(result).decode().strip())
                try:
                    write_receipt(args.receipt.with_name(args.receipt.name + ".failure.json"), result)
                except Exception as fallback_error:
                    print(encoded({"diagnostic": diagnostic("receipt-fallback", fallback_error,
                                                           "INSPECTION_FALLBACK_WRITE_FAILED"), **FALSE}).decode().strip())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
