"""Unit tests for the dependency self-check in ``costflow.app.bootstrap``.

These guard the regression fixed in this change: the self-check must locate
modules with :func:`importlib.util.find_spec` (no side effects) rather than
``__import__`` (which executes the package's top-level code). Importing
``translators`` performs blocking network I/O at import time and previously
hung startup for many minutes before the GUI appeared.
"""

import importlib.util
import sys

from costflow.app import bootstrap


def test_all_present_does_not_pip_install(monkeypatch):
    """When every package is found, no pip subprocess runs."""
    calls = []
    monkeypatch.setattr(bootstrap.subprocess, "check_call", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(bootstrap.importlib.util, "find_spec", lambda name: object())

    bootstrap.install_requirements()

    assert calls == []


def test_missing_package_triggers_pip_install(monkeypatch):
    """A package reported absent by find_spec is pip-installed."""
    calls = []
    monkeypatch.setattr(bootstrap.subprocess, "check_call", lambda *a, **k: calls.append(a))

    def fake_find_spec(name):
        # Pretend only ``xlwings`` is missing.
        return None if name == "xlwings" else object()

    monkeypatch.setattr(bootstrap.importlib.util, "find_spec", fake_find_spec)

    bootstrap.install_requirements()

    flat = " ".join(str(arg) for call in calls for arg in call[0])
    assert "pip" in flat and "xlwings" in flat
    # Only the one missing package is installed.
    assert len(calls) == 1


def test_self_check_never_imports_translators(monkeypatch):
    """Regression guard: the self-check must not import ``translators``.

    ``translators`` is unused by the app and makes network calls on import; the
    self-check must neither probe nor import it.
    """
    monkeypatch.setattr(bootstrap.subprocess, "check_call", lambda *a, **k: None)
    probed = []

    real_find_spec = importlib.util.find_spec

    def spy_find_spec(name):
        probed.append(name)
        return real_find_spec(name)

    monkeypatch.setattr(bootstrap.importlib.util, "find_spec", spy_find_spec)
    sys.modules.pop("translators", None)

    bootstrap.install_requirements()

    assert "translators" not in probed
    assert "translators" not in sys.modules


def test_uses_find_spec_not_import(monkeypatch):
    """The check must go through find_spec (side-effect free), not __import__."""
    monkeypatch.setattr(bootstrap.subprocess, "check_call", lambda *a, **k: None)
    seen = []
    monkeypatch.setattr(
        bootstrap.importlib.util,
        "find_spec",
        lambda name: seen.append(name) or object(),
    )

    bootstrap.install_requirements()

    # Every required package was located via find_spec.
    assert {"PyQt6", "playwright", "pandas", "openpyxl", "xlwings", "keyring"} <= set(seen)
