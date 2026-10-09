"""Synthetic-only private intake: no provider, usable keys, Docker or restore."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts import encrypted_backup_restore as mod


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _private(path, data):
    path.write_bytes(data)
    path.chmod(0o600)
    return path


def _fixture(tmp_path, *, plain=b"PGDMP\x01synthetic-only", age_body=None, remote=None):
    tmp_path.chmod(0o700)
    output = tmp_path / "output"
    output.mkdir(mode=0o700)
    cipher = mod.HEADER + b"SYNTHETIC-NOT-ENCRYPTED\n" + plain
    object_file = _private(tmp_path / "object.age", cipher if remote is None else remote)
    receipt = _private(tmp_path / "receipt.json", json.dumps({
        "ciphertext_sha256": _hash(cipher), "ciphertext_bytes": len(cipher),
        "readback_verified": True, "retention_verified": False}).encode())
    key = _private(tmp_path / "identity.txt", b"AGE-SECRET-KEY-1" + b"Q" * 58 + b"\n")
    config = _private(tmp_path / "config.conf", b"[fixture]\ntype = local\n")
    log = tmp_path / "age-called"
    rclone = tmp_path / "rclone"
    rclone.write_text("#!/usr/bin/python3\nimport sys\nfrom pathlib import Path\n"
        + f"sys.stdout.buffer.write(Path({str(object_file)!r}).read_bytes()[:int(sys.argv[sys.argv.index('--head')+1])])\n")
    age = tmp_path / "age"
    age.write_text("#!/usr/bin/python3\nimport sys\nfrom pathlib import Path\n"
        + f"Path({str(log)!r}).write_text('called')\n"
        + (age_body if age_body is not None else f"sys.stdin.buffer.read()\nsys.stdout.buffer.write({plain!r})\n"))
    age.chmod(0o700)
    rclone.chmod(0o700)
    args = dict(object_name="fixture:" + str(object_file), receipt_path=receipt,
        receipt_sha256=_hash(receipt.read_bytes()), plaintext_sha256=_hash(plain),
        plaintext_bytes=len(plain), identity_path=key, config_path=config,
        output_dir=output, _tools={"age": str(age), "rclone": str(rclone)})
    return args, log, cipher


def _tar(name="safe/file", *, kind=tarfile.REGTYPE):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        member = tarfile.TarInfo(name)
        member.type, member.mode = kind, 0o600
        member.linkname = "safe/file" if kind in {tarfile.SYMTYPE, tarfile.LNKTYPE} else ""
        payload = b"synthetic" if kind == tarfile.REGTYPE else b""
        member.size = len(payload)
        archive.addfile(member, io.BytesIO(payload))
    return output.getvalue()


def _assert_no_data_output(args):
    assert not any(path.name.startswith("bundle.") for path in args["output_dir"].iterdir())


def test_default_plan_is_local_and_preserves_inputs(tmp_path):
    args, called, _ = _fixture(tmp_path)
    before = {key: args[key].read_bytes() for key in ("receipt_path", "identity_path", "config_path")}
    args["_tools"] = {}
    record = mod.prepare(**args)
    assert record["status"] == "planned" and record["restore_applied"] is False
    assert not called.exists() and not list(args["output_dir"].iterdir())
    assert before == {key: args[key].read_bytes() for key in before}


@pytest.mark.parametrize("plain,kind", [(b"PGDMP\x01synthetic", "pg_dump"), (_tar(), "tar")], ids=["pg_dump", "tar"])
def test_verified_intake_keeps_only_private_plaintext_and_sanitized_receipts(tmp_path, plain, kind):
    args, _, cipher = _fixture(tmp_path, plain=plain)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "verified" and record["format"] == kind
    assert record["cleanup_complete"] and not record["restore_applied"]
    assert Path(record["artifact"]["path"]).read_bytes() == plain
    assert not (args["output_dir"] / "bundle.tar.age.partial").exists()
    for path in args["output_dir"].iterdir():
        assert path.stat().st_mode & 0o777 == 0o600
        if path.name.endswith(".json"):
            raw = path.read_bytes()
            assert len(raw) <= 32768 and b"AGE-SECRET" not in raw and plain not in raw and cipher not in raw
            assert b"argv" not in raw and str(args["identity_path"]).encode() not in raw


@pytest.mark.parametrize("mutation", ["wrong_cipher_hash", "truncated", "oversized", "wrong_plain_hash", "receipt_hash", "bad_header"])
def test_independent_integrity_failures_block_handoff_and_clean_owned_files(tmp_path, mutation):
    args, called, cipher = _fixture(tmp_path)
    remote = Path(args["object_name"].split(":", 1)[1])
    if mutation in {"truncated", "oversized"}:
        remote.write_bytes(cipher[:-1] if mutation == "truncated" else cipher + b"extra")
    elif mutation in {"wrong_cipher_hash", "bad_header"}:
        if mutation == "bad_header":
            remote.write_bytes(b"X" * len(mod.HEADER) + cipher[len(mod.HEADER):])
        receipt = json.loads(args["receipt_path"].read_bytes())
        receipt["ciphertext_sha256"] = "0" * 64 if mutation == "wrong_cipher_hash" else _hash(remote.read_bytes())
        args["receipt_path"].write_text(json.dumps(receipt))
        args["receipt_sha256"] = _hash(args["receipt_path"].read_bytes())
    elif mutation == "wrong_plain_hash":
        args["plaintext_sha256"] = "0" * 64
    else:
        args["receipt_sha256"] = "0" * 64
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and "artifact" not in record
    assert record["cleanup_complete"]
    assert called.exists() == (mutation == "wrong_plain_hash")
    _assert_no_data_output(args)


@pytest.mark.parametrize("body", ["sys.exit(7)\n", "sys.stdout.buffer.write(b'partial')\nsys.exit(9)\n",
    "key = Path(sys.argv[-1]).read_text()\nif 'Q'*58 in key: sys.exit(3)\n"])
def test_wrong_key_or_decryption_failure_cleans_partial_without_key_disclosure(tmp_path, body):
    args, _, _ = _fixture(tmp_path, age_body=body)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["error_code"] == "decrypt_failed"
    assert "AGE-SECRET" not in json.dumps(record)
    assert args["identity_path"].exists() and args["config_path"].exists()
    _assert_no_data_output(args)


@pytest.mark.parametrize("name,kind", [("../escaped", tarfile.REGTYPE), ("/absolute", tarfile.REGTYPE),
    ("safe//file", tarfile.REGTYPE), ("safe\\file", tarfile.REGTYPE), ("safe/link", tarfile.SYMTYPE),
    ("safe/link", tarfile.LNKTYPE)])
def test_tar_traversal_and_link_members_never_extract_or_handoff(tmp_path, name, kind):
    args, _, _ = _fixture(tmp_path, plain=_tar(name, kind=kind))
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["error_code"] == "component_archive_member_rejected"
    assert not (tmp_path / "escaped").exists()
    _assert_no_data_output(args)


def test_structurally_truncated_tar_with_matching_binding_still_rejects(tmp_path):
    args, _, _ = _fixture(tmp_path, plain=_tar()[:514])
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["error_code"].startswith("component_archive")
    _assert_no_data_output(args)


def test_raw_tool_errors_are_discarded_while_correct_plaintext_verifies(tmp_path):
    plain = b"PGDMP\x01synthetic-only"
    body = "sys.stderr.write('SYNTHETIC-PRIVATE-MARKER' * 10000)\n" + f"sys.stdout.buffer.write({plain!r})\n"
    args, _, _ = _fixture(tmp_path, plain=plain, age_body=body)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "verified"
    assert "SYNTHETIC-PRIVATE-MARKER" not in json.dumps(record)
    for path in args["output_dir"].glob("*.json"):
        assert b"SYNTHETIC-PRIVATE-MARKER" not in path.read_bytes()


@pytest.mark.parametrize("name", ["bundle.tar", "bundle.tar.partial", "bundle.tar.age.partial", "download-process.json", "decrypt-process.pending"])
def test_existing_targets_are_preserved_without_invoking_tools(tmp_path, name):
    args, called, _ = _fixture(tmp_path)
    existing = _private(args["output_dir"] / name, b"previous-attempt")
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["error_code"] == "preparation_target_exists"
    assert existing.read_bytes() == b"previous-attempt" and not called.exists()


def test_parent_symlink_and_remote_traversal_rejected_without_mutation(tmp_path):
    args, called, _ = _fixture(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(args["output_dir"], target_is_directory=True)
    args["output_dir"] = alias
    assert mod.prepare(**args, fetch=True)["status"] == "blocked"
    args["object_name"] = "fixture:../object.age"
    assert mod.prepare(**args, fetch=True)["error_code"] == "selected_object_rejected"
    assert not called.exists()


def test_decrypt_hang_uses_existing_runner_timeout_and_cleanup(tmp_path):
    args, _, _ = _fixture(tmp_path, age_body="import time\ntime.sleep(60)\n")
    record = mod.prepare(**args, fetch=True, timeout_seconds=1)
    assert record["status"] == "blocked"
    assert record["decrypt"]["state"] == "timeout"
    assert record["decrypt"]["child_reaped"] and record["decrypt"]["cleanup_complete"]
    _assert_no_data_output(args)


def test_cleanup_failure_blocks_verified_handoff(tmp_path, monkeypatch):
    args, _, _ = _fixture(tmp_path)
    original = mod.os.unlink
    def reject_cipher(name, **kwargs):
        if name == "bundle.tar.age.partial":
            raise OSError("synthetic unlink failure")
        return original(name, **kwargs)
    monkeypatch.setattr(mod.os, "unlink", reject_cipher)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["cleanup_complete"] is False
    assert "artifact" not in record and record["error_code"] == "owned_cleanup_unverified"
    assert not (args["output_dir"] / "bundle.tar").exists()
    with pytest.raises(mod.FAIL, match="verified_dump_required"):
        mod.plan_isolated_restore(record, [])


def test_managed_process_cleanup_failure_blocks_decrypt(tmp_path, monkeypatch):
    args, called, _ = _fixture(tmp_path)
    original = mod._run_progress_captured
    def fail_cleanup(*a, **kw):
        result = original(*a, **kw)
        result.execution["cleanup_complete"] = False
        return result
    monkeypatch.setattr(mod, "_run_progress_captured", fail_cleanup)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["error_code"] == "managed_process_cleanup_unverified"
    assert record["cleanup_complete"] is False
    assert not called.exists()
    _assert_no_data_output(args)


def test_interrupted_format_check_cleans_owned_partials_and_returns_blocked(tmp_path, monkeypatch):
    args, _, _ = _fixture(tmp_path)
    def interrupted(*a, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(mod, "_format", interrupted)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["error_code"] == "preparation_interrupted"
    assert record["cleanup_complete"]
    _assert_no_data_output(args)


def test_replaced_owned_cipher_is_preserved_and_blocks_handoff(tmp_path, monkeypatch):
    args, _, _ = _fixture(tmp_path)
    foreign = _private(tmp_path / "foreign", b"foreign-preserved")
    original = mod._format
    def replace_after_verification(*a, **kw):
        result = original(*a, **kw)
        os.replace(foreign, args["output_dir"] / "bundle.tar.age.partial")
        return result
    monkeypatch.setattr(mod, "_format", replace_after_verification)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["cleanup_complete"] is False
    assert (args["output_dir"] / "bundle.tar.age.partial").read_bytes() == b"foreign-preserved"
    assert not (args["output_dir"] / "bundle.tar").exists()


@pytest.mark.parametrize("mutation", ["native_identity", "inherited_override", "input_mode", "disk_reserve"])
def test_private_prerequisites_reject_before_any_tool(tmp_path, monkeypatch, mutation):
    args, called, _ = _fixture(tmp_path)
    if mutation == "native_identity":
        args["identity_path"].write_text("AGE-PLUGIN-SYNTHETIC-FORBIDDEN\n")
    elif mutation == "inherited_override":
        monkeypatch.setenv("RCLONE_SYNTHETIC_OVERRIDE", "must-not-be-read")
    elif mutation == "input_mode":
        args["config_path"].chmod(0o644)
    else:
        from types import SimpleNamespace
        monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=mod.RESERVE))
    assert mod.prepare(**args, fetch=True)["status"] == "blocked"
    assert not called.exists() and not list(args["output_dir"].iterdir())


@pytest.mark.parametrize("mutation", ["ok", "wrong_key", "ciphertext_auth_failure"])
def test_native_age_and_rclone_local_intake_with_ephemeral_synthetic_keys(tmp_path, mutation, record_property):
    selected = os.environ.get("COSTFLOW_TEST_AGE_BINARY")
    if not selected:
        pytest.skip("explicit checksum-verified native age binary not supplied")
    age = Path(selected)
    keygen = age.parent / "age-keygen"
    assert not age.is_symlink() and _hash(age.read_bytes()) == "eb7dd1b518f0a307c99cd97782623c5321da049154b04acd2d98d21aa7bc9b2c"
    assert not keygen.is_symlink() and _hash(keygen.read_bytes()) == "0a0009db842259d6717f7eeb30acb6b90d2a2eb924c6acd0a0db0ca1f1537899"
    plain = b"PGDMP\x01SYNTHETIC-NATIVE-CRYPTOGRAPHY-ONLY\n" * 4096
    args, _, _ = _fixture(tmp_path, plain=plain)
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    material = subprocess.check_output([str(keygen)], stderr=subprocess.DEVNULL, env=env, timeout=10)
    args["identity_path"].write_bytes(material)
    public = subprocess.check_output([str(keygen), "-y", str(args["identity_path"])], env=env, timeout=10).strip()
    cipher = subprocess.run([str(age), "--encrypt", "--recipient", public.decode("ascii")], input=plain,
        capture_output=True, env=env, check=True, timeout=15).stdout
    if mutation == "wrong_key":
        args["identity_path"].write_bytes(subprocess.check_output([str(keygen)], stderr=subprocess.DEVNULL, env=env, timeout=10))
    elif mutation == "ciphertext_auth_failure":
        cipher = cipher[:-1] + bytes([cipher[-1] ^ 1])
    Path(args["object_name"].split(":", 1)[1]).write_bytes(cipher)
    args["receipt_path"].write_text(json.dumps({"ciphertext_sha256": _hash(cipher), "ciphertext_bytes": len(cipher),
        "readback_verified": True, "retention_verified": False}))
    args["receipt_sha256"] = _hash(args["receipt_path"].read_bytes())
    args["_tools"] = {"age": str(age), "rclone": "/usr/bin/rclone"}
    record = mod.prepare(**args, fetch=True)
    record_property("native_age_version", "v1.3.2")
    record_property("provider", "rclone-local-synthetic-only")
    assert record["cleanup_complete"]
    if mutation == "ok":
        assert record["status"] == "verified" and Path(record["artifact"]["path"]).read_bytes() == plain
    else:
        assert record["status"] == "blocked" and record["error_code"] == "decrypt_failed"
        _assert_no_data_output(args)


def _plan_args():
    return ["--image", "supabase/postgres@sha256:" + "1" * 64, "--environment", "staging",
        "--release-version", mod.restore.CURRENT_RESTORE_VERSIONS[0], "--expected-commit", "2" * 40,
        "--expected-tree", "3" * 40, "--expected-source-archive-sha256", "4" * 64,
        "--expected-canonical-snapshot-sha256", "5" * 64, "--expected-active-source-count", "1"]


def test_only_reverified_dump_can_enter_existing_staging_plan(tmp_path, monkeypatch):
    args, _, _ = _fixture(tmp_path)
    record = mod.prepare(**args, fetch=True)
    calls = []
    monkeypatch.setattr(mod.restore, "main", lambda argv, **kw: calls.append(argv) or 0)
    assert mod.plan_isolated_restore(record, _plan_args()) == 0
    assert len(calls) == 1 and "--apply" not in calls[0]
    Path(record["artifact"]["path"]).write_bytes(b"changed-after-verification")
    with pytest.raises(mod.FAIL):
        mod.plan_isolated_restore(record, _plan_args())
    assert len(calls) == 1


def test_verified_intake_enters_real_existing_current_staging_plan_without_external_calls(tmp_path, monkeypatch):
    from test_phase9_local_dump_restore import _staging_request

    original_args, _, _ = _staging_request(tmp_path, mod.restore.CURRENT_RESTORE_VERSIONS[0])
    plain = Path(original_args[original_args.index("--dump") + 1]).read_bytes()
    args, _, _ = _fixture(tmp_path, plain=plain)
    record = mod.prepare(**args, fetch=True)
    original = mod.restore.main
    def no_external_calls(*a, **kw):
        pytest.fail("staging PLAN must not execute external commands")
    monkeypatch.setattr(mod.restore, "main", lambda argv, **kw: original(argv, runner=no_external_calls, environ={}, **kw))
    assert mod.plan_isolated_restore(record, original_args[4:], stdout=io.StringIO()) == 0
    report = json.loads((tmp_path / "restore.json").read_bytes())
    assert report["status"] == "planned" and report["production_touched"] is False
    assert report["staging_binding"]["external_assertions_verified"] is False
    assert report["restore"]["preserve_owner"] and report["restore"]["preserve_acl"]


def test_ciphertext_changed_between_hash_and_open_is_rejected_before_handoff(tmp_path, monkeypatch):
    args, _, _ = _fixture(tmp_path)
    original = mod.restore._component_read
    changed = False
    def change_after_first_cipher_hash(descriptor, **kw):
        nonlocal changed
        result = original(descriptor, **kw)
        if descriptor["path"].endswith("bundle.tar.age.partial") and not changed:
            changed = True
            path = Path(descriptor["path"])
            data = path.read_bytes()
            path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        return result
    monkeypatch.setattr(mod.restore, "_component_read", change_after_first_cipher_hash)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and "artifact" not in record
    _assert_no_data_output(args)


def test_native_identity_bytes_are_frozen_and_input_change_blocks_handoff(tmp_path):
    key = tmp_path / "identity.txt"
    plain = b"PGDMP\x01synthetic-only"
    body = (f"Path({str(key)!r}).write_text('AGE-PLUGIN-FORBIDDEN\\n')\n"
        + "frozen = Path(sys.argv[-1]).read_bytes()\n"
        + "assert b'AGE-SECRET-KEY-1' in frozen and b'AGE-PLUGIN' not in frozen\n"
        + f"sys.stdout.buffer.write({plain!r})\n")
    args, _, _ = _fixture(tmp_path, plain=plain, age_body=body)
    record = mod.prepare(**args, fetch=True)
    assert record["status"] == "blocked" and record["error_code"] == "private_input_changed"
    _assert_no_data_output(args)


@pytest.mark.parametrize("extra", [["--apply"], ["--ap"], ["--no-owner"], ["--no-acl"],
    ["--environment", "development"], ["--dump", "/tmp/another.dump"], ["--same-host-batch"]])
def test_plan_handoff_cannot_apply_relax_owner_acl_or_switch_source(tmp_path, monkeypatch, extra):
    args, _, _ = _fixture(tmp_path)
    record = mod.prepare(**args, fetch=True)
    monkeypatch.setattr(mod.restore, "main", lambda *a, **kw: pytest.fail("unsafe handoff"))
    with pytest.raises((mod.FAIL, SystemExit)):
        mod.plan_isolated_restore(record, [*_plan_args(), *extra])


def test_shared_tar_rules_preserve_existing_payload_and_member_budget():
    raw = _tar()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        members, size = mod.restore._component_tar_members(archive, maximum_bytes=9)
    assert size == 9 and members[0]["payload"] == b"synthetic"
    assert members[0]["sha256"] == _hash(b"synthetic")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        with pytest.raises(mod.FAIL, match="component_archive_size_exceeded"):
            mod.restore._component_tar_members(archive, maximum_bytes=8)


def test_cli_help_has_no_restore_apply_and_import_performs_no_operations():
    result = subprocess.run([sys.executable, "-I", "-B", str(Path(mod.__file__)), "--help"],
        capture_output=True, text=True, timeout=15, env={"PATH": os.defpath})
    assert result.returncode == 0 and "--fetch" in result.stdout
    assert "--apply" not in result.stdout
