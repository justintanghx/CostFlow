"""Synthetic bounded transport contracts; no GitHub token or real asset reads."""

import copy
import hashlib
import io
import json
import os
import threading
import time
import traceback
from pathlib import Path

import pytest

from scripts import cloud_release_assets as assets

COMMIT = "a" * 40
TREE = "b" * 40
TOKEN = "synthetic-token-never-real"
BODY = b"synthetic binary bytes; never executable"
REDIRECT = ("https://release-assets.githubusercontent.com/github-production-release-asset/"
            "123/456?jwt=synthetic-sensitive-redirect")


class Response:
    def __init__(self, body=b"", status=200, headers=None, error=None):
        self.body = io.BytesIO(body)
        self.status = status
        self.headers = headers or {}
        self.error = error
        self.closed = False
        self.close_event = threading.Event()
        self.read_counts = []

    def read(self, count):
        self.read_counts.append(count)
        if self.error:
            raise self.error
        return self.body.read(count)

    def close(self):
        self.closed = True
        self.close_event.set()


class Transport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def open(self, url, headers, timeout):
        self.calls.append((url, dict(headers), timeout))
        return self.responses.pop(0)


def json_response(value):
    return Response(json.dumps(value).encode())


@pytest.fixture
def frozen(monkeypatch):
    row = assets.known_asset(597402415)
    row["bytes"] = len(BODY)
    row["sha256"] = hashlib.sha256(BODY).hexdigest()
    monkeypatch.setitem(assets.KNOWN_ASSETS, row["asset_id"], row)
    monkeypatch.setattr(assets.sys, "platform", "win32")
    checked = []
    monkeypatch.setattr(assets.cloud_dev, "check_source", lambda *args: checked.append(args))
    manifest = {"schema": assets.SCHEMA, "ready": True, "repository": assets.REPOSITORY,
                "source": {"commit": COMMIT, "tree": TREE}, "assets": [dict(row)]}
    env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": assets.REPOSITORY,
           "GITHUB_RUN_ATTEMPT": "1", "RUNNER_ENVIRONMENT": "github-hosted",
           "RUNNER_OS": "Windows", "FROZEN_SOURCE_SHA": COMMIT, "FROZEN_SOURCE_TREE": TREE,
           "GITHUB_SHA": "c" * 40, "GITHUB_TOKEN": TOKEN}
    metadata = {"id": row["asset_id"], "name": row["name"], "size": row["bytes"],
                "digest": "sha256:" + row["sha256"], "state": "uploaded",
                "url": f"{assets.API_ROOT}/assets/{row['asset_id']}"}
    release = {"id": row["release_id"], "tag_name": row["tag"],
               "target_commitish": row["source_sha"], "draft": False, "immutable": True,
               "assets": [copy.deepcopy(metadata)]}
    return manifest, env, metadata, release, checked


def transport_for(frozen, binary=None):
    _, _, metadata, release, _ = frozen
    return Transport([json_response(release), json_response(metadata), binary or Response(BODY)])


def apply(frozen, output, transport):
    manifest, env, *_ = frozen
    return assets.acquire_assets(manifest, output, environ=env, transport=transport)


def test_dry_plan_never_constructs_transport_or_reads_environment(frozen, monkeypatch):
    monkeypatch.setattr(assets, "HttpTransport", lambda: pytest.fail("No network in preparation"))
    monkeypatch.setattr(assets, "_hosted_token", lambda *a: pytest.fail("No token in preparation"))
    result = assets.plan_assets(frozen[0])
    assert result["prepared"] and not result["network_executed"]
    assert result["total_bytes"] == len(BODY)
    assert not result["native_trust_qualified"]


def test_retained_inventory_never_substitutes_original_245_setup():
    assert assets.known_asset(597830626)["release_id"] == 399001741
    assert assets.known_asset(597830626)["sha256"] == "cc104445ebf943bd09548ab755328b5b42b52504a3a4100a22f9f9249613a5ae"
    assert all(row["name"] != "CostFlow-win-Setup-2.4.5.exe" for row in assets.KNOWN_ASSETS.values())
    assert assets.known_asset(598034903)["source_sha"] == "095e488d85ac9c5540d8383992054922af42d2c0"


