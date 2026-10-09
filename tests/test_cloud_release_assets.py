"""Synthetic bounded transport contracts; no GitHub token or real asset reads."""

import copy
import errno
import hashlib
import io
import json
import os
import socket
import ssl
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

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
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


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
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", Transport([]))
    assert error.value.diagnostic()["stage"] == "source-before"
    assert error.value.diagnostic()["kind"] == "source"
    assert "Source changed" not in str(error.value)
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


def transport_failure_at(frozen, stage, failure):
    responses = [json_response(frozen[3]), json_response(frozen[2]), Response(BODY)]
    index = {"release-metadata-get": 0, "asset-metadata-get": 1, "binary-api-get": 2}.get(stage)
    if stage == "binary-redirect-get":
        responses[2] = Response(status=302, headers={"Location": REDIRECT})
        responses.append(failure)
    else:
        responses[index] = failure
    return Transport(responses)


@pytest.mark.parametrize("stage", ["release-metadata-get", "asset-metadata-get",
                                  "binary-api-get", "binary-redirect-get"])
@pytest.mark.parametrize("status", [401, 403, 404])
def test_terminal_http_preserves_stage_status_without_retry(frozen, tmp_path, monkeypatch,
                                                          stage, status):
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("No retry"))
    response = Response(status=status, headers={"Retry-After": "1", "Location": REDIRECT})
    transport = transport_failure_at(frozen, stage, response)
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    diagnostic = error.value.diagnostic()
    assert diagnostic == {"schema": "costflow.cloud_release_asset_failure.v1", "stage": stage,
                          "kind": "http", "http_status": status, "get_attempt": 1,
                          "asset_id": frozen[0]["assets"][0]["asset_id"],
                          "response_close_request": "requested",
                          "staging_cleanup": "removed"}
    assert len(transport.calls) == {"release-metadata-get": 1, "asset-metadata-get": 2,
                                    "binary-api-get": 3, "binary-redirect-get": 4}[stage]
    assert not response.read_counts and response.close_event.wait(0.5)
    assert not (tmp_path / "fresh").exists()
    assert TOKEN not in json.dumps(diagnostic) and REDIRECT not in json.dumps(diagnostic)


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
@pytest.mark.parametrize("stage", ["release-metadata-get", "binary-redirect-get"])
def test_transient_http_retries_same_get_without_credential_forwarding(frozen, tmp_path,
                                                                    monkeypatch, status, stage):
    waits = []
    monkeypatch.setattr(assets.time, "sleep", waits.append)
    transient = Response(status=status, headers={"Location": REDIRECT})
    transport = transport_failure_at(frozen, stage, transient)
    replacement = json_response(frozen[3]) if stage == "release-metadata-get" else Response(BODY)
    index = 1 if stage == "release-metadata-get" else 4
    transport.responses.insert(index, replacement)
    result = apply(frozen, tmp_path / "fresh", transport)
    calls = transport.calls[:2] if stage == "release-metadata-get" else transport.calls[-2:]
    assert calls[0][:2] == calls[1][:2]
    assert waits == [1] and transient.close_event.wait(0.5)
    if stage == "binary-redirect-get":
        assert calls[0][1] == {"Accept": "application/octet-stream"}
    assert result["get_retries"] == [{"stage": stage, "kind": "http", "http_status": status,
                                     "get_attempt": 1, "wait_seconds": 1}]
    assert TOKEN not in json.dumps(result) and REDIRECT not in json.dumps(result)


@pytest.mark.parametrize("failure,kind", [
    (TimeoutError(TOKEN + REDIRECT), "timeout"),
    (assets.urllib.error.URLError(TimeoutError(TOKEN + REDIRECT)), "timeout"),
    (ConnectionResetError(errno.ECONNRESET, TOKEN + REDIRECT), "network"),
    (OSError(errno.ECONNABORTED, TOKEN + REDIRECT), "network"),
    (OSError(errno.ETIMEDOUT, TOKEN + REDIRECT), "timeout"),
    (socket.gaierror(socket.EAI_AGAIN, TOKEN + REDIRECT), "network"),
])
def test_completed_transient_open_error_retries_with_typed_safe_evidence(frozen, tmp_path,
                                                                      monkeypatch, failure, kind):
    waits = []
    monkeypatch.setattr(assets.time, "sleep", waits.append)
    transport = transport_for(frozen)
    transport.responses.insert(0, failure)
    result = apply(frozen, tmp_path / "fresh", transport)
    assert len(transport.calls) == 4 and transport.calls[0][:2] == transport.calls[1][:2]
    assert waits == [1] and result["get_retries"][0]["kind"] == kind
    assert TOKEN not in json.dumps(result) and REDIRECT not in json.dumps(result)


