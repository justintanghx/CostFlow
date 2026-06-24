"""cert_installer 单测 — 纯 mock subprocess, 不真改 cert store."""

from __future__ import annotations

import subprocess

from costflow.services import cert_installer as ci


def _fake_run(stdout: str, returncode: int = 0):
    """构造 subprocess.run 的假返回."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def test_is_ca_in_trusted_publisher_found(monkeypatch):
    """certutil 输出含 'CostFlow Internal CA' → True."""
    stdout = """================ Certificate 0 ================
Serial Number: abc
Issuer: CN=CostFlow Internal CA
Subject: CN=CostFlow Internal CA
"""
    monkeypatch.setattr("subprocess.run", lambda *a, **k: _fake_run(stdout))
    assert ci.is_ca_in_trusted_publisher() is True


def test_is_ca_in_trusted_publisher_not_found(monkeypatch):
    """certutil 输出不含 CN → False."""
    stdout = "Some other certificate\nIssuer: CN=Microsoft Root\n"
    monkeypatch.setattr("subprocess.run", lambda *a, **k: _fake_run(stdout))
    assert ci.is_ca_in_trusted_publisher() is False


def test_is_ca_in_trusted_publisher_case_insensitive(monkeypatch):
    """大小写不应影响匹配."""
    stdout = "Subject: cn=costflow internal ca\n"
    monkeypatch.setattr("subprocess.run", lambda *a, **k: _fake_run(stdout))
    assert ci.is_ca_in_trusted_publisher() is True


def test_is_ca_in_trusted_publisher_returns_none_when_certutil_missing(monkeypatch):
    """非 Win / certutil 不在 → None."""

    def fake_run(*a, **k):
        raise FileNotFoundError("certutil not found")

    monkeypatch.setattr("subprocess.run", fake_run)
    assert ci.is_ca_in_trusted_publisher() is None


def test_is_ca_in_trusted_publisher_returns_none_on_timeout(monkeypatch):
    def fake_run(*a, **k):
        raise subprocess.TimeoutExpired(cmd="certutil", timeout=10)

    monkeypatch.setattr("subprocess.run", fake_run)
    assert ci.is_ca_in_trusted_publisher() is None


def test_is_ca_in_trusted_publisher_returns_none_on_nonzero_rc(monkeypatch):
    """certutil 返非 0 → 查询失败 → None."""
    monkeypatch.setattr("subprocess.run", lambda *a, **k: _fake_run("error", returncode=1))
    assert ci.is_ca_in_trusted_publisher() is None


def test_is_ca_in_root_found(monkeypatch):
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **k: _fake_run("Subject: CN=CostFlow Internal CA"),
    )
    assert ci.is_ca_in_root() is True


def test_is_ca_in_root_not_found(monkeypatch):
    monkeypatch.setattr("subprocess.run", lambda *a, **k: _fake_run("nothing"))
    assert ci.is_ca_in_root() is False


def test_ca_status_returns_trusted_plus_root(monkeypatch):
    """两个 store 都装好 → 'trusted+root'."""
    monkeypatch.setattr(ci, "is_ca_in_trusted_publisher", lambda: True)
    monkeypatch.setattr(ci, "is_ca_in_root", lambda: True)
    assert ci.ca_status() == "trusted+root"


def test_ca_status_returns_trusted_only(monkeypatch):
    monkeypatch.setattr(ci, "is_ca_in_trusted_publisher", lambda: True)
    monkeypatch.setattr(ci, "is_ca_in_root", lambda: False)
    assert ci.ca_status() == "trusted_only"


def test_ca_status_returns_root_only(monkeypatch):
    monkeypatch.setattr(ci, "is_ca_in_trusted_publisher", lambda: False)
    monkeypatch.setattr(ci, "is_ca_in_root", lambda: True)
    assert ci.ca_status() == "root_only"


def test_ca_status_returns_missing(monkeypatch):
    monkeypatch.setattr(ci, "is_ca_in_trusted_publisher", lambda: False)
    monkeypatch.setattr(ci, "is_ca_in_root", lambda: False)
    assert ci.ca_status() == "missing"


def test_ca_status_returns_error_when_certutil_fails(monkeypatch):
    monkeypatch.setattr(ci, "is_ca_in_trusted_publisher", lambda: None)
    monkeypatch.setattr(ci, "is_ca_in_root", lambda: None)
    assert ci.ca_status() == "(error)"


def test_ca_status_never_raises(monkeypatch):
    """ca_status 给 boot.log 用, 永不能抛 — 否则 app 启动崩."""

    def raising(*a, **k):
        raise RuntimeError("certutil exploded")

    monkeypatch.setattr(ci, "is_ca_in_trusted_publisher", raising)
    monkeypatch.setattr(ci, "is_ca_in_root", raising)
    assert ci.ca_status() == "(error)"
