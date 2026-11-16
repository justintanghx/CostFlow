"""Synthetic fail-closed construction tests, not production qualification."""
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import contract_transition_callback as callback  # noqa: E402
import contract_transition_export as facade  # noqa: E402
import image_only_controller as controller  # noqa: E402


def test_construction_is_one_parameter_and_has_no_io():
    adapter = callback.make_owner_bound_transition(object())
    assert list(inspect.signature(adapter).parameters) == ['owner']
    assert inspect.isfunction(adapter)
    assert Path(inspect.getsourcefile(adapter)) == Path(callback.__file__)


def test_wrong_owner_rejected_before_probe_or_mutation(monkeypatch):
    seen = []
    def reject(*args):
        raise ValueError('wrong owner')
    monkeypatch.setattr(facade, '_guard', reject)
    monkeypatch.setattr(facade, 'validate_native_export_preflight', lambda *a: seen.append('probe'))
    monkeypatch.setattr(callback, 'run_transition', lambda *a: seen.append('mutation'))
    with pytest.raises(ValueError, match='wrong owner'):
        callback.make_owner_bound_transition(object())(object())
    assert not seen


def test_missing_preflight_rejected_before_mutation(monkeypatch):
    monkeypatch.setattr(facade, '_guard', lambda *a: None)
    def reject(*args):
        raise ValueError('missing preflight')
    monkeypatch.setattr(facade, 'validate_native_export_preflight', reject)
    with pytest.raises(ValueError, match='missing preflight'):
        callback.make_owner_bound_transition(SimpleNamespace())(object())


def test_original_hardgate_preserved_and_offline_never_promoted(monkeypatch):
    calls = []
    monkeypatch.setattr(facade, '_guard', lambda *a: calls.append('guard'))
    monkeypatch.setattr(facade, 'validate_native_export_preflight', lambda *a: calls.append('revalidate'))
    monkeypatch.setattr(callback, 'run_transition', lambda *a: calls.append('mutation'))
    with pytest.raises(facade.ProductionExportNotReady):
        callback.make_owner_bound_transition(SimpleNamespace())(object())
    assert calls == ['guard', 'revalidate']


def test_default_constructor_binds_fixed_adapter(monkeypatch):
    io = SimpleNamespace()
    bound = []
    admission = SimpleNamespace(bind_transports=lambda s, b: bound.append((s, b)))
    monkeypatch.setattr(controller, 'validate_production_plan', lambda p: None)
    monkeypatch.setattr(controller, 'LocalReleaseIO', lambda p: io)
    monkeypatch.setattr(controller, 'contract_admission', lambda p: admission)
    monkeypatch.setattr(controller, 'DockerBackend', lambda *a, **k: k['release_io'])
    def sessions(*args):
        return None
    assert controller.build_production_backend({'operation': 'contract-091092'}, contract_sessions=sessions) is io
    assert bound == [(sessions, io.contract_business_transition)]
    assert inspect.getsourcefile(io.contract_business_transition) == callback.__file__