@pytest.mark.parametrize("failure,kind", [
    (ssl.SSLError(TOKEN + REDIRECT), "tls"),
    (assets.urllib.error.URLError(ssl.SSLCertVerificationError(TOKEN + REDIRECT)), "tls"),
    (PermissionError(errno.EACCES, TOKEN + REDIRECT), "network"),
    (socket.gaierror(socket.EAI_NONAME, TOKEN + REDIRECT), "network"),
    (RuntimeError(TOKEN + REDIRECT), "transport"),
])
def test_unproven_or_nonrecoverable_transport_error_never_retries(frozen, tmp_path, monkeypatch,
                                                               failure, kind):
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("No retry"))
    transport = Transport([failure])
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    assert len(transport.calls) == 1 and not (tmp_path / "fresh").exists()
    assert error.value.diagnostic()["stage"] == "release-metadata-get"
    assert error.value.diagnostic()["kind"] == kind
    rendered = "".join(traceback.format_exception(error.value)) + json.dumps(error.value.diagnostic())
    assert TOKEN not in rendered and REDIRECT not in rendered


def test_transient_get_stops_after_three_attempts_with_exponential_backoff(frozen, tmp_path,
                                                                        monkeypatch):
    waits = []
    monkeypatch.setattr(assets.time, "sleep", waits.append)
    responses = [Response(status=503) for _ in range(4)]
    transport = Transport(responses)
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    assert waits == [1, 2] and len(transport.calls) == 3
    assert error.value.diagnostic()["http_status"] == 503
    assert error.value.diagnostic()["get_attempt"] == 3
    assert all(call[:2] == transport.calls[0][:2] for call in transport.calls)
    assert all(response.close_event.wait(0.5) for response in responses[:3])
    assert not responses[3].closed and not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("hint,wait", [("0", 1), ("5", 5), ("30", 30), ("31", None),
                                     ("999", None), ("-1", None), ("nan", None),
                                     ("Sat, 03 Oct 2026 20:15:00 GMT", None), (TOKEN, None)])
def test_retry_after_never_retries_earlier_than_supported_bounded_hint(frozen, tmp_path,
                                                                    monkeypatch, hint, wait):
    waits = []
    monkeypatch.setattr(assets.time, "sleep", waits.append)
    transport = transport_for(frozen)
    response = Response(status=429, headers={"Retry-After": hint})
    transport.responses.insert(0, response)
    if wait is None:
        with pytest.raises(assets.AcquisitionError) as error:
            apply(frozen, tmp_path / "fresh", transport)
        assert len(transport.calls) == 1 and error.value.http_status == 429
        assert waits == [] and TOKEN not in json.dumps(error.value.diagnostic())
    else:
        result = apply(frozen, tmp_path / "fresh", transport)
        assert len(transport.calls) == 4 and waits == [wait]
        assert result["get_retries"][0]["wait_seconds"] == wait
    assert response.close_event.wait(0.5)


@pytest.mark.parametrize("remaining,hint", [(0.5, None), (20, "30")])
def test_retry_wait_cannot_exceed_original_deadline(frozen, tmp_path, monkeypatch, remaining, hint):
    clock = [0.0]
    monkeypatch.setattr(assets.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("Deadline blocks retry"))

    class NearDeadline(Transport):
        def open(self, *args):
            response = super().open(*args)
            clock[0] = assets.TOTAL_TIMEOUT - remaining
            return response

    response = Response(status=503, headers={} if hint is None else {"Retry-After": hint})
    transport = NearDeadline([response])
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    assert error.value.http_status == 503 and error.value.attempt == 1
    assert len(transport.calls) == 1 and not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("stage", ["release-metadata-body", "binary-body"])
