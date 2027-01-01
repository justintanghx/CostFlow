"""Retained image supply requires reviewed immutable bytes and existing access."""

import hashlib
import io
import json
import subprocess
import urllib.error

import pytest

from scripts import ci_retained_policy_images as supply


def archive_record(payload=b"synthetic-reviewed-archive"):
    digest = hashlib.sha256(payload).hexdigest()
    return {
        "bytes": len(payload),
        "sha256": digest,
        "image_ids": list(supply.IMAGE_IDS),
        "pins": supply.pin_hashes(),
        "review": {
            "decision": "approved-for-existing-private-repository-readers-and-actions",
            "audit_report_sha256": "a" * 64,
        },
        "release_id": 10,
        "asset_id": 20,
        "release_tag": "ci-retained-policy-images-test",
        "name": f"retained-policy-originals-{digest[:12]}.docker.tar",
    }


def test_missing_supply_is_explicitly_unready(tmp_path):
    path = tmp_path / "lock.json"
    path.write_text(json.dumps({"version": 1, "repository": supply.REPOSITORY, "archive": None}))
    with pytest.raises(RuntimeError, match="not configured"):
        supply.validated_lock(path)


@pytest.mark.parametrize(
    "defect", ["size", "sha", "images", "pins", "approval", "audit", "repository"]
)
def test_unreviewed_or_mismatched_archive_contract_is_rejected(tmp_path, defect):
    value = {"version": 1, "repository": supply.REPOSITORY, "archive": archive_record()}
    archive = value["archive"]
    if defect == "size":
        archive["bytes"] = 0
    elif defect == "sha":
        archive["sha256"] = "unknown"
    elif defect == "images":
        archive["image_ids"] = ["sha256:" + "c" * 64]
    elif defect == "pins":
        archive["pins"] = {}
    elif defect == "approval":
        archive["review"]["decision"] = "pending"
    elif defect == "audit":
        archive["review"]["audit_report_sha256"] = ""
    else:
        value["repository"] = "another/repo"
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(value))
    with pytest.raises(RuntimeError):
        supply.validated_lock(path)


def test_hash_verified_before_any_docker_load_and_exact_ids_checked(tmp_path):
    payload = b"synthetic-reviewed-archive"
    path = tmp_path / "original.tar"
    path.write_bytes(payload)
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        assert command[:3] == ["docker", "--host", supply.LOCAL_DOCKER]
        assert kwargs["env"]["DOCKER_HOST"] == supply.LOCAL_DOCKER
        assert "DOCKER_CONTEXT" not in kwargs["env"]
        if "load" in command:
            assert kwargs["stdin"].read() == payload
        if "info" in command:
            return subprocess.CompletedProcess(
                command, 0, '[["driver-type","io.containerd.snapshotter.v1"]]', ""
            )
        return subprocess.CompletedProcess(
            command,
            0,
            command[-1] + "|linux|amd64|" + command[-1] + "|" + supply.CONFIG_DIGESTS[command[-1]]
            if "inspect" in command
            else "",
            "",
        )

    supply.load_archive(path, archive_record(), run=run)
    assert commands[1][3:] == ["image", "load"]
    assert [command[-1] for command in commands[2:]] == list(supply.IMAGE_IDS)
    commands.clear()
    path.write_bytes(b"x" * len(payload))
    with pytest.raises(RuntimeError, match="hash mismatch"):
        supply.load_archive(path, archive_record(), run=run)
    assert not commands


def test_wrong_loaded_image_platform_cannot_pass(tmp_path):
    path = tmp_path / "original.tar"
    path.write_bytes(b"synthetic-reviewed-archive")

    def run(command, **kwargs):
        if "info" in command:
            return subprocess.CompletedProcess(
                command, 0, '[["driver-type","io.containerd.snapshotter.v1"]]', ""
            )
        return subprocess.CompletedProcess(command, 0, command[-1] + "|windows|amd64", "")

    with pytest.raises(RuntimeError, match="platform mismatch"):
        supply.load_archive(path, archive_record(), run=run)


def test_classic_image_store_is_refused_before_load(tmp_path):
    path = tmp_path / "original.tar"
    path.write_bytes(b"synthetic-reviewed-archive")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, '[["Backing Filesystem","extfs"]]', "")

    with pytest.raises(RuntimeError, match="containerd"):
        supply.load_archive(path, archive_record(), run=run)
    assert len(calls) == 1 and "info" in calls[0]


