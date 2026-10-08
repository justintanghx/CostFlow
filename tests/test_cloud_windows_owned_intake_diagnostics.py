"""Actual controls/Git/intake/transport seams; synthetic lower facts, no native run."""

import copy
import inspect
import json
import os
import subprocess
import threading
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_cloud_release_assets import Response, Transport, json_response
from test_cloud_windows_owned_product_activation import composed as composed
from test_cloud_windows_owned_product_activation import (
    native_flow_simulation as native_flow_simulation,
)
from test_cloud_windows_owned_product_activation import product_transport as product_transport
from test_cloud_windows_payload_functional import owned_materials as owned_materials
from test_cloud_windows_payload_functional import synthetic_intake as synthetic_intake

from scripts import cloud_release_assets as assets
from scripts import cloud_velopack_fixture as packer
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_owned_product as owned
from scripts.release_signing_preflight import PreparationError

BASELINES = {key: copy.deepcopy(assets.KNOWN_ASSETS[key]) for key in (598034903, 598034912)}


def test_real_static_receipt_and_prepared_proof_preserve_existing_intake(owned_materials):
    root = Path(__file__).resolve().parents[1]
    receipt_path = root / "docs/qualification/baseline-updater-static-source-binding-20261008.json"
    raw = receipt_path.read_bytes()
    assert (
        len(raw) == 4014
        and qa.digest(receipt_path)
        == "2455bdec572462b039c4d8daeb8566d0329c05dca277be3ad041a742a8018cb4"
    )
    receipt = json.loads(raw)
    proof_path = root / owned.UPDATER_PROOF_PATH
    proof = json.loads(proof_path.read_bytes())
    assert proof["provenance_evidence_sha256"] == qa.digest(receipt_path)
    assert receipt["costflow_source"] == {
        "commit": "90d14165ca0aafc156b0bcae61abe34287daea6b",
        "tree": "8cdbb2e4ddd1a68805b6fed635939a63f0b4f6c7",
    }
    assert receipt["costflow_source"] != owned.PRODUCT_SOURCE
    assert proof["image"] == {
        "bytes": receipt["historical"]["image_bytes"],
        "sha256": receipt["historical"]["image_sha256"],
    }
    lock = json.loads((root / "scripts/cloud_velopack_tool_lock.json").read_bytes())
    assert lock["members"]["vendor/update.exe"] == {
        "bytes": receipt["official_vpk"]["member_bytes"],
        "sha256": receipt["official_vpk"]["member_sha256"],
    }
    history = receipt["historical"]
    archive = root / history["archive_path"]
    assert (
        archive.stat().st_size == history["archive_bytes"]
        and qa.digest(archive) == history["archive_sha256"]
    )
    with zipfile.ZipFile(archive) as data:
        for prefix in ("evidence", "public_proof"):
            content = data.read(history[prefix + "_member"])
            assert len(content) == history[prefix + "_bytes"]
            assert qa.hashlib.sha256(content).hexdigest() == history[prefix + "_sha256"]
    assert (
        receipt["vendor_pe"]["authenticode_sha256"]
        == history["recorded_verified_authenticode_sha256"]
    )
    assert (
        not receipt["conclusion"]["reproducible_build_verified"]
        and not receipt["conclusion"]["product_acceptance_qualified"]
    )
    assert (
        not receipt["official_vpk"]["whole_archive_hash_rechecked"]
        and not history["raw_product_binary_reacquired"]
    )
    assert not receipt["xdialog"]["crate_vcs_commit_reverified"]
    owned_materials.proof_path.write_bytes(proof_path.read_bytes())
    # Actual Git/intake validation; only the trust-provider controls are synthetic.
    assert owned_materials.freeze()["updater_source"] == proof


