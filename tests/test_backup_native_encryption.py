"""Opt-in native Linux age qualification; no account, provider or real data.

Bind COSTFLOW_TEST_AGE_BINARY to the checksum-verified official v1.3.2 binary.
The passphrase lives only in Python/PTY memory and never enters argv, env or a
file. Production encryption stays on the separately approved recipient route.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

if sys.platform == "linux":
    import pty
    import termios

from test_backup_encrypted_transfer import _fixture, _run

BINARY_SHA256 = "eb7dd1b518f0a307c99cd97782623c5321da049154b04acd2d98d21aa7bc9b2c"


def _terminal_age(binary: Path, arguments: list[str], passphrase: str, cwd: Path) -> dict:
    """Give age a private controlling terminal with echo disabled before input."""
    master, slave = pty.openpty()
    attributes = termios.tcgetattr(slave)
    attributes[3] &= ~(termios.ECHO | termios.ECHONL)
    termios.tcsetattr(slave, termios.TCSANOW, attributes)
    process = None
    transcript = bytearray()
    started = time.monotonic()
    max_rss = 0
    enter_sent = False
    confirm_sent = False
    try:
        process = subprocess.Popen(
            ["/usr/bin/setsid", "--ctty", "--wait", str(binary), *arguments],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=cwd,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
        os.close(slave)
        slave = -1
        while True:
            if time.monotonic() - started > 30:
                raise AssertionError("native_age_deadline_exceeded")
            try:
                max_rss = max(max_rss, psutil.Process(process.pid).memory_info().rss)
            except psutil.NoSuchProcess:
                pass
            if select.select([master], [], [], 0.05)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    chunk = b""
                transcript.extend(chunk)
                assert len(transcript) <= 16384, "native_age_terminal_output_budget_exceeded"
                if b"Enter passphrase" in transcript and not enter_sent:
                    os.write(master, passphrase.encode() + b"\n")
                    enter_sent = True
                if b"Confirm passphrase" in transcript and not confirm_sent:
                    os.write(master, passphrase.encode() + b"\n")
                    confirm_sent = True
            if process.poll() is not None:
                break
        assert passphrase.encode() not in transcript, "native_age_passphrase_echoed"
        return {
            "returncode": process.wait(),
            "enter_prompt_answered": enter_sent,
            "confirm_prompt_answered": confirm_sent,
            "passphrase_echoed": False,
            "terminal_bytes": len(transcript),
            "max_rss_bytes": max_rss,
            "seconds": round(time.monotonic() - started, 3),
            "process_reaped": True,
        }
    finally:
        if process is not None and process.poll() is None:
            if os.getpgid(process.pid) == process.pid:
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait(timeout=5)
        os.close(master)
        if slave != -1:
            os.close(slave)


def _ciphertext_adapter(
    binaries: Path, ciphertext: Path, plaintext: Path, arguments: list[str]
) -> None:
    """The wrapper transfer receives a previously native-encrypted fixture.

    This does not pretend passphrase encryption is its production-recipient
    mode. The native cipher and retained transfer are separately tested layers.
    """
    source = plaintext.read_bytes()
    Path(arguments[3]).write_bytes(source)
    arguments[4] = hashlib.sha256(source).hexdigest()
    (binaries / "age").write_text(
        "#!/usr/bin/env python3\nimport sys\nfrom pathlib import Path\n"
        f"sys.stdout.buffer.write(Path({str(ciphertext)!r}).read_bytes())\n"
    )


@pytest.mark.gate_b
def test_native_age_roundtrip_rejection_and_existing_local_transfer(tmp_path, record_property):
    if sys.platform != "linux":
        pytest.skip("native age PTY qualification requires an authorized Linux workspace")
    selected = os.environ.get("COSTFLOW_TEST_AGE_BINARY")
    if not selected:
        pytest.skip("explicit checksum-verified native age binary not supplied")
    assert shutil.which("rclone"), "existing_local_rclone_required"
    binary = Path(selected)
    assert binary.is_file() and not binary.is_symlink(), "ordinary_native_age_binary_required"
    assert hashlib.sha256(binary.read_bytes()).hexdigest() == BINARY_SHA256, (
        "native_age_binary_hash_mismatch"
    )
    version = subprocess.check_output(
        [str(binary), "--version"], env={"PATH": "/usr/bin:/bin"}, text=True, timeout=5
    ).strip()
    assert version == "v1.3.2"
    tmp_path.chmod(0o700)
    payload = b"COSTFLOW SYNTHETIC NONBUSINESS RECOVERY FIXTURE\n" * 5000
    plain = tmp_path / "synthetic.tar"
    plain.write_bytes(payload)
    plain.chmod(0o600)
    plaintext_hash = hashlib.sha256(payload).hexdigest()
    ciphertext = tmp_path / "synthetic.tar.age"
    restored = tmp_path / "restored.tar"
    passphrase = secrets.token_urlsafe(32)
    evidence = {
        "schema": "costflow.native_age_synthetic_qualification.v1",
        "version": version,
        "binary_sha256": BINARY_SHA256,
        "plaintext_bytes": len(payload),
        "plaintext_sha256": plaintext_hash,
        "passphrase_delivery": "private_echo_disabled_controlling_PTY_only",
        "wrapper_encryption_adapter": "previous_native_ciphertext_of_identical_source_bytes",
        "passphrase_in_argv_env_files_or_logs": False,
        "production_data_used": False,
        "provider_access_used": False,
        "persistent_keys_created": False,
        "production_restore_accepted": False,
        "production_recipient_custody_qualified": False,
        "provider_atomic_create_qualified": False,
        "onedrive_route_qualified": False,
        "rclone_version": subprocess.check_output(
            [shutil.which("rclone"), "version"],
            env={"PATH": "/usr/bin:/bin"},
            text=True,
            timeout=5,
        ).splitlines()[0],
        "checks": {},
    }
    checks = evidence["checks"]
    checks["native_encrypt"] = _terminal_age(
        binary,
        ["--encrypt", "--passphrase", "--output", str(ciphertext), str(plain)],
        passphrase,
        tmp_path,
    )
    assert checks["native_encrypt"]["returncode"] == 0, "native_encryption_failed"
    assert checks["native_encrypt"]["confirm_prompt_answered"] is True
    assert ciphertext.read_bytes().startswith(b"age-encryption.org/v1\n")
    checks["native_decrypt"] = _terminal_age(
        binary, ["--decrypt", "--output", str(restored), str(ciphertext)], passphrase, tmp_path
    )
    assert checks["native_decrypt"]["returncode"] == 0, "native_decryption_failed"
    assert restored.read_bytes() == payload, "native_roundtrip_mismatch"
    checks["roundtrip_sha256_equal"] = (
        hashlib.sha256(restored.read_bytes()).hexdigest() == plaintext_hash
    )

    corrupted = tmp_path / "corrupted.age"
    damaged = bytearray(ciphertext.read_bytes())
    damaged[-1] ^= 1
    corrupted.write_bytes(damaged)
    partial = tmp_path / "corruption-partial.tar"
    checks["corruption"] = _terminal_age(
        binary, ["--decrypt", "--output", str(partial), str(corrupted)], passphrase, tmp_path
    )
    assert checks["corruption"]["returncode"] != 0, "corrupt_ciphertext_accepted"
    assert not partial.exists() or partial.read_bytes() != payload
    checks["corruption"]["partial_plaintext_bytes"] = (
        partial.stat().st_size if partial.exists() else 0
    )
    checks["corruption"]["partial_output_accepted"] = False

    wrong_output = tmp_path / "wrong-passphrase.tar"
    checks["wrong_passphrase"] = _terminal_age(
        binary,
        ["--decrypt", "--output", str(wrong_output), str(ciphertext)],
        secrets.token_urlsafe(32),
        tmp_path,
    )
    assert checks["wrong_passphrase"]["returncode"] != 0, "wrong_passphrase_accepted"
    assert not wrong_output.exists() or wrong_output.stat().st_size == 0
    missing_output = tmp_path / "missing-passphrase.tar"
    missing = subprocess.run(
        [str(binary), "--decrypt", "--output", str(missing_output), str(ciphertext)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        start_new_session=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        cwd=tmp_path,
        timeout=10,
    )
    assert missing.returncode != 0, "missing_passphrase_accepted"
    assert passphrase.encode() not in missing.stdout + missing.stderr
    assert not missing_output.exists() or missing_output.stat().st_size == 0
    checks["missing_passphrase"] = {
        "returncode": missing.returncode,
        "plaintext_output_created": False,
    }

    missing_key_output = tmp_path / "missing-identity.tar"
    missing_key = subprocess.run(
        [
            str(binary),
            "--decrypt",
            "--identity",
            str(tmp_path / "absent-test-key.txt"),
            "--output",
            str(missing_key_output),
            str(ciphertext),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        start_new_session=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        cwd=tmp_path,
        timeout=10,
    )
    assert missing_key.returncode != 0, "missing_identity_file_accepted"
    assert not missing_key_output.exists() or missing_key_output.stat().st_size == 0
    assert passphrase.encode() not in missing_key.stdout + missing_key.stderr
    checks["missing_identity_file"] = {
        "returncode": missing_key.returncode,
        "plaintext_output_created": False,
    }

    transfer_path = tmp_path / "native-transfer"
    transfer_path.mkdir(mode=0o700)
    args, environment, output, _log, remote = _fixture(transfer_path, real_rclone=True)
    _ciphertext_adapter(transfer_path / "bin", ciphertext, plain, args)
    transferred = _run(args, environment)
    assert transferred.returncode == 0, "native_ciphertext_local_transfer_failed"
    receipt = json.loads(transferred.stdout)
    assert remote.read_bytes() == ciphertext.read_bytes()
    assert receipt["readback_verified"] is True
    assert receipt["ciphertext_sha256"] == hashlib.sha256(ciphertext.read_bytes()).hexdigest()
    checks["local_transfer"] = receipt
    transferred_plain = tmp_path / "transferred-restored.tar"
    checks["transferred_decrypt"] = _terminal_age(
        binary, ["--decrypt", "--output", str(transferred_plain), str(remote)], passphrase, tmp_path
    )
    assert checks["transferred_decrypt"]["returncode"] == 0
    assert transferred_plain.read_bytes() == payload

    retry_output = transfer_path / "retry-private"
    retry_output.mkdir(mode=0o700)
    args[-1] = str(retry_output)
    original_remote = remote.read_bytes()
    failed = _run(args, environment)
    assert failed.returncode == 2 and failed.stdout == ""
    assert failed.stderr.strip() == "encrypted_private_destination_exists"
    assert remote.read_bytes() == original_remote
    checks["existing_destination"] = {"rejected": True, "bytes_preserved": True}

    unavailable_path = tmp_path / "unavailable-transfer"
    unavailable_path.mkdir(mode=0o700)
    bad_args, bad_env, _bad_output, _bad_log, _bad_remote = _fixture(
        unavailable_path, real_rclone=True
    )
    _ciphertext_adapter(unavailable_path / "bin", ciphertext, plain, bad_args)
    bad_args[7] = "not_configured:synthetic.age"
    failed = _run(bad_args, bad_env)
    assert failed.returncode == 2 and failed.stdout == ""
    assert failed.stderr.strip() == "encrypted_private_destination_unverified"
    checks["unconfigured_destination"] = {"rejected": True, "credentials_discovered": False}

    denied_path = tmp_path / "denied-transfer"
    denied_path.mkdir(mode=0o700)
    denied_args, denied_env, _denied_output, _denied_log, _denied_remote = _fixture(
        denied_path, real_rclone=True
    )
    _ciphertext_adapter(denied_path / "bin", ciphertext, plain, denied_args)
    blocked_parent = denied_path / "nonwritable-parent"
    blocked_parent.mkdir(mode=0o500)
    denied_args[7] = "fixture:" + str(blocked_parent / "synthetic.age")
    try:
        failed = _run(denied_args, denied_env)
        assert failed.returncode == 2 and failed.stdout == ""
        assert failed.stderr.strip() == "encrypted_private_transfer_failed"
        assert not (blocked_parent / "synthetic.age").exists()
    finally:
        blocked_parent.chmod(0o700)
    checks["real_copy_failure"] = {"rejected": True, "success_receipt_emitted": False}

    real_rclone = shutil.which("rclone")
    tamper_path = tmp_path / "tampered-readback"
    tamper_path.mkdir(mode=0o700)
    tamper_args, tamper_env, _tamper_output, _tamper_log, _tamper_remote = _fixture(
        tamper_path, real_rclone=True
    )
    _ciphertext_adapter(tamper_path / "bin", ciphertext, plain, tamper_args)
    (tamper_path / "bin/rclone").write_text(
        "#!/usr/bin/env python3\nimport os, subprocess, sys\nfrom pathlib import Path\n"
        "args = sys.argv[1:]\nif 'cat' in args:\n"
        "    remote = Path(os.environ['REMOTE_FILE'])\n"
        "    data = bytearray(remote.read_bytes())\n    data[-1] ^= 1\n    remote.write_bytes(data)\n"
        f"sys.exit(subprocess.run([{real_rclone!r}, *args], check=False).returncode)\n"
    )
    (tamper_path / "bin/rclone").chmod(0o700)
    failed = _run(tamper_args, tamper_env)
    assert failed.returncode == 2 and failed.stdout == ""
    assert failed.stderr.strip() == "encrypted_private_readback_mismatch"
    checks["tampered_ciphertext_readback"] = {
        "corruption_interleaving_simulated": True,
        "native_local_copy_and_readback": True,
        "rejected": True,
        "success_receipt_emitted": False,
    }
    for matching in (True, False):
        race_path = tmp_path / ("matching-race" if matching else "different-race")
        race_path.mkdir(mode=0o700)
        race_args, race_env, _race_output, race_log, race_remote = _fixture(
            race_path, real_rclone=True
        )
        _ciphertext_adapter(race_path / "bin", ciphertext, plain, race_args)
        # Simulate only the stat/write interleaving. The retained native rclone
        # decides the copy/skip result against actual local ciphertext bytes.
        (race_path / "bin/rclone").write_text(
            "#!/usr/bin/env python3\nimport json, os, subprocess, sys\nfrom pathlib import Path\n"
            "args = sys.argv[1:]\nif 'lsjson' in args:\n"
            f"    data = Path({str(ciphertext)!r}).read_bytes() if {matching!r} else b'PRESERVE-COMPETING-WRITER'\n"
            "    Path(os.environ['REMOTE_FILE']).write_bytes(data)\n    sys.exit(3)\n"
            f"completed = subprocess.run([{real_rclone!r}, *args], check=False)\n"
            "Path(os.environ['CALL_LOG']).write_text(json.dumps({'returncode': completed.returncode}))\n"
            "sys.exit(completed.returncode)\n"
        )
        (race_path / "bin/rclone").chmod(0o700)
        failed = _run(race_args, race_env)
        assert failed.returncode == 2 and failed.stdout == ""
        assert failed.stderr.strip() == "encrypted_private_transfer_failed"
        assert race_remote.read_bytes() == (
            ciphertext.read_bytes() if matching else b"PRESERVE-COMPETING-WRITER"
        )
        assert json.loads(race_log.read_text())["returncode"] == 9
        checks["matching_raced_destination" if matching else "different_raced_destination"] = {
            "stat_interleaving_simulated": True,
            "native_local_rclone_returncode": 9,
            "copy_skipped_and_rejected": True,
            "existing_bytes_preserved": True,
            "atomic_create_proven": False,
        }

    encrypted_hash = hashlib.sha256(ciphertext.read_bytes()).hexdigest()
    evidence.update(
        ciphertext_sha256=encrypted_hash,
        ciphertext_bytes=ciphertext.stat().st_size,
        status="passed",
        scope="native passphrase crypto and existing local transfer only",
    )
    rendered = json.dumps(evidence, indent=2) + "\n"
    assert passphrase not in rendered, "passphrase_in_evidence"
    for path in tmp_path.rglob("*"):
        if path.is_file() and not path.is_symlink():
            assert passphrase.encode() not in path.read_bytes(), (
                "passphrase_persisted_to_fixture_file"
            )
    del passphrase
    result = tmp_path / "native-age-result.json"
    result.write_text(rendered)
    result.chmod(0o600)
    record_property("native_age_result_sha256", hashlib.sha256(result.read_bytes()).hexdigest())
    record_property("native_age_production_or_provider_qualified", "false")
