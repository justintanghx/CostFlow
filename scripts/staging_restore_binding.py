"""Bind an isolated restore to reviewed backup bytes; no Docker or network calls."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

SCHEMA = "costflow.staging_restore_binding.v1"
HEX64 = re.compile(r"[0-9a-f]{64}\Z")


class StagingBindingError(ValueError):
    """Field-only errors never include manifest values or backup content."""


def _require(condition: bool, field: str) -> None:
    if not condition:
        raise StagingBindingError("staging_" + field)


def _read_record(base: Path, reference: object, field: str) -> tuple[dict, str]:
    _require(isinstance(reference, dict) and set(reference) == {"path", "sha256"}, field)
    relative = PurePosixPath(str(reference["path"]))
    _require(bool(relative.parts) and not relative.is_absolute()
             and ".." not in relative.parts and "\\" not in str(relative), field)
    path = base.joinpath(*relative.parts)
    _require(not path.is_symlink() and path.resolve().is_relative_to(base), field)
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    _require(digest == reference["sha256"], field + "_sha256")
    record = json.loads(raw)
    _require(isinstance(record, dict), field)
    return record, digest


def validate(
    path: Path, *, dump_sha256: str, image: str, database: str,
    commit: str, tree: str, source_archive_sha256: str, now: datetime | None = None,
    release_version: str = "2.2.2",
) -> dict:
    """Validate portable operator records, not the truth of external assertions."""
    try:
        base = path.resolve(strict=True).parent
        raw = path.read_bytes()
        data = json.loads(raw)
        _require(isinstance(data, dict) and set(data) == {
            "schema", "environment", "source", "target", "image",
            "postgres_version", "backup_provenance", "approval",
        }, "manifest_shape")
        _require(data["schema"] == SCHEMA and data["environment"] == "staging", "environment")
        expected_source = {
            "commit": commit, "tree": tree, "archive_sha256": source_archive_sha256,
        }
        if release_version != "2.2.2":
            _require(release_version == "2.4.6", "release_version")
            expected_source["release_version"] = release_version
        _require(data["source"] == expected_source, "source_identity")
        target = data["target"]
        _require(isinstance(target, dict) and set(target) == {
            "id", "database", "fingerprint_sha256", "source_fingerprint_sha256",
        }, "target")
        _require(bool(re.fullmatch(r"costflow-staging-[a-z0-9-]{8,40}", str(target["id"]))), "target_id")
        _require(bool(re.fullmatch(r"costflow_staging_[a-z0-9_]{8,40}", database))
                 and target["database"] == database, "database")
        for field in ("fingerprint_sha256", "source_fingerprint_sha256"):
            _require(bool(HEX64.fullmatch(str(target[field]))), "target_fingerprint")
        _require(target["fingerprint_sha256"] != target["source_fingerprint_sha256"], "distinct_target")
        _require(data["image"] == image and bool(re.fullmatch(
            r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}", image)), "image")
        _require(data["postgres_version"] == "15.8", "postgres_version")
        backup, backup_digest = _read_record(base, data["backup_provenance"], "backup_provenance")
        _require(set(backup) == {
            "schema", "complete", "readback_verified", "source_fingerprint_sha256",
            "dump_sha256", "completed_at",
        } and backup["schema"] == "costflow.backup_provenance.v1", "backup_shape")
        _require(backup["complete"] is True and backup["readback_verified"] is True,
                 "backup_complete")
        _require(backup["dump_sha256"] == dump_sha256 and bool(HEX64.fullmatch(dump_sha256)), "backup_dump")
        _require(backup["source_fingerprint_sha256"] == target["source_fingerprint_sha256"], "backup_source")
        completed = datetime.fromisoformat(backup["completed_at"].replace("Z", "+00:00"))
        _require(completed.tzinfo is not None, "backup_timestamp")
        age = (now or datetime.now(UTC)) - completed
        _require(-timedelta(minutes=1) <= age <= timedelta(hours=26), "backup_stale")
        approval, approval_digest = _read_record(base, data["approval"], "approval")
        _require(approval == {
            "schema": "costflow.staging_restore_approval.v1", "environment": "staging",
            "target": target, "source": data["source"], "image": image,
            "postgres_version": "15.8", "backup_provenance_sha256": backup_digest,
            "max_incremental_usd": 0, "existing_resources_only": True,
            "preserve_owner": True, "preserve_acl": True,
        } and type(approval["max_incremental_usd"]) is int
                 and all(approval.get(key) is True for key in (
                     "existing_resources_only", "preserve_owner", "preserve_acl",
                 )), "approval_binding")
        return {
            "schema": SCHEMA, "environment": "staging",
            "manifest_sha256": hashlib.sha256(raw).hexdigest(),
            "backup_provenance_sha256": backup_digest, "approval_sha256": approval_digest,
            "target_fingerprint_sha256": target["fingerprint_sha256"],
            "source_fingerprint_sha256": target["source_fingerprint_sha256"],
            "postgres_version": "15.8", "external_assertions_verified": False,
        }
    except StagingBindingError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise StagingBindingError("staging_manifest_unreadable") from exc


def validate_verifier(command: list[str], *, python: str, root: Path, database: str,
                      commit: str, tree: str, archive: str, output: Path | None,
                      release_version: str = "2.2.2") -> None:
    """Staging must run the retained gate, never a caller-supplied shell script."""
    if command and command[0] == "--":
        command = command[1:]
    try:
        _require(len(command) >= 3 and Path(command[0]).resolve() == Path(python).resolve()
                 and Path(command[1]).resolve() == root / "scripts/phase9_application_restore_gate.py",
                 "verifier")
        arguments = command[2:]
        _require(arguments.count("--apply") == 1, "verifier_apply")
        arguments = [part for part in arguments if part != "--apply"]
        _require(len(arguments) % 2 == 0, "verifier_arguments")
        pairs = list(zip(arguments[::2], arguments[1::2], strict=True))
        flags = dict(pairs)
        _require(len(flags) == len(pairs), "verifier_arguments")
        if "--release-version" in flags or release_version != "2.2.2":
            _require(flags.pop("--release-version", None) == release_version, "verifier_release")
            pairs = [(key, value) for key, value in pairs if key != "--release-version"]
        if release_version == "2.4.6":
            _require(flags.pop("--migration-rehearsal", None) == "current-snapshot-086",
                     "verifier_rehearsal")
            pairs = [(key, value) for key, value in pairs if key != "--migration-rehearsal"]
        _require(len(flags) == len(pairs) and set(flags) == {
            "--expected-manifest", "--expected-database", "--expected-commit", "--expected-tree",
            "--expected-source-archive-sha256", "--business-scenario", "--business-gate",
            "--business-evidence-out", "--migration-evidence-out", "--json-out",
        }, "verifier_arguments")
        _require(flags["--expected-database"] == database and flags["--expected-commit"] == commit
                 and flags["--expected-tree"] == tree
                 and flags["--expected-source-archive-sha256"] == archive, "verifier_identity")
        _require(output is not None and Path(flags["--json-out"]).resolve() == output.resolve(),
                 "verifier_output")
    except (IndexError, OSError, TypeError) as exc:
        raise StagingBindingError("staging_verifier") from exc
