from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_release_226_cos import _load_module as _load_cos_module
from tests.test_release_226_tail import FakeObjectStore, _prepare


def _restore_inputs(tmp_path: Path) -> tuple[Any, dict[str, Any], Path, FakeObjectStore]:
    module, inputs, prepared_path, prepared = _prepare(tmp_path)
    prefix = prepared["destination"]["prefix"]
    baseline = prepared["evidence"]["feed_baseline"]["baseline_full_nupkg"]
    store = FakeObjectStore({
        f"{prefix}/releases.win.json": Path(prepared["feed"]["path"]).read_bytes(),
        baseline["remote_key"]: Path(prepared["baseline"]["path"]).read_bytes(),
    })
    return module, inputs, prepared_path, store


def test_feed_restore_dry_run_has_no_lock_or_write_and_requires_confirmation(
    tmp_path: Path,
) -> None:
    module, _inputs, prepared_path, store = _restore_inputs(tmp_path)
    plan = module.restore_previous_feed(prepared_path, object_store=store)
    assert plan["mode"] == "dry-run"
    assert plan["remote_writes"] is False
    assert store.uploads == []
    assert store.lock_events == []
    with pytest.raises(ValueError, match="confirmation"):
        module.restore_previous_feed(
            prepared_path, object_store=store, apply=True,
            output_path=tmp_path / "restore.json",
        )
    assert store.lock_events == []


def test_feed_restore_reuses_channel_lock_and_persists_before_unlock(
    tmp_path: Path,
) -> None:
    module, inputs, prepared_path, store = _restore_inputs(tmp_path)
    output = tmp_path / "restore.json"
    original_release = store.release_lock

    def release_with_receipt_check(key: str, owner: dict[str, Any]) -> None:
        receipt = json.loads(Path(str(output) + ".locked.json").read_text(encoding="utf-8"))
        assert receipt["ready"] is False
        assert not output.exists()
        assert receipt["scope"] == "feed_only"
        assert key == "costflow/velopack/release-promotion.lock.json"
        assert receipt["feed_readback"]["sha256"] == owner["target_feed_sha256"]
        original_release(key, owner)

    store.release_lock = release_with_receipt_check
    receipt = module.restore_previous_feed(
        prepared_path, object_store=store, apply=True,
        confirmation=module.RESTORE_CONFIRMATION, output_path=output,
    )
    assert receipt["ready"] is True
    assert receipt["promotion_lock"]["release_state"] == "released"
    assert store.objects["costflow/velopack/releases.win.json"] == inputs["previous_feed"]
    assert store.uploads == ["costflow/velopack/releases.win.json"]
    assert store.lock_events == ["acquire", "release"]
    assert store.locks == {}


@pytest.mark.parametrize("drift", ["feed", "baseline"])
def test_feed_restore_refuses_unbound_remote_content_and_retains_lock(
    tmp_path: Path, drift: str,
) -> None:
    module, _inputs, prepared_path, store = _restore_inputs(tmp_path)
    key = next(
        key for key in store.objects
        if key.endswith("releases.win.json") == (drift == "feed")
    )
    store.objects[key] = b"unbound remote bytes"
    with pytest.raises(ValueError, match="drift"):
        module.restore_previous_feed(
            prepared_path, object_store=store, apply=True,
            confirmation=module.RESTORE_CONFIRMATION,
            output_path=tmp_path / "restore.json",
        )
    assert store.uploads == []
    assert len(store.locks) == 1
    assert not (tmp_path / "restore.json").exists()


def test_feed_restore_release_unknown_leaves_only_unqualified_intermediate(
    tmp_path: Path,
) -> None:
    module, _inputs, prepared_path, store = _restore_inputs(tmp_path)
    output = tmp_path / "restore.json"

    def release_unknown(_key: str, _owner: dict[str, Any]) -> None:
        raise TimeoutError("release outcome unknown")

    store.release_lock = release_unknown
    with pytest.raises(TimeoutError, match="release outcome unknown"):
        module.restore_previous_feed(
            prepared_path, object_store=store, apply=True,
            confirmation=module.RESTORE_CONFIRMATION, output_path=output,
        )
    assert not output.exists()
    intermediate = json.loads(Path(str(output) + ".locked.json").read_text(encoding="utf-8"))
    assert intermediate["ready"] is False
    assert intermediate["promotion_lock"]["release_state"] != "released"


