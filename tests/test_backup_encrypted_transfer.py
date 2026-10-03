from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "admin_service/backup.sh"


def _fixture(tmp_path, *, real_rclone=False):
    binaries = tmp_path / "bin"
    binaries.mkdir()
    # No encryption key or real remote: synthetic command fixtures only.
    commands = {
        "age": r"""#!/usr/bin/env python3
import os, sys
from pathlib import Path
if os.environ.get('FAIL_AGE'): sys.exit(1)
sys.stdout.buffer.write(b'age-encryption.org/v1\nSYNTHETIC-CIPHERTEXT\n')
if os.environ.get('DRIFT_SOURCE'): Path(sys.argv[-1]).write_bytes(b'CHANGED')
""",
        "df": "#!/bin/sh\nprintf 'Avail\n4294967296\n'\n",
        "docker": "#!/bin/sh\necho docker_must_never_run >&2\nexit 99\n",
    }
    if not real_rclone:
        commands["rclone"] = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ['CALL_LOG'], 'a') as f: f.write(json.dumps(args) + '\n')
if 'lsjson' in args:
    if os.environ.get('FAIL_STAT'): sys.exit(1)
    sys.exit(0 if Path(os.environ['REMOTE_FILE']).exists() else 3)
elif 'copyto' in args:
    if os.environ.get('FAIL_COPY'): sys.exit(1)
    Path(os.environ['REMOTE_FILE']).write_bytes(Path(args[args.index('copyto')+1]).read_bytes())
elif 'cat' in args:
    if os.environ.get('FAIL_CAT'): sys.exit(1)
    data = Path(os.environ['REMOTE_FILE']).read_bytes()
    if os.environ.get('CORRUPT_REMOTE'): data = b'CORRUPTED'
    sys.stdout.buffer.write(data[:int(args[args.index('--head')+1])])
