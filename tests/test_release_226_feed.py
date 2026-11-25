from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.release_226_feed import main, prepare_release_feed


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
    return path


def _asset(path: Path, *, version: str, package_type: str) -> dict[str, object]:
    return {
        "PackageId": "CostFlow",
        "Version": version,
        "Type": package_type,
        "FileName": path.name,
        "SHA1": hashlib.sha1(path.read_bytes()).hexdigest().upper(),  # noqa: S324
        "SHA256": _sha256(path).upper(),
        "Size": path.stat().st_size,
    }


def _inputs(
    tmp_path: Path, *, release: str = "2.4.6", previous: str = "2.4.5"
) -> dict[str, Path]:
    baseline = tmp_path / f"CostFlow-{previous}-full.nupkg"
    full = tmp_path / f"CostFlow-{release}-full.nupkg"
    delta = tmp_path / f"CostFlow-{release}-delta.nupkg"
    baseline.write_bytes(f"accepted {previous} full".encode())
    import zipfile

    with zipfile.ZipFile(full, "w") as package:
        package.writestr("lib/app/CostFlow.exe", f"new {release} full".encode())
    delta.write_bytes(f"new {release} delta".encode())
    remote_baseline = {
        **_asset(baseline, version=previous, package_type="Full"),
        "FileName": f"CostFlow-{previous}-{_sha256(baseline)[:12]}-full.nupkg",
    }
    previous_feed = _write_json(
        tmp_path / "previous-feed.json",
        {
            "Assets": [
                remote_baseline,
                {
                    "PackageId": "CostFlow",
                    "Version": previous,
                    "Type": "Delta",
                    "FileName": f"CostFlow-{previous}-123456789abc-delta.nupkg",
                    "SHA1": "1" * 40,
                    "SHA256": "2" * 64,
                    "Size": 123,
                },
                {
                    "PackageId": "CostFlow",
                    "Version": "2.2.4",
                    "Type": "Full",
                    "FileName": "CostFlow-2.2.4-abcdef012345-full.nupkg",
                    "SHA1": "3" * 40,
                    "SHA256": "4" * 64,
                    "Size": 456,
                },
            ]
        },
    )
    generated = _write_json(
        tmp_path / "releases.win.json",
        {
            "Assets": [
                _asset(full, version=release, package_type="Full"),
                _asset(delta, version=release, package_type="Delta"),
                _asset(baseline, version=previous, package_type="Full"),
            ]
        },
    )
    return {
        "baseline": baseline,
        "full": full,
        "delta": delta,
        "previous": previous_feed,
        "generated": generated,
    }


def test_prepare_release_feed_content_addresses_new_packages_and_preserves_history(
    tmp_path: Path,
) -> None:
    paths = _inputs(tmp_path)

    result = prepare_release_feed(
        previous_feed_path=paths["previous"],
        generated_feed_path=paths["generated"],
        baseline_full_nupkg_path=paths["baseline"],
        full_nupkg_path=paths["full"],
        delta_nupkg_path=paths["delta"],
    )

    expected_full = tmp_path / f"CostFlow-2.4.6-{_sha256(result['full'])[:12]}-full.nupkg"
    expected_delta = tmp_path / f"CostFlow-2.4.6-{_sha256(result['delta'])[:12]}-delta.nupkg"
    assert result["full"] == expected_full
    assert result["delta"] == expected_delta
    assert expected_full.is_file() and expected_delta.is_file()
    assert not paths["full"].exists() and not paths["delta"].exists()
    feed = json.loads(paths["generated"].read_text(encoding="utf-8"))
    assert [row["Version"] for row in feed["Assets"]] == ["2.4.6", "2.4.6", "2.4.5", "2.4.5", "2.2.4"]
    assert feed["Assets"][0]["FileName"] == expected_full.name
    from costflow.services.package_content import package_content_digest

    assert feed["Assets"][0]["ContentDigest"] == package_content_digest(expected_full)
    assert feed["Assets"][1]["FileName"] == expected_delta.name
    assert feed["Assets"][2:] == json.loads(paths["previous"].read_text(encoding="utf-8"))["Assets"]