@pytest.mark.parametrize("key,value", [
    ("repository", "other/CostFlow"), ("ready", "true"), ("schema", "unbound"),
    ("source", {"commit": "main", "tree": TREE}), ("assets", []),
])
def test_manifest_scope_refused_offline(frozen, key, value):
    manifest = copy.deepcopy(frozen[0])
    manifest[key] = value
    with pytest.raises(assets.AcquisitionError):
        assets.plan_assets(manifest)


@pytest.mark.parametrize("key,value", [
    ("name", "../../other.exe"), ("bytes", True), ("bytes", 999),
    ("sha256", "c" * 64), ("asset_id", 1), ("release_id", 1),
    ("source_sha", "c" * 40), ("tag", "v2.4.5"),
])
def test_descriptor_identity_cannot_be_rebound(frozen, key, value):
    manifest = copy.deepcopy(frozen[0])
    manifest["assets"][0][key] = value
    with pytest.raises(assets.AcquisitionError):
        assets.plan_assets(manifest)


def test_duplicate_assets_and_total_budget_refused(frozen, monkeypatch):
    manifest = copy.deepcopy(frozen[0])
    manifest["assets"] *= 2
    with pytest.raises(assets.AcquisitionError, match="overlap"):
        assets.plan_assets(manifest)
    monkeypatch.setattr(assets, "MAX_TOTAL_BYTES", len(BODY) - 1)
    with pytest.raises(assets.AcquisitionError, match="byte limit"):
        assets.plan_assets(frozen[0])


def test_direct_download_validates_provenance_before_bytes(frozen, tmp_path):
    transport = transport_for(frozen)
    output = tmp_path / "fresh-assets"
    result = apply(frozen, output, transport)
    assert (output / frozen[0]["assets"][0]["name"]).read_bytes() == BODY
    assert result["assets"][0]["verified"]
    assert result["assets"][0]["release_immutable"] is True
    assert result["assets"][0]["release_draft"] is False
    assert result["source"] == {"commit": COMMIT, "tree": TREE}
    assert not result["native_trust_qualified"] and not result["credential_persisted"]
    assert TOKEN not in json.dumps(result) and BODY.decode() not in json.dumps(result)
    assert [call[1]["Accept"] for call in transport.calls] == [
        "application/vnd.github+json", "application/vnd.github+json", "application/octet-stream"]
    assert all(call[1]["Authorization"] == "Bearer " + TOKEN for call in transport.calls)
    assert all(0 < call[2] <= assets.SOCKET_TIMEOUT for call in transport.calls)
    # The activation event SHA intentionally differs from the frozen checkout.
    assert frozen[4] == [(COMMIT, TREE, "1"), (COMMIT, TREE, "1")]
    assert list(output.iterdir()) == [output / frozen[0]["assets"][0]["name"]]


def test_redirect_uses_no_credential_or_sensitive_receipt(frozen, tmp_path):
    redirect = Response(status=302, headers={"Location": REDIRECT})
    transport = transport_for(frozen, redirect)
    terminal = Response(BODY)
    transport.responses.append(terminal)
    result = apply(frozen, tmp_path / "fresh", transport)
    assert transport.calls[-1][1] == {"Accept": "application/octet-stream"}
    assert transport.calls[-1][0] == REDIRECT
    assert redirect.close_event.wait(0.5) and terminal.close_event.wait(0.5)
    assert "jwt" not in json.dumps(result) and REDIRECT not in json.dumps(result)


