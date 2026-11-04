from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "scripts" / "release_226_tail.py"
VERSION = "2.4.6"
PREVIOUS_VERSION = "2.4.5"
COMMIT = "a" * 40
TREE = "b" * 40
SIGNER = "C" * 40
DESTINATION = {
    "provider": "tencent-cos",
    "environment": "production",
    "bucket": "costflow-1443255891",
    "region": "ap-shanghai",
    "prefix": "costflow/velopack",
}


def _load_module():
    spec = importlib.util.spec_from_file_location("release_226_tail", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _write_json(path: Path, payload: dict[str, Any]) -> Path:
    path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _package_bytes(executable: bytes) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        package.writestr(zipfile.ZipInfo("lib/app/CostFlow.exe"), executable)
    return output.getvalue()


def _shipping_canary_payload(
    tmp_path: Path, manifest: dict[str, Any], *, route: str = "full_fallback"
) -> dict[str, Any]:
    """File-backed external-runner fixture shared by release-tail consumers."""

    from scripts import release_226_canary

    packages = {item["label"]: item for item in manifest["assets"]}
    full = packages["full_nupkg"]
    delta = packages["delta_nupkg"]
    root = tmp_path / f"attended-canary-{route}"
    evidence_dir = root / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    full_name = f"CostFlow-{VERSION}-full.nupkg" if route == "delta" else full["name"]
    downloaded = delta if route == "delta" else full
    destination = manifest["destination"]
    url = f"https://{destination['bucket']}.cos.{destination['region']}.myqcloud.com/{destination['prefix']}"
    messages = [f"vp_download START url={url} out=C:\\SandboxTemp\\costflow_velopack_fixture prefer_delta=True"]
    if route == "delta":
        messages.extend([
            f"vp_download delta got {delta['name']}; patch base={PREVIOUS_VERSION} → reconstruct full",
            f"vp_download DONE (delta→recon full) {full_name} size={full['bytes']} base={PREVIOUS_VERSION}",
        ])
    else:
        messages.extend([
            "vp_download delta attempt failed → full fallback: network interruption",
            f"vp_download direct full asset {full_name}",
        ])
    messages.extend([
        "on_finished installing_shown (manual)",
        "on_finished sync_done (manual)",
        f"vp_spawn_apply Popen waitPid=123 silent=False norestart=False elevated=False pkg={full_name}",
        "on_finished apply_spawned (manual)",
        "on_finished os_exit (manual)",
    ])
    update_log = evidence_dir / "client-update.log"
    update_log.write_text("".join(f"2026-09-03T00:04:{index:02d} pid=123 {message}\n" for index, message in enumerate(messages)), encoding="utf-8")
    native_log = evidence_dir / "client-velopack.log"
    native_log.write_text("native shipping updater apply log\n", encoding="utf-8")

    def image_identity(package: dict[str, Any]) -> dict[str, Any]:
        with zipfile.ZipFile(package["path"]) as archive:
            executable = archive.read("lib/app/CostFlow.exe")
        return {
            "bytes": len(executable), "sha256": _sha256_bytes(executable),
            "authenticode_status": "Valid", "signer_thumbprint": manifest["signer_thumbprint"],
        }

    runner = {
        "schema": "costflow.product_recovery_canary_runner.v1",
        "terminal_status": "passed", "execution_boundary": "windows-sandbox",
        "test_root": str(root.resolve()), "isolated_root": True,
        "baseline_installed_version": PREVIOUS_VERSION, "installed_release_version": VERSION,
        "feed_sha256": manifest["feed"]["sha256"],
        "downloaded_package": {field: downloaded[field] for field in ("name", "bytes", "sha256")},
        "installed_image": {**image_identity(full), "process_id": 124},
        "baseline_setup": {
            "name": release_226_canary.BASELINE_SETUP_NAME,
            "bytes": release_226_canary.BASELINE_SETUP_BYTES,
            "sha256": release_226_canary.BASELINE_SETUP_SHA256,
            "source_sha256_after": release_226_canary.BASELINE_SETUP_SHA256,
            "authenticode_status": "Valid", "signer_thumbprint": manifest["signer_thumbprint"],
        },
        "cache_bypassed": True, "update_applied": True, "self_test_ok": True,
        "gui_started": True, "second_launch_ok": True, "processes_terminated": True,
        "shipping_update": {
            "entry": "signed_installed_client_gui", "logs_absent_before_baseline_install": True,
            "baseline_process_exited": True, "candidate_auto_restarted": True,
            "baseline_pid": 123, "apply_pid": 125, "candidate_parent_pid": 125, "candidate_pid": 124,
            "baseline_image": image_identity(manifest["baseline"]),
            "applied_package": {"name": full_name, "bytes": full["bytes"], "sha256": full["sha256"]},
            **{label: {"path": str(path.resolve()), "bytes": path.stat().st_size, "sha256": _sha256(path)} for label, path in (("update_log", update_log), ("velopack_log", native_log))},
        },
    }
    return {
        "schema": "costflow.product_recovery_canary.v1", "ready": True, "terminal_status": "passed",
        "release_version": VERSION, "previous_release_version": PREVIOUS_VERSION,
        "installed_release_version": VERSION, "binding": manifest["binding"],
        "asset_set_sha256": manifest["asset_set_sha256"], "feed_sha256": manifest["feed"]["sha256"],
        "downloaded_package_sha256": downloaded["sha256"], "update_applied": True,
        "self_test_ok": True, "second_launch_ok": True, "cache_bypassed": True,
        "verified_at": "2026-09-03T00:05:00Z", "execution_boundary": "windows-sandbox",
        "test_root": str(root.resolve()), "runner_evidence": runner,
    }


def _binding(source_archive: Path) -> dict[str, str]:
    return {
        "commit": COMMIT,
        "tree": TREE,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
    }


def _asset_set_sha256(assets: list[dict[str, Any]]) -> str:
    identity = [
        {
            "label": item["label"],
            "name": Path(item["path"]).name,
            "bytes": item["bytes"],
            "sha256": item["sha256"],
        }
        for item in assets
    ]
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return _sha256_bytes(encoded)


def _feed_row(
    *,
    version: str,
    package_type: str,
    name: str,
    content: bytes,
) -> dict[str, Any]:
    return {
        "PackageId": "CostFlow",
        "Version": version,
        "Type": package_type,
        "FileName": name,
        "SHA1": hashlib.sha1(content).hexdigest().upper(),  # noqa: S324
        "SHA256": _sha256_bytes(content).upper(),
        "Size": len(content),
    }


def _release_inputs(tmp_path: Path, *, version=VERSION, previous_version=PREVIOUS_VERSION) -> dict[str, Any]:
    source_archive = tmp_path / f"CostFlow-{version}-source.zip"
    source_archive.write_bytes(f"source archive {version}".encode())
    full_gate = tmp_path / "quality-gate.json"
    _write_json(full_gate, {"schema": "costflow.quality_gate.v2", "terminal_status": "passed"})

    baseline_bytes = _package_bytes(f"baseline-full-{previous_version}".encode())
    full_bytes = _package_bytes(f"full-{version}".encode())
    delta_bytes = f"delta-{version}".encode()
    remote_baseline_name = (
        f"CostFlow-{previous_version}-{_sha256_bytes(baseline_bytes)[:12]}-full.nupkg"
    )
    full_name = f"CostFlow-{version}-{_sha256_bytes(full_bytes)[:12]}-full.nupkg"
    delta_name = f"CostFlow-{version}-{_sha256_bytes(delta_bytes)[:12]}-delta.nupkg"
    previous_feed_payload = {
        "Assets": [
            _feed_row(
                version=previous_version,
                package_type="Full",
                name=remote_baseline_name,
                content=baseline_bytes,
            )
        ]
    }
    previous_feed = (
        json.dumps(previous_feed_payload, separators=(",", ":")) + "\n"
    ).encode()
    feed_bytes = (
        json.dumps(
            {
                "Assets": [
                    _feed_row(
                        version=version,
                        package_type="Full",
                        name=full_name,
                        content=full_bytes,
                    ),
                    _feed_row(
                        version=version,
                        package_type="Delta",
                        name=delta_name,
                        content=delta_bytes,
                    ),
                    *previous_feed_payload["Assets"],
                ]
            },
            separators=(",", ":"),
        )
        + "\n"
    ).encode()
    asset_specs = [
        ("setup", f"CostFlow-win-Setup-{version}.exe", f"setup-{version}".encode()),
        ("portable", f"CostFlow-win-Portable-{version}.zip", f"portable-{version}".encode()),
        ("full_setup", f"CostFlow-Full-Setup-{version}.exe", f"full-setup-{version}".encode()),
        ("baseline_full_nupkg", f"CostFlow-{previous_version}-full.nupkg", baseline_bytes),
        ("full_nupkg", full_name, full_bytes),
        ("delta_nupkg", delta_name, delta_bytes),
        ("feed", "releases.win.json", feed_bytes),
    ]
    assets: list[dict[str, Any]] = []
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

    binding = _binding(source_archive)
    previous_feed_path = tmp_path / "releases.win.previous.json"
    previous_feed_path.write_bytes(previous_feed)
    signed_build = _write_json(
        tmp_path / f"signed-build-{version}.json",
        {
            "schema": "costflow.product_recovery_signed_build.v1",
            "ready": True,
            "release_version": version,
            "binding": binding,
            "signer_thumbprint": SIGNER,
            "full_gate": {
                "status": "passed",
                "path": str(full_gate.resolve()),
                "sha256": _sha256(full_gate),
            },
            "previous_feed": {
                "path": str(previous_feed_path.resolve()),
                "bytes": previous_feed_path.stat().st_size,
                "sha256": _sha256(previous_feed_path),
            },
            "assets": assets,
            "remote_writes": False,
            "pfx_used": False,
        },
    )
    asset_set_sha256 = _asset_set_sha256(assets)
    evidence_paths: dict[str, Path] = {}
    for evidence_type in ("deploy", "smoke"):
        payload: dict[str, Any] = {
            "schema": f"costflow.product_recovery_{evidence_type}.v1",
            "ready": True,
            "terminal_status": "passed",
            "release_version": version,
            "binding": binding,
            "asset_set_sha256": asset_set_sha256,
        }
        evidence_paths[evidence_type] = _write_json(tmp_path / f"{evidence_type}.json", payload)
    evidence_paths["feed_baseline"] = _write_json(
        tmp_path / "feed-baseline.json",
        {
            "schema": "costflow.product_recovery_feed_baseline.v1",
            "ready": True,
            "terminal_status": "passed",
            "release_version": version,
            "previous_release_version": previous_version,
            "binding": binding,
            "asset_set_sha256": asset_set_sha256,
            "destination": DESTINATION,
            "remote_key": "costflow/velopack/releases.win.json",
            "feed_bytes": len(previous_feed),
            "feed_sha256": _sha256_bytes(previous_feed),
            "cache_bypassed": True,
            "verified_at": "2026-09-03T00:00:00Z",
            "baseline_full_nupkg": {
                "name": remote_baseline_name,
                "remote_key": f"costflow/velopack/{remote_baseline_name}",
                "bytes": len(baseline_bytes),
                "sha256": _sha256_bytes(baseline_bytes),
                "cache_bypassed": True,
                "verified_at": "2026-09-03T00:00:01Z",
            },
            "remote_writes": False,
        },
    )
    return {
        "source_archive": source_archive,
        "assets": assets,
        "binding": binding,
        "asset_set_sha256": asset_set_sha256,
        "previous_feed": previous_feed,
        "previous_feed_path": previous_feed_path,
        "signed_build": signed_build,
        **evidence_paths,
    }


def _prepare(
    tmp_path: Path, *, full_gate: dict[str, Any] | None = None
) -> tuple[Any, dict[str, Any], Path, dict[str, Any]]:
    module = _load_module()
    inputs = _release_inputs(tmp_path)
    if full_gate is not None:
        signed = json.loads(inputs["signed_build"].read_text(encoding="utf-8"))
        signed["full_gate"] = full_gate
        _write_json(inputs["signed_build"], signed)
    output = tmp_path / "promotion-prepared-2.4.6.json"
    manifest = module.prepare_promotion(
        signed_build_path=inputs["signed_build"],
        deploy_path=inputs["deploy"],
        smoke_path=inputs["smoke"],
        feed_baseline_path=inputs["feed_baseline"],
        output_path=output,
    )
    return module, inputs, output, manifest


class FakeObjectStore:
    def __init__(self, initial: dict[str, bytes] | None = None) -> None:
        self.objects = dict(initial or {})
        self.uploads: list[str] = []
        self.inspections: list[str] = []
        self.readbacks: list[tuple[str, bool]] = []
        self.locks: dict[str, dict[str, Any]] = {}
        self.lock_events: list[str] = []

    def acquire_lock(self, key: str, owner: Mapping[str, Any]) -> None:
        self.lock_events.append("acquire")
        if key in self.locks:
            raise RuntimeError("promotion lock already exists")
        self.locks[key] = dict(owner)

    def assert_lock_owned(self, key: str, owner: Mapping[str, Any]) -> None:
        if self.locks.get(key) != dict(owner):
            raise RuntimeError("promotion lock ownership lost")

    def release_lock(self, key: str, owner: Mapping[str, Any]) -> None:
        self.assert_lock_owned(key, owner)
        self.lock_events.append("release")
        del self.locks[key]

    def inspect(self, key: str) -> dict[str, Any] | None:
        self.inspections.append(key)
        value = self.objects.get(key)
        if value is None:
            return None
        return {"bytes": len(value), "sha256": _sha256_bytes(value)}

    def upload_if_unchanged(
        self,
        source: Path,
        key: str,
        *,
        expected_remote_sha256: str | None,
    ) -> None:
        current = self.objects.get(key)
        current_sha = _sha256_bytes(current) if current is not None else None
        if current_sha != expected_remote_sha256:
            raise RuntimeError("conditional upload rejected")
        self.objects[key] = source.read_bytes()
        self.uploads.append(key)

    def readback(self, key: str, *, cache_bypass: bool) -> dict[str, Any]:
        self.readbacks.append((key, cache_bypass))
        value = self.objects[key]
        return {
            "bytes": len(value),
            "sha256": _sha256_bytes(value),
            "cache_bypassed": cache_bypass,
            "public_url_origin": (
                "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com"
            ),
            "cache_control": (
                "no-cache, no-store, max-age=0"
                if key.endswith("/releases.win.json")
                else "public, max-age=31536000, immutable"
            ),
            "verified_at": "2026-09-03T00:00:00Z",
        }


def test_prepare_is_strictly_bound_to_226_and_feed_last(tmp_path: Path) -> None:
    module, inputs, prepared_path, manifest = _prepare(tmp_path)

    assert manifest["schema"] == "costflow.product_recovery_promotion.v1"
    assert manifest["release_version"] == VERSION
    assert manifest["binding"] == inputs["binding"]
    assert manifest["asset_set_sha256"] == inputs["asset_set_sha256"]
    assert manifest["evidence"]["feed_baseline"]["previous_release_version"] == PREVIOUS_VERSION
    assert manifest["destination"] == DESTINATION
    assert manifest["expected_previous_feed_sha256"] == _sha256_bytes(inputs["previous_feed"])
    assert "canary" not in manifest["evidence"]
    assert manifest["upload_order"][-1] == "releases.win.json"
    assert "CostFlow-2.4.5-full.nupkg" not in manifest["upload_order"]
    assert manifest["remote_writes"] is False
    assert module.load_prepared_manifest(prepared_path) == manifest


def test_explicit_2415_promotion_and_249_restore_keep_original_guards(tmp_path: Path) -> None:
    module = _load_module()
    module.select_release_version("2.4.15")
    inputs = _release_inputs(tmp_path, version="2.4.15", previous_version="2.4.9")
    prepared = tmp_path / "prepared-2415.json"
    manifest = module.prepare_promotion(signed_build_path=inputs["signed_build"],
        deploy_path=inputs["deploy"], smoke_path=inputs["smoke"],
        feed_baseline_path=inputs["feed_baseline"], output_path=prepared)
    feed_key = "costflow/velopack/releases.win.json"
    baseline = json.loads(inputs["feed_baseline"].read_text())["baseline_full_nupkg"]
    local_baseline = next(item for item in inputs["assets"] if item["label"] == "baseline_full_nupkg")
    store = FakeObjectStore({feed_key: inputs["previous_feed"],
                            baseline["remote_key"]: Path(local_baseline["path"]).read_bytes()})
    with pytest.raises(ValueError, match="confirmation"):
        module.promote_assets(prepared, object_store=store, apply=True,
            confirmation="PROMOTE COSTFLOW 2.4.6 FEED LAST", output_path=tmp_path / "wrong.json")
    assert not store.uploads and not store.locks
    receipt = module.promote_assets(prepared, object_store=store, apply=True,
        confirmation="PROMOTE COSTFLOW 2.4.15 FEED LAST", output_path=tmp_path / "promoted.json")
    assert receipt["ready"] and receipt["release_version"] == "2.4.15"
    assert store.uploads == ["costflow/velopack/" + name for name in manifest["upload_order"]]
    assert store.uploads[-1] == feed_key and not store.locks
    assert all("2.4.9" not in key for key in store.uploads)
    restored = module.restore_previous_feed(prepared, object_store=store, apply=True,
        confirmation="RESTORE COSTFLOW 2.4.9 FEED", output_path=tmp_path / "restored.json")
    assert restored["ready"] and restored["restored_version"] == "2.4.9"
    assert store.objects[feed_key] == inputs["previous_feed"] and not store.locks


def test_current_client_promotion_version_is_explicit_and_does_not_finalize(tmp_path: Path) -> None:
    module = _load_module()
    with pytest.raises(ValueError, match="not explicitly supported"):
        module.select_release_version("2.4.16")
    args = ["--release-version", "2.4.15", "finalize"]
    for flag in ("prepared-manifest", "feed-readback", "canary", "floor", "main-readback",
                 "tag-readback", "github-release-readback", "json-out"):
        args.extend(["--" + flag, str(tmp_path / (flag + ".json"))])
    with pytest.raises(ValueError, match="does not authorize"):
        module.main(args)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("invalid", [None, "source", "failure", "missing_node", "skip", "exit", "scope",
                                     "junit_rewrite", "junit_descriptor_path", "missing_junit"])
def test_2415_consumes_exact_scoped_gate_without_waiver(tmp_path: Path, invalid) -> None:
    from scripts.phase7s_pytest_lanes import scope_definition_hash

    module = _load_module()
    module.select_release_version("2.4.15")
    inputs = _release_inputs(tmp_path, version="2.4.15", previous_version="2.4.9")
    selection = {"scope": "standard-names", "definition_sha256": scope_definition_hash(), "lanes": {}}
    lanes = []
    for letter in "abc":
        node = f"tests/test_{letter}.py::test_original"
        selection["lanes"][letter] = {"selected": [node]}
        junit = tmp_path / f"{letter}.xml"
        junit.write_text(f'<testsuite tests="1" failures="0" errors="0" skipped="0">'
                         f'<testcase classname="tests.test_{letter}" name="test_original"/></testsuite>')
        lanes.append({"lane": letter.upper(), "ready": True, "exit_code": 0, "execution_exit_code": 0,
                      "counts": {"tests": 1, "failures": 0, "errors": 0, "skipped": 0}, "junit": str(junit)})
    if invalid == "missing_node":
        selection["lanes"]["c"]["selected"].append("tests/test_c.py::test_missing")
    for key in ("failure", "skip"):
        if invalid == key:
            attribute = "failures" if key == "failure" else "skipped"
            path = Path(lanes[-1]["junit"])
            path.write_text(path.read_text().replace(f'{attribute}="0"', f'{attribute}="1"'))
            lanes[-1]["counts"][attribute] = 1
    if invalid == "exit":
        lanes[-1]["execution_exit_code"] = 1
    selection_path = _write_json(tmp_path / "selection.json", selection)
    summary_path = _write_json(tmp_path / "lanes.json", {"ready": True, "validation_scope": "standard-names",
        "selected": ["a", "b", "c"], "scope_definition_sha256": scope_definition_hash(),
        "scope_selection_sha256": _sha256(selection_path), "postgres_binding_mode": "explicit_dsn", "lanes": lanes})
    ruff_path = _write_json(tmp_path / "ruff.json", {"schema": "costflow.touched_ruff.v1", "ready": True,
                                                  "head_commit": COMMIT, "new_diagnostic_count": 0})
    actual = {"schema": "costflow.quality_gate.v2", "terminal_status": "passed", "aggregate_exit_code": 0,
        "tracked_worktree_clean": True, "source_commit": "c" * 40 if invalid == "source" else COMMIT,
        "source_tree": TREE, "validation_scope": "standard-names", "whole_product_qualified": False,
        "postgres_required": True, "postgres_binding_mode": "explicit_dsn",
        "sections": [{"name": name, "gating": True, "passed": True}
                     for name in ("compile", "pytest", "postgres_contract", "ruff", "generated_docs")],
        "scope_definition_sha256": scope_definition_hash(),
        "scope_selection": module._file_descriptor(selection_path), "pytest_summary": module._file_descriptor(summary_path),
        "touched_source_ruff": module._file_descriptor(ruff_path),
        "junit": [module._file_descriptor(Path(lane["junit"])) for lane in lanes]}
    if invalid == "junit_descriptor_path":
        actual["junit"][-1] = actual["junit"][0]
    elif invalid == "missing_junit":
        actual.pop("junit")
    path = _write_json(tmp_path / "quality-gate.json", actual)
    signed = json.loads(inputs["signed_build"].read_text())
    signed["full_gate"] = {"status": "passed_standard_name_scope", "validation_scope": "full" if invalid == "scope" else "standard-names",
                           "whole_product_qualified": False, "path": str(path), "sha256": _sha256(path)}
    _write_json(inputs["signed_build"], signed)
    if invalid == "junit_rewrite":
        junit = Path(lanes[-1]["junit"])
        junit.write_text(junit.read_text() + "\n")  # Same nodes/counts; changed bound bytes.
    if invalid:
        with pytest.raises(ValueError):
            module._validate_signed_build(inputs["signed_build"])
    else:
        descriptor, *_ = module._validate_signed_build(inputs["signed_build"])
        assert descriptor["full_gate"]["status"] == "passed_standard_name_scope"
        assert descriptor["full_gate"]["whole_product_qualified"] is False


def test_prepare_rejects_a_staging_or_incomplete_destination(tmp_path: Path) -> None:
    module = _load_module()
    inputs = _release_inputs(tmp_path)
    baseline = json.loads(inputs["feed_baseline"].read_text(encoding="utf-8"))
    baseline["destination"]["environment"] = "staging"
    _write_json(inputs["feed_baseline"], baseline)

    with pytest.raises(ValueError, match="production"):
        module.prepare_promotion(
            signed_build_path=inputs["signed_build"],
            deploy_path=inputs["deploy"],
            smoke_path=inputs["smoke"],
            feed_baseline_path=inputs["feed_baseline"],
        )


def test_signed_build_rejects_feed_history_or_content_address_drift(tmp_path: Path) -> None:
    module = _load_module()
    inputs = _release_inputs(tmp_path)
    feed = next(item for item in inputs["assets"] if item["label"] == "feed")
    feed_path = Path(feed["path"])
    payload = json.loads(feed_path.read_text(encoding="utf-8"))
    payload["Assets"][0]["FileName"] = "CostFlow-2.4.6-badbadbadbad-full.nupkg"
    _write_json(feed_path, payload)
    feed["bytes"] = feed_path.stat().st_size
    feed["sha256"] = _sha256(feed_path)
    signed = json.loads(inputs["signed_build"].read_text(encoding="utf-8"))
    signed["assets"] = inputs["assets"]
    _write_json(inputs["signed_build"], signed)

    with pytest.raises(ValueError, match="feed|content-addressed"):
        module._validate_signed_build(inputs["signed_build"])


@pytest.mark.parametrize(
    "full_gate",
    [
        {"status": "failed", "authority": "explicit_product_owner_instruction", "reason": "Owner request"},
        {"status": "skipped", "authority": "explicit_product_owner_instruction", "reason": "Owner request"},
        {"status": "waived", "reason": "Owner request"},
        {"status": "waived", "authority": "agent_decision", "reason": "Owner request"},
        {"status": "waived", "authority": "explicit_product_owner_instruction"},
        {"status": "waived", "authority": "explicit_product_owner_instruction", "reason": "  "},
        {"status": "waived", "authority": "explicit_product_owner_instruction", "reason": 1},
    ],
)
def test_full_gate_waiver_rejects_missing_authority_reason_or_other_status(
    tmp_path: Path, full_gate: dict[str, Any]
) -> None:
    with pytest.raises(ValueError, match="Gate"):
        _prepare(tmp_path, full_gate=full_gate)


@pytest.mark.parametrize("missing", [False, True])
def test_passed_full_gate_still_requires_the_bound_file_hash(tmp_path: Path, missing: bool) -> None:
    module = _load_module()
    inputs = _release_inputs(tmp_path)
    signed = json.loads(inputs["signed_build"].read_text(encoding="utf-8"))
    gate_path = Path(signed["full_gate"]["path"])
    if missing:
        signed["full_gate"]["path"] = str(tmp_path / "absent-gate.json")
        _write_json(inputs["signed_build"], signed)
    else:
        gate_path.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="full Gate evidence changed or is missing"):
        module._validate_signed_build(inputs["signed_build"])