def test_body_timeout_never_restarts_get_or_partial_bytes(frozen, tmp_path, monkeypatch, stage):
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("No body retry"))
    response = Response(error=TimeoutError(TOKEN + REDIRECT))
    transport = transport_for(frozen, response)
    if stage == "release-metadata-body":
        transport.responses[0] = response
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    diagnostic = error.value.diagnostic()
    assert diagnostic["stage"] == stage and diagnostic["kind"] == "timeout"
    assert diagnostic["staging_cleanup"] == "removed" and not (tmp_path / "fresh").exists()
    assert len(transport.calls) == (1 if stage == "release-metadata-body" else 3)
    assert TOKEN not in json.dumps(diagnostic) and REDIRECT not in json.dumps(diagnostic)


@pytest.mark.parametrize("failure,stage,kind", [
    (Response(b"{" + TOKEN.encode()), "release-metadata-decode", "metadata-json"),
    (Response(b"[]"), "release-metadata-decode", "metadata-json"),
    (Response(b"x" * (assets.MAX_METADATA_BYTES + 1)), "release-metadata-body", "metadata-limit"),
    (Response(b"x" * len(BODY)), "binary-verification", "hash"),
    (Response(BODY[:-1]), "binary-verification", "length"),
    (Response(BODY, headers={"Content-Length": "999"}), "binary-headers", "length"),
])
def test_metadata_and_binary_validation_failures_keep_specific_stage_without_retry(frozen, tmp_path,
                                                                                 monkeypatch,
                                                                                 failure, stage, kind):
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("No validation retry"))
    transport = transport_for(frozen, failure)
    if stage.startswith("release-"):
        transport.responses[0] = failure
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    assert error.value.stage == stage and error.value.kind == kind
    assert error.value.http_status is None
    assert len(transport.calls) == (1 if stage.startswith("release-") else 3)
    assert not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("cleanup_error", [OSError(TOKEN + REDIRECT), RuntimeError(TOKEN + REDIRECT)])
def test_cleanup_failure_preserves_first_hash_failure(frozen, tmp_path, monkeypatch, cleanup_error):
    output = tmp_path / "fresh"
    original_rmdir = Path.rmdir

    def blocked_rmdir(path):
        if path == output:
            raise cleanup_error
        return original_rmdir(path)

    monkeypatch.setattr(Path, "rmdir", blocked_rmdir)
    transport = transport_for(frozen, Response(b"x" * len(BODY)))
    with pytest.raises(assets.AcquisitionError, match="cleanup requires review") as error:
        apply(frozen, output, transport)
    diagnostic = error.value.diagnostic()
    assert diagnostic["stage"] == "binary-verification" and diagnostic["kind"] == "hash"
    assert diagnostic["staging_cleanup"] == "review-required"
    assert list(output.iterdir()) == [] and len(transport.calls) == 3
    rendered = "".join(traceback.format_exception(error.value)) + json.dumps(diagnostic)
    assert TOKEN not in rendered and REDIRECT not in rendered