@pytest.mark.parametrize(
    "case",
    [
        "pass",
        "run",
        "artifact",
        "expired",
        "outer",
        "missing-token",
        "source",
        "material",
        "final-drift",
        "expired-batch",
        "source-before-budget",
        "source-after-budget",
    ],
)
def test_owned_download_uses_real_binding_git_and_bounded_transport(
    owned_materials, monkeypatch, tmp_path, case
):
    m = owned_materials
    m.binding["artifact"].update(artifact_id=123456789, run_id=987654321)
    material = m.freeze()
    source = material["controls_source"]
    artifact = m.binding["artifact"]
    for key, value in {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": "justintanghx/CostFlow",
        "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Windows",
        "GITHUB_SHA": "f" * 40,
        "GITHUB_WORKFLOW_SHA": "f" * 40,
        "RUNNER_TEMP": str(tmp_path),
        "FROZEN_SOURCE_SHA": source["commit"],
        "FROZEN_SOURCE_TREE": source["tree"],
        "GITHUB_TOKEN": "synthetic-CostFlow-only",
        "COSTFLOW_SIGNING_READ_TOKEN": "synthetic-authorized-Signing-only",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(assets.sys, "platform", "win32")
    rows = []
    for i, key in enumerate((598034903, 598034912)):
        row = copy.deepcopy(BASELINES[key])
        row.update(bytes=m.baseline[i].stat().st_size, sha256=qa.digest(m.baseline[i]))
        rows.append(row)
        monkeypatch.setitem(assets.KNOWN_ASSETS, key, row)
    metas = [
        {
            "id": r["asset_id"],
            "name": r["name"],
            "size": r["bytes"],
            "digest": "sha256:" + r["sha256"],
            "state": "uploaded",
            "url": f"{assets.API_ROOT}/assets/{r['asset_id']}",
        }
        for r in rows
    ]
    run = {
        "id": artifact["run_id"],
        "run_attempt": 1,
        "head_sha": artifact["signing_commit"],
        "conclusion": "success",
    }
    meta = {
        "id": artifact["artifact_id"],
        "name": artifact["artifact_name"],
        "expired": False,
        "expires_at": artifact["expiry_utc"],
        "workflow_run": {"id": artifact["run_id"], "head_sha": artifact["signing_commit"]},
    }
    if case == "run":
        run["head_sha"] = "a" * 40
    if case == "artifact":
        meta["id"] += 1
    if case == "expired":
        meta["expired"] = True
    release = {
        "id": 399073136,
        "tag_name": "v2.4.6",
        "target_commitish": rows[0]["source_sha"],
        "draft": False,
        "immutable": True,
        "assets": metas,
    }
    data = m.archive.read_bytes()
    responses = [
        json_response(run),
        json_response(meta),
        json_response(release),
        *[json_response(v) for v in metas],
        json_response(
            {"ref": "refs/tags/v2.4.6", "object": {"type": "commit", "sha": rows[0]["source_sha"]}}
        ),
        Response(
            status=302,
            headers={"Location": "https://synthetic.blob.core.windows.net/owned?sig=PRIVATE"},
        ),
        Response(data if case != "outer" else b"x" * len(data)),
        *[Response(path.read_bytes()) for path in m.baseline],
    ]
    if case == "missing-token":
        monkeypatch.delenv("COSTFLOW_SIGNING_READ_TOKEN")
    if case == "source":
        source = {"commit": "a" * 40, "tree": "b" * 40}
    if case == "material":
        material = copy.deepcopy(material)
        material["binding"]["artifact"]["artifact_id"] += 1
    if case == "final-drift":
        original = responses[-1].read

        def read(n):
            result = original(n)
            if not result:
                m.path.write_text("PRIVATE path receipt API body")
            return result

        responses[-1].read = read
    transport = Transport(responses)
    staging = tmp_path / "new-owned-inputs"
    started = datetime.now(UTC).isoformat()
    if case == "expired-batch":
        started = "2020-01-01T00:00:00+00:00"
    if case in {"source-before-budget", "source-after-budget"}:
        real_run = owned.capability.subprocess.run
        clock = time.monotonic
        heads = []

        def run(arguments, **kwargs):
            result = real_run(arguments, **kwargs)
            if tuple(arguments[-2:]) == ("rev-parse", "HEAD"):
                heads.append(kwargs["timeout"])
                assert 0 < kwargs["timeout"] <= 12
                if len(heads) == (1 if case == "source-before-budget" else 4):
                    monkeypatch.setattr(time, "monotonic", lambda: clock() + 601)
            return result

        monkeypatch.setattr(owned.capability.subprocess, "run", run)
    if case != "pass":
        with pytest.raises((assets.AcquisitionError, owned.capability.Refusal)) as error:
            assets.acquire_owned_product_inputs(
                material, source, staging, started, transport=transport
            )
        assert not staging.exists()
        if case in {"expired-batch", "source-before-budget"}:
            assert not transport.calls
        if case == "source-after-budget":
            assert not transport.responses and error.value.cleanup == "removed"
        if isinstance(error.value, assets.AcquisitionError):
            assert not any(
                word in json.dumps(error.value.diagnostic())
                for word in ("PRIVATE", "synthetic-CostFlow", "synthetic-authorized")
            )
        return
    result = assets.acquire_owned_product_inputs(
        material, source, staging, datetime.now(UTC).isoformat(), transport=transport
    )
    assert (
        result["binary_hash_verified"]
        and not result["qualified"]
        and not result["signing_performed"]
    )
    assert (staging / "signed-outer.zip").read_bytes() == data
    context = qa.prepare_payload_context(
        m.binding,
        staging / "signed-outer.zip",
        tmp_path / "intake",
        staging / rows[0]["name"],
        staging / rows[1]["name"],
        started=time.monotonic(),
        signed_input=material,
    )
    assert (
        context["product_source"] == owned.PRODUCT_SOURCE
        and context["input_binding_sha256"] == material["sha256"]
    )
    assert not transport.responses
    assert len(transport.calls) == 10
    for index, (url, headers, timeout) in enumerate(transport.calls):
        assert 0 < timeout <= 30
        assert headers["Accept"] == (
            "application/vnd.github+json" if index < 7 else "application/octet-stream"
        )
        if ".blob.core.windows.net" in url:
            assert headers == {"Accept": "application/octet-stream"}
        elif "CostFlow-Signing" in url:
            assert headers["Authorization"] == "Bearer synthetic-authorized-Signing-only"
            assert headers["Accept"] == "application/vnd.github+json"
        else:
            assert headers["Authorization"] == "Bearer synthetic-CostFlow-only"
    assert any("/artifacts/123456789/zip" in url for url, _, _ in transport.calls)


@pytest.mark.parametrize(
    "code", ["input-rejected", "target-popup-rejected", "PAYLOAD_PACK_INVENTORY", "unknown"]
)
def test_real_outer_summary_retains_first_fixed_code(composed, monkeypatch, capsys, code):
    error = (
        PreparationError("PRIVATE SID receipt API body", code)
        if code.startswith("PAYLOAD")
        else owned.InputRefusal(code)
        if code == "input-rejected"
        else owned.capability.Refusal(code)
    )

    def pack(*args, **kwargs):
        raise error

    monkeypatch.setattr(packer, "pack_verified_payload", pack)
    status, summary, _ = composed.run("")
    expected = code if code != "unknown" else "operation-failed"
    assert status == 1 and summary["failure"] == {
        "checkpoint": "pack_readback",
        "failure_code": expected,
    }
    assert summary["schema"] == "costflow.windows_payload_functional_summary.v3"
    assert qa.check_safe_functional_summary(
        composed.output / "reports/summary.json",
        qa.digest(composed.output / "reports/summary.json"),
        summary["source"],
    )["safe_public_summary"]
    assert (
        "PRIVATE"
        not in (composed.output / "reports/summary.json").read_text() + capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "value",
    [
        {"checkpoint": "PRIVATE", "failure_code": "operation-failed"},
        {"checkpoint": "pack_readback", "failure_code": "PRIVATE"},
        {"checkpoint": "pack_readback", "failure_code": "operation-failed", "receipt": "PRIVATE"},
        {"checkpoint": "pack_readback", "failure_code": True},
    ],
)
def test_summary_rejects_unmapped_or_extra_failure_fields(tmp_path, value):
    with pytest.raises(RuntimeError):
        qa.write_functional_summary(
            tmp_path / "s.json",
            {"commit": "a" * 40, "tree": "b" * 40},
            {"owner_binding_sha256": "c" * 64},
            {"pack_readback": "blocked"},
            [],
            scope="owned-product",
            failure=value,
        )
    assert not (tmp_path / "s.json").exists()


def test_first_refusal_unknown_exception_and_hostile_attributes_are_safe():
    class Hostile(RuntimeError):
        @property
        def code(self):
            raise AssertionError("must not read arbitrary attributes")

    result = {"checkpoint": "completed", "failure_code": None}
    owned.record_failure(result, "updater_progress", Hostile("PRIVATE"))
    owned.record_failure(result, "cleanup", owned.capability.Refusal("cleanup-failed"))
    assert result == {"checkpoint": "updater_progress", "failure_code": "operation-failed"}


@pytest.mark.parametrize("late", [False, True])
def test_real_baseline_terminal_gap_has_valid_next_stage_failure(composed, monkeypatch, late):
    from scripts import release_signing_preflight as signing

    original = signing.inventory_rows
    injected = []

    def inventory(path):
        caller = inspect.currentframe().f_back
        flow = caller
        while flow is not None and flow.f_code.co_name != "functional_native_flow":
            flow = flow.f_back
        if (
            caller.f_code.co_name == "installed"
            and flow is not None
            and flow.f_locals["phase"] == "login_update_preflight"
        ):
            injected.append(True)
            if late:
                composed.sim.clock[0] += 1200
            else:
                raise owned.capability.Refusal("target-popup-rejected")
        return original(path)

    monkeypatch.setattr(signing, "inventory_rows", inventory)
    status, summary, _ = composed.run("")
    assert injected and status == 1 and not summary["functional_passed"]
    assert summary["stages"]["baseline_for_shipping"] == "passed"
    assert summary["stages"]["login_update_preflight"] == "blocked"
    assert summary["failure"] == {
        "checkpoint": "login_update_preflight",
        "failure_code": "operation-failed" if late else "target-popup-rejected",
    }
    assert qa.check_safe_functional_summary(
        composed.output / "reports/summary.json",
        qa.digest(composed.output / "reports/summary.json"),
        summary["source"],
    )["safe_public_summary"]


@pytest.mark.parametrize(
    "change", ["pass", "source", "hash", "mixed", "missing-controls", "large", "oversized"]
)
def test_normal_owned_acquisition_cli_requires_real_controls_without_network(
    owned_materials, monkeypatch, capsys, change
):
    material = owned_materials.freeze()
    if change in {"large", "oversized"}:
        m = owned_materials
        m.path.write_bytes(m.path.read_bytes() + b" " * (70 if change == "large" else 129) * 1024)
        subprocess.run(["git", "-C", str(m.root), "add", str(m.path)], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(m.root),
                "-c",
                "user.name=Synthetic",
                "-c",
                "user.email=synthetic@example.invalid",
                "commit",
                "-qm",
                "Synthetic input whitespace",
            ],
            check=True,
        )
        source = {
            key: subprocess.check_output(
                ["git", "-C", str(m.root), "rev-parse", rev], text=True
            ).strip()
            for key, rev in (("commit", "HEAD"), ("tree", "HEAD^{tree}"))
        }
        material.update(controls_source=source, sha256=qa.digest(m.path))
        m.trusted[0].update(
            source=source, manifest_sha256=material["sha256"], manifest_bytes=m.path.stat().st_size
        )
    args = [
        "--owned-product",
        "--manifest",
        str(material["path"]),
        "--manifest-sha256",
        material["sha256"],
        "--source-commit",
        material["controls_source"]["commit"],
        "--source-tree",
        material["controls_source"]["tree"],
    ]
    if change == "source":
        args[-1] = "f" * 40
    if change == "hash":
        args[args.index("--manifest-sha256") + 1] = "f" * 64
    if change == "mixed":
        args.append("--payload-qa")
    if change == "missing-controls":
        monkeypatch.setattr(
            owned, "trusted_controls", lambda _: owned.require("controls-required", False)
        )
    monkeypatch.setattr(
        assets, "HttpTransport", lambda: pytest.fail("dry CLI must not create network transport")
    )
    status = assets.main(args)
    public = capsys.readouterr()
    if change in {"pass", "large"}:
        assert status == 0
        assert json.loads(public.out)["input_binding_sha256"] == material["sha256"]
    else:
        assert status == 2
    assert "API body" not in public.out + public.err


