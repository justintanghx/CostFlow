from __future__ import annotations

import json
from types import SimpleNamespace


class _Runtime:
    def __init__(self, snapshots=None):
        self.snapshots = dict(snapshots or {})
        self.mutations = []
        self.jobs = []
        self.observed = []

    def ensure_session_ready(self):
        return SimpleNamespace(active=True, user_id="acct", session_id="session")

    def load_authoritative_snapshot(self, scope):
        return self.snapshots[scope.view_key]

    def submit_mutation(self, command):
        self.mutations.append(command)
        return SimpleNamespace(revision=f"analysis-r{len(self.mutations)}")

    def start_job(self, command):
        self.jobs.append(command)
        return SimpleNamespace(job_id="job-1", status="running", progress=0.1)

    def observe_job(self, job_id):
        self.observed.append(job_id)
        return SimpleNamespace(
            job_id=job_id,
            status="succeeded",
            progress=1.0,
            output_revision="flow-r9",
        )


def _scope(view_key: str):
    return SimpleNamespace(
        account_id="acct",
        org_id="org",
        project_id="project",
        view_key=view_key,
    )


def _envelope(view_key: str, rows):
    scope = _scope(view_key)
    return SimpleNamespace(
        manifest=SimpleNamespace(scope=scope, revision="r1", content_hash="hash"),
        payload={
            "schema_version": "cloud_ui_snapshot.v1",
            "view_key": view_key,
            "complete": True,
            "projection_revision": "r1",
            "rows": list(rows),
        },
    )


def test_cloud_ai_apply_persists_result_then_runs_server_job_without_split_commands():
    from costflow.services.cloud_ai_result_authority import (
        CloudAIResultAuthority,
        build_ai_result_mutation,
    )

    runtime = _Runtime()
    authority = CloudAIResultAuthority(runtime, poll_interval_seconds=0)
    mutation = build_ai_result_mutation(
        SimpleNamespace,
        analysis_id="analysis-1",
        expected_revision="0",
        record_id=42,
        project_id="project",
        rows=[{"project": "P", "code": "03-30-0010", "amount": 100.0}],
        result={"total": 100.0, "advice": "ok", "warnings": {}},
        created_by="user-1",
    )

    outcome = authority.apply(
        mutation,
        scope=_scope("flow"),
        job_factory=SimpleNamespace,
    )

    assert [command.entity_type for command in runtime.mutations] == ["ai_cost_analysis"]
    assert runtime.mutations[0].payload["status"] == "pending"
    assert len(runtime.jobs) == 1
    job = runtime.jobs[0]
    assert job.job_type == "apply_ai_cost_analysis"
    assert job.payload == {
        "analysis_id": "analysis-1",
        "expected_analysis_revision": "analysis-r1",
    }
    assert runtime.observed == ["job-1"]
    assert outcome.output_revision == "flow-r9"
    assert all(command.entity_type != "split_row" for command in runtime.mutations)


def test_cloud_ai_pending_and_discard_are_typed_authoritative_mutations():
    from costflow.services.cloud_ai_result_authority import (
        CloudAIResultAuthority,
        build_ai_discard_mutation,
        build_ai_result_mutation,
    )

    runtime = _Runtime()
    authority = CloudAIResultAuthority(runtime, poll_interval_seconds=0)
    pending = build_ai_result_mutation(
        SimpleNamespace,
        analysis_id="analysis-2",
        expected_revision="0",
        record_id=77,
        project_id="project",
        rows=[],
        result={"total": 0, "warnings": {}},
        created_by="user-1",
    )
    discard = build_ai_discard_mutation(
        SimpleNamespace,
        analysis_id="analysis-2",
        expected_revision="analysis-r1",
    )

    authority.persist(pending)
    authority.persist(discard)

    assert [(item.operation, item.entity_type) for item in runtime.mutations] == [
        ("upsert", "ai_cost_analysis"),
        ("delete", "ai_cost_analysis"),
    ]
    assert runtime.mutations[1].expected_revision == "analysis-r1"


