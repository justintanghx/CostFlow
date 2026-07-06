"""Phase 6b 数据/代码物理分家: 出厂(frozen)版数据落 %APPDATA%\\CostFlow, 开发版仍在 <root>/data。

让自动更新替换安装目录代码时**绝不碰用户数据**(DB/state/备份)。tests 永不 frozen → 不受影响,
始终用显式 root 隔离。
"""

from __future__ import annotations

import os

import pytest

import costflow.paths as paths

pytestmark = pytest.mark.unit


def test_dev_data_dir_under_explicit_root(tmp_path):
    """开发(非 frozen)+ 显式 root → <root>/data, 不碰 %APPDATA%(各 worktree 隔离)。"""
    got = paths.data_dir(str(tmp_path))
    assert got == os.path.join(str(tmp_path), "data")
    assert os.path.isdir(got)


def test_frozen_data_dir_uses_appdata(tmp_path, monkeypatch):
    """出厂(frozen)版 → %APPDATA%\\CostFlow, 即便调用方传了安装目录 root 也忽略它。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    got = paths.data_dir("C:/Program Files/CostFlow")  # app 传安装目录, frozen 下应被忽略
    assert got == os.path.join(str(tmp_path), "CostFlow")
    assert "Program Files" not in got  # 绝不落在被更新覆盖的安装目录
    assert os.path.isdir(got)


def test_frozen_db_and_state_live_in_appdata(tmp_path, monkeypatch):
    """DB 与 state 子目录都跟着数据根走 %APPDATA% —— 更新换代码不丢库。"""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    base = os.path.join(str(tmp_path), "CostFlow")
    assert paths.db_path("C:/Program Files/CostFlow").startswith(base)
    assert paths.state_dir("C:/Program Files/CostFlow").startswith(base)


def test_appdata_base_falls_back_without_appdata_env(tmp_path, monkeypatch):
    """无 %APPDATA%(非 Windows 开发兜底)→ ~/.costflow。"""
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(paths.os.path, "expanduser", lambda p: str(tmp_path))
    assert paths.appdata_base() == os.path.join(str(tmp_path), ".costflow")