def test_cli_failure_emits_only_sanitized_structured_diagnostic(frozen, tmp_path, monkeypatch, capsys):
    path = tmp_path / "acquisition.json"
    payload = json.dumps(frozen[0]).encode()
    path.write_bytes(payload)
    monkeypatch.setattr(assets.os, "environ", frozen[1])
    transport = Transport([Response(status=403, headers={"Location": REDIRECT})])
    monkeypatch.setattr(assets, "HttpTransport", lambda: transport)
    assert assets.main(["--manifest", str(path), "--manifest-sha256",
                        hashlib.sha256(payload).hexdigest(), "--apply",
                        "--output", str(tmp_path / "fresh")]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    diagnostic = json.loads(captured.err)
    assert diagnostic["stage"] == "release-metadata-get" and diagnostic["http_status"] == 403
    assert TOKEN not in captured.err and REDIRECT not in captured.err and "jwt" not in captured.err


@pytest.mark.parametrize("nonliteral", [TOKEN, [TOKEN], {"secret": TOKEN}])
def test_diagnostic_rejects_nonliteral_fields_and_http_status(nonliteral):
    failure = assets.AcquisitionError(TOKEN + REDIRECT, stage=nonliteral, kind=nonliteral,
                                     http_status=TOKEN, attempt=True)
    failure.asset_id, failure.cleanup = TOKEN, nonliteral
    diagnostic = failure.diagnostic()
    assert diagnostic["stage"] == "unknown" and diagnostic["kind"] == "unknown"
    assert diagnostic["http_status"] is None and diagnostic["get_attempt"] is None
    assert diagnostic["asset_id"] is None and diagnostic["staging_cleanup"] == "unknown"
    assert TOKEN not in json.dumps(diagnostic) and REDIRECT not in json.dumps(diagnostic)


@pytest.mark.parametrize("stage", ["release-metadata-get", "binary-redirect-get"])
@pytest.mark.parametrize("terminal", ["http", "body", "validation"])
def test_failure_after_retry_preserves_actual_successful_open_attempt(frozen, tmp_path, monkeypatch,
                                                                    stage, terminal):
    monkeypatch.setattr(assets.time, "sleep", lambda _: None)
    transport = transport_failure_at(frozen, stage, Response(status=503))
    if terminal == "http":
        response = Response(status=401)
    elif terminal == "body":
        response = Response(error=TimeoutError(TOKEN + REDIRECT))
    else:
        response = Response(b"{" if stage == "release-metadata-get" else b"x" * len(BODY))
    transport.responses.insert(1 if stage == "release-metadata-get" else 4, response)
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    assert error.value.attempt == 2
    assert error.value.kind == {"http": "http", "body": "timeout", "validation":
                              "metadata-json" if stage == "release-metadata-get" else "hash"}[terminal]
    assert len(transport.calls) == (2 if stage == "release-metadata-get" else 5)
    assert not (tmp_path / "fresh").exists()


def test_unbound_new_staging_identity_reports_cleanup_debt_without_adoption(frozen, tmp_path,
                                                                          monkeypatch):
    output = tmp_path / "fresh"
    original_identity = assets._identity

    def unreadable_identity(path):
        if path == output:
            raise OSError(TOKEN + REDIRECT)
        return original_identity(path)

    monkeypatch.setattr(assets, "_identity", unreadable_identity)
    transport = Transport([])
    with pytest.raises(assets.AcquisitionError, match="cleanup requires review") as error:
        apply(frozen, output, transport)
    assert error.value.diagnostic()["stage"] == "fresh-staging"
    assert error.value.diagnostic()["kind"] == "identity"
    assert error.value.diagnostic()["staging_cleanup"] == "review-required"
    assert output.is_dir() and list(output.iterdir()) == [] and transport.calls == []
    assert TOKEN not in json.dumps(error.value.diagnostic())


@pytest.mark.parametrize("stage,kind", [("release-metadata-get", "http"),
                                     ("binary-verification", "hash"),
                                     ("binary-body", "timeout")])
def test_close_worker_start_failure_preserves_primary_without_retry(frozen, tmp_path, monkeypatch,
                                                                  stage, kind):
    original_start = threading.Thread.start
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("No retry after close debt"))

    def reject_close_worker(thread):
        if thread._target.__name__ == "close_worker":
            raise RuntimeError(TOKEN + REDIRECT)
        return original_start(thread)

    response = (Response(status=503) if kind == "http" else Response(b"x" * len(BODY))
                if kind == "hash" else Response(error=TimeoutError(TOKEN + REDIRECT)))
    transport = transport_for(frozen, response)
    if kind == "http":
        transport.responses[0] = response
    else:
        # Allow prior metadata responses to close; reject only binary close requests.
        original_close = assets._close
        monkeypatch.setattr(assets, "_close", lambda value: False if value is response else original_close(value))
    if kind == "http":
        monkeypatch.setattr(threading.Thread, "start", reject_close_worker)
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    diagnostic = error.value.diagnostic()
    assert diagnostic["stage"] == stage and diagnostic["kind"] == kind
    assert diagnostic["response_close_request"] == "review-required"
    assert diagnostic["staging_cleanup"] == "removed" and not (tmp_path / "fresh").exists()
    assert len(transport.calls) == (1 if kind == "http" else 3)
    assert TOKEN not in json.dumps(diagnostic) and REDIRECT not in json.dumps(diagnostic)


def test_successful_body_with_unavailable_close_request_is_not_accepted(frozen, tmp_path, monkeypatch):
    response = Response(BODY)
    original_close = assets._close
    monkeypatch.setattr(assets, "_close", lambda value: False if value is response else original_close(value))
    transport = transport_for(frozen, response)
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    assert error.value.stage == "binary-response-close" and error.value.kind == "response-close"
    assert error.value.response_close_request == "review-required"
    assert len(transport.calls) == 3 and not (tmp_path / "fresh").exists()


