"""Publication waits may outlast the ordinary uncached read retry budget."""

import ast
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6 import QtCore


class ViewMode(StrEnum):
    FLOW = "flow"


def _scope(project_id="project-one"):
    return SimpleNamespace(account_id="account-one", org_id="org-one",
                           project_id=project_id, view_key="flow", project_ids=())


def _identity(scope):
    return (scope.account_id, scope.org_id, scope.project_id,
            scope.view_key, tuple(scope.project_ids))


def _schedule_method():
    path = Path(__file__).parents[1] / "costflow/app/controllers/cloud_authority.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    controller = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == "CloudAuthorityMixin")
    method = next(node for node in controller.body if isinstance(node, ast.FunctionDef)
                  and node.name == "_v2_schedule_cloud_read_recovery")
    future = ast.parse("from __future__ import annotations").body[0]
    namespace = {"ViewMode": ViewMode, "_cloud_scope_identity": _identity,
                 "t": lambda key, *args, **kwargs: key}
    exec(compile(ast.Module(body=[future, method], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[method.name]


class Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self):
        for callback in tuple(self.callbacks):
            callback()


class State:
    def __init__(self, generation):
        self.generation = generation

    def is_current(self, _scope, generation):
        return generation == self.generation


@pytest.fixture
def harness(monkeypatch):
    timers = []

    class Timer:
        def __init__(self, parent):
            self.parent = parent
            self.timeout = Signal()
            self.active = False
            self.deleted = False
            self.single_shot = False
            self.interval = None
            timers.append(self)

        def stop(self):
            self.active = False

        def deleteLater(self):
            self.deleted = True

        def setSingleShot(self, value):
            self.single_shot = value

        def start(self, milliseconds):
            self.interval = milliseconds
            self.active = True

        def fire(self):
            if not self.active or self.deleted:
                return
            if self.single_shot:
                self.active = False
            self.timeout.emit()

    monkeypatch.setattr(QtCore, "QTimer", Timer)

    class Owner:
        def __init__(self):
            self.scope = _scope()
            self.generation = 11
            self.runtime = object()
            self._v2_cloud_authority_state = State(self.generation)
            self._v2_cloud_read_recovery_attempts = 0
            self._v2_cloud_read_recovery_binding = None
            self._v2_cloud_publication_wait_binding = None
            self._v2_cloud_loading_scope = None
            self._v2_cloud_snapshot = None
            self._v2_cloud_showing_last_known = False
            self._v2_source_flow_wait_binding = None
            self._v2_close_requested = False
            self._v2_view_mode = ViewMode.FLOW
            self.reads = []
            self.hints = []
            self.lbl_table_hint = SimpleNamespace(setText=self.hints.append)

        def _v2_cloud_runtime_instance(self):
            return self.runtime

        def _v2_cloud_scope_for_mode(self, _mode):
            return self.scope

        def _v2_request_authoritative_view(self, mode, *, preserve_verified_surface=False):
            self.reads.append((mode, preserve_verified_surface))

    Owner._v2_schedule_cloud_read_recovery = _schedule_method()
    return SimpleNamespace(owner=Owner(), timers=timers)


def _arm(harness, *, attempt, cached=False, publication="pending"):
    owner = harness.owner
    owner._v2_cloud_showing_last_known = cached
    owner._v2_cloud_snapshot = SimpleNamespace(scope=owner.scope, revision="retained-r1") if cached else None
    binding = [_identity(owner.scope), owner.runtime, owner._v2_cloud_authority_state, owner.generation]
    if publication == "none":
        owner._v2_cloud_publication_wait_binding = None
    else:
        if publication == "scope":
            binding[0] = _identity(_scope("another-project"))
        elif publication == "runtime":
            binding[1] = object()
        elif publication == "state":
            binding[2] = State(owner.generation)
        elif publication == "generation":
            binding[3] += 1
        owner._v2_cloud_publication_wait_binding = tuple(binding)
    # Let the real method establish its own recovery-binding representation;
    # then model a later attempt under exactly that same read identity/policy.
    owner._v2_schedule_cloud_read_recovery(
        generation=owner.generation, scope=owner.scope, cached_surface=cached)
    assert harness.timers
    harness.timers[-1].stop()
    owner._v2_cloud_read_recovery_attempts = attempt
    previous_count = len(harness.timers)
    owner._v2_schedule_cloud_read_recovery(
        generation=owner.generation, scope=owner.scope, cached_surface=cached)
    return harness.timers[-1] if len(harness.timers) > previous_count else None


@pytest.mark.parametrize("attempt,interval", [(3, 8000), (4, 16000), (5, 30000), (8, 30000)])
def test_bound_uncached_publication_wait_continues_and_caps_backoff(harness, attempt, interval):
    timer = _arm(harness, attempt=attempt)
    assert timer is not None
    assert timer.interval == interval
    assert timer.single_shot
    assert harness.owner.reads == []
    assert harness.owner._v2_cloud_snapshot is None


@pytest.mark.parametrize("publication", ["none", "scope", "runtime", "state", "generation"])
def test_unknown_or_mismatched_pending_only_gets_slow_current_scope_probe(harness, publication):
    timer = _arm(harness, attempt=3, publication=publication)
    assert timer is not None and timer.interval == 60_000
    assert timer.single_shot
    assert harness.owner.reads == []
    timer.fire()
    assert harness.owner.reads == [(ViewMode.FLOW, False)]
    assert harness.owner._v2_cloud_snapshot is None
    timer.fire()
    assert len(harness.owner.reads) == 1


def test_ordinary_uncached_read_still_gets_its_third_attempt(harness):
    timer = _arm(harness, attempt=2, publication="none")
    assert timer is not None and timer.interval == 4000


def test_cached_recovery_keeps_existing_retry_policy_and_verified_surface(harness):
    timer = _arm(harness, attempt=8, cached=True, publication="none")
    snapshot = harness.owner._v2_cloud_snapshot
    assert timer is not None and timer.interval == 30000
    assert harness.owner._v2_cloud_snapshot is snapshot
    assert harness.owner._v2_cloud_showing_last_known


@pytest.mark.parametrize("cached", [False, True])
def test_current_retry_callback_requests_one_read_after_publication_wait(harness, cached):
    timer = _arm(harness, attempt=5, cached=cached)
    timer.fire()
    assert harness.owner.reads == [(ViewMode.FLOW, cached)]
    timer.fire()
    assert len(harness.owner.reads) == 1


@pytest.mark.parametrize("changed", ["scope", "generation", "runtime", "state", "close", "view", "loading"])
def test_retired_context_callback_never_starts_a_read(harness, changed):
    timer = _arm(harness, attempt=4)
    owner = harness.owner
    if changed == "scope":
        owner.scope = _scope("another-project")
    elif changed == "generation":
        owner._v2_cloud_authority_state.generation += 1
    elif changed == "runtime":
        owner.runtime = object()
    elif changed == "state":
        owner._v2_cloud_authority_state = State(owner.generation)
    elif changed == "close":
        owner._v2_close_requested = True
    elif changed == "view":
        owner._v2_view_mode = "another-view"
    else:
        owner._v2_cloud_loading_scope = owner.scope
    timer.fire()
    assert owner.reads == []


def test_uncached_callback_does_not_replace_a_newly_ready_snapshot(harness):
    timer = _arm(harness, attempt=4)
    ready = SimpleNamespace(scope=harness.owner.scope, revision="ready-r2")
    harness.owner._v2_cloud_snapshot = ready
    timer.fire()
    assert harness.owner.reads == []
    assert harness.owner._v2_cloud_snapshot is ready


def test_cached_callback_stops_after_last_known_surface_becomes_current(harness):
    timer = _arm(harness, attempt=4, cached=True)
    harness.owner._v2_cloud_showing_last_known = False
    timer.fire()
    assert harness.owner.reads == []