def test_waived_full_gate_does_not_waive_asset_integrity(tmp_path: Path) -> None:
    module, _inputs, prepared_path, manifest = _prepare(
        tmp_path,
        full_gate={
            "status": "waived",
            "authority": "explicit_product_owner_instruction",
            "reason": "Owner explicitly requested focused validation instead of repeating the full gate.",
        },
    )
    Path(manifest["assets"][0]["path"]).write_bytes(b"changed after prepare")
    with pytest.raises(ValueError, match="changed"):
        module.load_prepared_manifest(prepared_path)


def test_prepare_cli_requires_the_feed_baseline_receipt(tmp_path: Path) -> None:
    module = _load_module()
    inputs = _release_inputs(tmp_path)
    output = tmp_path / "promotion-prepared-cli.json"

    assert (
        module.main(
            [
                "prepare",
                "--signed-build",
                str(inputs["signed_build"]),
                "--deploy",
                str(inputs["deploy"]),
                "--smoke",
                str(inputs["smoke"]),
                "--feed-baseline",
                str(inputs["feed_baseline"]),
                "--json-out",
                str(output),
            ]
        )
        == 0
    )
    assert json.loads(output.read_text(encoding="utf-8"))["evidence"]["feed_baseline"]


@pytest.mark.parametrize(
    ("target", "value"),
    [
        ("signed_schema", "costflow.signed_build.v1"),
        ("signed_version", "2.4.5"),
        ("deploy_commit", "d" * 40),
        ("smoke_tree", "e" * 40),
        ("feed_baseline_archive", "f" * 64),
        ("feed_baseline_asset_set", "0" * 64),
        ("feed_baseline_cache", False),
        ("feed_baseline_verified_at", " "),
    ],
)
def test_prepare_rejects_wrong_schema_version_or_phase_binding(
    tmp_path: Path, target: str, value: Any
) -> None:
    module = _load_module()
    inputs = _release_inputs(tmp_path)
    path_key, field = {
        "signed_schema": ("signed_build", "schema"),
        "signed_version": ("signed_build", "release_version"),
        "deploy_commit": ("deploy", "binding.commit"),
        "smoke_tree": ("smoke", "binding.tree"),
        "feed_baseline_archive": ("feed_baseline", "binding.source_archive_sha256"),
        "feed_baseline_asset_set": ("feed_baseline", "asset_set_sha256"),
        "feed_baseline_cache": ("feed_baseline", "cache_bypassed"),
        "feed_baseline_verified_at": ("feed_baseline", "verified_at"),
    }[target]
    path = inputs[path_key]
    payload = json.loads(path.read_text(encoding="utf-8"))
    if field.startswith("binding."):
        payload["binding"][field.split(".", 1)[1]] = value
    else:
        payload[field] = value
    _write_json(path, payload)

    with pytest.raises(ValueError):
        module.prepare_promotion(
            signed_build_path=inputs["signed_build"],
            deploy_path=inputs["deploy"],
            smoke_path=inputs["smoke"],
            feed_baseline_path=inputs["feed_baseline"],
        )