def test_io_worker_start_failure_is_safe_terminal_get_failure(frozen, tmp_path, monkeypatch):
    def reject_start(thread):
        raise RuntimeError(TOKEN + REDIRECT)

    monkeypatch.setattr(threading.Thread, "start", reject_start)
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("No worker retry"))
    transport = Transport([])
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    assert error.value.stage == "release-metadata-get" and error.value.kind == "transport"
    assert error.value.attempt == 1 and transport.calls == [] and not (tmp_path / "fresh").exists()
    assert TOKEN not in json.dumps(error.value.diagnostic())


@pytest.mark.parametrize("stage", ["release-metadata-validation", "asset-metadata-validation"])
def test_metadata_identity_failure_reports_exact_validation_stage(frozen, tmp_path, monkeypatch, stage):
    monkeypatch.setattr(assets.time, "sleep", lambda _: pytest.fail("No metadata retry"))
    if stage == "release-metadata-validation":
        frozen[3]["target_commitish"] = "c" * 40
    else:
        frozen[2]["digest"] = "sha256:" + "c" * 64
    transport = transport_for(frozen)
    with pytest.raises(assets.AcquisitionError) as error:
        apply(frozen, tmp_path / "fresh", transport)
    assert error.value.stage == stage and error.value.kind == "metadata-identity"
    assert len(transport.calls) == (1 if stage == "release-metadata-validation" else 2)
    assert not (tmp_path / "fresh").exists()


@pytest.mark.parametrize('drift', [None, 'attempt_float', 'workflow_id_float', 'run_failed', 'expired', 'head', 'outer_hash',
                                  'expiry_boundary', 'expired_now'])