@pytest.mark.parametrize("location", [
    "http://release-assets.githubusercontent.com/github-production-release-asset/a",
    "https://release-assets.githubusercontent.com.evil.invalid/github-production-release-asset/a",
    "https://user:password@release-assets.githubusercontent.com/github-production-release-asset/a",
    "https://release-assets.githubusercontent.com:443/github-production-release-asset/a",
    "https://release-assets.githubusercontent.com/github-production-release-asset/a#fragment",
    "https://api.github.com/repos/other/repo/releases/assets/1",
    "https://localhost/github-production-release-asset/a",
    "https://release-assets.githubusercontent.com/other-path",
    "//release-assets.githubusercontent.com/github-production-release-asset/a",
    "https://release-assets.githubusercontent.com/github-production-release-asset/a\nsecret",
    "https://release-assets.githubusercontent.com\\evil.invalid/github-production-release-asset/a",
    None,
])
def test_redirect_origin_refused_without_second_request(frozen, tmp_path, location):
    transport = transport_for(frozen, Response(status=302, headers={"Location": location}))
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", transport)
    assert len(transport.calls) == 3 and not (tmp_path / "fresh").exists()


def test_second_redirect_never_followed(frozen, tmp_path):
    transport = transport_for(frozen, Response(status=302, headers={"Location": REDIRECT}))
    transport.responses.append(Response(status=302, headers={"Location": REDIRECT}))
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", transport)
    assert len(transport.calls) == 4 and not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("key,value", [
    ("id", 1), ("name", "other.exe"), ("size", 5), ("size", True),
    ("digest", "sha256:" + "c" * 64), ("state", "new"),
    ("url", "https://api.github.com/repos/other/CostFlow/releases/assets/597402415"),
])
def test_asset_metadata_drift_prevents_binary_transfer(frozen, tmp_path, key, value):
    frozen[2][key] = value
    transport = transport_for(frozen)
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", transport)
    assert len(transport.calls) == 2 and not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("key,value", [
    ("id", 1), ("target_commitish", "c" * 40), ("tag_name", "v2.4.5"),
    ("draft", True), ("immutable", False), ("assets", []),
])
def test_release_provenance_drift_prevents_binary_transfer(frozen, tmp_path, key, value):
    frozen[3][key] = value
    transport = transport_for(frozen)
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", transport)
    assert len(transport.calls) == 1 and not (tmp_path / "fresh").exists()


def test_metadata_body_capped_and_redirect_forbidden(frozen, tmp_path):
    for response in (Response(b"a" * (assets.MAX_METADATA_BYTES + 1)),
                     Response(status=302, headers={"Location": REDIRECT})):
        transport = Transport([response])
        with pytest.raises(assets.AcquisitionError):
            apply(frozen, tmp_path / "fresh", transport)
        assert response.close_event.wait(0.5) and len(transport.calls) == 1
        assert not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("binary", [
    Response(BODY[:-1]), Response(BODY + b"extra"), Response(b"x" * len(BODY)),
    Response(BODY, headers={"Content-Length": "999"}),
    Response(BODY, headers={"Content-Encoding": "gzip"}), Response(status=401),
    Response(error=TimeoutError(TOKEN + " " + REDIRECT)),
])
def test_failed_binary_has_no_partial_or_secret_traceback(frozen, tmp_path, binary):
    transport = transport_for(frozen, binary)
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    rendered = "".join(traceback.format_exception(error.value))
    assert TOKEN not in rendered and REDIRECT not in rendered
    assert not (tmp_path / "fresh").exists()
    assert binary.close_event.wait(0.5)
    assert all(0 < count <= assets.READ_BYTES for count in binary.read_counts)


