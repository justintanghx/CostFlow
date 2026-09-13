from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from business_api.job_control import checkpoint_job
from scripts import phase9_projection_performance_collect as mod


def test_main_persists_sanitized_failure_and_database_readback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "projection-secret-never-persist"
    output = tmp_path / "projection-red.json"
    args = argparse.Namespace(output=output, dsn_env="COSTFLOW_TEST_DSN")
    monkeypatch.setattr(
        mod,
        "_parser",
        lambda: type("Parser", (), {"parse_args": lambda self, _argv=None: args})(),
    )
    monkeypatch.setattr(
        mod,
        "_validate_binding",
        lambda _args: (_ for _ in ()).throw(RuntimeError(f"password={secret}")),
    )

    async def readback(_args):
        return {
            "available": True,
            "database_name": "costflow_perf",
            "server_version": "15.8",
            "active_source_rows": 30685,
        }

    monkeypatch.setattr(mod, "_failure_database_readback", readback)

    assert mod.main([]) == 2
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["execution_failure"]["stage"] == "input"
    assert payload["execution_failure"]["database_readback"]["available"] is True
    assert secret not in json.dumps(payload)


def _valid_machine_payload() -> tuple[dict[str, object], dict[str, str], dict[str, object]]:
    binding = {
        "release_version": mod.RELEASE_VERSION,
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": "C:/tmp/source.tar",
        "source_archive_sha256": "c" * 64,
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    business_evidence = {
        "scenario": {"path": "scenario.json", "bytes": 1, "sha256": "4" * 64},
        "gate": {"path": "gate.json", "bytes": 1, "sha256": "5" * 64},
        "producer_inputs": {},
    }

    def dataset(source_rows: int, projection_rows: int, digest: str) -> dict[str, object]:
        return {
            **asdict(
                mod.DatasetResult(
                    source_rows=source_rows,
                    projection_rows=projection_rows,
                    warmup_seconds=1.0,
                    measured_seconds=(10.0, 11.0, 12.0),
                    median_seconds=11.0,
                    measured_nanoseconds=(
                        10_000_000_000,
                        11_000_000_000,
                        12_000_000_000,
                    ),
                    median_nanoseconds=11_000_000_000,
                    projection_sha256=digest,
                    measured_projection_sha256=(digest, digest, digest),
                    measured_projection_rows=(
                        projection_rows,
                        projection_rows,
                        projection_rows,
                    ),
                    measured_run_observations=(
                        {"run": 1},
                        {"run": 2},
                        {"run": 3},
                    ),
                )
            )
        }

    payload = {
        "schema": mod.SCHEMA,
        "evidence_type": mod.EVIDENCE_TYPE,
        "release_version": mod.RELEASE_VERSION,
        "binding": binding,
        "business_evidence": business_evidence,
        "prepared_input_manifest": {
            "schema": mod.PREPARED_INPUT_SCHEMA,
            "bytes": 123,
            "sha256": "0" * 64,
        },
        "source_image": {
            "image_digest": "sha256:" + "d" * 64,
            "embedded_source": {
                "commit": binding["commit"],
                "tree": binding["tree"],
                "source_archive_sha256": binding["source_archive_sha256"],
            },
        },
        "terminal_status": "passed",
        "ready": True,
        "performance": {
            "passed": True,
            "environment": {
                "in_container": True,
                "effective_cpu_count": 4,
                "cpuset_cpu_count": 4,
                "visible_cpu_count": 4,
                "memory_limit_bytes": 4 * 1024**3,
                "source_bind_mount": False,
            },
            "database_connection": {"database": "costflow_staging"},
            "database_config": {"database_name": "costflow_staging"},
            "planner_statistics_refreshed": ["source_transactions"],
            "planner_statistics_refreshed_after_double": ["source_transactions"],
            "datasets": {
                "production": dataset(30_685, 45_678, "6" * 64),
                "synthetic_2x": dataset(61_370, 91_356, "7" * 64),
            },
            "source_distribution": {
                "production_source_rows": 30_685,
                "production_source_counts": {
                    "speed_lark": 24_295,
                    "payment_lark": 2_770,
                    "ramp": 3_620,
                },
                "expected_production_source_counts": {
                    "speed_lark": 24_295,
                    "payment_lark": 2_770,
                    "ramp": 3_620,
                },
                "synthetic_2x_source_rows": 61_370,
                "independent_primary_keys": True,
                "source_field_project_cost_code_distribution_preserved": True,
                "production_distribution_sha256": "8" * 64,
                "synthetic_2x_distribution_sha256": "9" * 64,
            },
            "parity": {
                "unoptimized_oracle_rows": 45_678,
                "unoptimized_oracle_sha256": "6" * 64,
                "production_full_field_oracle_hash_match": True,
                "synthetic_2x_normalized_double_oracle_hash_match": True,
                "production_measured_hashes_stable": True,
                "synthetic_2x_measured_hashes_stable": True,
                "existing_split_inventory": {
                    "total_rows_including_deleted": 45_000,
                    "active_rows": 44_000,
                    "active_sha256": "a" * 64,
                    "reconciliation_to_current_rule_oracle": {"matched": 44_000},
                },
            },
            "gates": {
                "status": "green",
                "ratio_status": "green",
                "passed": True,
                "release_allowed": True,
                "target_met": True,
                "production_median_nanoseconds": 11_000_000_000,
                "synthetic_2x_median_nanoseconds": 11_000_000_000,
                "warnings": [],
            },
        },
        "blocking_failures": [],
    }
    return json.loads(json.dumps(payload)), binding, business_evidence


def _result(seconds: tuple[float, float, float]) -> mod.DatasetResult:
    nanoseconds = tuple(round(value * 1_000_000_000) for value in seconds)
    return mod.DatasetResult(
        source_rows=30_685,
        projection_rows=45_678,
        warmup_seconds=1.0,
        measured_seconds=seconds,
        median_seconds=sorted(seconds)[1],
        measured_nanoseconds=nanoseconds,
        median_nanoseconds=sorted(nanoseconds)[1],
        projection_sha256="a" * 64,
        measured_projection_sha256=("a" * 64, "a" * 64, "a" * 64),
        measured_projection_rows=(45_678, 45_678, 45_678),
        measured_run_observations=(),
    )


def _result_with_median_nanoseconds(nanoseconds: int) -> mod.DatasetResult:
    seconds = nanoseconds / 1_000_000_000
    return mod.DatasetResult(
        source_rows=30_685,
        projection_rows=45_678,
        warmup_seconds=1.0,
        measured_seconds=(seconds, seconds, seconds),
        median_seconds=seconds,
        measured_nanoseconds=(nanoseconds, nanoseconds, nanoseconds),
        median_nanoseconds=nanoseconds,
        projection_sha256="a" * 64,
        measured_projection_sha256=("a" * 64, "a" * 64, "a" * 64),
        measured_projection_rows=(45_678, 45_678, 45_678),
        measured_run_observations=(),
    )


def test_ratio_gate_uses_unrounded_medians_and_preserves_amber_band() -> None:
    production = _result((9.9, 10.0, 10.1))
    doubled = _result((22.9, 23.0, 23.1))

    gates, failures = mod._gate_payload(production, doubled, parity=True)

    assert gates["median_ratio"] == 2.3
    assert gates["median_ratio_exact"] == "23000000000/10000000000"
    assert gates["ratio_status"] == "amber"
    assert gates["status"] == "amber"
    assert gates["passed"] is True
    assert gates["release_allowed"] is True
    assert gates["production_median_nanoseconds"] == 10_000_000_000
    assert gates["synthetic_2x_median_nanoseconds"] == 23_000_000_000
    assert gates["warnings"] == ["synthetic_2x/production median ratio is above 2.2 target"]
    assert failures == []


def test_target_missed_is_amber_even_when_ratio_status_stays_green() -> None:
    gates, failures = mod._gate_payload(
        _result((19.9, 20.0, 20.1)),
        _result((39.9, 40.0, 40.1)),
        parity=True,
    )

    assert gates["ratio_status"] == "green"
    assert gates["status"] == "amber"
    assert gates["passed"] is True
    assert gates["target_met"] is False
    assert gates["warnings"] == [
        "production median is above 15 second target",
        "synthetic_2x median is above 30 second target",
    ]


def test_any_measured_run_above_absolute_hard_limit_is_red() -> None:
    production = _result((21.709686021, 26.790523883, 24.347936536))
    doubled = _result((70.383238988, 52.274273996, 41.190219549))

    gates, failures = mod._gate_payload(production, doubled, parity=True)

    assert gates["ratio_status"] == "green"
    assert gates["median_ratio_exact"] == "52274273996/24347936536"
    assert gates["status"] == "red"
    assert gates["passed"] is False
    assert gates["release_allowed"] is False
    assert failures == ["synthetic_2x measured run 1 exceeds 60 second hard limit"]


@pytest.mark.parametrize(
    ("ratio", "status"),
    [(2.2, "green"), (2.200000001, "amber"), (2.5, "amber"), (2.500000001, "red")],
)
def test_exact_ratio_boundaries_use_unrounded_nanoseconds(
    ratio: float,
    status: str,
) -> None:
    production = _result((1.0, 1.0, 1.0))
    doubled = _result((ratio, ratio, ratio))

    gates, _failures = mod._gate_payload(production, doubled, parity=True)

    assert gates["ratio_status"] == status


@pytest.mark.parametrize(
    ("numerator", "expected_status"),
    [
        (2_200_000_000_000_000_000, "green"),
        (2_200_000_000_000_000_001, "amber"),
        (2_500_000_000_000_000_000, "amber"),
        (2_500_000_000_000_000_001, "red"),
    ],
)
def test_ratio_gate_does_not_let_float_rounding_cross_exact_boundaries(
    numerator: int,
    expected_status: str,
) -> None:
    denominator = 1_000_000_000_000_000_000

    gates, _failures = mod._gate_payload(
        _result_with_median_nanoseconds(denominator),
        _result_with_median_nanoseconds(numerator),
        parity=True,
    )

    assert gates["median_ratio"] == numerator / denominator
    assert gates["median_ratio_exact"] == f"{numerator}/{denominator}"
    assert gates["ratio_status"] == expected_status


@pytest.mark.parametrize(
    ("production_seconds", "doubled_seconds", "failure"),
    [
        (30.01, 40.0, "production measured run 1 exceeds"),
        (20.0, 60.01, "synthetic_2x measured run 1 exceeds"),
        (10.0, 25.01, "ratio exceeds 2.5"),
    ],
)
def test_absolute_or_ratio_hard_limit_is_red(
    production_seconds: float,
    doubled_seconds: float,
    failure: str,
) -> None:
    gates, failures = mod._gate_payload(
        _result((production_seconds,) * 3),
        _result((doubled_seconds,) * 3),
        parity=True,
    )

    assert gates["status"] == "red"
    assert gates["passed"] is False
    assert gates["release_allowed"] is False
    assert any(failure in item for item in failures)


def test_environment_must_prove_exact_four_cores_and_four_gib(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cpu = tmp_path / "cpu.max"
    memory = tmp_path / "memory.max"
    cpuset = tmp_path / "cpuset.cpus.effective"
    cpu.write_text("400000 100000\n", encoding="ascii")
    memory.write_text(f"{4 * 1024**3}\n", encoding="ascii")
    cpuset.write_text("0-3\n", encoding="ascii")
    container_marker = tmp_path / ".dockerenv"
    container_marker.touch()
    monkeypatch.setattr(mod.os, "cpu_count", lambda: 4)

    environment = mod._effective_environment(
        cpu,
        memory,
        cpuset_path=cpuset,
        container_marker=container_marker,
    )

    assert environment["effective_cpu_count"] == 4
    assert environment["memory_limit_bytes"] == 4 * 1024**3
    assert environment["cpuset_cpu_count"] == 4
    assert mod._environment_failures(environment) == []

    environment["memory_limit_bytes"] = 8 * 1024**3
    assert mod._environment_failures(environment) == ["memory limit is not exactly 4 GiB"]


def test_duplicate_projection_normalization_restores_original_identity() -> None:
    duplicate_key = "perf2x::speed::9"
    duplicate_id = mod.record_id_for_key(duplicate_key)
    original_id = mod.record_id_for_key("speed::9")
    row = {
        "record_key": duplicate_key,
        "record_id": duplicate_id,
        "row_id": f"{duplicate_id}-L1",
        "parent_row_id": "perf2x::manual-parent",
        "source_batch_id": "batch-1::perf2x",
    }

    normalized = mod._normalize_duplicate_projection(
        row,
        {duplicate_id: (original_id, "speed::9")},
    )

    assert normalized == {
        "record_key": "speed::9",
        "record_id": original_id,
        "row_id": f"{original_id}-L1",
        "parent_row_id": "manual-parent",
        "source_batch_id": "batch-1",
    }


def test_duplicate_projection_row_id_preserves_merge_compatible_identity() -> None:
    original_id = mod.record_id_for_key("speed::9")
    duplicate_id = mod.record_id_for_key("perf2x::speed::9")

    assert (
        mod._duplicate_projection_row_id(
            f"{original_id}-L3-2",
            original_record_id=original_id,
            duplicate_record_id=duplicate_id,
        )
        == f"{duplicate_id}-L3-2"
    )
    assert (
        mod._duplicate_projection_row_id(
            "legacy-parent",
            original_record_id=original_id,
            duplicate_record_id=duplicate_id,
        )
        == "perf2x::legacy-parent"
    )


def test_binding_and_disposable_database_acknowledgement_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = argparse.Namespace(
        image_digest="sha256:" + "f" * 64,
        i_understand_disposable_database=False,
    )

    with pytest.raises(ValueError, match="disposable"):
        mod._validate_binding(args)
    args.i_understand_disposable_database = True
    with pytest.raises(ValueError, match="prepared-input-manifest"):
        mod._validate_binding(args)

    producer_labels = {
        "canonical_raw",
        "source_archive",
        "canonical_snapshot",
        "migration_ledger",
        "fixture_manifest",
        "runtime_manifest",
        "legacy_oracle_db.database",
        "legacy_oracle_db.shm",
        "legacy_oracle_db.wal",
    }
    files = {}
    for label in {"business_scenario", "business_gate", *producer_labels}:
        path = tmp_path / f"{label.replace('.', '-')}.bin"
        path.write_bytes(label.encode())
        files[label] = {
            "path": str(path.resolve()),
            "bytes": path.stat().st_size,
            "sha256": mod.hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    binding = {
        "commit": "c" * 40,
        "tree": "d" * 40,
        "source_archive_path": files["source_archive"]["path"],
        "source_archive_sha256": files["source_archive"]["sha256"],
    }
    ordinary_labels = sorted(
        producer_labels
        - {
            "legacy_oracle_db.database",
            "legacy_oracle_db.shm",
            "legacy_oracle_db.wal",
        }
    )
    scenario_payload = {
        "release_identity": binding,
        "producer_inputs": {
            **{label: dict(files[label]) for label in ordinary_labels},
            "legacy_oracle_db": {
                "components": {
                    component: dict(files[f"legacy_oracle_db.{component}"])
                    for component in ("database", "shm", "wal")
                },
                "binding_sha256": "0" * 64,
            },
        },
    }
    Path(files["business_scenario"]["path"]).write_text(
        json.dumps(scenario_payload), encoding="utf-8"
    )
    Path(files["business_gate"]["path"]).write_text(
        json.dumps({"release_identity": binding}), encoding="utf-8"
    )
    for label in ("business_scenario", "business_gate"):
        path = Path(files[label]["path"])
        files[label] = {
            "path": str(path.resolve()),
            "bytes": path.stat().st_size,
            "sha256": mod.hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    canonical_business = {
        "binding": binding,
        "business_evidence": {
            "scenario": files["business_scenario"],
            "gate": files["business_gate"],
            "producer_inputs": {label: files[label] for label in sorted(producer_labels)},
        },
    }

    def load_binding(scenario_path: Path, _gate_path: Path):
        if scenario_path.resolve() == Path(files["business_scenario"]["path"]):
            return canonical_business
        rebound_scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
        rebound_inputs = rebound_scenario["producer_inputs"]
        legacy_components = rebound_inputs["legacy_oracle_db"]["components"]
        return {
            "binding": rebound_scenario["release_identity"],
            "business_evidence": {
                "producer_inputs": {
                    **{label: rebound_inputs[label] for label in ordinary_labels},
                    **{
                        f"legacy_oracle_db.{component}": legacy_components[component]
                        for component in ("database", "shm", "wal")
                    },
                }
            },
        }

    monkeypatch.setattr(mod, "load_business_performance_binding", load_binding)
    output_dir = tmp_path / "linux-inputs"
    prepare_argv = [
        "prepare-linux-inputs",
        "--business-scenario",
        files["business_scenario"]["path"],
        "--business-gate",
        files["business_gate"]["path"],
        "--output-dir",
        str(output_dir),
    ]
    assert mod.main(prepare_argv) == 0
    manifest = json.loads((output_dir / "input-manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == mod.PREPARED_INPUT_SCHEMA
    assert manifest["ready"] is True
    assert set(manifest["files"]) == {"business_scenario", "business_gate", *producer_labels}
    assert mod.main(prepare_argv) == 1
    forbidden_output = mod.ROOT / "projection-inputs-forbidden-test"
    assert not forbidden_output.exists()
    assert mod.main([*prepare_argv[:-1], str(forbidden_output)]) == 1
    assert not forbidden_output.exists()

    copied_scenario = output_dir / manifest["files"]["business_scenario"]["relative_path"]
    copied_gate = output_dir / manifest["files"]["business_gate"]["relative_path"]
    monkeypatch.delenv("COSTFLOW_INTENTIONALLY_MISSING_DSN", raising=False)
    collect_args = argparse.Namespace(
        prepared_input_manifest=output_dir / "input-manifest.json",
        business_scenario=copied_scenario,
        business_gate=copied_gate,
        dsn_env="COSTFLOW_INTENTIONALLY_MISSING_DSN",
    )
    with pytest.raises(RuntimeError, match="database DSN environment variable is missing"):
        asyncio.run(mod._collect(collect_args))


def test_image_source_binding_must_match_embedded_exact_h(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding = {
        "commit": "c" * 40,
        "tree": "d" * 40,
        "source_archive_sha256": "e" * 64,
    }
    monkeypatch.setenv("COSTFLOW_IMAGE_SOURCE_COMMIT", binding["commit"])
    monkeypatch.setenv("COSTFLOW_IMAGE_SOURCE_TREE", binding["tree"])
    monkeypatch.setenv("COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256", "0" * 64)

    embedded, failures = mod._image_source_binding(binding)

    assert embedded["commit"] == binding["commit"]
    assert failures == ["embedded image source_archive_sha256 does not match requested binding"]


def test_raw_projection_performance_validator_rechecks_fields_not_only_ready() -> None:
    payload, binding, business_evidence = _valid_machine_payload()

    assert (
        mod.validate_projection_performance_evidence(
            payload,
            expected_binding=binding,
            expected_business_evidence=business_evidence,
        )
        == []
    )

    payload["performance"]["gates"]["status"] = "amber"  # type: ignore[index]
    failures = mod.validate_projection_performance_evidence(
        payload,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "projection performance gates are not GREEN" in failures

    payload["performance"]["gates"]["status"] = "green"  # type: ignore[index]
    payload["performance"]["datasets"]["production"][  # type: ignore[index]
        "measured_projection_sha256"
    ][1] = "0" * 64
    failures = mod.validate_projection_performance_evidence(
        payload,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "projection production measured hashes or rows drifted" in failures

    payload, binding, business_evidence = _valid_machine_payload()
    payload["source_image"]["embedded_source"]["tree"] = "0" * 40  # type: ignore[index]
    failures = mod.validate_projection_performance_evidence(
        payload,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "projection source image binding is incomplete or drifted" in failures

    payload, binding, business_evidence = _valid_machine_payload()
    payload["prepared_input_manifest"]["sha256"] = "not-a-hash"  # type: ignore[index]
    failures = mod.validate_projection_performance_evidence(
        payload,
        expected_binding=binding,
        expected_business_evidence=business_evidence,
    )
    assert "prepared projection input manifest binding is incomplete" in failures


def test_source_mount_evidence_rejects_mount_over_image_source(tmp_path: Path) -> None:
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        "1 0 0:1 / / rw - overlay overlay rw\n"
        "2 1 0:2 /host /app rw - 9p host rw\n"
        "3 1 0:3 /host/evidence /evidence rw - 9p host rw\n",
        encoding="utf-8",
    )

    evidence = mod._source_mount_evidence(mountinfo, Path("/app"))

    assert evidence == {
        "source_root": "/app",
        "source_root_mount_points": ["/app"],
        "source_bind_mount": True,
    }
    environment = {
        "in_container": True,
        "effective_cpu_count": 4,
        "cpuset_cpu_count": 4,
        "visible_cpu_count": 4,
        "memory_limit_bytes": 4 * 1024**3,
        **evidence,
    }
    assert mod._environment_failures(environment) == [
        "Business API source root is covered by a runtime mount"
    ]


def test_doubled_distribution_requires_exact_group_count_doubling() -> None:
    production = [
        mod._canonical_line(
            {
                "source_key": "speed_lark",
                "desc_project": "P1",
                "sw_project_addr": "P1",
                "desc_cost_code": "C1",
                "sw_cost_code": "C1",
                "row_count": 7,
            }
        )
    ]
    doubled = [
        mod._canonical_line(
            {
                "source_key": "speed_lark",
                "desc_project": "P1",
                "sw_project_addr": "P1",
                "desc_cost_code": "C1",
                "sw_cost_code": "C1",
                "row_count": 14,
            }
        )
    ]

    assert mod._doubled_distribution_matches(production, doubled) is True
    changed = [doubled[0].replace('"row_count":14', '"row_count":13')]
    assert mod._doubled_distribution_matches(production, changed) is False


def test_duplicate_distribution_copies_every_tree_reused_by_production() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.statements: list[tuple[str, object]] = []
            self.results = iter(
                (
                    [{"source_key": "speed_lark", "record_key": "speed::1"}],
                    [],
                )
            )

        async def execute(self, statement: str, params: object = None) -> None:
            self.statements.append((statement, params))

        async def fetchall(self) -> list[dict[str, object]]:
            return next(self.results)

    cursor = Cursor()

    duplicate_record_ids = asyncio.run(mod._duplicate_distribution(cursor))

    persisted_tree_sql, persisted_tree_params = cursor.statements[2]
    assert "source.source_key=any(%s)" in persisted_tree_sql
    assert "coalesce(changed.is_user_modified,0)=1" in persisted_tree_sql
    assert persisted_tree_params == (list(mod.FLOW_PROJECTION_REUSED_SOURCE_KEYS),)
    assert len(duplicate_record_ids) == 1


def test_database_connection_evidence_hashes_but_never_emits_dsn() -> None:
    dsn = "postgresql://measurement-user:ephemeral-value@db:5432/staging"

    identity = mod._database_connection_identity("PHASE9_STAGING_DATABASE_URL", dsn)

    assert identity["dsn_env"] == "PHASE9_STAGING_DATABASE_URL"
    assert len(identity["dsn_sha256"]) == 64
    assert dsn not in str(identity)
    assert "ephemeral-value" not in str(identity)


def test_planner_statistics_refresh_uses_only_fixed_projection_tables() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.statements: list[str] = []

        async def execute(self, statement: str) -> None:
            self.statements.append(statement)

    cursor = Cursor()

    refreshed = asyncio.run(mod._refresh_planner_statistics(cursor))

    assert refreshed == mod._PLANNER_STATISTICS_TABLES
    assert cursor.statements == [f"analyze {table}" for table in mod._PLANNER_STATISTICS_TABLES]


def test_existing_split_inventory_is_reconciled_but_not_used_as_oracle() -> None:
    existing = [
        mod._canonical_line(
            {"source_key": "speed_lark", "record_key": "r1", "row_id": "l1", "code": "old"}
        )
    ]
    oracle = [
        mod._canonical_line(
            {"source_key": "speed_lark", "record_key": "r1", "row_id": "l1", "code": "new"}
        )
    ]

    reconciliation = mod._reconcile_lines(existing, oracle)

    assert reconciliation == {
        "existing_only_rows": 0,
        "oracle_only_rows": 0,
        "field_mismatch_counts": {"code": 1},
        "same_current_rule_semantics": False,
    }


def test_release_scale_fixes_source_partitions_but_derives_split_inventory() -> None:
    assert mod.EXPECTED_PRODUCTION_SOURCE_COUNTS == {
        "speed_lark": 24_295,
        "payment_lark": 2_770,
        "ramp": 3_620,
    }
    assert mod.EXPECTED_PRODUCTION_SOURCES == 30_685
    assert not hasattr(mod, "EXPECTED_SPLIT_REFERENCE_ROWS")


def test_active_source_counts_are_read_from_the_runtime_snapshot() -> None:
    class Cursor:
        async def execute(self, statement: str) -> None:
            assert "group by source_key" in statement

        async def fetchall(self) -> list[dict[str, object]]:
            return [
                {"source_key": "payment_lark", "row_count": 2_770},
                {"source_key": "ramp", "row_count": 3_620},
                {"source_key": "speed_lark", "row_count": 24_295},
            ]

    assert asyncio.run(mod._active_source_counts(Cursor())) == {
        "payment_lark": 2_770,
        "ramp": 3_620,
        "speed_lark": 24_295,
    }


def test_unoptimized_oracle_disables_prefilter_and_parallel_workers_temporarily(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, object] = {}

    async def fake_run_once(
        *_args: object, **_kwargs: object
    ) -> tuple[float, int, list[str], dict[str, object]]:
        observed["workers"] = mod.os.environ.get("COSTFLOW_PROJECTION_WORKERS")
        observed["process"] = mod.budget_recognition._rf_process
        observed["fuzz"] = mod.budget_recognition._rf_fuzz
        return 1.0, 2, ["oracle"], {}

    process = object()
    fuzz = object()
    monkeypatch.setenv("COSTFLOW_PROJECTION_WORKERS", "4")
    monkeypatch.setattr(mod.budget_recognition, "_rf_process", process)
    monkeypatch.setattr(mod.budget_recognition, "_rf_fuzz", fuzz)
    monkeypatch.setattr(mod, "_run_once", fake_run_once)

    result = asyncio.run(mod._oracle_projection(object()))

    assert result == (1.0, 2, ["oracle"])
    assert observed == {"workers": "1", "process": None, "fuzz": None}
    assert mod.os.environ["COSTFLOW_PROJECTION_WORKERS"] == "4"
    assert mod.budget_recognition._rf_process is process
    assert mod.budget_recognition._rf_fuzz is fuzz


def test_run_observation_records_checkpoint_offsets_and_process_cpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wall = iter((100, 200, 300, 400))
    cpu = iter((10, 20))

    class Cursor:
        reads = 0

        async def execute(self, *_args: object, **_kwargs: object) -> None:
            return None

        async def fetchone(self):
            self.reads += 1
            return {"rows_read": self.reads * 11, "rows_written": self.reads * 2}

    class Result:
        output_revision = 1
        leaf_rows = 2

    async def fake_rebuild(_cur: object, job: dict[str, object]) -> Result:
        await checkpoint_job(job, stage="flow_projection_prepare", current=0, total=3)
        await checkpoint_job(job, stage="flow_leaf_projection", current=2, total=3)
        return Result()

    async def fake_roundtrip(_cur):
        return {"outside_business_timer": True}

    monkeypatch.setattr(mod, "measure_database_roundtrip", fake_roundtrip)
    monkeypatch.setattr(mod.time, "perf_counter_ns", lambda: next(wall))
    monkeypatch.setattr(mod.time, "process_time_ns", lambda: next(cpu))
    monkeypatch.setattr(mod, "rebuild_flow_projection", fake_rebuild)

    elapsed, rows, lines, observation = asyncio.run(
        mod._run_once(
            Cursor(),
            savepoint="observed",
            duplicate_record_ids={},
            collect_hash=False,
        )
    )

    assert (elapsed, rows, lines) == (300, 2, [])
    assert observation == {
        "operation_id": "performance-observed",
        "sql_statement_count": 0,
        "sql_statement_ms": 0.0,
        "database_roundtrip_probe": {"outside_business_timer": True},
        "rows_read": 11,
        "rows_written": 2,
        "rows_read_semantics": "postgres_transaction_table_tuple_visits",
        "wall_nanoseconds": 300,
        "process_cpu_nanoseconds": 10,
        "checkpoints": [
            {
                "stage": "flow_projection_prepare",
                "current": 0,
                "total": 3,
                "offset_nanoseconds": 100,
            },
            {
                "stage": "flow_leaf_projection",
                "current": 2,
                "total": 3,
                "offset_nanoseconds": 200,
            },
        ],
    }


def test_sql_observer_counts_batches_without_retaining_query_or_parameters():
    from contextlib import asynccontextmanager

    class Cursor:
        connection = object()

        async def execute(self, *args, **kwargs):
            pass

        async def executemany(self, query, values):
            for _ in values:
                pass

        @asynccontextmanager
        async def copy(self, query):
            yield object()

    async def scenario():
        raw = Cursor()
        observed = mod._RunSqlObserver(raw)
        assert await observed.execute("select %s", ("private",)) is observed
        await observed.executemany("insert", ((value,) for value in range(3)))
        async with observed.copy("copy"):
            pass
        assert observed.connection is raw.connection
        assert observed.statement_count == 5
        assert observed.statement_ms >= 0
        assert "private" not in repr(vars(observed))
    asyncio.run(scenario())


def test_database_roundtrip_probe_excludes_warmup_and_preserves_latency_semantics(monkeypatch):
    ticks = iter(value for index, duration in enumerate((100, 1, 2, 3, 4))
                 for value in (index * 200_000_000, index * 200_000_000 + duration * 1_000_000))
    monkeypatch.setattr(mod.time, "perf_counter_ns", lambda: next(ticks))

    class Cursor:
        calls = 0
        async def execute(self, sql):
            assert sql == "select 1 as probe_value"
            self.calls += 1
        async def fetchone(self):
            return {"probe_value": 1}

    cursor = Cursor()
    result = asyncio.run(mod.measure_database_roundtrip(cursor, sample_count=4))
    assert cursor.calls == 5
    assert result == {
        "method": "serial_select_one_with_fetch", "sample_count": 4,
        "warmup_statement_count": 1, "p50_ms": 2.5, "p95_ms": 4,
        "min_ms": 1, "max_ms": 4, "total_sample_ms": 10,
        "excluded_from_business_timer": True, "subtracted_from_business_latency": False,
    }
    for count in (True, 0, 1, 101):
        with pytest.raises(ValueError, match="samples"):
            asyncio.run(mod.measure_database_roundtrip(cursor, sample_count=count))
    assert cursor.calls == 5
