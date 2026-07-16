from __future__ import annotations

import importlib.util
import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from business_api.semantic_parity import (
    LEAF_COMPARISON_FIELDS,
    REQUIRED_OPERATION_SEQUENCE,
    REQUIRED_RULE_IDS,
    REQUIRED_VIEW_KEYS,
    SEMANTIC_COMPARISON_FIELDS,
)
from business_api.semantic_parity_producers import CLOUD_FIXTURE_EVIDENCE

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "phase9_semantic_parity_evidence",
    ROOT / "scripts" / "phase9_semantic_parity_evidence.py",
)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def test_evidence_writer_streams_canonical_json_without_whole_payload_buffer(
    tmp_path, monkeypatch
) -> None:
    output = tmp_path / "evidence.json"
    monkeypatch.setattr(
        mod,
        "_canonical_bytes",
        lambda _payload: (_ for _ in ()).throw(AssertionError("whole payload buffered")),
    )

    receipt = mod._write_new(output, {"z": [1, 2], "a": "值"})

    raw = output.read_bytes()
    assert raw == '{"a":"值","z":[1,2]}\n'.encode()
    assert receipt == {
        "path": str(output),
        "bytes": len(raw),
        "sha256": mod._sha256_file(output),
    }


def test_full_active_source_contract_binds_30141_three_sources_and_revisions(tmp_path) -> None:
    source = tmp_path / "active.json"
    records = _active_records()
    source.write_text(json.dumps({"records": records}), encoding="utf-8")

    loaded = mod.load_active_source_manifest(source)
    scenario = mod.build_scenario(
        loaded,
        release_identity={
            "commit": "a" * 40,
            "tree": "b" * 40,
            "source_archive_sha256": "c" * 64,
        },
        project_master_revision=7,
        cost_code_dict_revision=11,
        parent_amounts={"flow-a": "100.00"},
    )

    assert len(loaded) == 30_141
    assert scenario["active_source_manifest"]["source_counts"] == {
        "payment_lark": 2_770,
        "ramp": 3_076,
        "speed_lark": 24_295,
    }
    assert scenario["project_master_revision"] == 7
    assert scenario["project_master_manifest"] == {
        "active_record_count": 438,
        "max_revision": 7,
    }
    assert scenario["cost_code_dict_revision"] == 11
    assert set(scenario["operation_sequence"]) == set(REQUIRED_OPERATION_SEQUENCE)


def test_release_repository_must_be_clean_exact_commit_and_tree(monkeypatch) -> None:
    identity = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }

    def clean_run(args, **_kwargs):
        value = identity["commit"] if args[-1] == "HEAD" else identity["tree"]
        if args[1] == "status":
            value = ""
        return type("Completed", (), {"stdout": value})()

    monkeypatch.setattr(mod.subprocess, "run", clean_run)
    mod._verify_repo_identity(identity)

    def dirty_run(args, **_kwargs):
        value = identity["commit"] if args[-1] == "HEAD" else identity["tree"]
        if args[1] == "status":
            value = "?? forged.py"
        return type("Completed", (), {"stdout": value})()

    monkeypatch.setattr(mod.subprocess, "run", dirty_run)
    with pytest.raises(mod.EvidenceInputError, match="release_repository_identity_mismatch"):
        mod._verify_repo_identity(identity)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda rows: rows.pop(), "record_count"),
        (lambda rows: rows[0].update(is_deleted=True), "contains_deleted"),
        (lambda rows: rows[1].update(rows[0]), "identity_duplicate"),
        (lambda rows: rows[0].update(source_key="unknown"), "identity_invalid"),
    ],
)
def test_active_source_contract_fails_closed(tmp_path, mutation, message) -> None:
    rows = _active_records()
    mutation(rows)
    source = tmp_path / "active.json"
    source.write_text(json.dumps({"records": rows}), encoding="utf-8")

    with pytest.raises(mod.EvidenceInputError, match=message):
        mod.load_active_source_manifest(source)