def test_cloud_ai_summary_and_cost_codes_parse_only_verified_snapshot_values():
    from costflow.services.cloud_ai_result_authority import (
        cost_code_index_from_snapshot,
        pending_entries_from_snapshot,
    )

    summary = _envelope(
        "ai_cost_analysis",
        [
            {
                "row_key": "analysis-1",
                "row_revision": 4,
                "values": {
                    "id": "analysis-1",
                    "record_id": 42,
                    "status": "pending",
                    "reported_total": 100,
                    "rows_json": json.dumps(
                        [{"project": "P", "code": "03-30-0010", "amount": 100}]
                    ),
                    "advice": "ok",
                    "warnings_json": json.dumps({"out_of_dict": 1}),
                },
            },
            {
                "row_key": "analysis-2",
                "row_revision": 2,
                "values": {"id": "analysis-2", "record_id": 43, "status": "applied"},
            },
        ],
    )
    cost_codes = _envelope(
        "cost_code_dict",
        [
            {
                "row_key": "03-30-0010",
                "values": {
                    "code": "03-30-0010",
                    "description": "Concrete",
                    "desc_zh": "混凝土",
                    "scope_en": "Concrete work",
                    "scope_zh": "混凝土工程",
                    "level": 3,
                    "sort_order": 9,
                },
            }
        ],
    )

    entries = pending_entries_from_snapshot(summary)
    assert len(entries) == 1
    assert entries[0]["id"] == "analysis-1"
    assert entries[0]["revision"] == "4"
    assert entries[0]["rows"][0]["code"] == "03-30-0010"
    assert "1" in entries[0]["warn_text"]
    index = cost_code_index_from_snapshot(cost_codes)
    assert index.get("03-30-0010").description == "Concrete"


def test_cloud_ai_record_lookup_never_reads_legacy_record_cache():
    from costflow.app.controllers.analysis import AnalysisMixin

    class _Poison:
        def __iter__(self):
            raise AssertionError("cloud AI read _costflow_records")

    class _Row:
        row_id = "split-42"
        record_id = 42
        level = 3
        raw_cells = {"amount": 125.0, "request_no": "REQ-42"}

    class _Model:
        def rows(self):
            return [_Row()]

    class _Grid:
        def grid_model(self):
            return _Model()

    class _Stub:
        _v2_dyn_grid = _Grid()
        _costflow_records = _Poison()

        def _v2_cloud_authority_active(self):
            return True

        def _record_by_id(self, _rid):
            raise AssertionError("cloud AI called _record_by_id")

        def _v2_ai_cost_reload_record_from_db(self, _rid):
            raise AssertionError("cloud AI used a local record reload")

    record = AnalysisMixin._v2_ai_cost_authoritative_record(_Stub(), 42)
    assert record.record_id == 42
    assert record.get("amount") == 125.0


def test_cloud_ai_cost_index_provider_never_loads_sqlite(monkeypatch):
    from costflow.app.controllers.analysis import AnalysisMixin

    envelope = _envelope(
        "cost_code_dict",
        [{"row_key": "03-30-0010", "values": {"code": "03-30-0010"}}],
    )
    runtime = _Runtime({"cost_code_dict": envelope})

    monkeypatch.setattr(
        "costflow.cost_code.load_cost_codes_from_db",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud AI loaded SQLite cost codes")
        ),
    )

    class _Stub:
        def _v2_cloud_authority_active(self):
            return True

        def _v2_cloud_runtime_instance(self):
            return runtime

        def _v2_cloud_scope_for_mode(self, mode):
            return _scope(str(mode))

    provider = AnalysisMixin._v2_ai_cost_cloud_index_provider(_Stub())
    assert provider().get("03-30-0010") is not None


def test_cloud_ai_apply_entry_never_touches_local_dao_or_split_engine(monkeypatch):
    from costflow.app.controllers.analysis import AnalysisMixin

    calls = []

    class _Stub:
        _costflow_db = object()
        _costflow_split_engine = property(
            lambda _self: (_ for _ in ()).throw(AssertionError("cloud AI touched SplitEngine"))
        )

        def _v2_cloud_authority_active(self):
            return True

        def _v2_ai_cost_submit_cloud_result(self, **kwargs):
            calls.append(kwargs)

        def _v2_replace_record_rows(self, *_args):
            raise AssertionError("cloud AI wrote local split rows")

    monkeypatch.setattr(
        "costflow.db.AICostAnalysisDAO",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud AI opened AICostAnalysisDAO")
        ),
    )
    record = SimpleNamespace(record_id=42, get=lambda key, default="": default)
    rows = [{"project": "P", "code": "03-30-0010", "amount": 100}]
    AnalysisMixin._v2_ai_cost_apply(
        _Stub(),
        42,
        record,
        100.0,
        rows,
        {"total": 100, "warnings": {}},
    )
    assert len(calls) == 1
    assert calls[0]["apply"] is True
    assert calls[0]["record_id"] == 42