@pytest.mark.parametrize("expired", [False, True])
def test_apply_cli_clock_precedes_real_preflight_and_uses_one_deadline(
    owned_materials, monkeypatch, tmp_path, expired
):
    material = owned_materials.freeze()
    timeouts, deadlines = [], []
    original_preflight, original_read = (
        owned.product_interpreter_preflight,
        owned.read_input_binding,
    )
    original_acquire = assets._acquire_owned_product_inputs

    def preflight(*, timeout):
        timeouts.append(timeout)
        return original_preflight(timeout=timeout)

    def read(*args, timeout):
        timeouts.append(timeout)
        return original_read(*args, timeout=timeout)

    def acquire(*args, deadline, **kwargs):
        deadlines.append(deadline)
        return original_acquire(*args, deadline=deadline, **kwargs)

    monkeypatch.setattr(owned, "product_interpreter_preflight", preflight)
    monkeypatch.setattr(owned, "read_input_binding", read)
    monkeypatch.setattr(assets, "_acquire_owned_product_inputs", acquire)
    monkeypatch.setattr(
        assets, "HttpTransport", lambda: pytest.fail("Linux/expired admission must start no HTTP")
    )
    args = [
        "--owned-product",
        "--manifest",
        str(material["path"]),
        "--manifest-sha256",
        material["sha256"],
        "--source-commit",
        material["controls_source"]["commit"],
        "--source-tree",
        material["controls_source"]["tree"],
        "--apply",
        "--output",
        str(tmp_path / "not-created"),
        "--batch-started-utc",
        (datetime.now(UTC) - timedelta(seconds=1171 if expired else 1167)).isoformat(),
    ]
    before = time.monotonic()
    assert assets.main(args) == 2  # Expired batch, or the genuine Linux host gate.
    assert not (tmp_path / "not-created").exists()
    if expired:
        assert not timeouts and not deadlines
    else:
        assert len(timeouts) == 3 and all(0 < value <= 3 for value in timeouts)
        assert timeouts == sorted(timeouts, reverse=True)
        assert len(deadlines) == 1 and 0 < deadlines[0] - before <= 3