def test_prepared_manifest_rejects_local_asset_drift(tmp_path: Path) -> None:
    module, _inputs, prepared_path, manifest = _prepare(tmp_path)
    Path(manifest["assets"][0]["path"]).write_bytes(b"changed after prepare")

    with pytest.raises(ValueError, match="changed"):
        module.load_prepared_manifest(prepared_path)


def test_promote_defaults_to_dry_run_and_requires_explicit_confirmation(
    tmp_path: Path,
) -> None:
    module, inputs, prepared_path, _manifest = _prepare(tmp_path)
    store = FakeObjectStore(
        {"costflow/velopack/releases.win.json": inputs["previous_feed"]}
    )

    dry_run = module.promote_assets(prepared_path, object_store=store)
    assert dry_run["mode"] == "dry-run"
    assert dry_run["remote_writes"] is False
    assert store.uploads == []


def test_promote_rejects_a_prefix_outside_the_prepared_destination(tmp_path: Path) -> None:
    module, inputs, prepared_path, _manifest = _prepare(tmp_path)
    store = FakeObjectStore(
        {"costflow/velopack/releases.win.json": inputs["previous_feed"]}
    )

    with pytest.raises(ValueError, match="prepared production destination"):
        module.promote_assets(
            prepared_path,
            object_store=store,
            prefix="another/channel",
        )

    assert store.inspections == []
    assert store.uploads == []

    with pytest.raises(ValueError, match="confirmation"):
        module.promote_assets(prepared_path, object_store=store, apply=True)
    assert store.uploads == []


