"""更新 bug 根治守卫: make_update_package 的 manifest 版本号必须锚定到 dist 实际烤进的版本。

背景(owner 2026-06-23 报障「点了更新重启后还弹更新」): 真因是 manifest.latest_version 与打包
二进制里实际的版本脱钩——manifest 写 X 但包里代码版本 < X → 用户更新后版本号永远追不上 manifest →
is_newer 恒真 → 无限弹更新。对抗审查进一步指出: 只看「源码树 __version__」不够, 若 dist 是用别的
源码构建的(改了源码但忘重建 dist)仍会脱钩。故版本号锚定到 **dist 内的版本指纹**
(_internal/_baked_version.txt, 构建时由 CostFlow.spec 写入), 退一步才用源码版本。这些测试钉死它。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from costflow import __version__
from scripts.make_update_package import build_package

_SENTINEL = object()
ROOT = Path(__file__).resolve().parents[1]


def _fake_dist(tmp_path, baked=_SENTINEL):
    """造最小 dist/CostFlow: exe + _internal/。baked: 写进 _baked_version.txt 的版本指纹;
    传 None=不写指纹(模拟老 dist); 默认=写当前 __version__。"""
    dist = tmp_path / "dist" / "CostFlow"
    (dist / "_internal").mkdir(parents=True)
    (dist / "CostFlow.exe").write_bytes(b"fake-exe")
    (dist / "_internal" / "code.pyc").write_bytes(b"fake-internal")
    if baked is _SENTINEL:
        baked = __version__
    if baked is not None:
        (dist / "_internal" / "_baked_version.txt").write_text(str(baked), encoding="utf-8")
    return str(dist)


def test_version_defaults_to_dist_stamp(tmp_path):
    """不传版本 → manifest.latest_version 自动取 dist 版本指纹。"""
    dist = _fake_dist(tmp_path)
    out = str(tmp_path / "release_out")
    m = build_package(None, dist, out)
    assert m["latest_version"] == __version__
    assert os.path.isfile(os.path.join(out, f"CostFlow-{__version__}.zip"))


def test_matching_version_ok(tmp_path):
    """显式传与指纹一致的版本 → 正常打包。"""
    dist = _fake_dist(tmp_path)
    out = str(tmp_path / "release_out")
    m = build_package(__version__, dist, out)
    assert m["latest_version"] == __version__


def test_mismatched_version_raises(tmp_path):
    """显式传与指纹不一致的版本 → 立即报错。"""
    dist = _fake_dist(tmp_path)
    out = str(tmp_path / "release_out")
    with pytest.raises(SystemExit):
        build_package("99.99.99", dist, out)


def test_dist_stamp_is_authoritative_over_source(tmp_path):
    """★核心: dist 指纹是权威。指纹=2.0.0-distonly(≠源码__version__)→ manifest 用指纹值,
    不用源码值。这堵住「改了源码版本但 dist 陈旧」的脱钩。"""
    distonly = "2.0.0-distonly"
    assert distonly != __version__
    dist = _fake_dist(tmp_path, baked=distonly)
    out = str(tmp_path / "release_out")
    m = build_package(None, dist, out)
    assert m["latest_version"] == distonly  # 用 dist 的真实版本, 不是源码 __version__


def test_passed_version_must_match_dist_stamp(tmp_path):
    """传的版本即便==源码__version__, 但≠dist指纹 → 报错(指纹才是包内二进制真实版本)。"""
    dist = _fake_dist(tmp_path, baked="2.0.0-distonly")
    out = str(tmp_path / "release_out")
    with pytest.raises(SystemExit):
        build_package(__version__, dist, out)


def test_no_stamp_falls_back_to_source(tmp_path, capsys):
    """老 dist 无指纹 → 退回源码 __version__ 并告警(不报错, 但提示可能脱钩)。"""
    dist = _fake_dist(tmp_path, baked=None)
    out = str(tmp_path / "release_out")
    m = build_package(None, dist, out)
    assert m["latest_version"] == __version__
    assert "无版本指纹" in capsys.readouterr().out  # 给了告警


def test_manifest_sha_matches_zip(tmp_path):
    """manifest 的 sha256 必须等于实际 zip 的 sha256(下载校验前提)。"""
    import hashlib

    dist = _fake_dist(tmp_path)
    out = str(tmp_path / "release_out")
    m = build_package(None, dist, out)
    zip_path = os.path.join(out, f"CostFlow-{__version__}.zip")
    h = hashlib.sha256()
    with open(zip_path, "rb") as fh:
        h.update(fh.read())
    assert m["sha256"] == h.hexdigest()


def test_223_release_is_exact_gate_and_certificate_store_only() -> None:
    release = (ROOT / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")
    full_setup = (ROOT / "scripts" / "build_full_setup.py").read_text(encoding="utf-8")
    check = (ROOT / "scripts" / "check.ps1").read_text(encoding="utf-8-sig")

    recovery = release.split("function Invoke-ProductRecoveryBuild", 1)[1].split(
        "if ($productRecoveryRelease)", 1
    )[0]
    assert 'schema = "costflow.product_recovery_signed_build.v1"' in recovery
    assert '$gate.source_commit -ne $sourceCommit' in recovery
    assert '$gate.source_tree -ne $sourceTree' in recovery
    assert 'Get-Item -LiteralPath "Cert:\\CurrentUser\\My\\$thumbprint"' in recovery
    assert '"/sha1 $thumbprint' in recovery
    assert '--cert-thumbprint $thumbprint' in recovery
    assert 'SetEnvironmentVariable("COSTFLOW_PFX_PASSWORD", $null, "Process")' in recovery
    assert "$PfxPath" not in recovery
    assert "$pfxPwd" not in recovery
    assert 'remote_writes = $false' in recovery
    assert 'pfx_used = $false' in recovery
    assert '"CostFlow-win-Setup-$Version.exe"' in recovery
    assert '"CostFlow-win-Portable-$Version.zip"' in recovery
    assert 'Move-Item -LiteralPath $setupExe -Destination $versionedSetupExe' in recovery
    assert 'Move-Item -LiteralPath $portableZip -Destination $versionedPortableZip' in recovery
    assert '$Version -ne [string]$releaseVersions[0]' in recovery
    assert 'from costflow import __version__' in recovery
    assert 'from scripts.release_226_feed import PREVIOUS_VERSION' in recovery
    assert 'else PREVIOUS_VERSION)' in recovery
    assert '$PreviousVersion)' in recovery
    assert '[version]$baselineVersion -ge $requestedReleaseVersion' in recovery
    assert '$baselineName = "CostFlow-$baselineVersion-full.nupkg"' in recovery
    assert 'delta baseline must be the preceding full nupkg' in recovery
    assert "2.2.3+ Build requires the previous public feed" in recovery
    assert "scripts\\release_226_feed.py" in recovery
    assert 'previous_feed = [ordered]@{' in recovery
    assert '2.2.3 delta baseline must be CostFlow-2.2.2-full.nupkg' not in recovery
    assert 'source_commit = $sourceCommit' in check
    assert 'source_tree = $sourceTree' in check
    assert "[switch]$AllowMissingPostgres" in check
    assert "if (-not $AllowMissingPostgres)" in check
    assert '$laneSummary.postgres_binding_mode -ne "explicit_dsn"' in check
    assert '$laneC[0].counts.skipped -ne 0' in check
    assert 'Record-Section "postgres_contract"' in check
    assert 'git describe --tags --abbrev=0 --match "v[0-9]*" HEAD^' in check
    assert '"scripts/check_touched_ruff.py"' in check
    assert 'touched_source = $ruffDeltaExit' in check
    assert 'touched_source_ruff = Observed-File $ruffDeltaPath' in check
    assert '$gate.postgres_required -ne $true' in recovery
    assert '$gate.postgres_binding_mode -ne "explicit_dsn"' in recovery
    assert 'Where-Object { $_.name -eq "postgres_contract" }' in recovery
    assert '$laneC[0].counts.skipped -ne 0' in recovery
    assert 'schema -ne "costflow.touched_ruff.v1"' in recovery
    assert '$ruffDelta.new_diagnostic_count -ne 0' in recovery
    assert 'Record-Section "advisory_format_debt"' in check
    assert 'vpk portable asset is missing' in recovery
    assert 'vpk portable executable does not match the signed application byte' in recovery
    assert 'New-PortableZip -SourceRoot $portableStage' not in recovery
    assert '"--cert-thumbprint"' in full_setup
    assert '"/sha1"' in full_setup
    assert "证书库签名与 PFX 签名参数不能同时使用" in full_setup


def test_226_operator_entry_is_gate_build_then_independent_tail() -> None:
    release = (ROOT / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")
    build_manual = (ROOT / "docs" / "BUILD_EXE.md").read_text(encoding="utf-8")
    development = (ROOT / "docs" / "DEVELOPMENT.md").read_text(encoding="utf-8")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    current_header = release.split("#>", 1)[0]
    recovery = release.split("function Invoke-ProductRecoveryBuild", 1)[1].split(
        "if ($productRecoveryRelease)", 1
    )[0]
    product_recovery_dispatch = release.split("if ($productRecoveryRelease)", 1)[1].split(
        "# ============================================================================",
        1,
    )[0]

    assert "retained Gate" in current_header
    assert "certificate store" in current_header
    assert "scripts/release_226_tail.py" in current_header
    assert "PFX" not in current_header
    assert "scripts/release_226_tail.py" in recovery
    assert "Invoke-ProductRecoveryBuild" in product_recovery_dispatch
    assert "return" in product_recovery_dispatch

    current_manual = build_manual.split("### 7.4", 1)[0]
    assert "scripts/check.ps1" in current_manual
    assert "scripts/release.ps1" in current_manual
    assert "scripts/release_226_tail.py" in current_manual
    assert "release_wipe_cloud.sql" not in current_manual
    assert "release_to_cos.py" not in current_manual
    assert "coscmd upload --recursive" not in current_manual
    assert "--pfx" not in current_manual
    assert "COSTFLOW_PFX_PASSWORD" not in current_manual

    assert f"{__version__} candidate" in development
    assert "scripts/release_226_tail.py" in development
    assert changelog.startswith(f"# CostFlow_X 版本演进\n\n## {__version__}\n")
    assert "\n## 2.2.6\n" in changelog


def test_touched_ruff_compares_structured_diagnostics_not_only_added_lines(
    tmp_path: Path,
) -> None:
    from scripts.check_touched_ruff import _new_diagnostics

    current_root = tmp_path / "current"
    baseline_root = tmp_path / "baseline"
    current_file = current_root / "costflow" / "module.py"
    baseline_file = baseline_root / "costflow" / "module.py"
    current_file.parent.mkdir(parents=True)
    baseline_file.parent.mkdir(parents=True)
    baseline_file.write_text(
        "from typing import List\nvalue: List[int] = []\n",
        encoding="utf-8",
    )
    current_file.write_text(
        "# inserted header\nfrom typing import List\nvalue: List[int] = []\n",
        encoding="utf-8",
    )

    def diagnostic(
        path: Path,
        code: str,
        message: str,
        row: int,
        *,
        end_column: int = 5,
    ) -> dict[str, object]:
        return {
            "filename": str(path),
            "code": code,
            "message": message,
            "location": {"row": row, "column": 1},
            "end_location": {"row": row, "column": end_column},
        }

    baseline = [diagnostic(baseline_file, "UP006", "old debt", 2)]
    current = [diagnostic(current_file, "UP006", "old debt", 3)]

    assert _new_diagnostics(
        current,
        baseline,
        current_root=current_root,
        baseline_root=baseline_root,
    ) == []


def test_touched_ruff_rejects_same_diagnostic_moved_to_changed_code(tmp_path: Path) -> None:
    from scripts.check_touched_ruff import _new_diagnostics

    current_root = tmp_path / "current"
    baseline_root = tmp_path / "baseline"
    current_file = current_root / "costflow" / "module.py"
    baseline_file = baseline_root / "costflow" / "module.py"
    current_file.parent.mkdir(parents=True)
    baseline_file.parent.mkdir(parents=True)
    baseline_file.write_text("value: List[int] = []\n", encoding="utf-8")
    current_file.write_text(
        "value: list[int] = []\nother: List[str] = []\n",
        encoding="utf-8",
    )

    baseline = [
        {
            "filename": str(baseline_file),
            "code": "UP006",
            "message": "old debt",
            "location": {"row": 1, "column": 1},
            "end_location": {"row": 1, "column": 5},
        }
    ]
    current = [
        {
            "filename": str(current_file),
            "code": "UP006",
            "message": "old debt",
            "location": {"row": 2, "column": 1},
            "end_location": {"row": 2, "column": 5},
        }
    ]

    assert _new_diagnostics(
        current,
        baseline,
        current_root=current_root,
        baseline_root=baseline_root,
    ) == [
        {
            "path": "costflow/module.py",
            "code": "UP006",
            "message": "old debt",
            "row": 2,
            "column": 1,
        }
    ]


def test_touched_ruff_rejects_changed_diagnostic_span(tmp_path: Path) -> None:
    from scripts.check_touched_ruff import _new_diagnostics

    current_root = tmp_path / "current"
    baseline_root = tmp_path / "baseline"
    current_file = current_root / "costflow" / "module.py"
    baseline_file = baseline_root / "costflow" / "module.py"
    current_file.parent.mkdir(parents=True)
    baseline_file.parent.mkdir(parents=True)
    current_file.write_text("value: List[int] = []\n", encoding="utf-8")
    baseline_file.write_text("value: List[int] = []\n", encoding="utf-8")
    baseline = [
        {
            "filename": str(baseline_file),
            "code": "UP006",
            "message": "old debt",
            "location": {"row": 1, "column": 1},
            "end_location": {"row": 1, "column": 5},
        }
    ]
    current = [
        {
            "filename": str(current_file),
            "code": "UP006",
            "message": "old debt",
            "location": {"row": 1, "column": 1},
            "end_location": {"row": 1, "column": 40},
        }
    ]

    assert _new_diagnostics(
        current,
        baseline,
        current_root=current_root,
        baseline_root=baseline_root,
    ) == [
        {
            "path": "costflow/module.py",
            "code": "UP006",
            "message": "old debt",
            "row": 1,
            "column": 1,
        }
    ]


def test_touched_ruff_keeps_moved_import_diagnostics_as_existing_debt(
    tmp_path: Path,
) -> None:
    from scripts.check_touched_ruff import _new_diagnostics

    current_root = tmp_path / "current"
    baseline_root = tmp_path / "baseline"
    current_file = current_root / "costflow" / "module.py"
    baseline_file = baseline_root / "costflow" / "module.py"
    current_file.parent.mkdir(parents=True)
    baseline_file.parent.mkdir(parents=True)
    baseline_file.write_text(
        "from typing import Dict, Iterable, List\nfrom example import (\n",
        encoding="utf-8",
    )
    current_file.write_text(
        "# explicit-key migration\n"
        "from typing import Iterable, List\n"
        "from example import (\n",
        encoding="utf-8",
    )

    def diagnostic(path: Path, code: str, message: str, row: int) -> dict[str, object]:
        return {
            "filename": str(path),
            "code": code,
            "message": message,
            "location": {"row": row, "column": 1},
            "end_location": {"row": row, "column": 5},
        }

    baseline = [
        diagnostic(
            baseline_file,
            "UP035",
            "`typing.List` is deprecated, use `list` instead",
            1,
        ),
        diagnostic(
            baseline_file,
            "E402",
            "Module level import not at top of file",
            2,
        ),
        diagnostic(
            baseline_file,
            "UP035",
            "Import from `collections.abc` instead: `Iterable`",
            1,
        ),
    ]
    current = [
        diagnostic(
            current_file,
            "UP035",
            "`typing.List` is deprecated, use `list` instead",
            2,
        ),
        diagnostic(
            current_file,
            "E402",
            "Module level import not at top of file",
            3,
        ),
        diagnostic(
            current_file,
            "UP035",
            "Import from `collections.abc` instead: `Iterable`",
            2,
        ),
    ]

    assert _new_diagnostics(
        current,
        baseline,
        current_root=current_root,
        baseline_root=baseline_root,
    ) == []