def test_parent_amounts_use_canonical_source_amount_not_split_detail_total(tmp_path) -> None:
    canonical = tmp_path / "canonical.json"
    canonical.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "source_key": "payment_lark",
                        "record_key": "payment-1",
                        "canonical_fields": {
                            "amount": "956.48",
                            "flow_split_amount": "500.00|500.00",
                        },
                    },
                    {
                        "source_key": "speed_lark",
                        "record_key": "speed-1",
                        "canonical_fields": {"amount": "100", "flow_split_amount": ""},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    bound = mod.bind_parent_amounts_to_canonical_source(
        canonical,
        {
            "payment_lark:payment-1": "999.00",
            "speed_lark:speed-1": "100.00",
        },
    )

    assert bound == {
        "payment_lark:payment-1": "956.48",
        "speed_lark:speed-1": "100",
    }


def test_parent_amount_binding_fails_closed_on_identity_drift(tmp_path) -> None:
    canonical = tmp_path / "canonical.json"
    canonical.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "source_key": "ramp",
                        "record_key": "ramp-1",
                        "canonical_fields": {"amount": "10", "flow_split_amount": ""},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(mod.EvidenceInputError, match="identity_mismatch"):
        mod.bind_parent_amounts_to_canonical_source(canonical, {"ramp:other": "10"})


def test_adapter_execution_is_real_and_rejects_static_or_sensitive_output(tmp_path) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")
    output = tmp_path / "legacy.json"
    spec = {
        "argv": ["{python}", "{adapter}", "--scenario", "{scenario}", "--output", "{output}"],
        "timeout_seconds": 10,
        "tracked_script": str(ROOT / "scripts" / "phase9_semantic_parity.py"),
        "tracked_repo_path": "scripts/phase9_semantic_parity.py",
        "tracked_git_blob": "a" * 40,
        "tracked_sha256": "b" * 64,
    }
    payload = {"execution_path": "legacy_canonical_pure"}

    def runner(argv, **kwargs):
        assert kwargs["shell"] is False
        assert str(scenario) in argv
        Path(argv[-1]).write_text(json.dumps(payload), encoding="utf-8")
        return _Completed(0)

    actual = mod.run_adapter(
        spec,
        scenario_path=scenario,
        output_path=output,
        side="legacy",
        runner=runner,
    )
    assert {key: actual[key] for key in payload} == payload
    assert actual["producer_binding"]["returncode"] == 0
    assert len(actual["producer_binding"]["scenario_sha256"]) == 64

    output.unlink()
    payload["database_dsn"] = "postgresql://user:private@localhost/db"
    with pytest.raises(mod.EvidenceRuntimeError, match="sensitive_evidence"):
        mod.run_adapter(
            spec,
            scenario_path=scenario,
            output_path=output,
            side="legacy",
            runner=runner,
        )


def test_adapters_are_fixed_tracked_paths_not_caller_specs(monkeypatch) -> None:
    repo_path = mod.LEGACY_ADAPTER_PATH
    script_bytes = (mod.ROOT / repo_path).read_bytes()
    monkeypatch.setattr(
        mod,
        "_git_blob_bytes",
        lambda **_kwargs: ("a" * 40, script_bytes),
    )
    monkeypatch.setattr(mod, "_git_worktree_blob_id", lambda **_kwargs: "a" * 40)

    loaded = mod._tracked_adapter_spec(repo_path, expected_commit="b" * 40)

    assert loaded["tracked_repo_path"] == repo_path
    assert loaded["tracked_git_blob"] == "a" * 40
    assert loaded["argv"][1] == "{adapter}"
    assert not hasattr(mod.main, "legacy_adapter")


def test_adapter_binding_accepts_crlf_checkout_and_rejects_real_mutation(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "costflow-test@example.invalid"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "CostFlow Test"],
        cwd=repo,
        check=True,
    )
    (repo / ".gitattributes").write_text("*.py text\n", encoding="utf-8")
    script = repo / "adapter.py"
    script.write_bytes(b"value = 1\nprint(value)\n")
    subprocess.run(["git", "add", ".gitattributes", "adapter.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", "fixture"], cwd=repo, check=True)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    script.write_bytes(b"value = 1\r\nprint(value)\r\n")
    spec = mod._tracked_adapter_spec(
        "adapter.py",
        expected_commit=commit,
        root=repo,
    )
    assert spec["tracked_git_blob"] == subprocess.run(
        ["git", "rev-parse", f"{commit}:adapter.py"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    script.write_bytes(b"value = 2\r\nprint(value)\r\n")
    with pytest.raises(mod.EvidenceInputError, match="adapter_exact_h_binding_mismatch"):
        mod._tracked_adapter_spec(
            "adapter.py",
            expected_commit=commit,
            root=repo,
        )


def test_evidence_requires_every_rule_operation_view_and_real_cloud_trace() -> None:
    scenario = _scenario()
    legacy = _evidence(scenario, side="legacy")
    cloud = _evidence(scenario, side="cloud")

    mod.validate_adapter_evidence(legacy, side="legacy", scenario=scenario)
    mod.validate_adapter_evidence(cloud, side="cloud", scenario=scenario)

    for key, value in (
        ("rule_invocations", legacy["rule_invocations"][:-1]),
        ("operations", {"create": legacy["operations"]["create"]}),
        ("views", {"flow": legacy["views"]["flow"]}),
    ):
        changed = deepcopy(legacy)
        changed[key] = value
        with pytest.raises(mod.EvidenceRuntimeError):
            mod.validate_adapter_evidence(changed, side="legacy", scenario=scenario)

    changed_cloud = deepcopy(cloud)
    changed_cloud["execution_trace"]["jobs"][0]["status"] = "running"
    with pytest.raises(mod.EvidenceRuntimeError, match="job_trace"):
        mod.validate_adapter_evidence(changed_cloud, side="cloud", scenario=scenario)


def test_cloud_postgres_readback_binds_source_revisions_api_and_jobs() -> None:
    scenario = _scenario()
    cloud = _evidence(scenario, side="cloud")
    connection = _Connection(scenario)

    binding = mod.inspect_cloud_postgres(
        "postgresql://runner@127.0.0.1:55432/costflow_semantic_exact_h",
        scenario=scenario,
        cloud_evidence=cloud,
        connect=lambda _dsn: connection,
    )

    assert binding["engine"] == "postgresql"
    assert binding["mode"] == "shadow"
    assert binding["source_record_count"] == len(scenario["normalized_source_records"])
    assert binding["api_operation_count"] == 1
    assert binding["succeeded_job_count"] == 1
    assert len(binding["database_fingerprint"]) == 64

    with pytest.raises(mod.EvidenceInputError, match="not_disposable_loopback"):
        mod.inspect_cloud_postgres(
            "postgresql://runner@production.example:5432/postgres",
            scenario=scenario,
            cloud_evidence=cloud,
            connect=lambda _dsn: connection,
        )


def test_cloud_postgres_readback_rejects_source_or_job_drift() -> None:
    scenario = _scenario()
    cloud = _evidence(scenario, side="cloud")
    source_drift = _Connection(scenario)
    source_drift.records[0]["revision"] += 1
    with pytest.raises(mod.EvidenceRuntimeError, match="source_manifest_mismatch"):
        mod.inspect_cloud_postgres(
            "postgresql://runner@localhost:55432/costflow_semantic_exact_h",
            scenario=scenario,
            cloud_evidence=cloud,
            connect=lambda _dsn: source_drift,
        )

    job_drift = _Connection(scenario)
    job_drift.job_status = "running"
    with pytest.raises(mod.EvidenceRuntimeError, match="job_readback_mismatch"):
        mod.inspect_cloud_postgres(
            "postgresql://runner@localhost:55432/costflow_semantic_exact_h",
            scenario=scenario,
            cloud_evidence=cloud,
            connect=lambda _dsn: job_drift,
        )


class _Completed:
    def __init__(self, returncode: int) -> None:
        self.returncode = returncode
        self.stdout = ""
        self.stderr = ""


class _Cursor:
    def __init__(self, connection) -> None:
        self.connection = connection
        self.sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params=()):
        self.sql = " ".join(str(sql).lower().split())
        self.params = params

    def fetchone(self):
        if "current_database" in self.sql:
            return {
                "database": "costflow_semantic_exact_h",
                "server_version": "PostgreSQL disposable",
            }
        if "cloud_project_master" in self.sql:
            return dict(self.connection.scenario["project_master_manifest"])
        if "cloud_cost_code_dict" in self.sql:
            return {"revision": self.connection.scenario["cost_code_dict_revision"]}
        return None

    def fetchall(self):
        if "from source_transactions" in self.sql:
            return deepcopy(self.connection.records)
        if "from business_mutations" in self.sql:
            return [{"operation_id": "operation-1"}]
        if "from business_compute_jobs" in self.sql:
            return [
                {
                    "job_id": "job-1",
                    "status": self.connection.job_status,
                    "output_revision": 9,
                }
            ]
        return []


class _Connection:
    def __init__(self, scenario) -> None:
        self.scenario = scenario
        self.records = deepcopy(scenario["normalized_source_records"])
        self.job_status = "succeeded"

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return _Cursor(self)


def _active_records() -> list[dict[str, object]]:
    rows = []
    for source, count in mod.PRODUCTION_SOURCE_COUNTS.items():
        rows.extend(
            {
                "source_key": source,
                "record_key": f"{source}:{index:05d}",
                "revision": index % 17,
                "is_deleted": False,
            }
            for index in range(count)
        )
    return rows


def _scenario() -> dict[str, object]:
    records = [
        {"source_key": "payment_lark", "record_key": "p-1", "revision": 1},
        {"source_key": "ramp", "record_key": "r-1", "revision": 2},
        {"source_key": "speed_lark", "record_key": "s-1", "revision": 3},
    ]
    return mod.build_scenario(
        records,
        release_identity={
            "commit": "a" * 40,
            "tree": "b" * 40,
            "source_archive_sha256": "c" * 64,
        },
        project_master_revision=7,
        cost_code_dict_revision=11,
        parent_amounts={"flow-a": "100.00"},
    )


def _record(identity: str) -> dict[str, object]:
    return {
        field: (
            identity
            if field == "record_identity"
            else False
            if field == "deleted"
            else 1
            if field == "revision"
            else "0"
        )
        for field in SEMANTIC_COMPARISON_FIELDS
    }


def _evidence(scenario: dict[str, object], *, side: str) -> dict[str, object]:
    record = _record("record-1")
    binding = {
        "source_content_hash": scenario["active_source_manifest"]["content_hash"],
        "project_master_revision": scenario["project_master_revision"],
        "project_master_manifest": scenario["project_master_manifest"],
        "cost_code_dict_revision": scenario["cost_code_dict_revision"],
        **scenario["release_identity"],
    }
    view = {
        "details": [deepcopy(record)],
        "summary": {"dynamic_cost": "0"},
        "revision": "revision-1",
        "content_hash": "hash-1",
    }
    payload = {
        "execution_path": (
            "legacy_canonical_pure" if side == "legacy" else "cloud_api_job_postgres"
        ),
        "input_binding": binding,
        "rule_invocations": [
            {
                "rule_id": rule_id,
                "status": "passed",
                "result_hash": "d" * 64,
                **(
                    {"oracle_source": "ORACLE_2_1_27"}
                    if side == "legacy"
                    else {"producer": "postgresql:tracked_readback"}
                ),
            }
            for rule_id in sorted(REQUIRED_RULE_IDS)
        ],
        "differential_fixtures": {
            fixture_id: [deepcopy(record)] for fixture_id in CLOUD_FIXTURE_EVIDENCE
        },
        "leaf_rows": [
            {
                field: (
                    True
                    if field in {"effective", "is_leaf"}
                    else False
                    if field == "deleted"
                    else 0
                    if field == "occurrence"
                    else {}
                    if field
                    in {
                        "recognition_rule",
                        "manual_override_state",
                        "vendor_attribution",
                        "other_attribution",
                    }
                    else []
                    if field == "contract_attribution"
                    else "leaf-1"
                )
                for field in LEAF_COMPARISON_FIELDS
            }
        ],
        "operations": {operation: [deepcopy(record)] for operation in REQUIRED_OPERATION_SEQUENCE},
        "views": {view_key: deepcopy(view) for view_key in REQUIRED_VIEW_KEYS},
    }
    if side == "legacy":
        payload["operation_oracle_sources"] = {
            operation: "INDEPENDENT_USER_APPROVED" for operation in REQUIRED_OPERATION_SEQUENCE
        }
        payload["view_oracle_sources"] = {
            view_key: "ORACLE_2_1_27" for view_key in REQUIRED_VIEW_KEYS
        }
        payload["fixture_oracle_sources"] = {
            fixture_id: "ORACLE_2_1_27" for fixture_id in CLOUD_FIXTURE_EVIDENCE
        }
    if side == "cloud":
        payload["clients"] = {
            "account_a": {"views": deepcopy(payload["views"])},
            "account_b": {"views": deepcopy(payload["views"])},
        }
        payload["execution_trace"] = {
            "api_requests": [
                {
                    "method": "POST",
                    "path": "/jobs",
                    "status_code": 200,
                    "operation_id": "operation-1",
                }
            ],
            "jobs": [
                {
                    "job_id": "job-1",
                    "job_type": "rebuild_split_rows",
                    "status": "succeeded",
                    "output_revision": 9,
                }
            ],
        }
    return payload