def test_deadline_prevents_next_request_and_cleans_staging(frozen, tmp_path, monkeypatch):
    ticks = iter([0, assets.TOTAL_TIMEOUT + 1])
    monkeypatch.setattr(assets.time, "monotonic", lambda: next(ticks))
    transport = transport_for(frozen)
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", transport)
    assert transport.calls == [] and not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("key,value", [
    ("GITHUB_REPOSITORY", "other/CostFlow"), ("GITHUB_RUN_ATTEMPT", "2"),
    ("RUNNER_ENVIRONMENT", "self-hosted"), ("GITHUB_ACTIONS", "false"),
    ("RUNNER_OS", "Linux"), ("FROZEN_SOURCE_SHA", "c" * 40),
    ("FROZEN_SOURCE_TREE", "c" * 40),
])
def test_hosted_scope_checked_before_token_access(frozen, tmp_path, key, value):
    manifest, env, *_ = frozen

    class GuardedEnv(dict):
        def get(self, requested, default=None):
            if requested == "GITHUB_TOKEN":
                pytest.fail("Blocked runner must not read token")
            return super().get(requested, default)

    env = GuardedEnv(env)
    env[key] = value
    with pytest.raises(assets.AcquisitionError):
        assets.acquire_assets(manifest, tmp_path / "fresh", environ=env,
                              transport=Transport([]))
    assert not (tmp_path / "fresh").exists()


def test_native_platform_and_source_guard_precede_token(frozen, tmp_path, monkeypatch):
    monkeypatch.setattr(assets.sys, "platform", "linux")
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", Transport([]))
    monkeypatch.setattr(assets.sys, "platform", "win32")
    monkeypatch.setattr(assets.cloud_dev, "check_source",
                        lambda *a: (_ for _ in ()).throw(RuntimeError("Source changed")))
    with pytest.raises(RuntimeError, match="Source changed"):
        apply(frozen, tmp_path / "fresh", Transport([]))
    assert not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("value", [None, "", "line\nbreak", "space token", "非ASCII"])
def test_token_unavailable_or_header_injection_refused(frozen, tmp_path, value):
    frozen[1]["GITHUB_TOKEN"] = value
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", Transport([]))
    assert not (tmp_path / "fresh").exists()


def test_preparation_only_cannot_apply(frozen, tmp_path):
    frozen[0]["ready"] = False
    with pytest.raises(assets.AcquisitionError, match="preparation only"):
        apply(frozen, tmp_path / "fresh", Transport([]))
    assert not (tmp_path / "fresh").exists()


def test_existing_output_preserved_and_symlink_ancestor_refused(frozen, tmp_path):
    existing = tmp_path / "existing"
    existing.mkdir()
    retained = existing / "owner-data.txt"
    retained.write_text("preserve me")
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, existing, Transport([]))
    assert retained.read_text() == "preserve me"
    linked = tmp_path / "linked"
    linked.symlink_to(existing, target_is_directory=True)
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, linked / "fresh", Transport([]))
    assert not (existing / "fresh").exists()


def test_partial_is_never_published_until_exact_hash(frozen, tmp_path):
    output = tmp_path / "fresh"
    name = frozen[0]["assets"][0]["name"]

    class InspectResponse(Response):
        def read(self, count):
            assert not (output / name).exists()
            assert (output / (name + ".partial")).is_file()
            return super().read(count)

    apply(frozen, output, transport_for(frozen, InspectResponse(BODY)))
    assert (output / name).read_bytes() == BODY


def test_final_source_drift_cleans_all_acquired_files(frozen, tmp_path, monkeypatch):
    calls = []

    def source_guard(*args):
        calls.append(args)
        if len(calls) == 2:
            raise RuntimeError("Synthetic final source drift")

    monkeypatch.setattr(assets.cloud_dev, "check_source", source_guard)
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", transport_for(frozen))
    assert len(calls) == 2 and not (tmp_path / "fresh").exists()