def test_cloud_ai_batch_entry_queues_typed_pending_without_local_dao(monkeypatch):
    from costflow.app.controllers.analysis import AnalysisMixin

    monkeypatch.setattr("costflow.services.ai_cost_log.log_ai", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "costflow.db.AICostAnalysisDAO",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud batch opened AICostAnalysisDAO")
        ),
    )
    command = SimpleNamespace(entity_type="ai_cost_analysis")

    class _Stub:
        _v2_ai_cost_batch_stats = {"saved": 0, "empty": 0, "failures": []}
        _v2_ai_cost_batch_recs = {42: SimpleNamespace(record_id=42)}
        _v2_ai_cost_batch_cloud_commands = []
        _costflow_db = object()

        def _v2_cloud_authority_active(self):
            return True

        def _v2_ai_cost_build_cloud_result_command(self, **kwargs):
            assert kwargs["record_id"] == 42
            return command

    stub = _Stub()
    AnalysisMixin._v2_ai_cost_batch_on_one(
        stub,
        42,
        {
            "rows": [{"project": "P", "code": "03-30-0010", "amount": 100}],
            "total": 100,
            "warnings": {},
        },
    )

    assert stub._v2_ai_cost_batch_cloud_commands == [command]
    assert stub._v2_ai_cost_batch_stats["saved"] == 1


def test_cloud_ai_batch_completion_persists_before_opening_verified_summary(monkeypatch):
    from costflow.app.controllers.analysis import AnalysisMixin

    monkeypatch.setattr(
        "costflow.app.controllers.analysis.QMessageBox.information",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud batch claimed completion before persistence")
        ),
    )
    calls = []
    command = SimpleNamespace(entity_type="ai_cost_analysis")

    class _Stub:
        _v2_ai_cost_batch_stats = {"saved": 1, "empty": 0, "failures": []}
        _v2_ai_cost_batch_cloud_commands = [command]

        def _v2_cloud_authority_active(self):
            return True

        def _v2_cloud_runtime_instance(self):
            return "runtime"

        def _v2_cloud_scope_for_mode(self, mode):
            return f"scope:{mode}"

        def _v2_ai_cost_start_cloud_worker(self, **kwargs):
            calls.append(kwargs)

        def _v2_open_ai_cost_summary(self):
            raise AssertionError("summary opened before cloud batch persistence")

    stub = _Stub()
    AnalysisMixin._v2_ai_cost_batch_on_done(stub, 1, 1, False)

    assert calls == [
        {
            "action": "batch_pending",
            "runtime": "runtime",
            "command": (command,),
            "scope": "scope:ai_cost_analysis",
        }
    ]
    assert stub._v2_ai_cost_batch_completion_state == {
        "completed": 1,
        "total": 1,
        "saved": 1,
        "empty": 0,
        "failures": [],
        "quota_stopped": False,
    }


def test_cloud_ai_summary_entries_never_read_local_result_or_record_dao(monkeypatch):
    from costflow.app.controllers.analysis import AnalysisMixin

    monkeypatch.setattr(
        "costflow.db.AICostAnalysisDAO",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud summary opened AICostAnalysisDAO")
        ),
    )
    snapshot = _envelope(
        "ai_cost_analysis",
        [
            {
                "row_key": "analysis-1",
                "row_revision": "rev-4",
                "values": {
                    "id": "analysis-1",
                    "record_id": 42,
                    "status": "pending",
                    "reported_total": 125,
                    "rows_json": [],
                },
            }
        ],
    )
    record = SimpleNamespace(
        record_id=42,
        derived={},
        get=lambda key, default="": {
            "request_no": "REQ-42",
            "amount": 125,
            "payee": "Vendor",
        }.get(key, default),
    )

    class _Stub:
        _v2_ai_cost_summary_snapshot = snapshot
        _costflow_db = property(
            lambda _self: (_ for _ in ()).throw(
                AssertionError("cloud summary touched local database")
            )
        )

        def _v2_cloud_authority_active(self):
            return True

        def _v2_ai_cost_authoritative_record(self, rid):
            assert rid == 42
            return record

        def _v2_ai_cost_flow_info(self, rec, *, engine=None):
            assert engine is None
            return {"request_no": "REQ-42", "amount": 125, "payee": "Vendor"}

        def _v2_ai_cost_flow_label(self, rec):
            return "REQ-42 · Vendor"

        def _record_by_id(self, _rid):
            raise AssertionError("cloud summary read _record_by_id")

    entries = AnalysisMixin._v2_ai_cost_summary_entries(_Stub())
    assert entries[0]["revision"] == "rev-4"
    assert entries[0]["label"] == "REQ-42 · Vendor"
    assert entries[0]["flow_amount"] == 125


