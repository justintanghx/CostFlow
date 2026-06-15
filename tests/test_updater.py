"""Phase 6 自动更新核心: 版本比较 / 清单解析 / sha256 校验(纯逻辑离线测)。"""

from __future__ import annotations

import hashlib

from costflow.services.updater import (
    check_for_update,
    is_newer,
    parse_version,
    verify_download,
)


def test_parse_version_pads_and_numeric():
    assert parse_version("2.1") == (2, 1)
    assert parse_version("2.10.3") == (2, 10, 3)
    assert parse_version("") == (0,)
    assert parse_version("v2.0.0-beta1") == (2, 0, 0, 1)  # 非数字段计 0, 数字提取


def test_is_newer_numeric_not_lexicographic():
    assert is_newer("2.10.0", "2.9.0")  # 数值比较: 10 > 9(字符串会错判)
    assert is_newer("2.0.1", "2.0.0")
    assert is_newer("2.1.0", "2.0.5")
    assert not is_newer("2.0.0", "2.0.0")  # 相等不算新
    assert not is_newer("2.0", "2.0.0")  # 补零对齐: 2.0 == 2.0.0
    assert not is_newer("1.9.9", "2.0.0")


def test_check_for_update_available():
    info = check_for_update(
        {
            "latest_version": "2.1.0",
            "url": "https://x/CostFlow-2.1.0.zip",
            "sha256": "ABC123",
            "notes": "修了若干",
        },
        "2.0.0",
    )
    assert info.available
    assert info.latest_version == "2.1.0"
    assert info.url.endswith("2.1.0.zip")
    assert info.sha256 == "abc123"  # 归一小写
    assert info.notes == "修了若干"


def test_check_for_update_up_to_date():
    info = check_for_update({"latest_version": "2.0.0"}, "2.0.0")
    assert not info.available


def test_check_for_update_missing_latest_degrades_safe():
    info = check_for_update({}, "2.0.0")
    assert not info.available and info.latest_version == "2.0.0"


def test_verify_download_matches(tmp_path):
    p = tmp_path / "pkg.zip"
    data = b"hello costflow update"
    p.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    assert verify_download(str(p), digest)
    assert verify_download(str(p), digest.upper())  # 大小写无关
    assert not verify_download(str(p), "deadbeef")  # 不匹配


def test_verify_download_requires_fingerprint(tmp_path):
    p = tmp_path / "pkg.zip"
    p.write_bytes(b"x")
    assert not verify_download(str(p), "")  # 无指纹 → 绝不放行
    assert not verify_download(str(tmp_path / "missing.zip"), "abc")  # 文件不存在 → False
