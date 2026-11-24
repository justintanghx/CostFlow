from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import release_226_finalize, release_226_tail
from tests.test_release_226_tail import _package_bytes, _shipping_canary_payload

H = "1" * 40
TREE = "2" * 40
OLD_MAIN = "3" * 40
TAG = "v2.4.29"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def _descriptor(path: Path) -> dict[str, object]:
    return {
        "path": str(path.resolve()),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _build_inputs(tmp_path: Path) -> dict[str, Path]:
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source archive")
    gate = tmp_path / "gate.json"
    gate.write_bytes(b'{"status":"passed"}')
    binding = {
        "commit": H,
        "tree": TREE,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
    }
    destination = {
        "provider": "tencent-cos",
        "environment": "production",
        "bucket": "costflow-1443255891",
        "region": "ap-shanghai",
        "prefix": "costflow/velopack",
    }
    public_origin = "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com"

    def feed_row(
        *, version: str, package_type: str, name: str, content: bytes
    ) -> dict[str, object]:
        return {
            "PackageId": "CostFlow",
            "Version": version,
            "Type": package_type,
            "FileName": name,
            "SHA1": "A" * 40,
            "SHA256": hashlib.sha256(content).hexdigest().upper(),
            "Size": len(content),
        }

    baseline_bytes = _package_bytes(b"baseline-exe-2.4.26")
    full_bytes = _package_bytes(b"exe-2.4.29")
    delta_bytes = b"delta-2.4.29"
    baseline_remote_name = (
        f"CostFlow-2.4.26-{hashlib.sha256(baseline_bytes).hexdigest()[:12]}-full.nupkg"
    )
    full_name = f"CostFlow-2.4.29-{hashlib.sha256(full_bytes).hexdigest()[:12]}-full.nupkg"
    delta_name = (
        f"CostFlow-2.4.29-{hashlib.sha256(delta_bytes).hexdigest()[:12]}-delta.nupkg"
    )
    previous_rows = [
        feed_row(
            version="2.4.26",
            package_type="Full",
            name=baseline_remote_name,
            content=baseline_bytes,
        )
    ]
    previous_feed = json.dumps(
        {"Assets": previous_rows}, separators=(",", ":")
    ).encode()
    release_feed = json.dumps(
        {
            "Assets": [
                feed_row(
                    version="2.4.29",
                    package_type="Full",
                    name=full_name,
                    content=full_bytes,
                ),
                feed_row(
                    version="2.4.29",
                    package_type="Delta",
                    name=delta_name,
                    content=delta_bytes,
                ),
                *previous_rows,
            ]
        },
        separators=(",", ":"),
    ).encode()
    asset_specs = [
        ("setup", "CostFlow-win-Setup-2.4.29.exe", b"setup-2.4.29"),
        ("portable", "CostFlow-win-Portable-2.4.29.zip", b"portable-2.4.29"),
        ("full_setup", "CostFlow-Full-Setup-2.4.29.exe", b"full-setup-2.4.29"),
        ("baseline_full_nupkg", "CostFlow-2.4.26-full.nupkg", baseline_bytes),
        ("full_nupkg", full_name, full_bytes),
        ("delta_nupkg", delta_name, delta_bytes),
        ("feed", "releases.win.json", release_feed),
    ]
    assets = []
    for label, name, content in asset_specs:
        path = tmp_path / name
        path.write_bytes(content)
        assets.append(
            {
                "label": label,
                "path": str(path.resolve()),
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
        )
    previous_feed_path = tmp_path / "releases.win.previous.json"
    previous_feed_path.write_bytes(previous_feed)
    signed = tmp_path / "signed.json"
    _write_json(
        signed,
        {
            "schema": release_226_tail.SIGNED_BUILD_SCHEMA,
            "ready": True,
            "release_version": "2.4.29",
            "remote_writes": False,
            "pfx_used": False,
            "binding": binding,
            "signer_thumbprint": "4" * 40,
            "full_gate": {
                "status": "passed",
                "path": str(gate.resolve()),
                "sha256": _sha256(gate),
            },
            "previous_feed": _descriptor(previous_feed_path),
            "assets": assets,
        },
    )
    normalized_assets = [
        {
            **asset,
            "name": Path(str(asset["path"])).name,
        }
        for asset in assets
    ]
    asset_identity = [
        {
            "label": asset["label"],
            "name": asset["name"],
            "bytes": asset["bytes"],
            "sha256": asset["sha256"],
        }
        for asset in normalized_assets
    ]
    asset_set_sha256 = hashlib.sha256(
        json.dumps(
            asset_identity,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    phase_paths: dict[str, Path] = {}
    for phase in ("deploy", "smoke"):
        path = tmp_path / f"{phase}.json"
        _write_json(
            path,
            {
                "schema": f"costflow.product_recovery_{phase}.v1",
                "ready": True,
                "terminal_status": "passed",
                "release_version": "2.4.29",
                "binding": binding,
                "asset_set_sha256": asset_set_sha256,
            },
        )
        phase_paths[phase] = path
    baseline = tmp_path / "feed-baseline.json"
    _write_json(
        baseline,
        {
            "schema": release_226_tail.FEED_BASELINE_SCHEMA,
            "ready": True,
            "terminal_status": "passed",
            "release_version": "2.4.29",
            "previous_release_version": "2.4.26",
            "binding": binding,
            "asset_set_sha256": asset_set_sha256,
            "destination": destination,
            "remote_key": "costflow/velopack/releases.win.json",
            "feed_bytes": len(previous_feed),
            "feed_sha256": hashlib.sha256(previous_feed).hexdigest(),
            "cache_bypassed": True,
            "verified_at": "2026-09-03T12:00:00Z",
            "baseline_full_nupkg": {
                "name": baseline_remote_name,
                "remote_key": f"costflow/velopack/{baseline_remote_name}",
                "bytes": len(baseline_bytes),
                "sha256": hashlib.sha256(baseline_bytes).hexdigest(),
                "cache_bypassed": True,
                "verified_at": "2026-09-03T12:00:01Z",
            },
            "remote_writes": False,
        },
    )
    prepared = tmp_path / "prepared.json"
    release_226_tail.prepare_promotion(
        signed_build_path=signed,
        deploy_path=phase_paths["deploy"],
        smoke_path=phase_paths["smoke"],
        feed_baseline_path=baseline,
        output_path=prepared,
    )
    prepared_payload = release_226_tail.load_prepared_manifest(prepared)
    publish_assets = prepared_payload["assets"]
    by_name = {item["name"]: item for item in publish_assets}
    feed = prepared_payload["feed"]
    feed_readback = tmp_path / "feed-readback.json"
    _write_json(
        feed_readback,
        {
            "schema": release_226_tail.FEED_READBACK_SCHEMA,
            "ready": True,
            "promotion_lock": {
                "remote_key": "costflow/velopack/release-promotion.lock.json",
                "release_state": "released",
                "owner": {
                    "schema": "costflow.release_promotion_lock.v1",
                    "nonce": "1" * 32,
                    "binding": binding,
                    "destination": destination,
                    "prepared_manifest_sha256": _descriptor(prepared)["sha256"],
                    "previous_feed_sha256": prepared_payload["expected_previous_feed_sha256"],
                    "target_feed_sha256": feed["sha256"],
                },
            },
            "release_version": "2.4.29",
            "binding": binding,
            "asset_set_sha256": asset_set_sha256,
            "prepared_manifest": _descriptor(prepared),
            "destination": destination,
            "remote_writes": True,
            "write_order": [
                f"costflow/velopack/{name}" for name in prepared_payload["upload_order"]
            ],
            "upload_order": list(prepared_payload["upload_order"]),
            "feed_published_last": True,
            "feed_readback": {
                "release_version": "2.4.29",
                "remote_key": "costflow/velopack/releases.win.json",
                "bytes": feed["bytes"],
                "sha256": feed["sha256"],
                "cache_bypassed": True,
                "public_url_origin": public_origin,
                "cache_control": "no-cache, no-store, max-age=0",
                "download_ready": True,
                "verified_at": "2026-09-03T12:01:00Z",
            },
            "asset_readbacks": [
                {
                    "name": name,
                    "remote_key": f"costflow/velopack/{name}",
                    "bytes": by_name[name]["bytes"],
                    "sha256": by_name[name]["sha256"],
                    "cache_bypassed": True,
                    "public_url_origin": public_origin,
                    "cache_control": (
                        "no-cache, no-store, max-age=0"
                        if name == "releases.win.json"
                        else "public, max-age=31536000, immutable"
                    ),
                    "verified_at": "2026-09-03T12:01:00Z",
                }
                for name in prepared_payload["upload_order"]
            ],
        },
    )
    canary = tmp_path / "canary.json"
    _write_json(
        canary,
        _shipping_canary_payload(tmp_path, prepared_payload),
    )
    floor = tmp_path / "floor.json"
    _write_json(
        floor,
        {
            "schema": "costflow.product_recovery_floor.v1",
            "ready": True,
            "release_version": "2.4.29",
            "binding": binding,
            "asset_set_sha256": asset_set_sha256,
            "before": "2.4.26",
            "requested": "2.4.29",
            "remote_env_readback": "2.4.29",
            "business_api_readback": "2.4.29",
            "changed_after_feed_readback": True,
            "service_restart_readback": True,
            "feed_sha256": feed["sha256"],
            "changed_after_canary": True,
            "post_promotion_canary": _descriptor(canary),
        },
    )
    return {
        "prepared": prepared,
        "feed": feed_readback,
        "canary": canary,
        "floor": floor,
    }


class FakeRunner:
    def __init__(
        self,
        prepared: Path,
        *,
        remote_main: str = OLD_MAIN,
        ancestor: bool = True,
        authenticated: bool = True,
        local_tag: bool = False,
        remote_tag_target: str | None = None,
        release_exists: bool = False,
        release_assets: set[str] | None = None,
        immutable: bool = False,
        corrupt_download: str | None = None,
        release_extra_asset: bool = False,
        published: bool = True,
        immutable_releases_enabled: object = True,
        fail_upload_once: str | None = None,
        omit_uploaded_asset: str | None = None,
    ) -> None:
        payload = release_226_tail.load_prepared_manifest(prepared)
        self.expected = {
            item["name"]: item for item in payload["assets"] if item["label"] != "feed"
        }
        self.remote_main = remote_main
        self.ancestor = ancestor
        self.authenticated = authenticated
        self.local_tag = local_tag
        self.remote_tag_target = remote_tag_target
        self.release_exists = release_exists
        self.release_assets = set(release_assets or set())
        self.immutable = immutable
        self.corrupt_download = corrupt_download
        self.release_extra_asset = release_extra_asset
        self.published = published
        self.immutable_releases_enabled = immutable_releases_enabled
        self.fail_upload_once = fail_upload_once
        self.omit_uploaded_asset = omit_uploaded_asset
        self.calls: list[tuple[str, ...]] = []

    @staticmethod
    def _result(rc: int = 0, stdout: str = "", stderr: str = "") -> SimpleNamespace:
        return SimpleNamespace(returncode=rc, stdout=stdout, stderr=stderr)

    def _view(self) -> dict[str, object]:
        assets = [
            {
                "name": name,
                "size": self.expected[name]["bytes"],
                "digest": f"sha256:{self.expected[name]['sha256']}",
            }
            for name in sorted(self.release_assets)
        ]
        if self.release_extra_asset:
            assets.append({"name": "unexpected.bin", "size": 1, "digest": f"sha256:{'a' * 64}"})
        return {
            "tagName": TAG,
            "targetCommitish": H,
            "isDraft": not self.published,
            "isPrerelease": False,
            "isImmutable": self.immutable,
            "publishedAt": "2026-09-03T12:03:00Z" if self.published else None,
            "url": "https://github.com/example/CostFlow/releases/tag/v2.4.29",
            "assets": assets,
        }

    def run(self, args: list[str], *, cwd: Path) -> SimpleNamespace:
        del cwd
        call = tuple(args)
        self.calls.append(call)
        if args[:3] == ["git", "status", "--porcelain=v1"]:
            return self._result()
        if args == ["git", "rev-parse", "HEAD"]:
            return self._result(stdout=f"{H}\n")
        if args == ["git", "rev-parse", "HEAD^{tree}"]:
            return self._result(stdout=f"{TREE}\n")
        if args == ["git", "remote", "get-url", "origin"]:
            return self._result(stdout="https://github.com/example/CostFlow.git\n")
        if args[:4] == ["git", "ls-remote", "--heads", "origin"]:
            return self._result(stdout=f"{self.remote_main}\trefs/heads/main\n")
        if args[:3] == ["git", "merge-base", "--is-ancestor"]:
            return self._result(rc=0 if self.ancestor else 1)
        if args[:3] == ["gh", "auth", "status"]:
            return self._result(rc=0 if self.authenticated else 1, stderr="secret-token-material")
        if args[:2] == ["gh", "api"]:
            assert args[2] == "repos/example/CostFlow/immutable-releases"
            assert args[args.index("--method") + 1] == "GET"
            return self._result(stdout=json.dumps({"enabled": self.immutable_releases_enabled}))
        if args[:4] == ["git", "show-ref", "--verify", "--quiet"]:
            return self._result(rc=0 if self.local_tag else 1)
        if args[:3] == ["git", "cat-file", "-t"]:
            return self._result(stdout="tag\n")
        if args[:4] == ["git", "rev-list", "-n", "1"]:
            return self._result(stdout=f"{H}\n")
        if args[:3] == ["git", "ls-remote", "--tags"]:
            if self.remote_tag_target is None:
                return self._result()
            return self._result(
                stdout=(
                    f"{'9' * 40}\trefs/tags/{TAG}\n"
                    f"{self.remote_tag_target}\trefs/tags/{TAG}^{{}}\n"
                )
            )
        if args[:3] == ["gh", "release", "view"]:
            if not self.release_exists:
                return self._result(rc=1, stderr="release not found")
            return self._result(stdout=json.dumps(self._view()))
        if args[:3] == ["git", "push", "origin"]:
            if args[-1].endswith(":refs/heads/main"):
                self.remote_main = H
            elif args[-1] == f"refs/tags/{TAG}":
                self.remote_tag_target = H
            return self._result()
        if args[:3] == ["git", "tag", "--annotate"]:
            self.local_tag = True
            return self._result()
        if args[:3] == ["gh", "release", "create"]:
            self.release_exists = True
            self.published = "--draft" not in args
            self.immutable = self.published and self.immutable_releases_enabled is True
            self.release_assets = set()
            if self.immutable and any(Path(arg).is_file() for arg in args[4:]):
                return self._result(rc=1, stderr="published immutable release rejects upload")
            return self._result()
        if args[:3] == ["gh", "release", "upload"]:
            if self.immutable:
                return self._result(rc=1, stderr="immutable release rejects upload")
            source = Path(args[4])
            if source.name == self.fail_upload_once:
                self.fail_upload_once = None
                return self._result(rc=1, stderr="temporary upload interruption")
            if source.name != self.omit_uploaded_asset:
                self.release_assets.add(source.name)
            return self._result()
        if args[:3] == ["gh", "release", "edit"]:
            assert "--draft=false" in args
            assert not self.published
            assert self.release_assets == set(self.expected)
            self.published = True
            self.immutable = self.immutable_releases_enabled is True
            return self._result()
        if args[:3] == ["gh", "release", "download"]:
            name = args[args.index("--pattern") + 1]
            output_dir = Path(args[args.index("--dir") + 1])
            output_dir.mkdir(parents=True, exist_ok=True)
            source = Path(str(self.expected[name]["path"]))
            data = source.read_bytes()
            if self.corrupt_download == name:
                data += b"drift"
            (output_dir / name).write_bytes(data)
            return self._result()
        raise AssertionError(f"unexpected fake command: {args!r}")

    def mutations(self) -> list[tuple[str, ...]]:
        prefixes = {
            ("git", "push"),
            ("git", "tag"),
            ("gh", "release", "create"),
            ("gh", "release", "upload"),
            ("gh", "release", "edit"),
        }
        return [
            call
            for call in self.calls
            if any(call[: len(prefix)] == prefix for prefix in prefixes)
        ]


def _invoke(
    tmp_path: Path,
    inputs: dict[str, Path],
    runner: FakeRunner,
    *,
    apply: bool = True,
    confirmation: str | None = release_226_finalize.APPLY_CONFIRMATION,
) -> dict[str, object]:
    return release_226_finalize.finalize_git_github(
        prepared_manifest_path=inputs["prepared"],
        feed_readback_path=inputs["feed"],
        canary_path=inputs["canary"],
        floor_path=inputs["floor"],
        checkout_path=tmp_path,
        output_dir=tmp_path / "finalize-output",
        runner=runner,
        apply=apply,
        confirmation=confirmation,
    )


def test_dry_run_preflights_everything_without_writes_or_output(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(inputs["prepared"])

    result = _invoke(tmp_path, inputs, runner, apply=False, confirmation=None)

    assert result["mode"] == "dry-run"
    assert result["ready"] is True
    assert result["remote_writes"] is False
    assert runner.mutations() == []
    assert not (tmp_path / "finalize-output").exists()


@pytest.mark.parametrize("enabled", [False, None, "true", 1])
def test_repository_must_enable_immutable_releases_before_any_write(
    tmp_path: Path, enabled: object
) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(inputs["prepared"], immutable_releases_enabled=enabled)

    with pytest.raises(ValueError, match="immutable releases must be enabled"):
        _invoke(tmp_path, inputs, runner)

    assert runner.mutations() == []
    assert not (tmp_path / "finalize-output").exists()


def test_apply_creates_main_tag_release_and_tail_accepted_receipts(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(inputs["prepared"])

    result = _invoke(tmp_path, inputs, runner)

    assert result["terminal_status"] == "passed"
    mutations = runner.mutations()
    assert mutations[0][:2] == ("git", "push")
    assert any(call[:3] == ("git", "tag", "--annotate") for call in mutations)
    assert any(call[:3] == ("gh", "release", "create") for call in mutations)
    create = next(call for call in mutations if call[:3] == ("gh", "release", "create"))
    assert "--draft" in create
    assert runner.published is True
    assert runner.immutable is True
    assert runner.release_assets == set(runner.expected)
    output = tmp_path / "finalize-output"
    finalized = release_226_tail.finalize_release(
        prepared_manifest_path=inputs["prepared"],
        feed_readback_path=inputs["feed"],
        canary_path=inputs["canary"],
        floor_path=inputs["floor"],
        main_path=output / "main-readback.json",
        tag_path=output / "tag-readback.json",
        github_release_path=output / "github-release-readback.json",
    )
    assert finalized["ready"] is True


def test_resume_uploads_only_missing_assets_without_clobber(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    probe = FakeRunner(inputs["prepared"])
    existing = {next(iter(probe.expected))}
    runner = FakeRunner(
        inputs["prepared"],
        remote_main=H,
        local_tag=True,
        remote_tag_target=H,
        release_exists=True,
        release_assets=existing,
        published=False,
    )

    _invoke(tmp_path, inputs, runner)

    uploads = [call for call in runner.calls if call[:3] == ("gh", "release", "upload")]
    assert {Path(call[4]).name for call in uploads} == set(runner.expected) - existing
    assert all("--clobber" not in call for call in uploads)
    assert not any(call[:2] == ("git", "push") for call in runner.calls)
    assert not any(call[:3] == ("git", "tag", "--annotate") for call in runner.calls)


def test_interrupted_draft_upload_resumes_without_replacing_existing_assets(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(inputs["prepared"])
    runner.fail_upload_once = list(runner.expected)[1]

    with pytest.raises(ValueError, match="GitHub asset upload"):
        _invoke(tmp_path, inputs, runner)

    assert runner.release_exists is True
    assert runner.published is False
    assert len(runner.release_assets) == 1
    present = set(runner.release_assets)
    first_run_calls = len(runner.calls)

    result = _invoke(tmp_path, inputs, runner)

    assert result["terminal_status"] == "passed"
    resumed = runner.calls[first_run_calls:]
    uploads = [call for call in resumed if call[:3] == ("gh", "release", "upload")]
    assert {Path(call[4]).name for call in uploads} == set(runner.expected) - present
    assert not any(call[:3] == ("gh", "release", "create") for call in resumed)


def test_complete_draft_can_publish_without_reuploading_assets(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(
        inputs["prepared"],
        remote_main=H,
        local_tag=True,
        remote_tag_target=H,
        release_exists=True,
        published=False,
    )
    runner.release_assets = set(runner.expected)

    result = _invoke(tmp_path, inputs, runner)

    assert result["terminal_status"] == "passed"
    assert [call[:3] for call in runner.mutations()] == [("gh", "release", "edit")]


def test_complete_published_immutable_release_only_recovers_receipts(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(
        inputs["prepared"],
        remote_main=H,
        local_tag=True,
        remote_tag_target=H,
        release_exists=True,
        immutable=True,
    )
    runner.release_assets = set(runner.expected)

    result = _invoke(tmp_path, inputs, runner)

    assert result["terminal_status"] == "passed"
    assert result["remote_writes"] is False
    assert runner.mutations() == []


def test_incomplete_draft_readback_cannot_be_published(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(inputs["prepared"])
    runner.omit_uploaded_asset = next(iter(runner.expected))

    with pytest.raises(ValueError, match="complete exact draft"):
        _invoke(tmp_path, inputs, runner)

    assert runner.published is False
    assert not any(call[:3] == ("gh", "release", "edit") for call in runner.calls)
    assert not (tmp_path / "finalize-output").exists()


@pytest.mark.parametrize("case", ["bad-floor", "bad-main", "bad-tag", "bad-release"])
def test_drift_fails_closed_before_any_remote_write(tmp_path: Path, case: str) -> None:
    inputs = _build_inputs(tmp_path)
    if case == "bad-floor":
        payload = json.loads(inputs["floor"].read_text())
        payload["requested"] = "9.9.9"
        _write_json(inputs["floor"], payload)
        runner = FakeRunner(inputs["prepared"])
    elif case == "bad-main":
        runner = FakeRunner(inputs["prepared"], ancestor=False)
    elif case == "bad-tag":
        runner = FakeRunner(inputs["prepared"], remote_tag_target="8" * 40)
    else:
        runner = FakeRunner(
            inputs["prepared"],
            release_exists=True,
            release_extra_asset=True,
        )

    with pytest.raises(ValueError):
        _invoke(tmp_path, inputs, runner)

    assert runner.mutations() == []
    if case == "bad-floor":
        assert runner.calls == []


def test_immutable_partial_release_is_not_resumable(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(
        inputs["prepared"],
        remote_main=H,
        local_tag=True,
        remote_tag_target=H,
        release_exists=True,
        release_assets=set(),
        immutable=True,
    )

    with pytest.raises(ValueError, match="immutable"):
        _invoke(tmp_path, inputs, runner)

    assert runner.mutations() == []


def test_published_nonimmutable_release_is_not_a_resumable_state(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(
        inputs["prepared"],
        remote_main=H,
        local_tag=True,
        remote_tag_target=H,
        release_exists=True,
        published=True,
    )

    with pytest.raises(ValueError, match="immutable"):
        _invoke(tmp_path, inputs, runner)

    assert runner.mutations() == []


def test_wrong_confirmation_and_existing_receipt_fail_before_writes(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(inputs["prepared"])
    with pytest.raises(ValueError, match="exact confirmation"):
        _invoke(tmp_path, inputs, runner, confirmation="yes")
    assert runner.mutations() == []

    output = tmp_path / "finalize-output"
    output.mkdir()
    (output / "main-readback.json").write_text("do not overwrite", encoding="utf-8")
    runner = FakeRunner(inputs["prepared"])
    with pytest.raises(ValueError, match="already exists"):
        _invoke(tmp_path, inputs, runner)
    assert runner.mutations() == []


def test_download_hash_drift_fails_without_claiming_receipts(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    probe = FakeRunner(inputs["prepared"])
    corrupt = next(iter(probe.expected))
    runner = FakeRunner(inputs["prepared"], corrupt_download=corrupt)

    with pytest.raises(ValueError, match="downloaded GitHub asset"):
        _invoke(tmp_path, inputs, runner)

    output = tmp_path / "finalize-output"
    assert not (output / "main-readback.json").exists()
    assert not (output / "tag-readback.json").exists()
    assert not (output / "github-release-readback.json").exists()


def test_auth_failure_is_sanitized_and_has_no_writes(tmp_path: Path) -> None:
    inputs = _build_inputs(tmp_path)
    runner = FakeRunner(inputs["prepared"], authenticated=False)

    with pytest.raises(ValueError) as raised:
        _invoke(tmp_path, inputs, runner)

    assert "secret-token-material" not in str(raised.value)
    assert runner.mutations() == []
