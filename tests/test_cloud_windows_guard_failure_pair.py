"""Synthetic private failure evidence; never reads Windows or captured VM facts."""

import base64
import copy
import hashlib
import json
import zlib
from pathlib import PureWindowsPath

import pytest
from test_cloud_windows_direct_historical import DIRECT_SOURCE, pair_packet, telemetry_pair
from test_cloud_windows_window_guard import native  # noqa: F401 pytest fixture

from scripts import cloud_windows_historical_diagnostic as d


def context(samples=None):
    return dict(
        source=DIRECT_SOURCE,
        scope="native-passive",
        stage="snapshot-second",
        samples=samples or [],
        prior_snapshots=[],
        comparison=None,
    )


@pytest.mark.parametrize("count", [0, 1, 2])
def test_lossless_actual_samples_and_prior_are_not_fabricated(count):
    c = context([{"synthetic": i} for i in range(count)])
    if count < 2:
        c["prior_snapshots"] = [{"prior": True}]
    p = d.pack_failure_observation(c)
    v = d.decode_failure_observation(p, DIRECT_SOURCE)
    assert p["coverage"] == "full" and p["actual_samples"] == count
    assert v["samples"] == c["samples"] and v["prior_snapshots"] == c["prior_snapshots"]


@pytest.mark.parametrize("group", ["passive", "process", "snapshot"])
def test_concrete_field_delta_keeps_missing_distinct_from_null(group):
    c = context([{"a": None}, {"b": 2}])
    d.capture_comparison(c, {"a": None}, {"b": 2}, group)
    v = d.decode_failure_observation(d.pack_failure_observation(c), DIRECT_SOURCE)
    assert v["comparison"]["differences"] == [
        dict(path=["a"], left_present=True, right_present=False, left=None, right=None),
        dict(path=["b"], left_present=False, right_present=True, left=None, right=2),
    ]


@pytest.mark.parametrize(
    "field,value",
    [
        ("source", {}),
        ("schema", "unknown"),
        ("stage", "other"),
        ("actual_samples", True),
        ("prior_snapshots_count", 3),
        ("raw_sha256", "0" * 64),
        ("raw_bytes", 1),
        ("compressed_bytes", 1),
        ("coverage", "limited"),
        ("payload", "!"),
        ("scope", "unknown"),
        ("extra", 1),
    ],
)
def test_transport_tampering_never_supplies_admission(field, value):
    p = d.pack_failure_observation(context([{"synthetic": True}]))
    p[field] = value
    with pytest.raises((ValueError, TypeError, zlib.error)):
        d.decode_failure_observation(p, DIRECT_SOURCE)


def rebind(p, raw, compressed):
    p.update(
        raw_bytes=len(raw),
        raw_sha256=hashlib.sha256(raw).hexdigest(),
        compressed_bytes=len(compressed),
        payload=base64.b64encode(compressed).decode(),
    )
    return p


@pytest.mark.parametrize("kind", ["truncated", "trailing", "concatenated", "bomb"])
def test_bounded_stream_rejects_truncation_trailing_concat_and_bomb(kind):
    p = d.pack_failure_observation(context())
    compressed = base64.b64decode(p["payload"])
    raw = zlib.decompress(compressed)
    if kind == "truncated":
        compressed = compressed[:-1]
    elif kind == "trailing":
        compressed += b"x"
    elif kind == "concatenated":
        compressed += zlib.compress(b"{}")
    else:
        compressed = zlib.compress(b"x" * (d.MAX_RECEIPT + 2))
    rebind(p, raw, compressed)
    with pytest.raises(ValueError):
        d.decode_failure_observation(p, DIRECT_SOURCE)


@pytest.mark.parametrize("fault", ["raw-cap", "encoding-failed"])
def test_secondary_evidence_debt_preserves_first_failure_and_small_delta(fault):
    c = context([{"large": "x" * (d.MAX_RECEIPT + 1) if fault == "raw-cap" else float("nan")}])
    d.capture_comparison(c, {"created": 1.0}, {"created": 2.0}, "process")
    result = {"failure": {"observer_primitive": "snapshot.stable.process.created"}}
    first = copy.deepcopy(result["failure"])
    d.attach_failure_observation(result, c)
    p = result["failure_observation"]
    v = d.decode_failure_observation(p, DIRECT_SOURCE)
    assert p["coverage"] == "limited" and p["evidence_debt"] == fault
    assert p["actual_samples"] == 1 and not v["samples"]
    assert v["comparison"]["differences"][0]["path"] == ["created"]
    assert result["failure"] == first and len(json.dumps(result).encode()) <= d.MAX_RECEIPT