def test_promote_cli_defaults_to_dry_run_with_an_injected_store(tmp_path: Path) -> None:
    module, inputs, prepared_path, _manifest = _prepare(tmp_path)
    store = FakeObjectStore(
        {"costflow/velopack/releases.win.json": inputs["previous_feed"]}
    )
    output = tmp_path / "promotion-plan.json"

    assert (
        module.main(
            [
                "promote",
                "--prepared-manifest",
                str(prepared_path),
                "--json-out",
                str(output),
            ],
            object_store=store,
        )
        == 0
    )
    assert json.loads(output.read_text(encoding="utf-8"))["mode"] == "dry-run"
    assert store.uploads == []


def test_target_feed_cannot_precede_missing_target_assets(tmp_path: Path) -> None:
    module, _inputs, prepared_path, manifest = _prepare(tmp_path)
    feed_path = Path(manifest["feed"]["path"])
    store = FakeObjectStore(
        {"costflow/velopack/releases.win.json": feed_path.read_bytes()}
    )

    with pytest.raises(ValueError, match="feed drift"):
        module.promote_assets(
            prepared_path,
            object_store=store,
            apply=True,
            confirmation=module.APPLY_CONFIRMATION,
        )
    assert store.uploads == []


@pytest.mark.parametrize(
    "drift_name",
    [
        "CostFlow-win-Setup-2.4.6.exe",
        "CostFlow-win-Portable-2.4.6.zip",
        "CostFlow-Full-Setup-2.4.6.exe",
        "full_nupkg",
        f"CostFlow-2.4.6-{_sha256_bytes(b'delta-2.4.6')[:12]}-delta.nupkg",
        "releases.win.json",
    ],
)
def test_every_remote_drift_is_rejected_before_the_first_write(
    tmp_path: Path, drift_name: str
) -> None:
    module, inputs, prepared_path, manifest = _prepare(tmp_path)
    if drift_name == "full_nupkg":
        drift_name = next(item["name"] for item in manifest["assets"] if item["label"] == drift_name)
    initial = {"costflow/velopack/releases.win.json": inputs["previous_feed"]}
    initial[f"costflow/velopack/{drift_name}"] = b"same-name wrong bytes"
    store = FakeObjectStore(initial)

    with pytest.raises(ValueError, match="remote .* drift"):
        module.promote_assets(
            prepared_path,
            object_store=store,
            apply=True,
            confirmation=module.APPLY_CONFIRMATION,
        )

    assert store.uploads == []


