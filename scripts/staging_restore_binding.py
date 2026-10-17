"""Bind an isolated restore to reviewed backup bytes; no Docker or network calls."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

UTC = timezone.utc  # noqa: UP017 -- retained server Python3.10 has no datetime.UTC alias.
SCHEMA = "costflow.staging_restore_binding.v1"
# Keep diagnostic code-only packets importable without the full product/SQL tree.
# Formal current restores also invoke the shared restore_contract below.
CURRENT_RESTORE_VERSIONS = ("2.4.6", "2.4.7-rc.1")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
RECOVERY_SCHEMA = "costflow.recovery_coverage.v1"
RECOVERY_SERVICES = frozenset(
    {
        "db",
        "auth",
        "kong",
        "rest",
        "supavisor",
        "business_api",
        "admin_service",
        "ai_gateway",
        "projection_job_executor",
        "diagnostics_retention",
    }
)
RECOVERY_COMPONENTS = frozenset(
    {
        "globals",
        "files",
        "configuration",
        "attachments",
        "image_inventory",
        "business_oracle",
    }
)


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
            _require(release_version in CURRENT_RESTORE_VERSIONS, "release_version")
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
                      release_version: str = "2.2.2",
                      canonical_snapshot_sha256: str | None = None) -> dict | None:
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
        if release_version in CURRENT_RESTORE_VERSIONS:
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
        if release_version in CURRENT_RESTORE_VERSIONS:
            # Reuse the gate's pure input contracts before any Docker/restore call.
            # These imports intentionally require a complete reviewed checkout
            # only in the formal product lane, never in the diagnostic packet.
            try:
                from scripts.phase9_application_restore_gate import (
                    _formal_business_binding,
                    load_business_performance_binding,
                )
                from scripts.phase9_capture_business_restore_expected import (
                    CURRENT_RESTORE_SQL_SHA256,
                    restore_contract,
                )
                from scripts.phase9_restore_business_verify import _load_expected_manifest

                _, schema = restore_contract(release_version, root=root)
                expected, manifest_sha = _load_expected_manifest(flags["--expected-manifest"], release_version)
                _require(expected["business_table_manifest"] == schema, "verifier_schema")
                formal = load_business_performance_binding(
                    Path(flags["--business-scenario"]), Path(flags["--business-gate"]),
                    expected_release_version=release_version,
                    expected_source={"commit": commit, "tree": tree},
                )
                binding, _, _ = _formal_business_binding(
                    formal, expected_source={"commit": commit, "tree": tree,
                                             "source_archive_sha256": archive},
                    release_version=release_version,
                )
                _require(binding["canonical_snapshot_sha256"] == canonical_snapshot_sha256,
                         "verifier_canonical_snapshot")
                result = {"release_version": release_version,
                          "expected_manifest_sha256": manifest_sha,
                          "business_table_manifest": schema,
                          "business_identity": binding}
                if release_version == "2.4.7-rc.1":
                    result["complete_sql_catalog_sha256"] = CURRENT_RESTORE_SQL_SHA256
                return result
            except StagingBindingError:
                raise
            except (ImportError, OSError, ValueError) as exc:
                raise StagingBindingError("staging_verifier_product_inputs_invalid") from exc
        return None
    except (IndexError, OSError, TypeError) as exc:
        raise StagingBindingError("staging_verifier") from exc


def validate_recovery_coverage(
    path: Path,
    *,
    expected_sha256: str,
    source_fingerprint_sha256: str,
    dump_sha256: str,
    canonical_snapshot_sha256: str,
    now: datetime | None = None,
    business_manifest_sha256: str | None = None,
    raw_bytes: bytes | None = None,
    expected_service_image_ids: dict[str, str] | None = None,
    expected_compose_chain: list[dict] | None = None,
) -> dict:
    """Check a reviewed coverage record; never assert external capture/restore truth.

    Descriptors bind private artifacts without opening dumps, globals, files,
    credentials or destinations. Empty file/attachment scope needs a nonempty
    inventory artifact; omission cannot stand for verified absence.
    A caller that already opened the private record can supply its immutable
    bytes; the same hash and coverage checks then run without reopening its path.
    Optional service image IDs must come from an independently selected deployment
    expectation and cover every service. Without them, image pins are format-only
    checks. An optional compose_chain reuses deployment's ordered path/bytes/sha256
    descriptors; expected_compose_chain must be selected independently. Equality
    verifies neither expectation freshness/authenticity nor artifact contents.
    """

    def require(condition: bool, field: str) -> None:
        if not condition:
            raise StagingBindingError("recovery_" + field)

    def digest(value: object, field: str) -> None:
        require(isinstance(value, str) and bool(HEX64.fullmatch(value)), field)

    def descriptor(value: object, field: str) -> None:
        require(
            isinstance(value, dict) and set(value) == {"sha256", "bytes", "readback_verified"},
            field,
        )
        digest(value["sha256"], field)
        require(
            type(value["bytes"]) is int
            and value["bytes"] > 0
            and value["readback_verified"] is True,
            field,
        )

    def compose_chain(value: object, field: str) -> None:
        require(type(value) is list and bool(value), field)
        paths = set()
        for item in value:
            require(type(item) is dict and set(item) == {"path", "bytes", "sha256"}, field)
            require(type(item["path"]) is str, field)
            path = item["path"]
            parsed = PurePosixPath(path)
            require(parsed.is_absolute() and str(parsed) == path and ".." not in parsed.parts
                    and "\\" not in path and not any(ord(char) < 32 for char in path)
                    and parsed.suffix in {".yml", ".yaml", ".json"} and path not in paths, field)
            paths.add(path)
            require(type(item["bytes"]) is int and item["bytes"] > 0, field)
            digest(item["sha256"], field)

    try:
        if raw_bytes is None:
            require(not path.is_symlink() and path.stat().st_size <= 1024 * 1024, "manifest")
            with path.open("rb") as stream:
                raw = stream.read(1024 * 1024 + 1)
            require(len(raw) <= 1024 * 1024, "manifest")
        else:
            require(isinstance(raw_bytes, bytes) and len(raw_bytes) <= 1024 * 1024, "manifest")
            raw = raw_bytes
        digest(expected_sha256, "manifest_sha256")
        require(hashlib.sha256(raw).hexdigest() == expected_sha256, "manifest_sha256")
        data = _recovery_json(raw)
        require(
            isinstance(data, dict)
            and set(data) - {"compose_chain"} == {
                "schema",
                "source_fingerprint_sha256",
                "capture",
                "databases",
                "components",
                "services",
                "oracle",
                "private_transfer",
                "retention",
            }
            and data["schema"] == RECOVERY_SCHEMA,
            "shape",
        )
        for value in (source_fingerprint_sha256, dump_sha256, canonical_snapshot_sha256):
            digest(value, "caller_binding")
        require(data["source_fingerprint_sha256"] == source_fingerprint_sha256, "source")
        capture = data["capture"]
        capture_fields = {
            "started_at", "completed_at", "mode", "all_writers_quiesced",
            "scope_inventory_sha256",
        }
        require(
            isinstance(capture, dict)
            and set(capture) in (
                capture_fields | {"quiescence_readback_sha256"},
                capture_fields | {"coordinated", "maximum_capture_seconds"},
            ),
            "capture",
        )
        coordinated = capture["mode"] == "coordinated_snapshots"
        if coordinated:
            require(set(capture) == capture_fields | {"coordinated", "maximum_capture_seconds"}
                    and type(capture["all_writers_quiesced"]) is bool, "consistency")
            require(type(capture["maximum_capture_seconds"]) is int
                    and 1 <= capture["maximum_capture_seconds"] <= 26 * 3600, "capture_policy")
        else:
            require(capture["mode"] == "maintenance_window"
                    and set(capture) == capture_fields | {"quiescence_readback_sha256"}
                    and capture["all_writers_quiesced"] is True, "consistency")
            digest(capture["quiescence_readback_sha256"], "quiescence")
        digest(capture["scope_inventory_sha256"], "scope_inventory")
        started = datetime.fromisoformat(capture["started_at"].replace("Z", "+00:00"))
        completed = datetime.fromisoformat(capture["completed_at"].replace("Z", "+00:00"))
        require(started.tzinfo is not None and completed.tzinfo is not None, "timestamp")
        require(completed >= started, "capture_window")
        if coordinated:
            require(completed - started <= timedelta(seconds=capture["maximum_capture_seconds"]),
                    "capture_window")
        else:
            require(completed - started <= timedelta(hours=1), "capture_window")
        require(
            -timedelta(minutes=1) <= (now or datetime.now(UTC)) - completed <= timedelta(hours=26),
            "stale",
        )
        databases = data["databases"]
        require(
            isinstance(databases, dict) and {"postgres", "_supabase"} <= databases.keys(),
            "databases",
        )
        for name, value in databases.items():
            require(
                isinstance(name, str) and bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", name)),
                "databases",
            )
            descriptor(value, "database_artifact")
        require(databases["postgres"]["sha256"] == dump_sha256, "dump")
        components = data["components"]
        require(
            isinstance(components, dict) and set(components) == RECOVERY_COMPONENTS, "components"
        )
        for value in components.values():
            descriptor(value, "component_artifact")
        services = data["services"]
        require(isinstance(services, dict) and set(services) == RECOVERY_SERVICES, "services")
        for value in services.values():
            require(isinstance(value, dict) and set(value) == {"reference", "image_id"}, "image")
            require(
                isinstance(value["reference"], str)
                and bool(
                    re.fullmatch(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}", value["reference"])
                )
                and isinstance(value["image_id"], str)
                and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", value["image_id"])),
                "image_pin",
            )
        require(
            all(
                services[name] == services["business_api"]
                for name in ("projection_job_executor", "diagnostics_retention")
            ),
            "worker_image_binding",
        )
        if expected_service_image_ids is not None:
            require(type(expected_service_image_ids) is dict
                    and set(expected_service_image_ids) == RECOVERY_SERVICES,
                    "service_image_binding")
            for name, image_id in expected_service_image_ids.items():
                require(type(image_id) is str
                        and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id))
                        and services[name]["image_id"] == image_id, "service_image_binding")
        if "compose_chain" in data:
            compose_chain(data["compose_chain"], "compose_chain")
        if expected_compose_chain is not None:
            compose_chain(expected_compose_chain, "compose_chain_binding")
            require(data.get("compose_chain") == expected_compose_chain, "compose_chain_binding")
        oracle = data["oracle"]
        require(
            isinstance(oracle, dict)
            and oracle.get("independently_captured") is True
            and oracle
            == {
                "independently_captured": True,
                "canonical_snapshot_sha256": canonical_snapshot_sha256,
                "business_manifest_sha256": components["business_oracle"]["sha256"],
            },
            "oracle",
        )
        if business_manifest_sha256 is not None:
            digest(business_manifest_sha256, "business_oracle_binding")
            require(
                oracle["business_manifest_sha256"] == business_manifest_sha256,
                "business_oracle_binding",
            )
        if coordinated:
            facts = capture["coordinated"]
            require(isinstance(facts, dict) and set(facts) == {
                "common_epoch", "database_snapshots", "globals_control_plane", "files", "sequences",
            }, "coordinated")

            def timestamp(value: object, field: str) -> datetime:
                require(isinstance(value, str), field)
                try:
                    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise StagingBindingError("recovery_" + field) from exc
                require(result.tzinfo is not None, field)
                return result

            epoch = facts["common_epoch"]
            require(isinstance(epoch, dict) and set(epoch) == {
                "id_sha256", "boundary_started_at", "boundary_completed_at",
                "writers_fenced", "transactions_drained", "readback_sha256",
            }, "common_epoch")
            digest(epoch["id_sha256"], "common_epoch")
            digest(epoch["readback_sha256"], "common_epoch")
            require(epoch["writers_fenced"] is True and epoch["transactions_drained"] is True,
                    "common_epoch")
            boundary_start = timestamp(epoch["boundary_started_at"], "common_epoch")
            boundary_end = timestamp(epoch["boundary_completed_at"], "common_epoch")
            require(started <= boundary_start <= boundary_end <= completed, "common_epoch")
            require(-timedelta(minutes=1) <= (now or datetime.now(UTC)) - boundary_start
                    <= timedelta(hours=26), "epoch_stale")
            snapshots = facts["database_snapshots"]
            require(isinstance(snapshots, dict) and set(snapshots) == set(databases),
                    "database_snapshots")
            snapshot_ids = set()
            for name, snapshot in snapshots.items():
                require(isinstance(snapshot, dict) and set(snapshot) == {
                    "database", "snapshot_id_sha256", "exported_at", "exporter_closed_at",
                    "export_readback_sha256", "dump", "oracle",
                }, "database_snapshot")
                require(snapshot["database"] == name, "snapshot_database")
                snapshot_id = snapshot["snapshot_id_sha256"]
                digest(snapshot_id, "snapshot_id")
                require(snapshot_id not in snapshot_ids, "snapshot_database")
                snapshot_ids.add(snapshot_id)
                digest(snapshot["export_readback_sha256"], "snapshot_export")
                exported = timestamp(snapshot["exported_at"], "snapshot_lifecycle")
                closed = timestamp(snapshot["exporter_closed_at"], "snapshot_lifecycle")
                require(boundary_start <= exported <= boundary_end and exported < closed <= completed,
                        "snapshot_lifecycle")
                for kind in ("dump", "oracle"):
                    imported = snapshot[kind]
                    fields = {
                        "database", "snapshot_id_sha256", "imported_at", "completed_at",
                        "artifact_sha256", "import_readback_sha256",
                    }
                    fields |= ({"snapshot_option_applied"} if kind == "dump" else {
                        "independently_captured", "imported_before_first_query",
                    })
                    require(isinstance(imported, dict) and set(imported) == fields,
                            "snapshot_import")
                    require(imported["database"] == name, "snapshot_database")
                    require(imported["snapshot_id_sha256"] == snapshot_id, "snapshot_binding")
                    digest(imported["artifact_sha256"], "snapshot_artifact")
                    digest(imported["import_readback_sha256"], "snapshot_import")
                    imported_at = timestamp(imported["imported_at"], "snapshot_lifecycle")
                    finished_at = timestamp(imported["completed_at"], "snapshot_lifecycle")
                    # The exporter may close once both imports have completed;
                    # consumers may continue reading their own transactions.
                    require(exported <= imported_at < closed
                            and imported_at <= finished_at <= completed, "snapshot_lifecycle")
                    if kind == "dump":
                        require(imported["snapshot_option_applied"] is True, "snapshot_import")
                        require(imported["artifact_sha256"] == databases[name]["sha256"],
                                "snapshot_artifact")
                    else:
                        require(imported["independently_captured"] is True
                                and imported["imported_before_first_query"] is True, "snapshot_import")
                        if name == "postgres":
                            require(imported["artifact_sha256"] == oracle["business_manifest_sha256"],
                                    "snapshot_artifact")
            control = facts["globals_control_plane"]
            require(isinstance(control, dict) and set(control) == {
                "fence_started_at", "fence_released_at", "captured_at", "metadata_writes_fenced",
                "readback_sha256", "globals_sha256", "configuration_sha256", "image_inventory_sha256",
            }, "control_plane")
            require(control["metadata_writes_fenced"] is True, "control_plane")
            digest(control["readback_sha256"], "control_plane")
            fence_start = timestamp(control["fence_started_at"], "control_plane")
            fence_end = timestamp(control["fence_released_at"], "control_plane")
            captured_at = timestamp(control["captured_at"], "control_plane")
            require(started <= fence_start <= boundary_start <= boundary_end <= fence_end <= completed
                    and fence_start <= captured_at <= fence_end, "control_plane")
            for component in ("globals", "configuration", "image_inventory"):
                require(control[component + "_sha256"] == components[component]["sha256"],
                        "control_plane_binding")
            files = facts["files"]
            require(isinstance(files, dict) and set(files) == {
                "mode", "common_epoch_sha256", "epoch_established_at", "files_sha256",
                "attachments_sha256", "readback_sha256",
            }, "file_epoch")
            require(files["mode"] in {"immutable_versioned", "existing_file_snapshot"}
                    and files["common_epoch_sha256"] == epoch["id_sha256"], "file_epoch")
            digest(files["readback_sha256"], "file_epoch")
            require(boundary_start <= timestamp(files["epoch_established_at"], "file_epoch")
                    <= boundary_end, "file_epoch")
            for component in ("files", "attachments"):
                require(files[component + "_sha256"] == components[component]["sha256"],
                        "file_epoch_binding")
            sequences = facts["sequences"]
            require(isinstance(sequences, dict) and set(sequences) == set(databases), "sequences")
            for name, sequence in sequences.items():
                require(isinstance(sequence, dict) and set(sequence) == {
                    "database", "mode", "common_epoch_sha256", "captured_at", "artifact",
                    "restore_policy", "restore_policy_sha256", "readback_sha256",
                }, "sequence_capture")
                require(sequence["database"] == name and sequence["mode"] == "fenced_capture"
                        and sequence["common_epoch_sha256"] == epoch["id_sha256"]
                        and sequence["restore_policy"] == "restore_fenced_values_after_dump",
                        "sequence_capture")
                require(boundary_start <= timestamp(sequence["captured_at"], "sequence_capture")
                        <= boundary_end, "sequence_capture")
                descriptor(sequence["artifact"], "sequence_artifact")
                digest(sequence["restore_policy_sha256"], "sequence_capture")
                digest(sequence["readback_sha256"], "sequence_capture")
        transfer = data["private_transfer"]
        require(
            isinstance(transfer, dict)
            and set(transfer)
            == {
                "destination",
                "owner_selection_sha256",
                "client_side_encrypted",
                "separate_key_custody",
                "ciphertext",
            },
            "transfer",
        )
        require(
            transfer["destination"] in {"existing_onedrive", "existing_tencent_backup"}
            and transfer["client_side_encrypted"] is True
            and transfer["separate_key_custody"] is True,
            "private_transfer",
        )
        digest(transfer["owner_selection_sha256"], "destination_selection")
        descriptor(transfer["ciphertext"], "ciphertext")
        retention = data["retention"]
        require(
            isinstance(retention, dict)
            and set(retention)
            == {
                "existing_policy_sha256",
                "max_bytes",
                "max_days",
                "quota_verified",
            },
            "retention",
        )
        digest(retention["existing_policy_sha256"], "retention_policy")
        require(
            type(retention["max_bytes"]) is int
            and retention["max_bytes"] > 0
            and type(retention["max_days"]) is int
            and 1 <= retention["max_days"] <= 60
            and retention["quota_verified"] is True
            and transfer["ciphertext"]["bytes"] <= retention["max_bytes"],
            "retention_budget",
        )
        return {
            "schema": RECOVERY_SCHEMA,
            "manifest_sha256": expected_sha256,
            "source_fingerprint_sha256": source_fingerprint_sha256,
            "database_count": len(databases),
            "service_count": len(services),
            "service_image_ids_bound_to_expected": expected_service_image_ids is not None,
            "compose_chain_bound_to_expected": expected_compose_chain is not None,
            "coverage_contract_validated": True,
            "external_assertions_verified": False,
            "production_restore_accepted": False,
        }
    except StagingBindingError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise StagingBindingError("recovery_manifest_unreadable") from exc


def _recovery_json(raw: bytes) -> dict:
    """No duplicate keys or non-JSON numeric constants in source evidence."""
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise StagingBindingError("recovery_duplicate_json_key")
            result[key] = value
        return result

    def constant(_value):
        raise StagingBindingError("recovery_json_constant")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=constant)


def recovery_capture_sha256(capture: dict) -> str:
    """Canonical identity of the existing capture object, not capture proof."""
    try:
        if type(capture) is not dict:
            raise TypeError
        raw = json.dumps(capture, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
        return hashlib.sha256(raw).hexdigest()
    except (ValueError, TypeError, RecursionError) as exc:
        raise StagingBindingError("recovery_capture_binding") from exc


def validate_recovery_oracle_bindings(
    path: Path,
    *,
    expected_sha256: str,
    source_fingerprint_sha256: str,
    dump_sha256: str,
    canonical_snapshot_sha256: str,
    business_manifest_sha256: str,
    expected_capture_sha256: str,
    expected_database_names: list[str] | tuple[str, ...],
    artifact_bindings: dict,
    source_oracle_projection: bytes,
    expected_projection_sha256: str,
    restore_oracles: dict,
    now: datetime | None = None,
    raw_bytes: bytes | None = None,
    expected_service_image_ids: dict[str, str] | None = None,
    expected_compose_chain: list[dict] | None = None,
) -> dict:
    """Bind a restore's SQL expectations to independently referenced source facts.

    The caller opens/identity-checks resident artifacts and supplies their exact
    sha256/bytes summaries under {databases, components}. All existing coverage
    components are mandatory, including absence inventories and BUSINESS.
    restore_oracles is {globals, databases}, normalized from the actual retained
    plan to {sql_sha256, expected_stdout_sha256, source_sha256} triples.

    The bounded source projection is referenced by original capture evidence,
    not synthesized from a target or accepted merely because it declares source
    origin. Its closed fields are origin='source', independently_captured=True,
    source_fingerprint_sha256, capture_sha256, globals and exact databases.
    Each oracle triple also binds its source_globals_sha256 or dump_sha256.
    The caller must obtain the expected projection/capture identities and exact
    discovered DB set independently of the restored target/plan. This function
    checks declarations/hash equalities, not capture authenticity, SQL semantics,
    filesystem custody, or the contents of artifacts it never opens.
    Both maintenance and coordinated coverage retain every existing safeguard.
    Optional independent service image and ordered Compose expectations pass through
    unchanged. A matching self-reported expectation cannot authenticate a snapshot.
    """
    def require(condition: bool, field: str) -> None:
        if not condition:
            raise StagingBindingError("recovery_oracle_" + field)

    def digest(value: object, field: str) -> None:
        require(type(value) is str and bool(HEX64.fullmatch(value)), field)

    triple = {"sql_sha256", "expected_stdout_sha256", "source_sha256"}

    def validate_triple(value, fields, field):
        require(type(value) is dict and set(value) == fields, field)
        for item in value.values():
            digest(item, field)

    try:
        # Retain one immutable copy; the ordinary validator must not reopen it.
        if raw_bytes is None:
            require(not path.is_symlink(), "coverage")
            with path.open("rb") as stream:
                raw = stream.read(1024 * 1024 + 1)
        else:
            raw = raw_bytes
        result = validate_recovery_coverage(path, expected_sha256=expected_sha256,
            source_fingerprint_sha256=source_fingerprint_sha256, dump_sha256=dump_sha256,
            canonical_snapshot_sha256=canonical_snapshot_sha256,
            business_manifest_sha256=business_manifest_sha256, now=now, raw_bytes=raw,
            expected_service_image_ids=expected_service_image_ids,
            expected_compose_chain=expected_compose_chain)
        coverage = _recovery_json(raw)
        digest(expected_capture_sha256, "capture_binding")
        actual_capture = recovery_capture_sha256(coverage["capture"])
        require(actual_capture == expected_capture_sha256, "capture_binding")
        require(type(expected_database_names) in (list, tuple)
                and 2 <= len(expected_database_names) <= 16
                and all(type(name) is str and bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", name))
                        for name in expected_database_names)
                and len(set(expected_database_names)) == len(expected_database_names)
                and set(expected_database_names) == set(coverage["databases"]), "database_inventory")
        require(type(artifact_bindings) is dict and set(artifact_bindings) == {"databases", "components"},
                "artifact_inventory")
        for group in ("databases", "components"):
            observed = artifact_bindings[group]
            require(type(observed) is dict and set(observed) == set(coverage[group]), "artifact_inventory")
            for name, record in observed.items():
                require(type(record) is dict and set(record) == {"sha256", "bytes"}, "artifact_binding")
                digest(record["sha256"], "artifact_binding")
                require(type(record["bytes"]) is int and record["bytes"] > 0
                        and record == {key: coverage[group][name][key] for key in ("sha256", "bytes")},
                        "artifact_binding")
        require(type(source_oracle_projection) is bytes and 0 < len(source_oracle_projection) <= 16384,
                "projection")
        digest(expected_projection_sha256, "projection_binding")
        require(hashlib.sha256(source_oracle_projection).hexdigest() == expected_projection_sha256,
                "projection_binding")
        source = _recovery_json(source_oracle_projection)
        require(type(source) is dict and set(source) == {
            "origin", "independently_captured", "source_fingerprint_sha256", "capture_sha256",
            "globals", "databases"}, "projection")
        require(source["origin"] == "source" and source["independently_captured"] is True
                and source["source_fingerprint_sha256"] == source_fingerprint_sha256,
                "source_origin")
        require(source["capture_sha256"] == expected_capture_sha256, "capture_binding")
        require(type(source["databases"]) is dict and set(source["databases"]) == set(coverage["databases"]),
                "database_inventory")
        require(type(restore_oracles) is dict and set(restore_oracles) == {"globals", "databases"}
                and type(restore_oracles["databases"]) is dict
                and set(restore_oracles["databases"]) == set(coverage["databases"]), "restore_inventory")
        validate_triple(source["globals"], triple | {"source_globals_sha256"}, "globals")
        require(source["globals"]["source_globals_sha256"] == coverage["components"]["globals"]["sha256"],
                "globals_source")
        validate_triple(restore_oracles["globals"], triple, "globals")
        require(restore_oracles["globals"] == {key: source["globals"][key] for key in triple}, "globals_expectation")
        for name, oracle in source["databases"].items():
            validate_triple(oracle, triple | {"dump_sha256"}, "database")
            require(oracle["dump_sha256"] == coverage["databases"][name]["sha256"], "database_source")
            validate_triple(restore_oracles["databases"][name], triple, "database")
            require(restore_oracles["databases"][name] == {key: oracle[key] for key in triple}, "database_expectation")
            if name == "postgres":
                require(oracle["source_sha256"] == business_manifest_sha256, "business_source")
            if coverage["capture"]["mode"] == "coordinated_snapshots":
                recorded = coverage["capture"]["coordinated"]["database_snapshots"][name]["oracle"]
                require(oracle["source_sha256"] == recorded["artifact_sha256"], "snapshot_source")
        return {**result, "capture_sha256": actual_capture,
                "source_oracle_projection_sha256": expected_projection_sha256,
                "database_oracle_count": len(source["databases"]),
                "component_artifact_count": len(coverage["components"]),
                "source_oracle_contract_validated": True, "capture_authenticity_verified": False,
                "resident_artifact_contents_verified": False}
    except StagingBindingError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise StagingBindingError("recovery_oracle_binding_unreadable") from exc