@pytest.mark.parametrize("baseline_has_edition", [False, True])
def test_first_database_downloads_once_and_later_releases_keep_delta(tmp_path, baseline_has_edition):
    import zipfile

    paths = _inputs(tmp_path)
    member = "lib/app/_internal/costflow/assets/business.sqlite"
    with zipfile.ZipFile(paths["baseline"], "w") as archive:
        archive.writestr("lib/app/CostFlow.exe", b"previous")
        if baseline_has_edition:
            archive.writestr(member, b"previous database")
    with zipfile.ZipFile(paths["full"], "a") as archive:
        archive.writestr(member, b"complete database")
    previous = json.loads(paths["previous"].read_text())
    generated = json.loads(paths["generated"].read_text())
    base = _asset(paths["baseline"], version="2.4.5", package_type="Full")
    previous["Assets"][0] = base
    generated["Assets"][2] = base
    generated["Assets"][0] = _asset(paths["full"], version="2.4.6", package_type="Full")
    _write_json(paths["previous"], previous)
    _write_json(paths["generated"], generated)
    result = prepare_release_feed(previous_feed_path=paths["previous"], generated_feed_path=paths["generated"],
                                  baseline_full_nupkg_path=paths["baseline"], full_nupkg_path=paths["full"],
                                  delta_nupkg_path=paths["delta"])
    rows = json.loads(result["feed"].read_text())["Assets"]
    assert [row["Type"] for row in rows if row["Version"] == "2.4.6"] == (
        ["Full", "Delta"] if baseline_has_edition else ["Full"]
    )
    assert rows[-len(previous["Assets"]):] == previous["Assets"]


@pytest.mark.parametrize("mutation", ["baseline_hash", "previous_version", "generated_hash"])
def test_prepare_release_feed_rejects_drift_before_renaming(
    tmp_path: Path, mutation: str
) -> None:
    paths = _inputs(tmp_path)
    if mutation == "baseline_hash":
        payload = json.loads(paths["previous"].read_text(encoding="utf-8"))
        payload["Assets"][0]["SHA256"] = "0" * 64
        _write_json(paths["previous"], payload)
    elif mutation == "previous_version":
        payload = json.loads(paths["previous"].read_text(encoding="utf-8"))
        for row in payload["Assets"]:
            row["Version"] = "2.2.4"
        _write_json(paths["previous"], payload)
    else:
        payload = json.loads(paths["generated"].read_text(encoding="utf-8"))
        payload["Assets"][0]["SHA256"] = "0" * 64
        _write_json(paths["generated"], payload)

    with pytest.raises(ValueError):
        prepare_release_feed(
            previous_feed_path=paths["previous"],
            generated_feed_path=paths["generated"],
            baseline_full_nupkg_path=paths["baseline"],
            full_nupkg_path=paths["full"],
            delta_nupkg_path=paths["delta"],
        )

    assert paths["full"].is_file()
    assert paths["delta"].is_file()


def test_prepare_release_feed_refuses_existing_content_addressed_target(tmp_path: Path) -> None:
    paths = _inputs(tmp_path)
    target = tmp_path / f"CostFlow-2.4.6-{_sha256(paths['full'])[:12]}-full.nupkg"
    target.write_bytes(b"existing")

    with pytest.raises(ValueError, match="already exists"):
        prepare_release_feed(
            previous_feed_path=paths["previous"],
            generated_feed_path=paths["generated"],
            baseline_full_nupkg_path=paths["baseline"],
            full_nupkg_path=paths["full"],
            delta_nupkg_path=paths["delta"],
        )

    assert paths["full"].is_file()
    assert paths["delta"].is_file()