def test_apply_uses_conditional_writes_readbacks_and_feed_last(tmp_path: Path) -> None:
    module, inputs, prepared_path, manifest = _prepare(tmp_path)
    store = FakeObjectStore(
        {"costflow/velopack/releases.win.json": inputs["previous_feed"]}
    )

    receipt = module.promote_assets(
        prepared_path,
        object_store=store,
        prefix="costflow/velopack",
        apply=True,
        confirmation=module.APPLY_CONFIRMATION,
        output_path=tmp_path / "promotion-success.json",
    )

    expected_order = [f"costflow/velopack/{name}" for name in manifest["upload_order"]]
    assert store.uploads == expected_order
    assert store.uploads[-1] == "costflow/velopack/releases.win.json"
    assert receipt["schema"] == "costflow.product_recovery_feed_readback.v1"
    assert receipt["ready"] is True
    assert receipt["feed_published_last"] is True
    assert receipt["feed_readback"]["cache_bypassed"] is True
    assert [row["remote_key"] for row in receipt["asset_readbacks"]] == expected_order


def test_promotion_competitor_cannot_write_or_expire_an_existing_lock(tmp_path: Path) -> None:
    module, inputs, prepared_path, _manifest = _prepare(tmp_path)
    store = FakeObjectStore({"costflow/velopack/releases.win.json": inputs["previous_feed"]})
    lock_key = "costflow/velopack/release-promotion.lock.json"
    store.locks[lock_key] = {"nonce": "older-owner", "created_at": "1999-01-01T00:00:00Z"}
    before = dict(store.objects)
    with pytest.raises(RuntimeError, match="lock already exists"):
        module.promote_assets(
            prepared_path, object_store=store, apply=True,
            confirmation=module.APPLY_CONFIRMATION, output_path=tmp_path / "receipt.json",
        )
    assert store.objects == before
    assert store.locks[lock_key]["nonce"] == "older-owner"
    assert store.lock_events == ["acquire"]


