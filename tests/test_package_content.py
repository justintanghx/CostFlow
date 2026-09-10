import hashlib
import json
import zipfile

import pytest

from costflow.services.package_content import bind_package_content, package_content_digest


def _package(path, *, reverse=False, changed=False):
    entries = [("lib/app/CostFlow.exe", b"signed executable"), ("CostFlow.nuspec", b"version 2.3.3")]
    if changed:
        entries[0] = (entries[0][0], b"changed executable")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED if reverse else zipfile.ZIP_STORED) as archive:
        for name, content in reversed(entries) if reverse else entries:
            item = zipfile.ZipInfo(name, date_time=(2026, 9, 10 if reverse else 9, 1, 0, 0))
            item.compress_type = archive.compression
            archive.writestr(item, content)
    return path


def test_package_digest_ignores_zip_container_but_binds_every_file(tmp_path):
    original = _package(tmp_path / "original.nupkg")
    rebuilt = _package(tmp_path / "rebuilt.nupkg", reverse=True)
    changed = _package(tmp_path / "changed.nupkg", changed=True)
    assert original.read_bytes() != rebuilt.read_bytes()
    assert package_content_digest(original) == package_content_digest(rebuilt)
    assert package_content_digest(original) != package_content_digest(changed)


@pytest.mark.parametrize("name", ["../outside", "/absolute", "lib/app/../file", "lib\\app\\file", "file:stream", "lib/file."])
def test_package_digest_rejects_ambiguous_windows_paths(tmp_path, name):
    path = tmp_path / "unsafe.nupkg"
    with zipfile.ZipFile(path, "w") as archive:
        item = zipfile.ZipInfo("safe")
        item.filename = name
        archive.writestr(item, b"payload")
    with pytest.raises(ValueError):
        package_content_digest(path)


def test_package_digest_rejects_case_collisions_and_symlinks(tmp_path):
    path = tmp_path / "collision.nupkg"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("lib/app/a", b"a")
        archive.writestr("lib/app/A", b"b")
    with pytest.raises(ValueError):
        package_content_digest(path)
    with zipfile.ZipFile(path, "w") as archive:
        link = zipfile.ZipInfo("link")
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        archive.writestr(link, "target")
    with pytest.raises(ValueError):
        package_content_digest(path)


def test_feed_content_metadata_requires_matching_download_bytes(tmp_path):
    package = _package(tmp_path / "CostFlow-2.3.3-full.nupkg")
    original = {"Assets": [{"FileName": package.name, "Type": "Full", "Version": "2.3.3",
                            "Size": package.stat().st_size, "SHA256": "0" * 64}]}
    feed = tmp_path / "releases.win.json"
    feed.write_text(json.dumps(original), encoding="utf-8")
    with pytest.raises(ValueError):
        bind_package_content(feed, package)
    assert json.loads(feed.read_text(encoding="utf-8")) == original
    original["Assets"][0]["SHA256"] = hashlib.sha256(package.read_bytes()).hexdigest()
    feed.write_text(json.dumps(original), encoding="utf-8")
    bind_package_content(feed, package)
    result = json.loads(feed.read_text(encoding="utf-8"))
    assert result["Assets"][0]["ContentDigest"] == package_content_digest(package)
    assert result["Assets"][0]["SHA256"] == original["Assets"][0]["SHA256"]


def test_feed_parser_retains_only_supported_complete_content_metadata(tmp_path):
    from costflow.services.velopack_bridge import VelopackAsset

    package = _package(tmp_path / "CostFlow-2.3.3-full.nupkg")
    content = package_content_digest(package)
    asset = {"PackageId": "CostFlow", "Version": "2.3.3", "Type": "Full",
             "FileName": package.name, "Size": package.stat().st_size, "SHA256": "a" * 64,
             "ContentDigest": content}
    assert VelopackAsset.from_dict(asset).content_digest == content
    for invalid in (None, {}, {**content, "schema_version": "unknown"},
                    {**content, "file_count": True}, {**content, "sha256": "broken"}):
        assert VelopackAsset.from_dict({**asset, "ContentDigest": invalid}).content_digest is None
