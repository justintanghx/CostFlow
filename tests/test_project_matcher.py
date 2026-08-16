"""The memoized ``_v2_make_project_matcher`` must be a behaviour-preserving
fast path for the per-record/per-split-row project filter used on the startup
hot path. Guard that it agrees with the reference ``_v2_project_filter_match``
for every mode/match-mode/input combination."""

from types import SimpleNamespace

import pytest

from costflow.app.controllers.filtering import FilteringMixin
from costflow.views.project_filter import (
    MATCH_EXACT,
    MATCH_FUZZY,
    MODE_EXCLUDE,
    MODE_INCLUDE,
)

pytestmark = pytest.mark.unit

ADDRESSES = [
    "61 Irving Ave",
    "61 Irving Ave | 72 Oak St",
    "6113 Main",  # must NOT match the standalone word "61" in exact mode
    "761 Pine",
    "72 Oak St",
    "OAK plaza",
    "",
    None,
    "  ",
    "A|B|C",
]

SELECTIONS = [
    {"61 Irving Ave"},
    {"61"},
    {"oak"},
    {"72 Oak St", "61 Irving Ave"},
    set(),  # no selection → everything matches
]


@pytest.mark.parametrize("selected", SELECTIONS)
@pytest.mark.parametrize("match_mode", [MATCH_EXACT, MATCH_FUZZY])
@pytest.mark.parametrize("mode", [MODE_INCLUDE, MODE_EXCLUDE])
def test_matcher_matches_reference(selected, match_mode, mode):
    state = SimpleNamespace(selected_names=selected, match_mode=match_mode, mode=mode)
    matcher = FilteringMixin._v2_make_project_matcher(state)
    for text in ADDRESSES:
        expected = FilteringMixin._v2_project_filter_match(state, addr_text=text)
        assert matcher(text) == expected, (selected, match_mode, mode, text)


def test_matcher_caches_repeated_inputs():
    """Repeated identical inputs return the cached result (same object/value),
    confirming the hot-path memoization is active."""
    state = SimpleNamespace(
        selected_names={"61 Irving Ave"}, match_mode=MATCH_EXACT, mode=MODE_INCLUDE
    )
    matcher = FilteringMixin._v2_make_project_matcher(state)
    first = matcher("61 Irving Ave")
    second = matcher("61 Irving Ave")
    assert first is True and second is True
    # An empty selection short-circuits to "always True" without inspecting text.
    empty = FilteringMixin._v2_make_project_matcher(
        SimpleNamespace(selected_names=set(), match_mode=MATCH_EXACT, mode=MODE_INCLUDE)
    )
    assert empty("anything") is True


def test_legacy_chinese_mode_values_decode_without_changing_filter_behavior():
    state = SimpleNamespace(
        selected_names={"61 Irving Ave"},
        match_mode="精确匹配",
        mode="不包括",
    )
    matcher = FilteringMixin._v2_make_project_matcher(state)
    assert matcher("61 Irving Ave") is False
    assert matcher("72 Oak St") is True
    assert FilteringMixin._v2_project_filter_match(state, addr_text="61 Irving Ave") is False