def test_frozen_draft_delta_and_completed_file_cleanup_on_later_failure(frozen, tmp_path, monkeypatch):
    manifest, _, first_metadata, first_release, _ = frozen
    delta = assets.known_asset(597830626)
    delta["bytes"] = len(BODY)
    delta["sha256"] = hashlib.sha256(BODY).hexdigest()
    monkeypatch.setitem(assets.KNOWN_ASSETS, delta["asset_id"], delta)
    manifest["assets"].append(dict(delta))
    metadata = {**first_metadata, "id": delta["asset_id"], "name": delta["name"],
                "url": f"{assets.API_ROOT}/assets/{delta['asset_id']}"}
    release = {"id": delta["release_id"], "tag_name": delta["tag"],
               "target_commitish": delta["source_sha"], "draft": True, "immutable": False,
               "assets": [metadata]}

    def make_transport(last):
        return Transport([json_response(first_release), json_response(first_metadata),
                          json_response(release), json_response(metadata), Response(BODY), last])

    result = apply(frozen, tmp_path / "valid", make_transport(Response(BODY)))
    assert result["assets"][1]["release_draft"] is True
    assert result["assets"][1]["release_immutable"] is False
    assert result["total_bytes"] == 2 * len(BODY)
    # A failed second transfer removes the already-verified first file as well.
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "failed", make_transport(Response(BODY[:-1])))
    assert not (tmp_path / "failed").exists()


def test_binary_transfer_starts_only_after_all_metadata_passes(frozen, tmp_path, monkeypatch):
    manifest, _, first_metadata, first_release, _ = frozen
    row = assets.known_asset(597402411)
    row["bytes"] = len(BODY)
    row["sha256"] = hashlib.sha256(BODY).hexdigest()
    monkeypatch.setitem(assets.KNOWN_ASSETS, row["asset_id"], row)
    manifest["assets"].append(dict(row))
    member = {**first_metadata, "id": row["asset_id"], "name": row["name"],
              "url": f"{assets.API_ROOT}/assets/{row['asset_id']}"}
    first_release["assets"].append(member)
    changed = {**member, "digest": "sha256:" + "c" * 64}
    transport = Transport([json_response(first_release), json_response(first_metadata),
                           json_response(changed)])
    with pytest.raises(assets.AcquisitionError):
        apply(frozen, tmp_path / "fresh", transport)
    assert all(call[1]["Accept"] == "application/vnd.github+json" for call in transport.calls)
    assert not (tmp_path / "fresh").exists()


def test_no_overwrite_if_target_appears_during_download(frozen, tmp_path):
    output = tmp_path / "fresh"
    name = frozen[0]["assets"][0]["name"]

    class RaceResponse(Response):
        def close(self):
            super().close()

        def read(self, count):
            if not (output / name).exists():
                (output / name).write_text("foreign concurrent file")
            return super().read(count)

    with pytest.raises(assets.AcquisitionError, match="cleanup requires review"):
        apply(frozen, output, transport_for(frozen, RaceResponse(BODY)))
    assert (output / name).read_text() == "foreign concurrent file"
    assert list(output.iterdir()) == [output / name]


@pytest.mark.parametrize("replaced", ["target", "partial"])
def test_post_link_replacement_never_blessed_or_deleted(frozen, tmp_path, monkeypatch, replaced):
    output = tmp_path / "fresh"
    name = frozen[0]["assets"][0]["name"]
    real_link = assets.os.link
    foreign = b"foreign file; preserve bytes"

    def link_then_replace(src, dst, **kwargs):
        real_link(src, dst, **kwargs)
        path = dst if replaced == "target" else src
        path.unlink()
        path.write_bytes(foreign)

    monkeypatch.setattr(assets.os, "link", link_then_replace)
    with pytest.raises(assets.AcquisitionError, match="cleanup requires review"):
        apply(frozen, output, transport_for(frozen))
    retained = output / (name if replaced == "target" else name + ".partial")
    assert retained.read_bytes() == foreign
    assert list(output.iterdir()) == [retained]