@pytest.mark.parametrize('current', [False, True])
def test_signing_qa_exact_intake_separates_tokens_and_preserves_raw_outer(tmp_path, monkeypatch, drift, current):
    import datetime as real_datetime
    from datetime import UTC, datetime, timedelta

    from scripts import cloud_windows_acceptance as qa
    binding = qa.payload_qa_binding(qa.cloud_dev.ROOT / 'scripts/cloud_windows_payload_qa_binding.json', qa.PAYLOAD_QA_BINDING_SHA256)
    binding['artifact']['archive_bytes'] = len(BODY)
    binding['artifact']['verified_download_sha256'] = hashlib.sha256(BODY).hexdigest()
    rows = [assets.known_asset(i) for i in (598034903, 598034912)]
    for row in rows:
        row.update(bytes=len(BODY), sha256=hashlib.sha256(BODY).hexdigest())
        monkeypatch.setitem(assets.KNOWN_ASSETS, row['asset_id'], row)
    monkeypatch.setattr(assets.sys, 'platform', 'win32')
    checks = []
    monkeypatch.setattr(assets.cloud_dev, 'check_source', lambda *args: checks.append(args))
    source = {'commit': COMMIT, 'tree': TREE}
    current_input = None
    if current:
        # Deliberately synthetic IDs, never submitted to a live API.
        binding['run_id'] = 900001
        binding['artifact']['artifact_id'] = 900002
        current_input = {'input': {'controller_source': source, 'binding': binding}}
    env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'justintanghx/CostFlow-Signing', 'GITHUB_RUN_ATTEMPT': '1',
        'RUNNER_ENVIRONMENT': 'github-hosted', 'RUNNER_OS': 'Windows', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
        'GITHUB_ACTOR': 'justintanghx', 'GITHUB_TRIGGERING_ACTOR': 'justintanghx',
        'GITHUB_WORKFLOW_REF': 'justintanghx/CostFlow-Signing/' + assets.PAYLOAD_QA_WORKFLOW_PATH + '@refs/heads/' + assets.PAYLOAD_QA_BRANCH,
        'GITHUB_SHA': 'a' * 40, 'GITHUB_WORKFLOW_SHA': 'a' * 40,
        'GITHUB_REF': 'refs/heads/' + assets.PAYLOAD_QA_BRANCH, 'FROZEN_SOURCE_SHA': COMMIT, 'FROZEN_SOURCE_TREE': TREE,
        'GITHUB_TOKEN': 'synthetic-own-token', 'COSTFLOW_SOURCE_READ_TOKEN': 'synthetic-source-token', 'RUNNER_TEMP': str(tmp_path)}
    meta = [{'id': r['asset_id'], 'name': r['name'], 'size': r['bytes'], 'digest': 'sha256:' + r['sha256'], 'state': 'uploaded',
             'url': f"{assets.API_ROOT}/assets/{r['asset_id']}"} for r in rows]
    release = {'id': 399073136, 'tag_name': 'v2.4.6', 'target_commitish': rows[0]['source_sha'], 'draft': False, 'immutable': True, 'assets': meta}
    artifact = binding['artifact']
    # This is an immutable historical synthetic artifact, not live authority.
    # Replace only the consumer's module attribute; never patch stdlib datetime
    # or time, so pytest and other tests retain their real clocks.
    fixed_now = datetime(2026, 10, 6, 13, 9, 50, tzinfo=UTC)
    expiry = datetime.fromisoformat(artifact['expiry_utc'].replace('Z', '+00:00'))
    if drift in {'expiry_boundary', 'expired_now'}:
        fixed_now = expiry + timedelta(seconds=1 if drift == 'expired_now' else 0)
    else:
        assert datetime.fromisoformat(artifact['creation_utc'].replace('Z', '+00:00')) < fixed_now < expiry

    class FixtureDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now.replace(tzinfo=None) if tz is None else fixed_now.astimezone(tz)

    monkeypatch.setattr(assets, 'datetime', SimpleNamespace(datetime=FixtureDatetime, UTC=UTC))
    assert real_datetime.datetime is datetime and assets.datetime is not real_datetime
    started = fixed_now.isoformat()
    responses = [json_response({'id': binding['run_id'], 'run_attempt': 1, 'head_sha': binding['signing_commit'], 'conclusion': 'success'}),
        json_response({'id': artifact['artifact_id'], 'name': artifact['artifact_name'], 'expired': False, 'expires_at': artifact['expiry_utc'],
                       'workflow_run': {'id': binding['run_id'], 'head_sha': binding['signing_commit']}}), json_response(release),
        *[json_response(m) for m in meta], json_response({'ref': 'refs/tags/v2.4.6', 'object': {'type': 'commit', 'sha': rows[0]['source_sha']}}),
        Response(status=302, headers={'Location': 'https://synthetic.blob.core.windows.net/frozen?sig=synthetic-sensitive'}),
        Response(BODY), Response(BODY), Response(BODY)]
    if current:
        run = json.loads(responses[0].body.getvalue())
        run.update(status='completed', event='workflow_dispatch', path='.github/workflows/cloud-signing-fixed.yml', head_branch=binding['signing_tag'],
                   repository={'full_name': binding['repository']}, head_repository={'full_name': binding['repository']},
                   actor={'login': 'justintanghx'}, triggering_actor={'login': 'justintanghx'})
        responses[0].body = io.BytesIO(json.dumps(run).encode())
    transport = Transport(responses)
    staging = tmp_path / 'exact-inputs'
    if drift in {'expiry_boundary', 'expired_now'}:
        with pytest.raises(assets.AcquisitionError, match='Original job budget or artifact lifetime exhausted') as failure:
            assets.acquire_payload_qa_inputs(binding, source, staging, started, environ=env, transport=transport,
                                             current_input=current_input)
        # Elapsed time is zero: refusal must come from the unchanged real expiry
        # condition, before any transport call or staging creation.
        assert failure.value.cleanup == 'not-created' and not staging.exists()
        assert transport.calls == [] and len(transport.responses) == len(responses)
        return
    if drift is not None:
        if drift == 'outer_hash':
            responses[7].body = io.BytesIO(b'x' * len(BODY))
        else:
            index = 0 if drift in {'attempt_float', 'run_failed'} else 1
            value = json.loads(responses[index].body.getvalue())
            if drift == 'attempt_float':
                value['run_attempt'] = 1.0
            elif drift == 'run_failed':
                value['conclusion'] = 'failure'
            elif drift == 'workflow_id_float':
                value['workflow_run']['id'] = float(binding['run_id'])
            elif drift == 'expired':
                value['expired'] = True
            else:
                value['workflow_run']['head_sha'] = 'f' * 40
            responses[index].body = io.BytesIO(json.dumps(value).encode())
        with pytest.raises(assets.AcquisitionError) as failure:
            assets.acquire_payload_qa_inputs(binding, source, staging, started, environ=env, transport=transport,
                                             current_input=current_input)
        assert not staging.exists()
        assert failure.value.cleanup == ('removed' if drift == 'outer_hash' else 'not-created')
        assert all(secret not in json.dumps(failure.value.diagnostic()) for secret in ('synthetic-own-token', 'synthetic-source-token', 'sig='))
        return
    result = assets.acquire_payload_qa_inputs(binding, source, staging, started, environ=env, transport=transport,
                                            current_input=current_input)
    assert result['binary_hash_verified'] and result['downloaded_bytes'] == 3 * len(BODY) and not result['signing_performed']
    assert (staging / 'signed-outer.zip').read_bytes() == BODY
    assert len(checks) == 2 and not transport.responses
    assert any('/git/ref/tags/v2.4.6' in url for url, _, _ in transport.calls)
    if current:
        assert any('/actions/runs/900001' in url for url, _, _ in transport.calls)
        assert any('/actions/artifacts/900002/zip' in url for url, _, _ in transport.calls)
        assert not any('/actions/runs/37449626136' in url or '/actions/artifacts/11406935685' in url for url, _, _ in transport.calls)
    assert all('/artifacts/11387335504' not in url and '/artifacts/11387235747' not in url for url, _, _ in transport.calls)
    for url, headers, _ in transport.calls:
        if '.blob.core.windows.net' in url:
            assert 'Authorization' not in headers
        elif '/CostFlow-Signing/' in url:
            assert headers['Authorization'] == 'Bearer synthetic-own-token'
        else:
            assert headers['Authorization'] == 'Bearer synthetic-source-token'


