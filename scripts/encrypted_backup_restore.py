"""Prepare one explicitly selected existing encrypted backup; never apply restore.

The default is a local plan. --fetch uses the retained rclone/age format and the
encrypted-copy receipt, plus independently supplied plaintext SHA-256/size.
Only private, exclusively created files are written. No remote listing, key
discovery, unpacking, provider mutation or Docker execution occurs here.
Verified PGDMP intake may feed the existing current-release staging PLAN; a tar
bundle still needs its independently reviewed component/coverage plan. Real
custody, provider refresh policy and full isolated restore remain separate gates.
Linux only: no-follow directory binding and inherited /proc file descriptors.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import phase9_local_dump_restore as restore  # noqa: E402
from scripts.phase7s_pytest_lanes import _run_progress_captured  # noqa: E402
from scripts.server_rebuild_reference import ReferenceError, _private_parent  # noqa: E402

MAX_PLAIN = 1024**3
MAX_CIPHER = MAX_PLAIN + 1024**2
RESERVE = 3 * 1024**3  # Retain the encrypted-copy disk reserve.
HEADER = b"age-encryption.org/v1\n"
FAIL = restore.RestoreFailure

# Only stdout-to-bound-file plumbing: lifetime/cancellation/receipts belong to
# the existing runner. Neither command receives a shell, caller env or a key
# pathname to reopen. Tool stderr and plaintext never enter the capture pipe.
_STREAM = r'''
import json, os, re, resource, stat, sys
try:
    task = json.loads(sys.argv[1])
    sys.path.insert(0, task["root"])
    from pathlib import Path
    from contextlib import ExitStack
    from scripts.server_rebuild_reference import _private_parent
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (task["limit"], task["limit"]))
    resource.setrlimit(resource.RLIMIT_CPU, (600, 600))
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 2)
    with ExitStack() as stack:
        def opened(name, write=False):
            item = task[name]
            path = Path(item["path"])
            parent, check = stack.enter_context(_private_parent(path))
            check()
            fd = os.open(path.name, (os.O_WRONLY if write else os.O_RDONLY) | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            info = os.fstat(fd)
            identity = [info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or identity != item["identity"]:
                os._exit(2)
            os.set_inheritable(fd, True)
            return fd
        out = opened("output", True)
        os.dup2(out, 1)
        if task["operation"] == "download":
            config = opened("config")
            argv = [task["tool"], "--config", "/proc/self/fd/" + str(config), "cat", task["object"],
                    "--head", str(task["limit"] + 1), "--retries", "1", "--low-level-retries", "1",
                    "--contimeout", "15s", "--timeout", "60s", "--ask-password=false"]
        elif task["operation"] == "decrypt":
            key, source = opened("identity"), opened("cipher")
            material = os.read(key, 16385)
            lines = [line for line in material.decode("ascii").splitlines() if line and not line.startswith("#")]
            if not lines or any(re.fullmatch(r"AGE-SECRET-KEY-1[0-9A-Z]{58}", line) is None for line in lines):
                os._exit(2)
            # Freeze validated native identities, so a same-inode edit cannot
            # turn this operation into age plugin execution after validation.
            frozen, writer = os.pipe()
            if len(material) > os.fpathconf(writer, "PC_PIPE_BUF"):
                os._exit(2)
            if os.write(writer, material) != len(material):
                os._exit(2)
            os.close(writer)
            os.set_inheritable(frozen, True)
            os.close(key)
            os.dup2(source, 0)
            argv = [task["tool"], "--decrypt", "--identity", "/proc/self/fd/" + str(frozen)]
        else:
            os._exit(2)
        os.execve(task["tool"], argv, {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"})
except BaseException:
    os._exit(2)
'''


def _require(ok, code):
    if not ok:
        raise FAIL(code)


def _identity(info):
    return [info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns]


@contextmanager
def _input(path, *, maximum, modes=(0o600,)):
    """Hold a private input's directory and inode throughout the operation."""
    path = Path(path)
    with _private_parent(path) as (parent, check):
        check()
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                     and stat.S_IMODE(info.st_mode) in modes and info.st_nlink == 1
                     and 0 < info.st_size <= maximum, "private_input_rejected")
            item = {"path": str(path), "identity": _identity(info)}
            def unchanged():
                check()
                opened, named = os.fstat(fd), os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                _require(opened.st_nlink == named.st_nlink == 1 and _identity(opened)
                         == item["identity"] == _identity(named), "private_input_changed")
            yield item, fd, unchanged
            unchanged()
        finally:
            os.close(fd)