def test_pack_exception_does_not_replace_worker_primary_failure(monkeypatch):
    monkeypatch.setattr(
        d.cloud_dev, "check_python", lambda: (_ for _ in ()).throw(ValueError("synthetic"))
    )
    monkeypatch.setattr(d.zlib, "compress", lambda _: (_ for _ in ()).throw(OSError("synthetic")))
    r = d.execute_window_observer(DIRECT_SOURCE, direct_baseline=True)
    assert r["failure"]["observer_primitive"] == "snapshot.runtime.python"
    assert r["failure_observation"]["evidence_debt"] == "capture-error"
    assert "failure_observation" not in d.public_failure_summary(r["failure"])


def test_receipt_cap_preserves_original_failure_marker():
    r = {"failure": {"step": "ordinary_setup_install"}, "padding": "x" * (d.MAX_RECEIPT - 400)}
    first = r["failure"].copy()
    d.attach_failure_observation(r, context([{"synthetic": True}] * 2))
    assert (
        r["failure"] == first
        and len((json.dumps(r, sort_keys=True) + "\n").encode()) <= d.MAX_RECEIPT
    )
    assert r["failure_observation"]["evidence_debt"] == "receipt-cap"


@pytest.mark.parametrize("count", [0, 1, 2])
def test_inner_worker_failure_keeps_measured_pair_and_prior_without_new_reads(monkeypatch, count):
    before, after = telemetry_pair()
    calls = []
    for name in ("check_python", "check_locks"):
        monkeypatch.setattr(d.cloud_dev, name, lambda: None)
    monkeypatch.setattr(d, "selfcheck_source", lambda _: None)
    monkeypatch.setattr(d, "observation_budget", lambda _: None)

    def fake_native(_checks, _deadline, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return before
        c = kwargs["failure_context"]
        c.update(scope="native-passive", samples=[before, after][:count])
        d.capture_comparison(c, {"created": 1.0}, {"created": 2.0}, "process")
        raise d.ObserverPrimitiveFailure("snapshot.stable.process.created")

    monkeypatch.setattr(d, "native_window_observation", fake_native)
    r = d.execute_window_observer(DIRECT_SOURCE, direct_baseline=True)
    p = r["failure_observation"]
    v = d.decode_failure_observation(p, DIRECT_SOURCE)
    assert len(calls) == 2 and p["actual_samples"] == count
    assert v["prior_snapshots"] == [before] and v["samples"] == [before, after][:count]
    assert r["failure"]["stage"] == "snapshot-second"
    assert r["failure"]["observer_primitive"] == "snapshot.stable.process.created"


def test_outer_parent_guard_retains_both_raw_samples_and_identity_delta(monkeypatch):
    monkeypatch.setattr(d, "Path", PureWindowsPath)
    before, after = telemetry_pair()
    pid = str(before["windows"]["400"]["pid"])
    after["processes"][pid]["created"] += 1
    c = context()
    monkeypatch.setattr(d, "observation_command", lambda *_, **__: ("synthetic",))
    monkeypatch.setattr(
        d, "run_json", lambda *_, **__: {**pair_packet(before, after), "observer_runtime": {}}
    )
    with pytest.raises(d.InfrastructureFailure) as failure:
        d.observe_windows({}, DIRECT_SOURCE, direct_baseline=True, failure_context=c)
    r = {"failure": failure.value.receipt}
    d.attach_failure_observation(r, c)
    v = d.decode_failure_observation(r["failure_observation"], DIRECT_SOURCE)
    assert v["samples"] == [before, after] and v["scope"] == "parent-observation"
    assert any(row["path"][-1] == "created" for row in v["comparison"]["differences"])
    assert r["failure"]["infrastructure_code"] == "guard.snapshot"


def test_difference_capture_failure_is_secondary_and_samples_stay_lossless(monkeypatch):
    c = context([{"synthetic": 1}, {"synthetic": 2}])
    monkeypatch.setattr(
        d, "stability_differences", lambda *a: (_ for _ in ()).throw(ValueError("synthetic"))
    )
    d.capture_comparison(c, {"created": 1}, {"created": 2}, "process")
    v = d.decode_failure_observation(d.pack_failure_observation(c), DIRECT_SOURCE)
    assert v["comparison"]["difference_state"] == "capture-failed"
    assert v["samples"] == c["samples"]


def test_new_observer_attempt_failure_cannot_relabel_previous_success(monkeypatch):
    previous = [{"synthetic": 1}, {"synthetic": 2}]
    c = context(previous)
    c["encoded"] = d.pack_failure_observation(c)
    monkeypatch.setattr(d, "observation_command", lambda *_, **__: ("synthetic",))

    def fail(*_, **__):
        raise d.HistoricalChildFailure("child.observation_failed", {})

    monkeypatch.setattr(d, "run_json", fail)
    with pytest.raises(d.InfrastructureFailure):
        d.observe_windows({}, DIRECT_SOURCE, direct_baseline=True, failure_context=c)
    assert "encoded" not in c and c["samples"] == [] and c["prior_snapshots"] == previous
    v = d.decode_failure_observation(d.pack_failure_observation(c), DIRECT_SOURCE)
    assert v["samples"] == [] and v["prior_snapshots"] == previous


def test_actual_native_collection_retains_prior_outer_and_inner_comparison(native, monkeypatch):  # noqa: F811
    c = context()
    c["prior_snapshots"] = [{"outer": True}]
    reads = []

    def measured_context():
        reads.append(1)
        return {
            "shell_hwnd": 0,
            "console_hwnd": len(reads),
            "windows_directory": "C:\\Windows",
            "program_files": "C:\\Program Files",
        }

    monkeypatch.setattr(d.passive, "native_context", measured_context)
    monkeypatch.setattr(d, "direct_baseline_projection", lambda frame: frame["passive"])
    with pytest.raises(d.InfrastructureFailure) as failed:
        d.native_window_observation({}, 10, direct_baseline=True, failure_context=c)
    assert failed.value.receipt["infrastructure_code"] == "guard.passive"
    v = d.decode_failure_observation(d.pack_failure_observation(c), DIRECT_SOURCE)
    assert len(reads) == 2 and len(v["samples"]) == 2 and v["prior_snapshots"] == [{"outer": True}]
    assert v["comparison"]["differences"][0]["path"] == ["context", "console_hwnd"]


@pytest.mark.parametrize(
    "mode,code",
    [("baseline", "guard.baseline"), ("security", "guard.security"), ("owner", "guard.new_owner")],
)
def test_later_guard_failure_keeps_previously_measured_pair(monkeypatch, mode, code):
    monkeypatch.setattr(d, "Path", PureWindowsPath)
    before, after = telemetry_pair()
    c = context([before, after])
    if mode == "baseline":
        after["active"] = False
    elif mode == "security":
        after["security"]["smartscreen.exe"] = [after["windows"]["400"]["pid"]]
    else:
        after["passive"]["windows"]["400"]["uia"]["is_modal"] = True
    with pytest.raises(d.InfrastructureFailure) as failed:
        d.guard_window_scope(
            after,
            before,
            "silent-install",
            {},
            d.Path("synthetic.exe"),
            "0" * 64,
            {},
            allow_preexisting_paging_notice=True,
            failure_context=c,
        )
    assert failed.value.receipt["infrastructure_code"] == code
    r = {"failure": failed.value.receipt}
    d.attach_failure_observation(r, c)
    assert d.decode_failure_observation(r["failure_observation"], DIRECT_SOURCE)["samples"] == [
        before,
        after,
    ]


@pytest.mark.parametrize("debt", ["capture-error", "receipt-cap"])
def test_source_bound_short_secondary_debt_markers(debt):
    p = dict(schema=d.FAILURE_PAIR_SCHEMA, source=DIRECT_SOURCE, evidence_debt=debt)
    if debt == "receipt-cap":
        p["actual_samples"] = 2
    assert d.decode_failure_observation(p, DIRECT_SOURCE) is None
    with pytest.raises(ValueError):
        d.decode_failure_observation(p, {"commit": "0" * 40, "tree": "1" * 40})


def test_insufficient_marker_space_keeps_existing_receipt_and_first_failure():
    r = {"failure": {"step": "ordinary_setup_install"}, "padding": "x" * (d.MAX_RECEIPT - 100)}
    original = copy.deepcopy(r)
    d.attach_failure_observation(r, context([{"synthetic": True}] * 2))
    assert r == original and len((json.dumps(r, sort_keys=True) + "\n").encode()) <= d.MAX_RECEIPT