@pytest.mark.parametrize("failure", ["acquire_unknown", "feed_drift", "readback", "owner_lost", "release_unknown"])
def test_promotion_uncertain_failure_retains_lock_and_never_auto_releases(
    tmp_path: Path, failure: str
) -> None:
    module, inputs, prepared_path, manifest = _prepare(tmp_path)
    feed_key = "costflow/velopack/releases.win.json"
    lock_key = "costflow/velopack/release-promotion.lock.json"
    output = tmp_path / "receipt.json"

    class FaultStore(FakeObjectStore):
        def acquire_lock(self, key: str, owner: Mapping[str, Any]) -> None:
            super().acquire_lock(key, owner)
            assert owner["binding"] == manifest["binding"]
            assert owner["prepared_manifest_sha256"] == _sha256(prepared_path)
            assert owner["destination"] == DESTINATION
            assert owner["previous_feed_sha256"] == _sha256_bytes(inputs["previous_feed"])
            assert "expires_at" not in owner
            if failure == "acquire_unknown":
                raise TimeoutError("unknown create result")
            if failure == "feed_drift":
                self.objects[feed_key] = b"uncooperative feed change"

        def readback(self, key: str, *, cache_bypass: bool) -> dict[str, Any]:
            if failure == "readback":
                raise TimeoutError("unknown payload readback")
            if failure == "owner_lost":
                self.locks[lock_key] = {"nonce": "different-owner"}
            return super().readback(key, cache_bypass=cache_bypass)

        def release_lock(self, key: str, owner: Mapping[str, Any]) -> None:
            assert not output.exists()
            saved = json.loads(Path(str(output) + ".locked.json").read_text(encoding="utf-8"))
            assert saved["ready"] is False
            assert saved["promotion_lock"]["release_state"] == "not_attempted"
            if failure == "release_unknown":
                self.lock_events.append("release-attempted")
                raise TimeoutError("unknown delete result")
            super().release_lock(key, owner)

    store = FaultStore({feed_key: inputs["previous_feed"]})
    with pytest.raises((TimeoutError, RuntimeError, ValueError)):
        module.promote_assets(
            prepared_path, object_store=store, apply=True,
            confirmation=module.APPLY_CONFIRMATION, output_path=output,
        )
    assert lock_key in store.locks
    assert "release" not in store.lock_events
    if failure != "release_unknown":
        assert feed_key not in store.uploads
        assert not output.exists()
    else:
        assert store.lock_events == ["acquire", "release-attempted"]
        assert not output.exists()
        assert Path(str(output) + ".locked.json").is_file()


def test_promotion_releases_only_after_durable_success_and_dry_run_never_locks(tmp_path: Path) -> None:
    module, inputs, prepared_path, _manifest = _prepare(tmp_path)
    output = tmp_path / "receipt.json"

    class ObservedStore(FakeObjectStore):
        def release_lock(self, key: str, owner: Mapping[str, Any]) -> None:
            assert not output.exists()
            receipt = json.loads(Path(str(output) + ".locked.json").read_text(encoding="utf-8"))
            assert receipt["ready"] is False
            assert receipt["feed_readback"]["sha256"] == owner["target_feed_sha256"]
            assert receipt["promotion_lock"]["owner"] == dict(owner)
            super().release_lock(key, owner)

    store = ObservedStore({"costflow/velopack/releases.win.json": inputs["previous_feed"]})
    module.promote_assets(prepared_path, object_store=store)
    assert store.lock_events == []
    assert store.uploads == []
    result = module.promote_assets(
        prepared_path, object_store=store, apply=True,
        confirmation=module.APPLY_CONFIRMATION, output_path=output,
    )
    assert store.lock_events == ["acquire", "release"]
    assert store.locks == {}
    assert result == json.loads(output.read_text(encoding="utf-8"))
    assert result["ready"] is True
    assert result["promotion_lock"]["release_state"] == "released"


def _finalize_inputs(
    tmp_path: Path,
    *,
    full_gate: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, Any], dict[str, Path], Path]:
    module, inputs, prepared_path, manifest = _prepare(tmp_path, full_gate=full_gate)
    store = FakeObjectStore(
        {"costflow/velopack/releases.win.json": inputs["previous_feed"]}
    )
    feed = module.promote_assets(
        prepared_path,
        object_store=store,
        apply=True,
        confirmation=module.APPLY_CONFIRMATION,
        output_path=tmp_path / "persisted-promotion.json",
    )
    paths: dict[str, Path] = {
        "feed": _write_json(tmp_path / "feed-readback.json", feed),
        "canary": _write_json(
            tmp_path / "canary.json",
            _shipping_canary_payload(tmp_path, manifest),
        ),
    }
    common = {
        "ready": True,
        "release_version": VERSION,
        "binding": inputs["binding"],
        "asset_set_sha256": inputs["asset_set_sha256"],
    }
    paths["floor"] = _write_json(
        tmp_path / "floor.json",
        {
            **common,
            "schema": "costflow.product_recovery_floor.v1",
            "before": PREVIOUS_VERSION,
            "requested": VERSION,
            "remote_env_readback": VERSION,
            "business_api_readback": VERSION,
            "changed_after_feed_readback": True,
            "changed_after_canary": True,
            "service_restart_readback": True,
            "feed_sha256": manifest["feed"]["sha256"],
            "post_promotion_canary": {
                "path": str(paths["canary"].resolve()),
                "bytes": paths["canary"].stat().st_size,
                "sha256": _sha256(paths["canary"]),
            },
        },
    )
    paths["main"] = _write_json(
        tmp_path / "main.json",
        {
            **common,
            "schema": "costflow.product_recovery_main.v1",
            "ref": "refs/heads/main",
            "before_commit": "9" * 40,
            "commit": COMMIT,
            "fast_forward": True,
            "ancestor_verified": True,
        },
    )
    paths["tag"] = _write_json(
        tmp_path / "tag.json",
        {
            **common,
            "schema": "costflow.product_recovery_tag.v1",
            "name": "v2.4.6",
            "target_commit": COMMIT,
            "object_type": "tag",
            "annotated": True,
        },
    )
    github_assets = [
        {
            "name": item["name"],
            "bytes": item["bytes"],
            "sha256": item["sha256"],
        }
        for item in manifest["assets"]
        if item["label"] != "feed"
    ]
    paths["github"] = _write_json(
        tmp_path / "github.json",
        {
            **common,
            "schema": "costflow.product_recovery_github_release.v1",
            "tag": "v2.4.6",
            "target_commit": COMMIT,
            "draft": False,
            "prerelease": False,
            "immutable": True,
            "assets": github_assets,
        },
    )
    return module, inputs, paths, prepared_path