@pytest.mark.parametrize("close_before_replace", [
    pytest.param(False, id="open-posix-handle", marks=pytest.mark.skipif(
        os.name == "nt", reason="Windows denies unlinking the open exclusive Python handle")),
    pytest.param(True, id="closed-handle"),
])
def test_partial_replacement_after_exclusive_open_is_never_owned(
        frozen, tmp_path, monkeypatch, close_before_replace):
    output = tmp_path / "fresh"
    name = frozen[0]["assets"][0]["name"]
    partial = output / (name + ".partial")
    foreign = b"foreign replacement must remain"
    original_open = Path.open

    def open_then_replace(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        if path == partial and mode == "xb":
            if close_before_replace:
                stream.close()
            path.unlink()
            with original_open(path, "wb") as replacement:
                replacement.write(foreign)
        return stream

    monkeypatch.setattr(Path, "open", open_then_replace)
    with pytest.raises(assets.AcquisitionError, match="cleanup requires review"):
        apply(frozen, output, transport_for(frozen))
    assert partial.read_bytes() == foreign
    assert list(output.iterdir()) == [partial]


def test_blocked_open_wall_timeout_and_late_response_closed(frozen, tmp_path, monkeypatch):
    release = threading.Event()
    started = threading.Event()
    returned = Response(BODY)
    monkeypatch.setattr(assets, "SOCKET_TIMEOUT", 0.03)

    class BlockedOpen:
        def open(self, *args):
            started.set()
            release.wait(2)
            return returned

    start = time.monotonic()
    try:
        with pytest.raises(assets.AcquisitionError):
            apply(frozen, tmp_path / "fresh", BlockedOpen())
        assert started.is_set() and time.monotonic() - start < 0.5
        assert not (tmp_path / "fresh").exists()
    finally:
        release.set()
    assert returned.close_event.wait(0.5)


def test_blocked_read_wall_timeout_and_partial_cleanup(frozen, tmp_path, monkeypatch):
    release = threading.Event()
    started = threading.Event()
    output = tmp_path / "fresh"
    name = frozen[0]["assets"][0]["name"]
    monkeypatch.setattr(assets, "SOCKET_TIMEOUT", 0.03)

    class BlockedRead(Response):
        def read(self, count):
            assert (output / (name + ".partial")).is_file()
            started.set()
            release.wait(2)
            return super().read(count)

    response = BlockedRead(BODY)
    start = time.monotonic()
    try:
        with pytest.raises(assets.AcquisitionError):
            apply(frozen, output, transport_for(frozen, response))
        assert started.is_set() and time.monotonic() - start < 0.5
        assert response.close_event.wait(0.5)
        assert not output.exists()
    finally:
        release.set()
    # The late reader can return bytes but has no filesystem-writing callback.
    assert not output.exists()


def test_blocked_close_does_not_hold_acquisition_caller(frozen, tmp_path):
    release = threading.Event()
    started = threading.Event()

    class BlockedClose(Response):
        def close(self):
            started.set()
            release.wait(2)
            super().close()

    response = BlockedClose(BODY)
    start = time.monotonic()
    try:
        result = apply(frozen, tmp_path / "fresh", transport_for(frozen, response))
        assert result["assets"][0]["verified"]
        assert started.wait(0.5) and time.monotonic() - start < 0.5
    finally:
        release.set()
    assert response.close_event.wait(0.5)


def test_cli_default_dry_binds_manifest_and_source(frozen, tmp_path, monkeypatch, capsys):
    path = tmp_path / "acquisition.json"
    payload = json.dumps(frozen[0]).encode()
    path.write_bytes(payload)
    monkeypatch.setattr(assets, "acquire_assets", lambda *a, **k: pytest.fail("No apply"))
    assert assets.main(["--manifest", str(path), "--manifest-sha256",
                        hashlib.sha256(payload).hexdigest()]) == 0
    value = json.loads(capsys.readouterr().out)
    assert value["network_executed"] is False and frozen[4] == [(COMMIT, TREE, "1")]
    assert assets.main(["--manifest", str(path), "--manifest-sha256", "c" * 64]) == 2


def test_default_transport_disables_automatic_redirects():
    transport = assets.HttpTransport()
    handlers = [handler for handler in transport._opener.handlers
                if isinstance(handler, assets.urllib.request.HTTPRedirectHandler)]
    assert len(handlers) == 1
    assert handlers[0].redirect_request(None, None, 302, "", {}, REDIRECT) is None
