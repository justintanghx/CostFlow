"""Code-only packaging and fixed launcher for the retained same-host batch.

No cloud calls, installation, backup contents or credentials. Package creation
is offline. The fixed launch binds a separately supplied private input hash;
that input disables apply until native TAT termination is separately qualified.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import json
import os
import re
import signal
import stat
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("/var/lib/costflow-ops/same-host-recovery")
INPUT = STATE / "restore-input.json"
BATCH = STATE / "batch-input.json"
FILES = (
    "scripts/ops_backup_daily_diagnostics.py",
    "scripts/ops_same_host_restore_preflight.py",
    "scripts/phase9_local_dump_restore.py",
    "scripts/same_host_restore_carrier.py",
    "scripts/server_rebuild_reference.py",
    "scripts/service_build_inputs.py",
    "scripts/staging_restore_binding.py",
)
HEX = re.compile(r"[0-9a-f]{64}")
MAX_PACKAGE = 1024 * 1024
POLICY = {"work_seconds": 810, "cleanup_seconds": 90, "total_seconds": 900,
          "apply_enabled": False, "native_tat_termination_qualified": False,
          "identity_transform": "DIAGNOSTIC_INSTANCE default replaced with None"}


class CarrierError(ValueError):
    """Constant codes only; raw private records never enter TAT output."""


def require(condition, code):
    if not condition:
        raise CarrierError(code)


def canonical(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def strict(data):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate_key")
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=pairs,
                      parse_constant=lambda _value: require(False, "nonfinite_json"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stable_stat(info):
    # Reading may change atime; identity, write time and permission drift block.
    return tuple(getattr(info, key) for key in ("st_dev", "st_ino", "st_uid", "st_gid", "st_mode", "st_nlink",
                                               "st_size", "st_mtime_ns", "st_ctime_ns"))


def code_files(root):
    """Explicit single AST-equivalent identity removal; never blind text filtering."""
    result, sources = {}, {}
    for name in FILES:
        path = root / name
        require(path.is_file() and not path.is_symlink(), "source_not_regular")
        source = path.read_bytes()
        data = source
        if name.endswith("/phase9_local_dump_restore.py"):
            tree = ast.parse(source)
            nodes = [node for node in tree.body if isinstance(node, ast.Assign)
                     and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                     and node.targets[0].id == "DIAGNOSTIC_INSTANCE"]
            require(len(nodes) == 1 and isinstance(nodes[0].value, ast.Constant)
                    and type(nodes[0].value.value) is str, "identity_default_missing")
            lines = source.splitlines(keepends=True)
            node = nodes[0]
            require(node.lineno == node.end_lineno, "identity_default_multiline")
            lines[node.lineno - 1] = b"DIAGNOSTIC_INSTANCE = None  # Bound only by the fixed private launcher input.\n"
            data = b"".join(lines)
            node.value = ast.Constant(value=None)
            require(ast.dump(tree, include_attributes=False)
                    == ast.dump(ast.parse(data), include_attributes=False), "identity_transform_changed_code")
        # These are identifier prefixes, not secrets scanners. Only the closed
        # source allowlist is ever archived; no input, dump, oracle or config.
        require(re.search(rb"(?:lhins-|cmd-|qcs::|AKID)[A-Za-z0-9_-]+", data) is None,
                "cloud_identity_in_code")
        result[name], sources[name] = data, digest(source)
    return result, sources


def package(root=ROOT):
    files, sources = code_files(root)
    manifest = {"schema": "costflow.same_host_restore_code.v1", "policy": POLICY,
                "files": [{"path": name, "bytes": len(files[name]), "sha256": digest(files[name]),
                           "source_sha256": sources[name]} for name in sorted(files)]}
    raw = canonical(manifest)
    files["manifest.json"] = raw
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name in sorted(files):
            item = tarfile.TarInfo(name)
            item.size, item.mode, item.mtime, item.uid, item.gid = len(files[name]), 0o644, 0, 0, 0
            item.uname = item.gname = ""
            archive.addfile(item, io.BytesIO(files[name]))
    payload = stream.getvalue()
    require(len(payload) <= MAX_PACKAGE, "code_package_too_large")
    return payload, raw


def launch_script(manifest_sha, launcher_sha, input_sha):
    require(all(type(value) is str and HEX.fullmatch(value)
                for value in (manifest_sha, launcher_sha, input_sha)), "invalid_hash")
    path = str(STATE / "helper-source" / ("packet-" + manifest_sha) / "scripts/same_host_restore_carrier.py")
    return (f"printf '%s\\n' '{launcher_sha}  {path}' | /usr/bin/sha256sum --check --status || exit 2; "
            f"exec /usr/bin/python3 -I -B -S {path} --launch "
            f"--manifest-sha256 {manifest_sha} --input-sha256 {input_sha}")


def timeout_argv(manifest_sha, launcher_sha, input_sha):
    return ["/usr/bin/timeout", "--foreground", "--signal=TERM", "--kill-after=90s", "810s",
            "/bin/sh", "-c", launch_script(manifest_sha, launcher_sha, input_sha)]


def definition(manifest, input_sha="0" * 64):
    raw = canonical(manifest)
    launcher = next(item for item in manifest["files"] if item["path"] == "scripts/same_host_restore_carrier.py")
    command = timeout_argv(digest(raw), launcher["sha256"], input_sha)
    # The sole shell-quoted argument contains fixed paths and validated hex.
    body = ("#!/bin/sh\nexec /usr/bin/env -i PATH=/usr/bin:/bin LANG=C LC_ALL=C "
            + " ".join(command[:-1]) + " '" + command[-1].replace("'", "'\"'\"'") + "'\n").encode("ascii")
    content = base64.b64encode(body).decode("ascii")
    require(len(content) <= 64 * 1024 and b"{{" not in body, "tat_content_limit")
    return {"CommandName": "costflow-same-host-restore-" + digest(raw)[:16],
            "CommandType": "SHELL", "Username": "root", "WorkingDirectory": "/",
            "Timeout": 900, "EnableParameter": False, "OutputCOSBucketUrl": "", "OutputCOSKeyPrefix": "",
            "Content": content}, {"content_bytes": len(body), "base64_bytes": len(content),
                                  "content_sha256": digest(body), "manifest_sha256": digest(raw),
                                  "launcher_sha256": launcher["sha256"], "input_sha256": input_sha}


def checked_file(path, maximum, *, private=False):
    for parent in reversed(path.parents):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                "untrusted_parent")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and not info.st_mode & 0o022 and 0 < info.st_size <= maximum
                and (not private or stat.S_IMODE(info.st_mode) == 0o600), "untrusted_file")
        raw = os.read(fd, maximum + 1)
        require(len(raw) == info.st_size and stable_stat(os.fstat(fd)) == stable_stat(info), "file_changed")
        return raw
    finally:
        os.close(fd)


def verify_package(manifest_sha):
    require(ROOT == STATE / "helper-source" / ("packet-" + manifest_sha), "package_path_mismatch")
    raw = checked_file(ROOT / "manifest.json", 16384)
    require(digest(raw) == manifest_sha, "manifest_hash_mismatch")
    record = strict(raw)
    require(canonical(record) == raw and set(record) == {"schema", "policy", "files"}
            and record["schema"] == "costflow.same_host_restore_code.v1" and record["policy"] == POLICY
            and type(record["files"]) is list and len(record["files"]) == len(FILES), "manifest_rejected")
    require([item.get("path") for item in record["files"]] == sorted(FILES), "package_allowlist_mismatch")
    for item in record["files"]:
        require(set(item) == {"path", "bytes", "sha256", "source_sha256"}
                and type(item["bytes"]) is int and 0 < item["bytes"] <= MAX_PACKAGE
                and all(type(item[key]) is str and HEX.fullmatch(item[key])
                        for key in ("sha256", "source_sha256")), "file_manifest_rejected")
        data = checked_file(ROOT / item["path"], MAX_PACKAGE)
        require(len(data) == item["bytes"] and digest(data) == item["sha256"], "code_hash_mismatch")
    entries = list(ROOT.rglob("*"))
    require(all(not path.is_symlink() and (not path.is_dir() or path.relative_to(ROOT).as_posix() == "scripts")
                for path in entries), "extra_package_directory_or_symlink")
    require(sorted(str(path.relative_to(ROOT)) for path in entries if not path.is_dir())
            == sorted([*FILES, "manifest.json"]), "extra_package_file")
    return record


def original_start(expected_argv):
    """Conservative timeout-parent birth, including shell checks and imports."""
    parent = Path("/proc") / str(os.getppid())
    before = (parent / "stat").read_text()
    require((parent / "exe").resolve() == Path("/usr/bin/timeout").resolve(), "fixed_timeout_parent_required")
    require((parent / "cmdline").read_bytes().split(b"\0")[:-1]
            == [value.encode("ascii") for value in expected_argv], "timeout_arguments_changed")
    ticks = int(before.rsplit(")", 1)[1].split()[19])
    hz = os.sysconf("SC_CLK_TCK")
    boot, mono = time.clock_gettime(time.CLOCK_BOOTTIME), time.monotonic()
    require((parent / "stat").read_text().rsplit(")", 1)[1].split()[19] == str(ticks), "timeout_parent_changed")
    age = boot - ticks / hz + 1 / hz  # Never grant the fractional birth tick back.
    require(0 <= age < 810, "original_work_deadline_exhausted")
    return mono - age, boot - mono


def project_result(result, manifest_sha, input_sha, started, boot_offset):
    cleanup = result.get("cleanup", {})
    clean = (type(cleanup) is dict and cleanup.get("status") == "passed"
             and cleanup.get("helper_groups_absent") is True)
    elapsed = time.monotonic() - started
    clock_ok = abs(time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic() - boot_offset) < 0.1
    passed = (result.get("status") == "components_restored_and_oracles_matched" and clean
              and clock_ok and 0 <= elapsed < 900
              and all(result.get(key) is False for key in ("production_modified", "offhost_transfer",
                  "complete_recovery_qualified", "application_restore_qualified", "native_qualification_inferred")))
    return {"schema": "costflow.same_host_restore_carrier_result.v1",
            "status": "batch_passed" if passed else "blocked", "cleanup_verified": clean,
            "manifest_sha256": manifest_sha, "input_sha256": input_sha,
            "elapsed_seconds": round(elapsed, 3), "total_seconds": 900,
            "production_modified": False, "complete_recovery_qualified": False,
            "native_qualification_inferred": False}


def launch(manifest_sha, input_sha):
    require(os.getuid() == os.geteuid() == 0 and sys.dont_write_bytecode, "private_root_launcher_required")
    manifest = verify_package(manifest_sha)
    launcher = next(item for item in manifest["files"] if item["path"] == "scripts/same_host_restore_carrier.py")
    started, boot_offset = original_start(timeout_argv(manifest_sha, launcher["sha256"], input_sha))
    raw = checked_file(INPUT, 4096, private=True)
    require(digest(raw) == input_sha, "private_input_hash_mismatch")
    record = strict(raw)
    require(canonical(record) == raw and set(record) == {"schema", "apply_enabled",
            "native_tat_termination_qualified", "qualification_reference", "instance_id", "batch_sha256"}
            and record["schema"] == "costflow.same_host_restore_launch.v1"
            and type(record["apply_enabled"]) is bool and type(record["native_tat_termination_qualified"]) is bool,
            "private_input_rejected")
    if not record["apply_enabled"]:
        return {"schema": "costflow.same_host_restore_carrier_result.v1", "status": "planned",
                "production_modified": False, "complete_recovery_qualified": False,
                "native_qualification_inferred": False}
    require(record["native_tat_termination_qualified"] is True
            and type(record["qualification_reference"]) is str and 1 <= len(record["qualification_reference"]) <= 128
            and type(record["instance_id"]) is str and re.fullmatch(r"lhins-[a-z0-9]{8}", record["instance_id"])
            and type(record["batch_sha256"]) is str and HEX.fullmatch(record["batch_sha256"]), "native_qualification_required")
    batch = checked_file(BATCH, 16384, private=True)
    require(digest(batch) == record["batch_sha256"], "private_batch_hash_mismatch")
    require(time.monotonic() < started + 810, "original_work_deadline_exhausted")
    sys.path.insert(0, str(ROOT))  # Only the verified, root-owned closed package.
    from scripts import phase9_local_dump_restore as retained

    require(retained.DIAGNOSTIC_INSTANCE is None, "packaged_identity_not_removed")
    retained.DIAGNOSTIC_INSTANCE = record["instance_id"]  # Watchdog fork inherits this exact binding.
    def terminated(_signum, _frame):
        raise retained.RestoreFailure("batch_outer_deadline")
    previous = signal.signal(signal.SIGTERM, terminated)
    try:
        sink = io.StringIO()
        retained._batch_main(["--batch-json", str(BATCH), "--expected-batch-sha256", record["batch_sha256"], "--apply"],
            runner=None, run_id_factory=None, secret_factory=None, sleeper=None,
            environ={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}, stdout=sink, operation_started=started)
        return project_result(strict(sink.getvalue()), manifest_sha, input_sha, started, boot_offset)
    finally:
        signal.signal(signal.SIGTERM, previous)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-out", type=Path)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--input-sha256", default="0" * 64)
    args = parser.parse_args(argv)
    try:
        if args.launch:
            require(args.package_out is None and type(args.manifest_sha256) is str
                    and HEX.fullmatch(args.manifest_sha256) and HEX.fullmatch(args.input_sha256), "launch_arguments_rejected")
            result = launch(args.manifest_sha256, args.input_sha256)
        else:
            require(args.manifest_sha256 is None, "offline_arguments_rejected")
            payload, manifest = package()
            settings, hashes = definition(strict(manifest), args.input_sha256)
            if args.package_out:
                require(args.package_out.parent.exists(), "package_output_parent_missing")
                with args.package_out.open("xb") as output:
                    output.write(payload)
            result = {"status": "offline_prepared", "package_bytes": len(payload), "package_sha256": digest(payload),
                      "manifest": strict(manifest), "fixed_command": settings, "hashes": hashes,
                      "apply_enabled": False, "native_tat_termination_qualified": False}
        sys.stdout.write(canonical(result).decode("ascii"))
        return 0 if result["status"] in {"planned", "offline_prepared", "batch_passed"} else 2
    except (CarrierError, OSError, ValueError, KeyError, TypeError, KeyboardInterrupt):
        sys.stdout.write('{"status":"blocked","code":"CarrierPreparationOrLaunchBlocked","production_modified":false}\n')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