def _finalize(module: Any, paths: dict[str, Path], prepared_path: Path) -> dict[str, Any]:
    return module.finalize_release(
        prepared_manifest_path=prepared_path,
        feed_readback_path=paths["feed"],
        floor_path=paths["floor"],
        canary_path=paths["canary"],
        main_path=paths["main"],
        tag_path=paths["tag"],
        github_release_path=paths["github"],
    )


@pytest.mark.parametrize("waived", [False, True])
def test_finalize_and_terminal_bind_the_complete_release_identity(tmp_path: Path, waived: bool) -> None:
    full_gate = {
        "status": "waived",
        "authority": "explicit_product_owner_instruction",
        "reason": "Owner explicitly requested focused validation instead of repeating the full gate.",
    } if waived else None
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path, full_gate=full_gate)
    finalized = _finalize(module, paths, prepared_path)
    finalized_path = _write_json(tmp_path / "release-finalized.json", finalized)

    assert finalized["schema"] == "costflow.product_recovery_release.v1"
    assert finalized["stage"] == "finalized"
    assert finalized["ready"] is True
    prepared = module.load_prepared_manifest(prepared_path)
    assert finalized["full_gate"] == prepared["signed_build"]["full_gate"]
    assert finalized["full_gate"]["status"] == ("waived" if waived else "passed")
    if waived:
        assert finalized["full_gate"] == full_gate
    terminal = module.terminal_release(
        finalized_path=finalized_path,
        prepared_manifest_path=prepared_path,
        feed_readback_path=paths["feed"],
        floor_path=paths["floor"],
        canary_path=paths["canary"],
        main_path=paths["main"],
        tag_path=paths["tag"],
        github_release_path=paths["github"],
    )
    assert terminal["schema"] == "costflow.product_recovery_release.v1"
    assert terminal["stage"] == "terminal"
    assert terminal["terminal_status"] == "passed"
    assert terminal["full_gate"] == finalized["full_gate"]


def test_finalize_requires_a_post_promotion_update_canary(tmp_path: Path) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    canary = json.loads(paths["canary"].read_text(encoding="utf-8"))
    del canary["installed_release_version"]
    _write_json(paths["canary"], canary)

    with pytest.raises(ValueError, match="post-promotion update canary"):
        _finalize(module, paths, prepared_path)


@pytest.mark.parametrize("ready", [False, True])
def test_finalize_refuses_a_feed_record_before_confirmed_lock_release(tmp_path: Path, ready: bool) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    receipt = json.loads(paths["feed"].read_text(encoding="utf-8"))
    receipt["ready"] = ready
    receipt["promotion_lock"]["release_state"] = "not_attempted"
    _write_json(paths["feed"], receipt)
    with pytest.raises(ValueError, match="not a ready|lock release"):
        _finalize(module, paths, prepared_path)


def test_finalize_rejects_raw_apply_receipt_without_shipping_client_proof(tmp_path: Path) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    canary_payload = json.loads(paths["canary"].read_text(encoding="utf-8"))
    canary_payload.pop("runner_evidence", None)
    _write_json(paths["canary"], canary_payload)

    with pytest.raises(ValueError, match="shipping client"):
        _finalize(module, paths, prepared_path)


@pytest.mark.parametrize("log_name", ["update_log", "velopack_log"])
def test_finalize_rechecks_shipping_client_log_bytes(tmp_path: Path, log_name: str) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    canary_payload = json.loads(paths["canary"].read_text(encoding="utf-8"))
    log = canary_payload["runner_evidence"]["shipping_update"][log_name]
    Path(log["path"]).write_text("replaced after the canary passed\n", encoding="utf-8")

    with pytest.raises(ValueError, match="shipping client.*changed after it was bound"):
        _finalize(module, paths, prepared_path)


def test_finalize_rederives_installed_image_from_signed_full_package(tmp_path: Path) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    canary_payload = json.loads(paths["canary"].read_text(encoding="utf-8"))
    canary_payload["runner_evidence"]["installed_image"]["sha256"] = "0" * 64
    _write_json(paths["canary"], canary_payload)

    with pytest.raises(ValueError, match="installed image differs from the signed full package"):
        _finalize(module, paths, prepared_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("previous_release_version", VERSION),
        ("installed_release_version", PREVIOUS_VERSION),
        ("feed_sha256", "1" * 64),
        ("downloaded_package_sha256", "2" * 64),
        ("update_applied", False),
        ("self_test_ok", False),
        ("second_launch_ok", False),
        ("cache_bypassed", False),
        ("verified_at", ""),
    ],
)
def test_finalize_rejects_incomplete_or_drifted_post_promotion_canary(
    tmp_path: Path, field: str, value: Any
) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    canary = json.loads(paths["canary"].read_text(encoding="utf-8"))
    canary[field] = value
    _write_json(paths["canary"], canary)

    with pytest.raises(ValueError, match="post-promotion update canary"):
        _finalize(module, paths, prepared_path)


def test_finalize_accepts_a_delta_package_update_canary(tmp_path: Path) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    manifest = module.load_prepared_manifest(prepared_path)
    canary = _shipping_canary_payload(tmp_path, manifest, route="delta")
    _write_json(paths["canary"], canary)
    floor = json.loads(paths["floor"].read_text(encoding="utf-8"))
    floor["post_promotion_canary"] = {
        "path": str(paths["canary"].resolve()),
        "bytes": paths["canary"].stat().st_size,
        "sha256": _sha256(paths["canary"]),
    }
    _write_json(paths["floor"], floor)

    assert _finalize(module, paths, prepared_path)["ready"] is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("changed_after_canary", False),
        ("post_promotion_canary.sha256", "0" * 64),
    ],
)
def test_finalize_requires_floor_to_follow_and_bind_the_update_canary(
    tmp_path: Path, field: str, value: Any
) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    floor = json.loads(paths["floor"].read_text(encoding="utf-8"))
    if "." in field:
        parent, child = field.split(".", 1)
        floor[parent][child] = value
    else:
        floor[field] = value
    _write_json(paths["floor"], floor)

    with pytest.raises(ValueError, match="after.*canary|canary.*binding"):
        _finalize(module, paths, prepared_path)