@pytest.mark.parametrize("unknown", [False, True])
def test_actual_async_watcher_preserves_fixed_first_refusal_through_cleanup(
    composed, monkeypatch, tmp_path_factory, capsys, unknown
):
    import psutil

    from scripts import release_signing_preflight as signing

    # Keep deliberately rejected files outside the product/tool fixture root,
    # whose existing lower-byte provider inventories that complete root.
    inventory = tmp_path_factory.mktemp("owned-watcher-inert")
    original = inventory / "inert.txt"
    original.write_text("synthetic data, not product binary")
    os.link(original, inventory / "hardlink.txt")
    finished = threading.Event()
    owned_watcher = threading.local()
    main = threading.current_thread()
    original_iter = psutil.process_iter
    clock = qa.time.monotonic
    captured = []
    record = owned.record_failure

    def record_failure(receipt, checkpoint, error):
        tb = error.__traceback__
        functions = []
        while tb is not None:
            functions.append(tb.tb_frame.f_code.co_name)
            tb = tb.tb_next
        captured.append((checkpoint, type(error).__name__, functions))
        return record(receipt, checkpoint, error)

    class WatcherThread(composed.sim.originals["thread"]):
        def __init__(self, *, target, **kwargs):
            def run():
                owned_watcher.active = True
                try:
                    target()  # Actual watcher, catch/projection and existing lock.
                finally:
                    finished.set()

            super().__init__(target=run, **kwargs)

    def processes(*args):
        if getattr(owned_watcher, "active", False):
            if unknown:
                raise RuntimeError("PRIVATE path SID credentials")
            signing.inventory_rows(inventory)  # Real FILE_HARDLINK_REFUSED predicate.
            pytest.fail("actual inventory predicate unexpectedly accepted")
        return original_iter(*args)

    def monotonic():
        caller = inspect.currentframe().f_back
        if (
            threading.current_thread() is main
            and caller.f_code.co_name == "budget"
            and caller.f_back.f_code.co_name == "guard"
        ):
            flow = caller
            while flow is not None and flow.f_code.co_name != "functional_native_flow":
                flow = flow.f_back
            if (
                flow is not None
                and flow.f_locals.get("active_install") is not None
                and not finished.is_set()
            ):
                assert finished.wait(1), "owned watcher did not reach its lower process facts"
        return clock()

    monkeypatch.setattr(qa.threading, "Thread", WatcherThread)
    monkeypatch.setattr(psutil, "process_iter", processes)
    monkeypatch.setattr(qa.time, "monotonic", monotonic)
    monkeypatch.setattr(owned, "record_failure", record_failure)
    status, summary, _ = composed.run("")
    assert finished.is_set() and status == 1, captured
    assert {"watcher", "discover"} <= set(captured[0][2])
    assert summary["failure"] == {
        "checkpoint": "candidate_first_install",
        "failure_code": "operation-failed" if unknown else "FILE_HARDLINK_REFUSED",
    }
    assert summary["stages"]["candidate_first_install"] == "blocked"
    assert summary["stages"]["cleanup"] == "failed"
    assert qa.check_safe_functional_summary(
        composed.output / "reports/summary.json",
        qa.digest(composed.output / "reports/summary.json"),
        summary["source"],
    )["safe_public_summary"]
    assert (
        "PRIVATE"
        not in (composed.output / "reports/summary.json").read_text() + capsys.readouterr().out
    )