@pytest.mark.parametrize("mutation", [None, "hash", "version", "malformed"])
def test_baseline_preflight_needs_no_built_assets_and_never_writes(
    tmp_path: Path, mutation: str | None
) -> None:
    paths = _inputs(tmp_path)
    if mutation:
        payload = json.loads(paths["previous"].read_text(encoding="utf-8"))
        if mutation == "hash":
            payload["Assets"][0]["SHA256"] = "0" * 64
        elif mutation == "version":
            payload["Assets"][0]["Version"] = "2.4.6"
        else:
            payload = {"Assets": []}
        _write_json(paths["previous"], payload)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    arguments = [
        "--validate-baseline-only", "--previous-feed", str(paths["previous"]),
        "--baseline-full-nupkg", str(paths["baseline"]),
    ]
    if mutation:
        with pytest.raises(ValueError):
            main(arguments)
    else:
        assert main(arguments) == 0
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_build_checks_baseline_before_generating_or_signing_assets() -> None:
    script = (Path(__file__).resolve().parents[1] / "scripts" / "release.ps1").read_text(
        encoding="utf-8-sig"
    )
    assert script.index("--validate-baseline-only") < script.index("python -m PyInstaller")


@pytest.mark.parametrize(
    ("requested", "current", "previous", "accepted"),
    [
        ("2.4.5", "2.4.5", "2.3.1", True),
        ("3.0.0", "3.0.0", "2.4.5", True),
        ("2.3.1", "2.4.5", "2.3.1", False),
        ("2.4.6", "2.4.5", "2.3.1", False),
        ("2.4.5", "2.4.5", "2.4.6", False),
        ("2.4.5", "2.4.5", "2.4.5", False),
    ],
)
def test_real_build_version_guard_accepts_minor_but_binds_current_and_older_baseline(
    tmp_path: Path, requested: str, current: str, previous: str, accepted: bool
) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if powershell is None:
        pytest.skip("PowerShell is required to execute the release version guard")
    script = (Path(__file__).resolve().parents[1] / "scripts" / "release.ps1").read_text(
        encoding="utf-8-sig"
    )
    start = script.index("    $releaseVersions = @(python -c ")
    guard = script[start:script.index('    $baselineName = ', start)]
    harness = tmp_path / "build-version-guard.ps1"
    harness.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        f"$Version = '{requested}'\n$requestedReleaseVersion = [version]$Version\n"
        "function python { $global:LASTEXITCODE = 0; "
        f"@('{current}', '{previous}') }}\n"
        + guard,
        encoding="utf-8-sig",
    )
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is accepted, result.stdout + result.stderr


def test_v2_application_and_release_versions_keep_separate_upgrade_baselines():
    from costflow import __version__
    from scripts.release_226_feed import PREVIOUS_VERSION, RELEASE_VERSION

    assert RELEASE_VERSION == "2.4.6"
    assert tuple(map(int, __version__.split("."))) > tuple(map(int, RELEASE_VERSION.split(".")))
    assert PREVIOUS_VERSION == "2.4.5"


def test_explicit_successor_feed_preserves_history_and_exact_baseline(tmp_path):
    paths = _inputs(tmp_path, release="2.4.10", previous="2.4.9")
    previous_bytes = paths["previous"].read_bytes()
    assert main([
        "--release-version", "2.4.10", "--previous-version", "2.4.9",
        "--previous-feed", str(paths["previous"]),
        "--generated-feed", str(paths["generated"]),
        "--baseline-full-nupkg", str(paths["baseline"]),
        "--full-nupkg", str(paths["full"]), "--delta-nupkg", str(paths["delta"]),
    ]) == 0
    rows = json.loads(paths["generated"].read_text())["Assets"]
    assert [row["Version"] for row in rows[:2]] == ["2.4.10", "2.4.10"]
    assert rows[2:] == json.loads(previous_bytes)["Assets"]
    assert paths["previous"].read_bytes() == previous_bytes
    assert rows[2]["SHA256"] == _sha256(paths["baseline"]).upper()


@pytest.mark.parametrize("previous,release", [("2.4.8", "2.4.10"), ("2.4.9", "2.4.9")])
def test_explicit_versions_do_not_accept_wrong_baseline_or_downgrade(tmp_path, previous, release):
    paths = _inputs(tmp_path, release="2.4.10", previous="2.4.9")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(ValueError):
        main([
            "--validate-baseline-only", "--release-version", release,
            "--previous-version", previous, "--previous-feed", str(paths["previous"]),
            "--baseline-full-nupkg", str(paths["baseline"]),
        ])
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