def test_cloud_ai_discard_entry_is_typed_and_never_opens_local_dao(monkeypatch):
    from costflow.app.controllers.analysis import AnalysisMixin

    monkeypatch.setattr(
        "costflow.db.AICostAnalysisDAO",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud discard opened AICostAnalysisDAO")
        ),
    )
    calls = []
    command = SimpleNamespace(operation="delete", entity_type="ai_cost_analysis")

    class _Stub:
        _costflow_db = object()

        def _v2_cloud_authority_active(self):
            return True

        def _v2_cloud_runtime_instance(self):
            return "runtime"

        def _v2_cloud_scope_for_mode(self, mode):
            return f"scope:{mode}"

        def _v2_ai_cost_build_cloud_discard_command(self, entry):
            assert entry == {"id": "analysis-1", "revision": "rev-4"}
            return command

        def _v2_ai_cost_start_cloud_worker(self, **kwargs):
            calls.append(kwargs)

    AnalysisMixin._v2_ai_cost_summary_discard(_Stub(), {"id": "analysis-1", "revision": "rev-4"})
    assert calls[0]["action"] == "discard"
    assert calls[0]["command"] is command


def test_cloud_ai_apply_completion_requests_authoritative_view_refresh(monkeypatch):
    from costflow.app.controllers.analysis import AnalysisMixin

    monkeypatch.setattr(
        "costflow.app.controllers.analysis.QMessageBox.information",
        lambda *_args, **_kwargs: None,
    )
    refreshes = []

    class _Stub:
        def _v2_request_authoritative_view(self):
            refreshes.append("refresh")

    AnalysisMixin._v2_ai_cost_on_cloud_result_completed(
        _Stub(), "apply", SimpleNamespace(output_revision="flow-r9")
    )
    assert refreshes == ["refresh"]


def test_cloud_ai_summary_open_uses_verified_record_and_analysis_revision(monkeypatch):
    from PyQt6.QtWidgets import QDialog

    from costflow.app.controllers.analysis import AnalysisMixin

    applied = []
    record = SimpleNamespace(
        record_id=42,
        derived={},
        get=lambda key, default="": {"amount": 125}.get(key, default),
    )

    class _Dialog:
        outcome = "apply"

        def __init__(self, *_args, project_picklist, cost_code_picklist, **_kwargs):
            assert project_picklist == ["Project A"]
            assert cost_code_picklist == ["03-30-0010"]

        def exec(self):
            return QDialog.DialogCode.Accepted

        def result_rows(self):
            return [{"project": "Project A", "code": "03-30-0010", "amount": 125}]

    monkeypatch.setattr("costflow.views.ai_cost_analysis_dialog.AICostAnalysisDialog", _Dialog)

    class _Stub:
        _v2_ai_cost_summary_index = SimpleNamespace(dropdown_options=lambda: ["03-30-0010"])
        _costflow_split_engine = property(
            lambda _self: (_ for _ in ()).throw(AssertionError("cloud summary touched SplitEngine"))
        )

        def _v2_cloud_authority_active(self):
            return True

        def _v2_ai_cost_authoritative_record(self, rid):
            assert rid == 42
            return record

        def _record_by_id(self, _rid):
            raise AssertionError("cloud summary read _record_by_id")

        def _v2_ai_cost_cloud_project_picklist(self):
            return ["Project A"]

        def _v2_project_picklist(self):
            raise AssertionError("cloud summary used local project picklist")

        def _v2_cost_code_picklist(self):
            raise AssertionError("cloud summary used local cost-code picklist")

        def _v2_ai_cost_flow_info(self, rec, *, engine=None):
            assert engine is None
            return {"amount": 125}

        def _v2_ai_cost_apply(self, *args, **kwargs):
            applied.append((args, kwargs))

    AnalysisMixin._v2_ai_cost_summary_open(
        _Stub(),
        {
            "id": "analysis-1",
            "revision": "rev-4",
            "record_id": 42,
            "rows": [{"project": "Project A", "code": "03-30-0010", "amount": 125}],
            "total": 125,
            "warnings": {},
        },
    )
    assert applied[0][1] == {"dao_id": "analysis-1", "dao_revision": "rev-4"}