def test_feed_restore_cannot_bypass_an_existing_publication_lock(tmp_path: Path) -> None:
    module, _inputs, prepared_path, store = _restore_inputs(tmp_path)
    key = "costflow/velopack/release-promotion.lock.json"
    existing = {"nonce": "other publisher", "created_at": "2000-01-01T00:00:00Z"}
    store.locks[key] = existing
    with pytest.raises(RuntimeError, match="already exists"):
        module.restore_previous_feed(
            prepared_path, object_store=store, apply=True,
            confirmation=module.RESTORE_CONFIRMATION,
            output_path=tmp_path / "restore.json",
        )
    assert store.locks[key] == existing
    assert store.uploads == []


def test_feed_restore_unknown_write_is_not_unlocked_or_retried(tmp_path: Path) -> None:
    module, inputs, prepared_path, store = _restore_inputs(tmp_path)
    original_upload = store.upload_if_unchanged

    def unknown_upload(source: Path, key: str, **kwargs: Any) -> None:
        original_upload(source, key, **kwargs)
        raise TimeoutError("response lost after write")

    store.upload_if_unchanged = unknown_upload
    with pytest.raises(TimeoutError, match="response lost"):
        module.restore_previous_feed(
            prepared_path, object_store=store, apply=True,
            confirmation=module.RESTORE_CONFIRMATION,
            output_path=tmp_path / "restore.json",
        )
    assert store.objects["costflow/velopack/releases.win.json"] == inputs["previous_feed"]
    assert store.uploads == ["costflow/velopack/releases.win.json"]
    assert store.lock_events == ["acquire"]
    assert len(store.locks) == 1
    assert not (tmp_path / "restore.json").exists()


def test_feed_restore_cli_dry_run_and_apply_use_the_shared_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    tail, _inputs, prepared_path, store = _restore_inputs(tmp_path)
    cos = _load_cos_module()
    destination = tail.load_prepared_manifest(prepared_path)["destination"]
    store.destination_identity = lambda _prefix: dict(destination)
    monkeypatch.setattr(cos, "from_phase9_env", lambda *_args, **_kwargs: store)
    args = [
        "restore-feed", "--phase9-env", str(tmp_path / "protected.env"),
        "--target", "prod", "--prepared-manifest", str(prepared_path),
        "--prefix", destination["prefix"],
    ]
    plan_path = tmp_path / "restore-plan.json"
    assert cos.main([*args, "--json-out", str(plan_path)]) == 0
    assert json.loads(plan_path.read_text(encoding="utf-8"))["remote_writes"] is False
    assert store.lock_events == []
    output = tmp_path / "restore-applied.json"
    assert cos.main([
        *args, "--json-out", str(output), "--apply", "--confirm", tail.RESTORE_CONFIRMATION,
    ]) == 0
    assert json.loads(output.read_text(encoding="utf-8"))["promotion_lock"]["release_state"] == "released"
    assert store.lock_events == ["acquire", "release"]


def test_feed_restore_cli_rejects_a_different_bucket_before_acquiring_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    tail, _inputs, prepared_path, store = _restore_inputs(tmp_path)
    cos = _load_cos_module()
    destination = tail.load_prepared_manifest(prepared_path)["destination"]
    store.destination_identity = lambda _prefix: {**destination, "bucket": "another-bucket"}
    monkeypatch.setattr(cos, "from_phase9_env", lambda *_args, **_kwargs: store)
    with pytest.raises(cos.CosObjectStoreError, match="does not match runtime"):
        cos.main([
            "restore-feed", "--phase9-env", str(tmp_path / "protected.env"),
            "--target", "prod", "--prepared-manifest", str(prepared_path),
            "--prefix", destination["prefix"], "--json-out", str(tmp_path / "restore.json"),
            "--apply", "--confirm", tail.RESTORE_CONFIRMATION,
        ])
    assert store.lock_events == []
    assert store.uploads == []
