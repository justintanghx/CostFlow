"""Inert native budget regression: actual clock helpers and entrypoint AST only."""

import ast
import datetime as dates
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

PROJECT = next(p for p in Path(__file__).parents if (p / "scripts/cloud_qa_verification_trust.py").is_file())


class Rejected(RuntimeError):
    pass


def helper_definitions():
    tree = ast.parse((PROJECT / "scripts/cloud_qa_verification_trust.py").read_text())
    names = {"native_budget_started", "native_started", "scoped_utc"}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    def require(condition, code):
        if not condition:
            raise Rejected(code)
    import re
    namespace = {"require": require, "re": re, "Path": Path, "SCOPE_LIMITS": {"work_seconds": 1170},
                 "time": SimpleNamespace(monotonic=lambda: 1000.0), "os": SimpleNamespace(environ={})}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "<actual-native-clock-helpers>", "exec"), namespace)
    return namespace


def records(lag=60, expiry=3600):
    start = dates.datetime(2026, 10, 12, tzinfo=dates.UTC)
    stamp = lambda seconds: (start + dates.timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")
    return start, {"expires_utc": stamp(expiry)}, {"qa_job_started_utc": stamp(0), "batch_started_utc": stamp(lag)}, {"batch_started_utc": stamp(lag)}


def test_sixty_second_local_lag_cannot_extend_work_process_or_trust_cleanup():
    ns = helper_definitions()
    start, grant, receipt, admission = records()
    now = start + dates.timedelta(seconds=600)
    origin = ns["native_budget_started"](grant, receipt, admission, now, 1000.0)
    assert origin == 400.0
    # Actual existing offsets remain unchanged and all are inside official1200.
    assert {seconds: origin + seconds for seconds in (1170, 1190, 1195, 1200)} == {
        1170: 1570.0, 1190: 1590.0, 1195: 1595.0, 1200: 1600.0}
    old_local_origin = 1000.0 - 540.0
    assert old_local_origin + 1170 == 1630.0 > origin + 1200


def test_scope_expiry_clamps_every_offset_including_cleanup():
    ns = helper_definitions()
    start, grant, receipt, admission = records(expiry=1000)
    origin = ns["native_budget_started"](grant, receipt, admission, start + dates.timedelta(seconds=600), 1000.0)
    assert origin == 200.0
    assert origin + 1200 == 1400.0
    assert origin + 1195 < 1400.0 and origin + 1190 < 1400.0 and origin + 1170 < 1400.0


@pytest.mark.parametrize("case", ["work_expired", "scope_expired", "local_drift", "future_local", "nonfinite_clock"])
def test_expired_or_changed_origin_cannot_start_native_work(case):
    ns = helper_definitions()
    start, grant, receipt, admission = records()
    now, clock = start + dates.timedelta(seconds=600), 1000.0
    if case == "work_expired": now = start + dates.timedelta(seconds=1170)
    if case == "scope_expired": grant["expires_utc"] = start.isoformat().replace("+00:00", "Z")
    if case == "local_drift": admission["batch_started_utc"] = receipt["qa_job_started_utc"]
    if case == "future_local": now = start + dates.timedelta(seconds=59)
    if case == "nonfinite_clock": clock = math.inf
    with pytest.raises(Rejected): ns["native_budget_started"](grant, receipt, admission, now, clock)


def test_native_loader_uses_authenticated_records_and_samples_monotonic_first(monkeypatch):
    ns = helper_definitions()
    start, grant, receipt, admission = records()
    events = []
    docs = {"scope": grant, "receipt": receipt, "admission": admission}
    proof = {key: {"path": key, "sha256": key + "-independently-pinned"} for key in docs}
    ns["time"] = SimpleNamespace(monotonic=lambda: events.append("monotonic") or 1000.0)
    ns["bound_approval"] = lambda env: events.append("authenticate") or (None, None, proof)
    def read(path, sha):
        key = str(path)
        assert sha == key + "-independently-pinned"
        return docs[key]
    ns["gate"] = SimpleNamespace(_json=read)
    class Clock(dates.datetime):
        @classmethod
        def now(cls, tz=None):
            events.append("utc")
            return start + dates.timedelta(seconds=600)
    monkeypatch.setattr(dates, "datetime", Clock)
    assert ns["native_started"](admission["batch_started_utc"], {}) == 400.0
    assert events == ["monotonic", "authenticate", "utc"]
    with pytest.raises(Rejected, match="NATIVE_ORIGIN"):
        ns["native_started"](receipt["qa_job_started_utc"], {})


def test_cancellation_during_authentication_cannot_produce_a_native_origin():
    ns = helper_definitions()
    def cancel(env):
        raise KeyboardInterrupt
    ns["bound_approval"] = cancel
    with pytest.raises(KeyboardInterrupt): ns["native_started"]("unused", {})


def test_actual_acquisition_native_and_outer_entries_use_the_shared_bound_origin():
    cases = {"scripts/cloud_release_assets.py": "acquire_payload_qa_inputs",
             "scripts/cloud_windows_acceptance.py": "run_payload_functional",
             "scripts/cloud_windows_outer_acceptance.py": "run_outer_functional"}
    for path, name in cases.items():
        tree = ast.parse((PROJECT / path).read_text())
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
        calls = [n for n in ast.walk(function) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and isinstance(n.func.value, ast.Name) and n.func.value.id == "qa_trust" and n.func.attr == "native_started"]
        assert len(calls) == 1, (path, name)
    outer = (PROJECT / "scripts/cloud_windows_outer_acceptance.py").read_text()
    assert "started = min(started, qa_trust.native_started" in outer
    assert "MachinePublicStores(policy, packed, root, started + 1195)" in outer
    intake = (PROJECT / "scripts/cloud_release_assets.py").read_text()
    assert "deadline = min(deadline, native_work_deadline)" in intake