def _descriptor(path, digest, size):
    return {"path": str(path), "sha256": digest, "bytes": size}


def _format(descriptor, check):
    header, _ = restore._component_read(descriptor, maximum=MAX_PLAIN, check=check)
    if header == b"PGDMP":
        return "pg_dump", 0
    with _input(descriptor["path"], maximum=MAX_PLAIN) as (_, fd, unchanged):
        with os.fdopen(os.dup(fd), "rb") as stream, tarfile.open(fileobj=stream, mode="r:") as archive:
            members, _ = restore._component_tar_members(archive, maximum_bytes=descriptor["bytes"],
                check=check, retain_payload=False, maximum_member_bytes=MAX_PLAIN)
        unchanged()
    # Bind the parsed inode back to independently expected bytes, not just stat.
    restore._component_read(descriptor, maximum=MAX_PLAIN, check=check)
    return "tar", len(members)


def prepare(*, object_name, receipt_path, receipt_sha256, plaintext_sha256,
            plaintext_bytes, identity_path, config_path, output_dir,
            fetch=False, timeout_seconds=600, _tools=None):
    """Return sanitized state. Failed/unclean files are never handed to restore."""
    record = {"status": "blocked", "cleanup_complete": True, "restore_applied": False}
    owned, published = {}, None
    deadline = time.monotonic() + timeout_seconds
    def check():
        _require(time.monotonic() < deadline, "preparation_timeout")
    try:
        _require(sys.platform == "linux", "linux_private_adapter_required")
        _require(type(timeout_seconds) is int and 1 <= timeout_seconds <= 600, "timeout_budget_rejected")
        _require(re.fullmatch(r"[A-Za-z0-9_-]+:[A-Za-z0-9_./-]+\.age", object_name) is not None
                 and ".." not in object_name, "selected_object_rejected")
        _require(re.fullmatch(r"[0-9a-f]{64}", plaintext_sha256) is not None
                 and type(plaintext_bytes) is int and 0 < plaintext_bytes <= MAX_PLAIN, "plaintext_binding_rejected")
        _require(not any(name.startswith(("RCLONE_", "AGE_PLUGIN_")) for name in os.environ), "inherited_transfer_override_rejected")
        receipt = restore._component_record(Path(receipt_path), receipt_sha256)
        _require(set(receipt) == {"ciphertext_sha256", "ciphertext_bytes", "readback_verified", "retention_verified"}
                 and receipt["readback_verified"] is True and type(receipt["retention_verified"]) is bool
                 and re.fullmatch(r"[0-9a-f]{64}", str(receipt["ciphertext_sha256"])) is not None
                 and type(receipt["ciphertext_bytes"]) is int and len(HEADER) < receipt["ciphertext_bytes"] <= MAX_CIPHER,
                 "encrypted_copy_receipt_rejected")
        output = Path(output_dir)
        cipher, plain, final = (output / name for name in ("bundle.tar.age.partial", "bundle.tar.partial", "bundle.tar"))
        diagnostics = [output / name for name in ("download-process.json", "decrypt-process.json")]
        with ExitStack() as stack:
            parent, parent_check = stack.enter_context(_private_parent(final))
            fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
            parent_check()
            for path in (cipher, plain, final, *diagnostics, *(path.with_suffix(".pending") for path in diagnostics)):
                try:
                    os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise FAIL("preparation_target_exists")
            _require(shutil.disk_usage(output).free >= plaintext_bytes + receipt["ciphertext_bytes"] + RESERVE,
                     "private_transfer_disk_budget_unavailable")
            config, _, config_check = stack.enter_context(_input(config_path, maximum=1024**2, modes=(0o400, 0o600)))
            key, key_fd, key_check = stack.enter_context(_input(identity_path, maximum=4096, modes=(0o400, 0o600)))
            lines = os.read(key_fd, 4097).decode("ascii").splitlines()
            native = [line for line in lines if line and not line.startswith("#")]
            _require(native and all(re.fullmatch(r"AGE-SECRET-KEY-1[0-9A-Z]{58}", line) for line in native),
                     "existing_native_identity_required")
            config_check()
            key_check()
            if not fetch:
                record.update(status="planned", ciphertext_bytes=receipt["ciphertext_bytes"], plaintext_bytes=plaintext_bytes)
                return record
            tools = _tools or {name: shutil.which(name, path="/usr/local/bin:/usr/bin:/bin") for name in ("age", "rclone")}
            _require(all(tools.get(name) and Path(tools[name]).is_absolute()
                         and Path(tools[name]).is_file() and os.access(tools[name], os.X_OK) for name in ("age", "rclone")),
                     "existing_transfer_tool_missing")
            previous_mask = os.umask(0o077)
            try:
                def create(path):
                    parent_check()
                    fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=parent)
                    info = os.fstat(fd)
                    os.close(fd)
                    owned[path.name] = (info.st_dev, info.st_ino)
                    return {"path": str(path), "identity": _identity(info)}
                def run(operation, target, limit, **inputs):
                    check()
                    config_check()
                    key_check()
                    task = {"root": str(ROOT), "operation": operation, "tool": tools["rclone" if operation == "download" else "age"],
                            "limit": limit, "output": target, **inputs}
                    result = _run_progress_captured([sys.executable, "-I", "-B", "-c", _STREAM, json.dumps(task)], ROOT,
                        deadline=deadline, diagnostics=diagnostics[0 if operation == "download" else 1],
                        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"},
                        capture_limit=8192)
                    record[operation] = {key: result.execution[key] for key in
                        ("state", "child_reaped", "cleanup_complete", "capture_complete", "returned_exit_code")}
                    parent_check()
                    config_check()
                    key_check()
                    if not result.execution["cleanup_complete"]:
                        record["cleanup_complete"] = False
                    _require(result.execution["cleanup_complete"], "managed_process_cleanup_unverified")
                    _require(result.returncode == 0, operation + "_failed")
                run("download", create(cipher), receipt["ciphertext_bytes"], config=config, object=object_name)
                cipher_descriptor = _descriptor(cipher, receipt["ciphertext_sha256"], receipt["ciphertext_bytes"])
                restore._component_read(cipher_descriptor, maximum=MAX_CIPHER, check=check)
                with _input(cipher, maximum=MAX_CIPHER) as (source, fd, unchanged):
                    _require(os.read(fd, len(HEADER)) == HEADER, "ciphertext_format_rejected")
                    run("decrypt", create(plain), plaintext_bytes, identity=key, cipher=source)
                    unchanged()
                restore._component_read(cipher_descriptor, maximum=MAX_CIPHER, check=check)
                descriptor = _descriptor(plain, plaintext_sha256, plaintext_bytes)
                kind, members = _format(descriptor, check)
                check()
                parent_check()
                os.link(plain.name, final.name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                owned[final.name] = owned[plain.name]
                os.unlink(plain.name, dir_fd=parent)
                del owned[plain.name]
                descriptor["path"] = str(final)
                restore._component_read(descriptor, maximum=MAX_PLAIN, check=check)
                published = final.name
                record.update(status="verified", artifact=descriptor, format=kind, archive_members=members)
            finally:
                # Unlink only the exact files this invocation created. A replaced
                # or linked inode is preserved and causes a fail-closed terminal.
                for name, identity in tuple(owned.items()):
                    if name == published:
                        continue
                    try:
                        parent_check()
                        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                                 and info.st_nlink == 1 and (info.st_dev, info.st_ino) == identity, "owned_cleanup_identity_changed")
                        os.unlink(name, dir_fd=parent)
                    except (OSError, ReferenceError, FAIL):
                        record.update(status="blocked", cleanup_complete=False, error_code="owned_cleanup_unverified")
                if not record["cleanup_complete"] and published is not None:
                    try:
                        parent_check()
                        info = os.stat(published, dir_fd=parent, follow_symlinks=False)
                        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
                                 and (info.st_dev, info.st_ino) == owned[published], "owned_cleanup_identity_changed")
                        os.unlink(published, dir_fd=parent)
                    except (OSError, ReferenceError, FAIL):
                        record["error_code"] = "owned_cleanup_unverified"
                os.umask(previous_mask)
    except (FAIL, ReferenceError, OSError, ValueError, TypeError, tarfile.TarError, UnicodeError) as error:
        record["status"] = "blocked"
        record.setdefault("error_code", getattr(error, "error_code", "private_preparation_rejected"))
    except (KeyboardInterrupt, SystemExit):
        record["status"] = "blocked"
        record.setdefault("error_code", "preparation_interrupted")
    if record["status"] != "verified":
        record.pop("artifact", None)
    return record