@pytest.mark.parametrize('redirect', ['http://synthetic.blob.core.windows.net/a?sig=x', 'https://evil.example/a?sig=x',
    'https://synthetic.blob.core.windows.net:443/a?sig=x', 'https://user@synthetic.blob.core.windows.net/a?sig=x',
    'https://synthetic.blob.core.windows.net/a', 'https://synthetic.blob.core.windows.net/a?sig=x#private'])
def test_artifact_redirect_cannot_expand_credential_origin(redirect):
    with pytest.raises(assets.AcquisitionError):
        assets._validate_artifact_redirect(redirect)


@pytest.mark.parametrize('boundary', ['repository', 'ref', 'tag', 'main', 'other_branch', 'attempt', 'source', 'actor', 'triggering_actor',
    'workflow_path', 'push', 'workflow_call', 'missing_sha', 'malformed_sha', 'workflow_sha',
    'expired_clock', 'missing_token', 'same_token', 'outside_temp'])
def test_signing_qa_intake_blocks_before_any_network_or_output(tmp_path, monkeypatch, boundary):
    from datetime import UTC, datetime, timedelta

    from scripts import cloud_windows_acceptance as qa
    binding = qa.payload_qa_binding(qa.cloud_dev.ROOT / 'scripts/cloud_windows_payload_qa_binding.json', qa.PAYLOAD_QA_BINDING_SHA256)
    source = {'commit': COMMIT, 'tree': TREE}
    env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'justintanghx/CostFlow-Signing', 'GITHUB_RUN_ATTEMPT': '1',
        'RUNNER_ENVIRONMENT': 'github-hosted', 'RUNNER_OS': 'Windows', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
        'GITHUB_ACTOR': 'justintanghx', 'GITHUB_TRIGGERING_ACTOR': 'justintanghx',
        'GITHUB_WORKFLOW_REF': 'justintanghx/CostFlow-Signing/' + assets.PAYLOAD_QA_WORKFLOW_PATH + '@refs/heads/' + assets.PAYLOAD_QA_BRANCH,
        'GITHUB_SHA': 'a' * 40, 'GITHUB_WORKFLOW_SHA': 'a' * 40,
        'GITHUB_REF': 'refs/heads/' + assets.PAYLOAD_QA_BRANCH, 'FROZEN_SOURCE_SHA': COMMIT, 'FROZEN_SOURCE_TREE': TREE,
        'GITHUB_TOKEN': 'synthetic-own-token', 'COSTFLOW_SOURCE_READ_TOKEN': 'synthetic-source-token', 'RUNNER_TEMP': str(tmp_path)}
    keys = {'repository': 'GITHUB_REPOSITORY', 'ref': 'GITHUB_REF', 'attempt': 'GITHUB_RUN_ATTEMPT', 'source': 'FROZEN_SOURCE_SHA',
        'actor': 'GITHUB_ACTOR', 'triggering_actor': 'GITHUB_TRIGGERING_ACTOR', 'workflow_path': 'GITHUB_WORKFLOW_REF',
        'missing_sha': 'GITHUB_SHA', 'workflow_sha': 'GITHUB_WORKFLOW_SHA', 'missing_token': 'GITHUB_TOKEN'}
    if boundary in keys:
        env[keys[boundary]] = ''
    if boundary in {'tag', 'main', 'other_branch'}:
        env['GITHUB_REF'] = {'tag': 'refs/tags/' + assets.PAYLOAD_QA_BRANCH,
                             'main': 'refs/heads/main', 'other_branch': 'refs/heads/other'}[boundary]
        env['GITHUB_WORKFLOW_REF'] = 'justintanghx/CostFlow-Signing/' + assets.PAYLOAD_QA_WORKFLOW_PATH + '@' + env['GITHUB_REF']
    if boundary in {'push', 'workflow_call'}:
        env['GITHUB_EVENT_NAME'] = boundary
    if boundary == 'malformed_sha':
        env['GITHUB_SHA'] = env['GITHUB_WORKFLOW_SHA'] = 'invalid'
    if boundary == 'same_token':
        env['COSTFLOW_SOURCE_READ_TOKEN'] = env['GITHUB_TOKEN']
    if boundary == 'outside_temp':
        env['RUNNER_TEMP'] = str(tmp_path / 'different-root')
    start = datetime.now(UTC) - timedelta(seconds=1171 if boundary == 'expired_clock' else 0)
    monkeypatch.setattr(assets.sys, 'platform', 'win32')
    monkeypatch.setattr(assets.cloud_dev, 'check_source', lambda *_: None)
    transport = Transport([])
    staging = tmp_path / 'never-created'
    with pytest.raises(assets.AcquisitionError):
        assets.acquire_payload_qa_inputs(binding, source, staging, start.isoformat(), environ=env, transport=transport)
    assert not transport.calls and not staging.exists()


