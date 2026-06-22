"""更新 bug 根治守卫: make_update_package 的 manifest 版本号必须锚定到 costflow.__version__。

背景(owner 2026-06-23 报障「点了更新重启后还弹更新」): 真因是 manifest.latest_version 与打包
二进制里实际的 __version__ 脱钩——manifest 写 2.1.0 但包里代码版本更低 → 用户更新后版本号永远
追不上 manifest → is_newer 恒真 → 无限弹更新。这些测试钉死「版本号单一锚定」不被回退。
"""

from __future__ import annotations

import os

import pytest

from costflow import __version__
from scripts.make_update_package import build_package


def _fake_dist(tmp_path):
    """造一个最小 dist/CostFlow: 一个 exe 占位 + 一个 _internal/ 里放一个文件。"""
    dist = tmp_path / "dist" / "CostFlow"
    (dist / "_internal").mkdir(parents=True)
    (dist / "CostFlow.exe").write_bytes(b"fake-exe")
    (dist / "_internal" / "code.pyc").write_bytes(b"fake-internal")
    return str(dist)


def test_version_defaults_to_baked_when_omitted(tmp_path):
    """不传版本 → manifest.latest_version 自动取 costflow.__version__。"""
    dist = _fake_dist(tmp_path)
    out = str(tmp_path / "release_out")
    m = build_package(None, dist, out)
    assert m["latest_version"] == __version__
    # zip 也按该版本命名, 且确实落了盘。
    assert os.path.isfile(os.path.join(out, f"CostFlow-{__version__}.zip"))


def test_matching_version_ok(tmp_path):
    """显式传与 __version__ 一致的版本 → 正常打包。"""
    dist = _fake_dist(tmp_path)
    out = str(tmp_path / "release_out")
    m = build_package(__version__, dist, out)
    assert m["latest_version"] == __version__


def test_mismatched_version_raises(tmp_path):
    """显式传与 __version__ 不一致的版本 → 立即报错(杜绝 manifest/二进制脱钩→无限弹更新)。"""
    dist = _fake_dist(tmp_path)
    out = str(tmp_path / "release_out")
    bogus = "99.99.99"
    assert bogus != __version__
    with pytest.raises(SystemExit):
        build_package(bogus, dist, out)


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