def plan_isolated_restore(record, arguments, *, stdout=None):
    """Recheck private bytes, then call only the retained staging plan entry."""
    _require(record.get("status") == "verified" and record.get("cleanup_complete") is True
             and record.get("format") == "pg_dump", "verified_dump_required")
    descriptor = record["artifact"]
    _require(_format(descriptor, lambda: None)[0] == "pg_dump", "verified_dump_required")
    argv = ["--dump", descriptor["path"], "--expected-sha256", descriptor["sha256"], *arguments]
    parser = restore._parser()
    parser.allow_abbrev = False
    parsed = parser.parse_args(argv)
    _require(not parsed.apply and not parsed.no_owner and not parsed.no_acl
             and parsed.environment == "staging" and parsed.release_version in restore.CURRENT_RESTORE_VERSIONS
             and str(parsed.dump) == descriptor["path"] and parsed.expected_sha256 == descriptor["sha256"],
             "staging_plan_only_required")
    if parsed.json_out is None:
        return restore.main(argv, stdout=stdout)
    with _private_parent(parsed.json_out) as (parent, check):
        fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check()
        try:
            os.stat(parsed.json_out.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FAIL("restore_plan_target_exists")
        previous_mask = os.umask(0o077)
        try:
            code = restore.main(argv, stdout=stdout)
            check()
            return code
        finally:
            os.umask(previous_mask)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--object", dest="object_name", required=True)
    parser.add_argument("--receipt", dest="receipt_path", type=Path, required=True)
    parser.add_argument("--expected-receipt-sha256", dest="receipt_sha256", required=True)
    parser.add_argument("--expected-plaintext-sha256", dest="plaintext_sha256", required=True)
    parser.add_argument("--expected-plaintext-bytes", dest="plaintext_bytes", type=int, required=True)
    parser.add_argument("--identity", dest="identity_path", type=Path, required=True)
    parser.add_argument("--config", dest="config_path", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=600)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--restore-plan-args", nargs=argparse.REMAINDER, default=[])
    args = vars(parser.parse_args(argv))
    plan_args = args.pop("restore_plan_args")
    record = prepare(**args)
    if plan_args:
        try:
            from io import StringIO
            output = StringIO()  # Existing entry owns its full sanitized plan.
            record["restore_plan_exit"] = plan_isolated_restore(record, plan_args, stdout=output)
            if record["restore_plan_exit"] != 0:
                record.update(status="blocked", error_code="isolated_restore_plan_rejected")
        except (FAIL, ReferenceError, SystemExit, OSError, ValueError) as error:
            record.update(status="blocked", error_code=getattr(error, "error_code", "isolated_restore_plan_rejected"))
    if record["status"] == "blocked":
        record.pop("artifact", None)
    print(json.dumps(record, sort_keys=True))
    return 0 if record["status"] in {"planned", "verified"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