@pytest.mark.parametrize('boundary', ['controller', 'binding', 'signing_configuration'])
def test_current_source_substitution_blocks_before_reading_credential_values(tmp_path, monkeypatch, boundary):
    from datetime import UTC, datetime

    from scripts import cloud_windows_acceptance as qa
    binding = qa.payload_qa_binding(qa.cloud_dev.ROOT / 'scripts/cloud_windows_payload_qa_binding.json', qa.PAYLOAD_QA_BINDING_SHA256)
    source = {'commit': COMMIT, 'tree': TREE}
    current = {'input': {'controller_source': dict(source), 'binding': binding}}
    if boundary == 'controller':
        current['input']['controller_source']['commit'] = '0' * 40
    elif boundary == 'binding':
        current['input']['binding'] = {**binding, 'run_id': 900003}

    class NameOnlyEnvironment(dict):
        def get(self, key, *args):
            if key in {'GITHUB_TOKEN', 'COSTFLOW_SOURCE_READ_TOKEN', 'SIGNING_PFX'}:
                pytest.fail('No credential value access before source/isolation checks')
            return super().get(key, *args)

    env = NameOnlyEnvironment({'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'justintanghx/CostFlow-Signing',
        'GITHUB_RUN_ATTEMPT': '1', 'RUNNER_ENVIRONMENT': 'github-hosted', 'RUNNER_OS': 'Windows',
        'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': 'refs/heads/' + assets.PAYLOAD_QA_BRANCH,
        'GITHUB_ACTOR': 'justintanghx', 'GITHUB_TRIGGERING_ACTOR': 'justintanghx',
        'GITHUB_WORKFLOW_REF': 'justintanghx/CostFlow-Signing/' + assets.PAYLOAD_QA_WORKFLOW_PATH + '@refs/heads/' + assets.PAYLOAD_QA_BRANCH,
        'GITHUB_SHA': 'a' * 40, 'GITHUB_WORKFLOW_SHA': 'a' * 40, 'FROZEN_SOURCE_SHA': COMMIT, 'FROZEN_SOURCE_TREE': TREE})
    if boundary == 'signing_configuration':
        env['SIGNING_PFX'] = object()
    monkeypatch.setattr(assets.sys, 'platform', 'win32')
    transport = Transport([])
    with pytest.raises(assets.AcquisitionError) as failure:
        assets.acquire_payload_qa_inputs(binding, source, tmp_path / 'never-created', datetime.now(UTC).isoformat(),
                                         environ=env, transport=transport, current_input=current)
    assert failure.value.cleanup == 'not-created' and not transport.calls
    assert 'PFX' not in json.dumps(failure.value.diagnostic())