def test_private_redirect_never_forwards_token(tmp_path, monkeypatch):
    archive = archive_record()
    calls = []

    def open_url(url, *, token="", binary=False):
        calls.append((url, token, binary))
        if "/releases/10" in url:
            return io.BytesIO(
                json.dumps(
                    {
                        "tag_name": archive["release_tag"],
                        "assets": [
                            {
                                "id": 20,
                                "name": archive["name"],
                                "size": archive["bytes"],
                                "state": "uploaded",
                            }
                        ],
                    }
                ).encode()
            )
        if "/assets/20" in url:
            raise urllib.error.HTTPError(
                url,
                302,
                "redirect",
                {
                    "Location": "https://release-assets.githubusercontent.com/synthetic?signature=private"
                },
                None,
            )
        return io.BytesIO(b"synthetic-reviewed-archive")

    monkeypatch.setattr(supply, "github_open", open_url)
    destination = tmp_path / "download.tar"
    supply.download(archive, destination, token="synthetic-token")
    assert calls[-1][1] == ""
    assert destination.read_bytes() == b"synthetic-reviewed-archive"
    with pytest.raises(RuntimeError):
        supply.download(archive, destination, token="synthetic-token")


def test_failed_access_is_closed_without_token_or_url_disclosure(tmp_path, monkeypatch):
    calls = []

    def fail(url, **kwargs):
        calls.append(url)
        raise RuntimeError("private-token and signed-secret-url")

    monkeypatch.setattr(supply, "github_open", fail)
    with pytest.raises(RuntimeError, match="no alternate access") as error:
        supply.download(archive_record(), tmp_path / "archive.tar", token="private-token")
    assert "private-token" not in str(error.value)
    assert len(calls) == 1
    assert not (tmp_path / "archive.tar").exists()


@pytest.mark.parametrize(
    "location", ["http://release-assets.githubusercontent.com/x", "https://example.invalid/x"]
)
def test_asset_redirect_to_unapproved_origin_is_not_followed(tmp_path, monkeypatch, location):
    archive = archive_record()
    calls = []

    def open_url(url, *, token="", binary=False):
        calls.append(url)
        if "/releases/10" in url:
            return io.BytesIO(
                json.dumps(
                    {
                        "tag_name": archive["release_tag"],
                        "assets": [
                            {
                                "id": 20,
                                "name": archive["name"],
                                "size": archive["bytes"],
                                "state": "uploaded",
                            }
                        ],
                    }
                ).encode()
            )
        raise urllib.error.HTTPError(url, 302, "redirect", {"Location": location}, None)

    monkeypatch.setattr(supply, "github_open", open_url)
    with pytest.raises(RuntimeError, match="no alternate access"):
        supply.download(archive, tmp_path / "archive.tar", token="synthetic-token")
    assert len(calls) == 2
    assert all(url.startswith("https://api.github.com/") for url in calls)
    assert not (tmp_path / "archive.tar").exists()


def test_supply_lock_rejects_duplicate_identity_fields(tmp_path):
    path = tmp_path / "lock.json"
    path.write_text('{"version":1,"version":1}')
    with pytest.raises(RuntimeError, match="Duplicate"):
        supply.validated_lock(path)


def test_private_fixture_stays_pinned_and_corrupt_bytes_never_reach_docker(tmp_path):
    lock = json.loads((supply.ROOT / "config/ci_retained_policy_images.json").read_bytes())
    archive = lock["archive"]
    assert lock["version"] == 2
    assert archive["repository"] == "justintanghx/CostFlow-CI-Fixtures"
    assert archive["image_ids"] == list(supply.IMAGE_IDS)
    assert archive["pins"] == supply.pin_hashes()
    assert len(archive["parts"]) >= 2
    path = tmp_path / "lock.json"

    def validated():
        path.write_text(json.dumps(lock))
        return supply.validated_lock(path)

    assert validated() == archive
    for item, key, value in (
        (archive, "repository", supply.REPOSITORY),
        (archive, "commit", "main"),
        (archive["review"], "decision", "pending"),
        (archive["parts"][0], "name", "../outside"),
        (archive["parts"][0], "bytes", -1),
        (archive["parts"][0], "sha256", "absent"),
        (archive, "pins", {}),
        (archive, "image_ids", []),
    ):
        saved = item[key]
        item[key] = value
        with pytest.raises(RuntimeError):
            validated()
        item[key] = saved

    source = tmp_path / "fixture"
    source.mkdir()
    report = b"test-only review"
    (source / "audit.json").write_bytes(report)
    archive["review"]["audit_report_sha256"] = hashlib.sha256(report).hexdigest()
    archive["sha256"] = hashlib.sha256(b"abcdef").hexdigest()
    archive["bytes"] = 6
    archive["parts"] = [
        {"name": f"originals.tar.part{i:03}", "sha256": hashlib.sha256(data).hexdigest(), "bytes": 3}
        for i, data in enumerate([b"abc", b"def"], 1)
    ]
    first = source / "originals.tar.part001"
    first.write_bytes(b"abc")
    last = source / "originals.tar.part002"
    last.write_bytes(b"bad")
    with pytest.raises(RuntimeError):
        supply.assemble_private(source, tmp_path / "bad.tar", validated())
    last.write_bytes(b"def")
    target = tmp_path / "ok.tar"
    supply.assemble_private(source, target, validated())
    assert target.read_bytes() == b"abcdef"
    (source / "audit.json").write_bytes(b"changed")
    with pytest.raises(RuntimeError):
        supply.assemble_private(source, tmp_path / "unreviewed.tar", validated())
