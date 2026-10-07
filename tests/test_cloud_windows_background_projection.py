"""Synthetic background refusal projection only; no observation or native/API calls."""
import copy
import json
import socket
import subprocess

import pytest

from scripts import cloud_windows_passive as passive
from scripts import cloud_windows_stage_diagnostics as stage

SECRET = "PRIVATE_path_message_pid_hwnd_sid_body"
BACKGROUND_FIELDS = {"background_candidate", "failed_component", "background_property_errors", "background_error"}


@pytest.fixture(autouse=True)
def no_operations(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Projection must not observe, launch, or connect")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(passive, "root_uia", forbidden)
    monkeypatch.setattr(passive, "background_role", forbidden)


def error(prop=None):
    result = {"predicate": "passive.uia.is_modal.unsupported", "hresult": "0x800B010A",
              "cleanup_reported": False}
    return result if prop is None else {"property": prop, **result}


def background(value):
    result = stage.safe_historical_receipt(value)
    assert stage.public_observer_failure(result) == result
    assert stage.safe_historical_receipt(result) == result
    return {key: result[key] for key in BACKGROUND_FIELDS}


@pytest.mark.parametrize("candidate", sorted(passive.BACKGROUND_CANDIDATES))
def test_candidates_are_fixed_enum(candidate):
    assert background({"background_candidate": candidate})["background_candidate"] == candidate


@pytest.mark.parametrize("component", sorted(passive.BACKGROUND_COMPONENTS))
def test_components_are_fixed_enum(component):
    assert background({"failed_component": component})["failed_component"] == component


def test_existing_predicate_component_is_preserved():
    predicate = next(iter(passive.PREDICATES))
    assert background({"failed_component": predicate})["failed_component"] == predicate


def test_missing_and_null_fields_have_explicit_defaults():
    expected = {"background_candidate": "unknown", "failed_component": None,
                "background_property_errors": [], "background_error": None}
    assert background({}) == expected
    assert background(dict.fromkeys(BACKGROUND_FIELDS)) == expected


def test_nine_property_errors_and_root_error_roundtrip_without_raw_fields():
    rows = [error(prop) | {"path": SECRET, "message": SECRET, "body": {"sid": SECRET}}
            for prop in passive.PROPERTIES]
    source = {"background_candidate": "terminal", "failed_component": "root-property-errors",
              "background_property_errors": rows, "background_error": error() | {"pid": SECRET},
              **dict.fromkeys(("path", "message", "pid", "hwnd", "sid", "body"), SECRET)}
    original = copy.deepcopy(source)
    result = background(source)
    assert source == original
    assert result["background_property_errors"] == [error(prop) for prop in passive.PROPERTIES]
    assert result["background_error"] == error()
    assert SECRET not in json.dumps(stage.safe_historical_receipt(source))


@pytest.mark.parametrize("bad", [SECRET, [], {}, True, 1])
def test_sensitive_unknown_enum_values_are_not_exposed(bad):
    result = background({"background_candidate": bad, "failed_component": bad,
                         "background_error": {"predicate": bad, "hresult": bad, "cleanup_reported": bad}})
    assert result["background_candidate"] == result["failed_component"] == "unknown"
    assert result["background_error"] == {"predicate": "unknown", "hresult": None,
                                          "cleanup_reported": bad if type(bad) is bool else None}
    assert SECRET not in json.dumps(result)


@pytest.mark.parametrize("hresult", ["0X800B010A", "0x800b010", "0x800b010aa", "0x800b010Z", 0, True, SECRET])
def test_hresult_requires_exact_hex_shape(hresult):
    assert background({"background_error": error() | {"hresult": hresult}})["background_error"]["hresult"] is None


@pytest.mark.parametrize("cleanup", [None, 0, 1, SECRET, [], {}])
def test_cleanup_requires_exact_bool_or_null(cleanup):
    assert background({"background_error": error() | {"cleanup_reported": cleanup}})["background_error"]["cleanup_reported"] is None


def test_property_errors_are_bounded_and_invalid_properties_are_omitted():
    rows = [error("enabled")] * 9 + [error("pid")]
    assert background({"background_property_errors": rows})["background_property_errors"] == [error("enabled")]
    assert background({"background_property_errors": [error(SECRET), None, error("enabled")]})["background_property_errors"] == [error("enabled")]
    assert background({"background_property_errors": tuple(rows)})["background_property_errors"] == []


def test_property_errors_normalize_fixed_order_and_keep_first_duplicate():
    first = error("enabled")
    duplicate = first | {"cleanup_reported": True, "hresult": "0x00000000"}
    raw = [first, error("pid"), duplicate, error("control_type_id")]
    assert background({"background_property_errors": raw})["background_property_errors"] == [
        error("control_type_id"), error("pid"), first]


@pytest.mark.parametrize("rows", [
    [error("enabled"), error("enabled")],
    [error("enabled"), error("pid")],
    [error("enabled"), error("enabled") | {"cleanup_reported": True}],
])
def test_strict_validator_rejects_duplicate_or_reordered_properties(rows):
    result = stage.safe_historical_receipt({}) | {"background_property_errors": rows}
    with pytest.raises(RuntimeError, match="Exact safe observer projection required"):
        stage.public_observer_failure(result)


def test_child_process_uses_same_projection():
    raw = {"background_candidate": "taskbar", "background_property_errors": [error("enabled")],
           "background_error": error(), "failed_component": "root-uia-error", "path": SECRET}
    result = stage.safe_historical_receipt({"child_process": raw})
    assert {key: result["child_process"][key] for key in BACKGROUND_FIELDS} == background(raw)
    assert stage.public_observer_failure(result) == result
    assert SECRET not in json.dumps(result)


@pytest.mark.parametrize("change", [
    {"background_candidate": SECRET}, {"failed_component": SECRET},
    {"background_property_errors": [error("enabled")] * 10},
    {"background_property_errors": [error(SECRET)]},
    {"background_property_errors": [error("enabled") | {"path": SECRET}]},
    {"background_property_errors": [error("enabled") | {"cleanup_reported": 1}]},
    {"background_error": error() | {"property": "enabled"}},
    {"background_error": error() | {"predicate": SECRET}},
    {"background_error": error() | {"hresult": SECRET}},
    {"background_error": error() | {"cleanup_reported": 0}},
    {"background_error": []}, {"pid": SECRET},
])
def test_strict_validator_rejects_forged_public_projection(change):
    result = stage.safe_historical_receipt({}) | change
    with pytest.raises(RuntimeError, match="Exact safe observer projection required"):
        stage.public_observer_failure(result)


def test_strict_validator_requires_new_fields():
    for key in BACKGROUND_FIELDS:
        result = stage.safe_historical_receipt({})
        del result[key]
        with pytest.raises(RuntimeError):
            stage.public_observer_failure(result)


def test_exact_builtin_types_only_without_callbacks():
    class HostileString(str):
        def __hash__(self):
            pytest.fail("No hostile hashing")

        def __eq__(self, _other):
            pytest.fail("No hostile equality")

    class HostileDict(dict):
        def items(self):
            pytest.fail("No hostile iteration")

    class HostileList(list):
        def __getitem__(self, _key):
            pytest.fail("No hostile slicing")

    bad = HostileString(SECRET)
    result = background({"background_candidate": bad, "failed_component": bad,
                         "background_property_errors": HostileList([error("enabled")]),
                         "background_error": HostileDict(error())})
    assert result == {"background_candidate": "unknown", "failed_component": "unknown",
                      "background_property_errors": [], "background_error": None}
    assert background({"background_property_errors": [error(bad), error("pid") | {
        "predicate": bad, "hresult": bad, "cleanup_reported": bad}]})["background_property_errors"] == [
            {"property": "pid", "predicate": "unknown", "hresult": None, "cleanup_reported": None}]


def test_stage_summary_uses_shared_projection():
    projected = stage.safe_historical_receipt({"background_candidate": "performance",
        "failed_component": "root-dialog", "background_error": error()})
    failure = stage.FunctionalStageError("window-policy", "operation-failed", SECRET,
                                         observer_failure=projected)
    assert stage.safe_observer_failure(failure) == projected
    assert SECRET not in json.dumps(stage.safe_observer_failure(failure))