else: sys.exit(99)
"""
    for name, body in commands.items():
        file = binaries / name
        file.write_text(body)
        file.chmod(0o700)
    bundle = tmp_path / "bundle.tar"
    bundle.write_bytes(b"SYNTHETIC-NO-BUSINESS-DATA")
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    recipients = tmp_path / "existing-recipients.txt"
    recipients.write_text("age1" + "q" * 58 + "\n")  # Invalid checksum: no usable key.
    config = tmp_path / "existing-config.conf"
    config.write_text("[fixture]\ntype = local\n")
    config.chmod(0o600)
    output = tmp_path / "private"
    output.mkdir(mode=0o700)
    log = tmp_path / "calls.jsonl"
    remote = tmp_path / "remote.age"
    destination = "fixture:" + str(remote)
    args = [
        "bash",
        str(SCRIPT),
        "--encrypted-copy",
        str(bundle),
        digest,
        str(recipients),
        str(config),
        destination,
        str(output),
    ]
    environment = {
        "PATH": str(binaries) + ":/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "CALL_LOG": str(log),
        "REMOTE_FILE": str(remote),
    }
    return args, environment, output, log, remote


def _run(args, environment):
    return subprocess.run(args, env=environment, capture_output=True, text=True, timeout=15)


def test_encrypted_copy_is_bounded_immutable_and_readback_verified(tmp_path):
    args, environment, output, log, _remote = _fixture(tmp_path)
    result = _run(args, environment)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    encrypted = next(output.glob("*.age"))
    assert receipt["ciphertext_sha256"] == hashlib.sha256(encrypted.read_bytes()).hexdigest()
    assert receipt["ciphertext_bytes"] == encrypted.stat().st_size
    assert receipt["readback_verified"] is True and receipt["retention_verified"] is False
    assert encrypted.stat().st_mode & 0o777 == 0o600
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 3 and "lsjson" in calls[0]
    assert "copyto" in calls[1] and "--immutable" in calls[1] and "--checksum" in calls[1]
    assert "--ignore-existing" in calls[1]
    assert calls[1][calls[1].index("--transfers") + 1] == "1"
    assert calls[1][calls[1].index("--retries") + 1] == "1"
    assert calls[2][calls[2].index("--head") + 1] == str(encrypted.stat().st_size + 1)
    assert not any(word in calls[1] for word in ("sync", "delete", "purge"))
    assert "SYNTHETIC" not in result.stdout


@pytest.mark.parametrize(
    "failure,code",
    [
        ("FAIL_AGE", "bundle_encryption_failed"),
        ("DRIFT_SOURCE", "bundle_changed_during_encryption"),
        ("FAIL_COPY", "encrypted_private_transfer_failed"),
        ("FAIL_CAT", "encrypted_private_readback_failed"),
        ("CORRUPT_REMOTE", "encrypted_private_readback_mismatch"),
        ("FAIL_STAT", "encrypted_private_destination_unverified"),
    ],
)
def test_encrypted_transfer_never_reports_success_after_failure(tmp_path, failure, code):
    args, environment, output, log, _remote = _fixture(tmp_path)
    environment[failure] = "1"
    result = _run(args, environment)
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr.strip() == code
    assert "SYNTHETIC" not in result.stderr
    if failure in {"FAIL_AGE", "DRIFT_SOURCE"}:
        assert not log.exists() and not list(output.glob("*.age"))


@pytest.mark.parametrize(
    "case,code",
    [
        ("hash", "bundle_hash_mismatch"),
        ("remote", "existing_destination_invalid"),
        ("public_config", "private_transfer_config_permissions_invalid"),
        ("public_directory", "private_output_directory_requires_existing_mode_700"),
        ("symlink", "private_input_invalid"),
        ("existing_output", "ciphertext_output_exists"),
        ("oversize", "bundle_exceeds_one_gib_budget"),
        ("recipient_plugin", "existing_native_recipients_required"),
        ("env_override", "inherited_rclone_overrides_forbidden"),
    ],
)
def test_transfer_prerequisites_fail_before_encryption_or_remote_access(tmp_path, case, code):
    args, environment, output, log, _remote = _fixture(tmp_path)
    if case == "hash":
        args[4] = "a" * 64
    elif case == "remote":
        args[7] = "fixture:../unsafe.age"
    elif case == "public_config":
        Path(args[6]).chmod(0o644)
    elif case == "public_directory":
        output.chmod(0o755)
    elif case == "symlink":
        link = tmp_path / "bundle-link.tar"
        link.symlink_to(args[3])
        args[3] = str(link)
    elif case == "existing_output":
        (output / f"bundle-{args[4]}.tar.age").write_bytes(b"PRESERVE")
    elif case == "oversize":
        with Path(args[3]).open("r+b") as handle:
            handle.truncate(1073741825)  # Sparse synthetic file; no allocation/load.
    elif case == "recipient_plugin":
        Path(args[5]).write_text("age1plugin-PRIVATE_SENTINEL\n")
    elif case == "env_override":
        environment["RCLONE_CONFIG_FIXTURE_TYPE"] = "PRIVATE_SENTINEL"
    result = _run(args, environment)
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr.strip() == code
    assert not log.exists()
    if case == "existing_output":
        assert next(output.glob("*.age")).read_bytes() == b"PRESERVE"


def test_existing_rclone_local_backend_copy_readback_and_nonoverwrite(tmp_path):
    if not shutil.which("rclone"):
        pytest.skip("existing rclone unavailable")
    args, environment, output, _log, remote = _fixture(tmp_path, real_rclone=True)
    result = _run(args, environment)
    assert result.returncode == 0, result.stderr
    assert remote.read_bytes() == next(output.glob("*.age")).read_bytes()
    # New attempt, different ciphertext, existing destination: the stat precheck
    # rejects replacement and the original bytes survive.
    age = tmp_path / "bin/age"
    age.write_text(age.read_text().replace("SYNTHETIC-CIPHERTEXT", "CHANGED-CIPHERTEXT"))
    second = tmp_path / "second-private"
    second.mkdir(mode=0o700)
    args[-1] = str(second)
    result = _run(args, environment)
    assert result.returncode == 2 and "encrypted_private_destination_exists" in result.stderr
    assert remote.read_bytes() == next(output.glob("*.age")).read_bytes()


@pytest.mark.parametrize("matching", [True, False])
def test_real_rclone_raced_destination_skip_is_not_a_successful_transfer(tmp_path, matching):
    real_rclone = shutil.which("rclone")
    if not real_rclone:
        pytest.skip("existing rclone unavailable")
    args, environment, output, log, remote = _fixture(tmp_path, real_rclone=True)
    environment["CIPHERTEXT_DIRECTORY"] = str(output)
    environment["MATCHING_RACE"] = "1" if matching else "0"
    # Only the stat result is simulated. The existing local rclone backend owns
    # the actual copy/skip decision; no provider, account or private data is used.
    shim = tmp_path / "bin/rclone"
    shim.write_text(f"""#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
args = sys.argv[1:]
if 'lsjson' in args:
    ciphertext = next(Path(os.environ['CIPHERTEXT_DIRECTORY']).glob('*.age'))
    data = ciphertext.read_bytes() if os.environ['MATCHING_RACE'] == '1' else b'PRESERVE-RACED-DESTINATION'
    Path(os.environ['REMOTE_FILE']).write_bytes(data)
    sys.exit(3)  # Destination appeared after the simulated missing-path read.
result = subprocess.run([{real_rclone!r}, *args], check=False)
with open(os.environ['CALL_LOG'], 'a') as stream:
    stream.write(json.dumps({{'operation': 'copyto' if 'copyto' in args else 'cat',
                             'returncode': result.returncode}}) + '\\n')
sys.exit(result.returncode)
""")
    shim.chmod(0o700)
    result = _run(args, environment)
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr.strip() == "encrypted_private_transfer_failed"
    expected = next(output.glob("*.age")).read_bytes() if matching else b"PRESERVE-RACED-DESTINATION"
    assert remote.read_bytes() == expected
    # Exit 9 positively distinguishes zero transferred files from a successful
    # copy. Even matching destination bytes cannot substitute for that outcome.
    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        {"operation": "copyto", "returncode": 9}
    ]
