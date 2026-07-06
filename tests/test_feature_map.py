from __future__ import annotations

from importlib import import_module

import pytest

from costflow.feature_map import FEATURE_ROUTES, feature_route_by_id

pytestmark = pytest.mark.unit


def _resolve_entry(module_name: str, symbol: str):
    target = import_module(module_name)
    for part in symbol.split("."):
        target = getattr(target, part)
    return target


def test_feature_route_ids_are_unique() -> None:
    ids = [route.feature_id for route in FEATURE_ROUTES]
    assert len(ids) == len(set(ids))


def test_feature_route_primary_entries_are_unique() -> None:
    entries = [route.primary_entry for route in FEATURE_ROUTES]
    assert len(entries) == len(set(entries))


def test_feature_route_entries_resolve() -> None:
    for route in FEATURE_ROUTES:
        assert _resolve_entry(route.module, route.symbol) is not None


def test_feature_route_lookup_by_id() -> None:
    route = feature_route_by_id("project_master_edit")
    assert route is not None
    assert route.primary_entry == (
        "costflow.app.controllers.editing:EditingMixin._v2_save_project_master_field"
    )


def test_feature_routes_carry_test_anchors() -> None:
    for route in FEATURE_ROUTES:
        assert route.tests