@pytest.mark.parametrize(
    ("name", "field", "value"),
    [
        ("floor", "remote_env_readback", "2.4.5"),
        ("canary", "asset_set_sha256", "0" * 64),
        ("feed", "feed_readback.sha256", "1" * 64),
        ("main", "fast_forward", False),
        ("main", "ancestor_verified", False),
        ("tag", "annotated", False),
        ("tag", "target_commit", "2" * 40),
        ("github", "assets.0.sha256", "3" * 64),
    ],
)
def test_finalize_fails_closed_on_floor_canary_feed_ref_tag_or_asset_drift(
    tmp_path: Path, name: str, field: str, value: Any
) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    payload = json.loads(paths[name].read_text(encoding="utf-8"))
    if field.startswith("feed_readback."):
        payload["feed_readback"][field.split(".", 1)[1]] = value
    elif field.startswith("assets."):
        _, index, asset_field = field.split(".")
        payload["assets"][int(index)][asset_field] = value
    else:
        payload[field] = value
    _write_json(paths[name], payload)

    with pytest.raises(ValueError):
        _finalize(module, paths, prepared_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("destination.bucket", "another-bucket-123"),
        ("asset_readbacks.0.remote_key", "another/channel/setup.exe"),
        ("asset_readbacks.0.public_url_origin", "https://example.invalid"),
        ("asset_readbacks.0.cache_control", "public, max-age=0"),
    ],
)
def test_finalize_rejects_production_download_authority_drift(
    tmp_path: Path, field: str, value: str
) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    payload = json.loads(paths["feed"].read_text(encoding="utf-8"))
    parts = field.split(".")
    target: Any = payload
    for part in parts[:-1]:
        target = target[int(part)] if part.isdigit() else target[part]
    target[parts[-1]] = value
    _write_json(paths["feed"], payload)

    with pytest.raises(ValueError, match="destination|remote key|public origin|cache policy"):
        _finalize(module, paths, prepared_path)


def test_terminal_rejects_finalized_receipt_or_evidence_drift(tmp_path: Path) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    finalized = _finalize(module, paths, prepared_path)
    finalized_path = _write_json(tmp_path / "release-finalized.json", finalized)
    finalized["binding"]["tree"] = "4" * 40
    _write_json(finalized_path, finalized)

    with pytest.raises(ValueError, match="finalized"):
        module.terminal_release(
            finalized_path=finalized_path,
            prepared_manifest_path=prepared_path,
            feed_readback_path=paths["feed"],
            floor_path=paths["floor"],
            canary_path=paths["canary"],
            main_path=paths["main"],
            tag_path=paths["tag"],
            github_release_path=paths["github"],
        )


@pytest.mark.parametrize("fault", [None, "server_contract_unchanged", "mode", "remote_writes", "business_api_readback", "post_promotion_canary"])
def test_desktop_patch_retains_only_proven_compatible_floor(tmp_path: Path, fault: str | None) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    prepared = module.load_prepared_manifest(prepared_path)
    deploy_path = Path(prepared["evidence"]["deploy"]["path"])
    deploy = json.loads(deploy_path.read_text(encoding="utf-8"))
    deploy.update(mode="retained_compatible_server", server_contract_unchanged=True,
                  remote_writes=False, min_client_version="2.4.0")
    if fault in {"server_contract_unchanged", "mode"}:
        deploy[fault] = False
    _write_json(deploy_path, deploy)
    prepared["evidence"]["deploy"].update(module._file_descriptor(deploy_path))
    floor = json.loads(paths["floor"].read_text(encoding="utf-8"))
    floor.update(mode="retained_compatible_server", before="2.4.0", requested="2.4.0",
                 remote_env_readback="2.4.0", business_api_readback="2.4.0",
                 remote_writes=False, service_restart_readback=False, verified_after_canary=True,
                 retained_server_evidence=prepared["evidence"]["deploy"])
    if fault == "remote_writes":
        floor[fault] = True
    elif fault in {"business_api_readback", "post_promotion_canary"}:
        floor[fault] = "drifted"
    _write_json(paths["floor"], floor)
    if fault:
        with pytest.raises(ValueError, match="retained minimum-client floor"):
            module._validate_floor(paths["floor"], prepared=prepared, canary_path=paths["canary"])
    else:
        result = module._validate_floor(paths["floor"], prepared=prepared, canary_path=paths["canary"])
        assert result["sha256"] == _sha256(paths["floor"])


@pytest.mark.parametrize("fault", [None, "mode", "remote_writes", "migration_changed",
    "min_client_version_before", "min_client_version", "installed_image", "server_image",
    "business_api_readback", "post_promotion_canary", "deployment_evidence"])
def test_image_patch_retains_only_bound_compatible_floor(tmp_path: Path, fault: str | None) -> None:
    module, _inputs, paths, prepared_path = _finalize_inputs(tmp_path)
    prepared = module.load_prepared_manifest(prepared_path)
    deploy_path = Path(prepared["evidence"]["deploy"]["path"])
    deploy = json.loads(deploy_path.read_text(encoding="utf-8"))
    image = "sha256:" + "d" * 64
    deploy.update(mode="image_only_deployment", remote_writes=True, migration_changed=False,
                  min_client_version_before="2.4.0", min_client_version="2.4.0", installed_image=image)
    if fault in {"mode", "remote_writes", "migration_changed", "min_client_version_before",
                 "min_client_version", "installed_image"}:
        deploy[fault] = "drifted"
    _write_json(deploy_path, deploy)
    prepared["evidence"]["deploy"].update(module._file_descriptor(deploy_path))
    floor = json.loads(paths["floor"].read_text(encoding="utf-8"))
    floor.update(mode="retained_compatible_floor", before="2.4.0", requested="2.4.0",
                 remote_env_readback="2.4.0", business_api_readback="2.4.0", server_image=image,
                 remote_writes=False, service_restart_readback=False, verified_after_canary=True,
                 deployment_evidence=prepared["evidence"]["deploy"])
    if fault in {"server_image", "business_api_readback", "post_promotion_canary", "deployment_evidence"}:
        floor[fault] = "drifted"
    _write_json(paths["floor"], floor)
    if fault:
        with pytest.raises(ValueError, match="retained compatible floor"):
            module._validate_floor(paths["floor"], prepared=prepared, canary_path=paths["canary"])
    else:
        assert module._validate_floor(paths["floor"], prepared=prepared,
                                      canary_path=paths["canary"])["sha256"] == _sha256(paths["floor"])
