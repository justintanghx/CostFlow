"""Synthetic COM/BSTR/SAFEARRAY body contracts; never native Windows qualification."""

import copy
import ctypes
import re
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_passive as p

E_FAIL = -2147467259


def scalar_error(value):
    """Same fixed scalar failure contract as validate_evidence's local validator."""
    return (isinstance(value, dict)
            and {"kind", "hresult"} <= set(value) <= {"kind", "hresult", "predicate", "cleanup"}
            and value["kind"] == "NativeFailure" and isinstance(value["hresult"], str)
            and re.fullmatch(r"0x[0-9a-f]{8}", value["hresult"])
            and ("predicate" not in value or isinstance(value["predicate"], str) and value["predicate"] in p.PREDICATES)
            and ("cleanup" not in value or isinstance(value["cleanup"], list) and 0 < len(value["cleanup"]) <= 16
                 and all(isinstance(code, str) and code in p.PREDICATES for code in value["cleanup"])))


class Call:
    def __init__(self, action):
        self.action = action

    def __call__(self, *args):
        return self.action(*args)


class Borrowed(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3),
                ("payload", ctypes.c_uint64 * 2)]


class BodyCOM:
    def __init__(self, monkeypatch, *, mode="normal", nodes=2, chain=False):
        self.mode, self.events, self.held, self.node_index = mode, [], [], {}
        self.structural_kind = 50018
        self.names, self.rectangles, self.elements, self.chain = {}, {}, [], chain
        self.count = nodes
        callback = ctypes.CFUNCTYPE
        self.reader = callback(ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_void_p)(self.read)
        self.checker = callback(ctypes.c_int32, ctypes.c_void_p, Borrowed, ctypes.POINTER(ctypes.c_int32))(self.check)
        self.held.extend((self.reader, self.checker))
        for index in range(nodes + 1):
            name = ("System Properties" if index == 0 else "warning: actual warning" if mode == "warning" and index == 1
                    else "N" * 512 if mode == "aggregate_limit" else "Normal Item")
            self.names[index] = ctypes.create_unicode_buffer(name)
            self.rectangles[index] = (ctypes.c_double * 4)(10, 20, 100, 30)
            release = callback(ctypes.c_uint32, ctypes.c_void_p)(lambda _, index=index: self.events.append(("release", index)) or 0)
            element = self.table({2: release, 11: self.reader})
            self.elements.append(element)
            self.node_index[element] = index
        first = callback(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(self.first)
        sibling = callback(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(self.sibling)
        self.walker = self.table({2: callback(ctypes.c_uint32, ctypes.c_void_p)(lambda _: self.events.append(("release", "walker")) or 0),
                                  4: first, 6: sibling})
        from_handle = callback(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            lambda _, hwnd, out: setattr(out.contents, "value", self.elements[0]) or 0)
        get_walker = callback(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            lambda _, out: setattr(out.contents, "value", self.walker) or 0)
        self.automation = self.table({
            2: callback(ctypes.c_uint32, ctypes.c_void_p)(lambda _: self.events.append(("release", "automation")) or 0),
            6: from_handle, 16: get_walker, 53: self.checker,
        })
        self.ole = SimpleNamespace(CoInitializeEx=Call(lambda *_: 0),
                                   CoUninitialize=Call(lambda: self.events.append(("uninitialize",))),
                                   CoCreateInstance=Call(self.create))
        self.auto = SimpleNamespace(VariantClear=Call(self.clear), SysStringLen=Call(self.string_length),
                                    SafeArrayGetDim=Call(self.dimension), SafeArrayGetLBound=Call(self.lower),
                                    SafeArrayGetUBound=Call(self.upper), SafeArrayGetElement=Call(self.coordinate))
        monkeypatch.setattr(ctypes, "WinDLL", lambda name, **_: self.ole if name == "ole32" else self.auto, raising=False)
        monkeypatch.setattr(ctypes, "WINFUNCTYPE", callback, raising=False)

    def table(self, slots):
        array = (ctypes.c_void_p * 54)()
        for index, function in slots.items():
            array[index] = ctypes.cast(function, ctypes.c_void_p)
        pointer = ctypes.pointer(ctypes.cast(array, ctypes.POINTER(ctypes.c_void_p)))
        self.held.extend((array, pointer, *slots.values()))
        return ctypes.cast(pointer, ctypes.c_void_p).value

    def create(self, _, parent, context, iid, output):
        ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p)).contents.value = self.automation
        return 0

    def first(self, walker, parent, output):
        index = self.node_index[parent]
        next_index = index + 1 if self.chain else 1 if index == 0 else self.count + 1
        output.contents.value = self.elements[next_index] if next_index <= self.count else None
        return 0

    def sibling(self, walker, node, output):
        index = self.node_index[node]
        output.contents.value = None if self.chain or index == self.count else self.elements[index + 1]
        return 0

    def read(self, node, identifier, ignore_defaults, variant):
        index = self.node_index[node]
        self.events.append(("read", index, identifier, ignore_defaults))
        ctypes.memset(variant, 0, 24)
        tag = ctypes.c_uint16.from_address(variant)
        if identifier == 30005:
            tag.value = (13 if (self.mode.startswith("structural_") and index == 1 or self.mode == "root_unsupported" and index == 0) else
                         3 if self.mode == "name_type" and index == 1 else 8)
            ctypes.c_uint64.from_address(variant + 8).value = ctypes.addressof(self.names[index])
            return E_FAIL if self.mode == "name_read" and index == 1 else 1 if self.mode == "structural_read_s_false" and index == 1 else 0
        if identifier == 30001:
            tag.value = 3 if self.mode == "geometry_type" and index == 1 else 0x2005
            ctypes.c_uint64.from_address(variant + 8).value = ctypes.addressof(self.rectangles[index])
            return E_FAIL if self.mode == "geometry_read" and index == 1 else 0
        key, kind = next((key, kind) for key, (value, kind) in p.PROPERTIES.items() if value == identifier)
        if self.mode == "is_dialog_unsupported" and index and key == "is_dialog":
            tag.value = 13
            return 0
        tag.value = 3 if kind is int else 11
        if kind is int:
            value = {"pid": 99 if self.mode == "foreign" and index else 42,
                     "native_hwnd": 100 if index == 0 else 0,
                     "control_type_id": (50032 if index == 0 else self.structural_kind if index == 1 and self.mode.startswith("structural_")
                                         else 99999 if self.mode == "unknown_control" else 50007)}[key]
            ctypes.c_int32.from_address(variant + 8).value = value
        else:
            value = (key in {"is_dialog", "window_pattern"} and index == 0
                     or key == "enabled" or key == "keyboard_focus" and index > 0
                     or key == "is_modal" and index > 0 and self.mode in {"actual_modal", "structural_modal"}
                     or key == "is_dialog" and index > 0 and self.mode == "structural_dialog"
                     or key == "window_pattern" and index > 0 and self.mode == "structural_window_pattern")
            ctypes.c_int16.from_address(variant + 8).value = -1 if value else 0
        return 0

    def check(self, automation, variant, output):
        pointer = variant.payload[0]
        is_name = pointer == ctypes.addressof(self.names[1])
        is_box = pointer == ctypes.addressof(self.rectangles[1])
        failure = self.mode in {"name_check", "structural_check"} and is_name or self.mode == "geometry_check" and is_box
        unsupported = (variant.vt == 13 or self.mode == "name_unsupported" and is_name
                       or self.mode == "geometry_unsupported" and is_box)
        output.contents.value = 7 if failure else 1 if unsupported else 0
        return E_FAIL if failure else 1 if self.mode == "structural_check_s_false" and is_name else 0

    def clear(self, variant):
        address = ctypes.cast(variant, ctypes.c_void_p).value
        tag, pointer = ctypes.c_uint16.from_address(address).value, ctypes.c_uint64.from_address(address + 8).value
        self.events.append(("clear", tag))
        ctypes.c_uint16.from_address(address).value = 0
        failure = (self.mode in {"name_clear", "structural_clear"} and pointer == ctypes.addressof(self.names[1])
                   or self.mode == "geometry_clear" and pointer == ctypes.addressof(self.rectangles[1]))
        return E_FAIL if failure else 1 if self.mode == "structural_clear_s_false" and pointer == ctypes.addressof(self.names[1]) else 0

    def string_length(self, pointer):
        index = next(index for index, text in self.names.items() if ctypes.addressof(text) == pointer)
        return 513 if self.mode == "name_size" and index == 1 else len(self.names[index].value)

    def dimension(self, pointer):
        return 2 if self.mode == "dimension" else 1

    def lower(self, pointer, dimension, output):
        ctypes.cast(output, ctypes.POINTER(ctypes.c_int32)).contents.value = 1 if self.mode == "lower" else 0
        return E_FAIL if self.mode == "lower_read" else 0

    def upper(self, pointer, dimension, output):
        ctypes.cast(output, ctypes.POINTER(ctypes.c_int32)).contents.value = 4 if self.mode == "upper" else 3
        return E_FAIL if self.mode == "upper_read" else 0

    def coordinate(self, pointer, index_ptr, output):
        index = ctypes.cast(index_ptr, ctypes.POINTER(ctypes.c_int32)).contents.value
        self.events.append(("coordinate", index))
        value = [10.0, 20.0, 100.0, 30.0][index]
        if self.mode == "nan" and index == 0:
            value = float("nan")
        if self.mode == "infinite" and index == 0:
            value = float("inf")
        if self.mode == "coordinate_limit" and index == 0:
            value = 2 ** 31
        if self.mode == "negative_width" and index == 2:
            value = -1
        ctypes.cast(output, ctypes.POINTER(ctypes.c_double)).contents.value = value
        return E_FAIL if self.mode == "element_read" else 0

    def run(self, **kwargs):
        defaults = dict(collect_body=True, operation_scope="silent-install", private_root_text=True,
                        private_owner_pid=42, scan_descendants=True, deadline=p.time.monotonic() + 12,
                        private_binding_check=lambda: True)
        defaults.update(kwargs)
        result = p.root_uia(100, **defaults)
        assert self.events[-1] == ("uninitialize",)
        p.validate_private_body(result, 42, scalar_error)
        assert p.clear_descendants(result, operation_scope="silent-install") == (result["body"]["complete"] and not result["body"]["warning_text"])
        return result


def test_complete_body_measures_bstr_safearray_and_preserves_focus(monkeypatch):
    native = BodyCOM(monkeypatch)
    result = native.run()
    assert "error" not in result and result["body"]["complete"]
    assert result["descendant_scan"]["input_policy"] == "no-global-input"
    assert result["private_name"]["text"] == "System Properties"
    for row in result["body"]["rows"]:
        assert row["name"]["state"] == "measured" and row["name"]["variant_tag"] == 8
        assert row["geometry"]["state"] == "measured" and row["geometry"]["variant_tag"] == 0x2005
        assert row["geometry"]["rect"] == [10.0, 20.0, 100.0, 30.0]
        assert row["properties"]["keyboard_focus"] is True
    assert native.auto.SysStringLen.argtypes == [ctypes.c_void_p]
    assert native.auto.SysStringLen.restype is ctypes.c_uint32
    assert [event[1] for event in native.events if event[0] == "coordinate"] == [0, 1, 2, 3] * 2
    assert set(event[1] for event in native.events if event[0] == "release") == {0, 1, 2, "walker", "automation"}


def test_nonwindow_canonical_dialog_unsupported_remains_unknown_but_complete(monkeypatch):
    native = BodyCOM(monkeypatch, mode="is_dialog_unsupported")
    result = native.run()
    assert result["body"]["complete"] and "error" not in result
    row = result["body"]["rows"][0]
    assert row["properties"]["is_dialog"] is None
    assert row["property_errors"]["is_dialog"]["predicate"] == "passive.uia.is_dialog.unsupported"


@pytest.mark.parametrize("mode,predicate", [
    ("name_read", "passive.private_name.read"), ("name_check", "passive.private_name.check"),
    ("name_type", "passive.private_name.type"), ("name_unsupported", "passive.private_name.type"),
    ("name_size", "passive.private_name.size"), ("name_clear", "passive.private_name.clear"),
    ("geometry_read", "passive.body.geometry.read"), ("geometry_check", "passive.body.geometry.check"),
    ("geometry_type", "passive.body.geometry.type"), ("geometry_unsupported", "passive.body.geometry.type"),
    ("dimension", "passive.body.geometry.bounds"), ("lower", "passive.body.geometry.bounds"),
    ("upper", "passive.body.geometry.bounds"), ("lower_read", "passive.body.geometry.bounds"),
    ("upper_read", "passive.body.geometry.bounds"), ("element_read", "passive.body.geometry.element"),
    ("nan", "passive.body.geometry.bounds"), ("infinite", "passive.body.geometry.bounds"),
    ("coordinate_limit", "passive.body.geometry.bounds"), ("negative_width", "passive.body.geometry.bounds"),
    ("geometry_clear", "passive.body.geometry.clear"),
])
def test_private_body_failure_retains_hresult_and_closes_variant_nodes(monkeypatch, mode, predicate):
    native = BodyCOM(monkeypatch, mode=mode)
    result = native.run()
    assert not result["body"]["complete"] and "descendant_scan" not in result
    assert result["error"]["predicate"] in {"passive.body.name", "passive.body.geometry"}
    row = result["body"]["rows"][0]
    witness = row["name"] if mode.startswith("name") else row["geometry"]
    assert witness["state"] == "unavailable" and witness["error"]["predicate"] == predicate
    assert witness["clear_hresult"] is not None
    assert "text" not in witness if mode.startswith("name") else "rect" not in witness
    if mode in {"name_check", "geometry_check"}:
        assert witness["check_hresult"] == E_FAIL and witness["check_bool"] == 7
    assert ("release", 1) in native.events and ("release", "walker") in native.events


@pytest.mark.parametrize("mode,predicate", [("unknown_control", "passive.descendants.warning_or_unknown"),
                                            ("actual_modal", "passive.descendants.warning_or_unknown")])
def test_unknown_control_or_modal_stops_partial_body(monkeypatch, mode, predicate):
    native = BodyCOM(monkeypatch, mode=mode)
    result = native.run()
    assert not result["body"]["complete"] and result["error"]["predicate"] == predicate
    assert result["body"]["warning_text"] == (mode == "warning")
    assert ("release", 1) in native.events


def test_fresh_binding_prevents_private_name_reads(monkeypatch):
    native = BodyCOM(monkeypatch)
    result = native.run(private_binding_check=lambda: False)
    assert not result["body"]["complete"] and result["error"]["predicate"] == "passive.body.name"
    assert not any(event[0] == "read" and event[2] == 30005 for event in native.events)
    assert result["body"]["rows"][0]["name"]["reason"] == "changed_binding"


def test_foreign_owner_never_reads_child_name_or_geometry(monkeypatch):
    native = BodyCOM(monkeypatch, mode="foreign")
    result = native.run()
    assert not result["body"]["complete"] and not result["body"]["rows"]
    assert set(result["descendant_witness"]) == {"state", "error"}
    assert result["descendant_witness"]["error"]["predicate"] == "passive.descendants.warning_or_unknown"
    assert not any(event[0] == "read" and event[1] == 1 and event[2] in {30005, 30001} for event in native.events)


@pytest.mark.parametrize("mode,nodes,chain,predicate,rows", [
    ("normal", 129, False, "passive.descendants.limit", 128),
    ("normal", 9, True, "passive.descendants.limit", 8),
    ("aggregate_limit", 9, False, "passive.body.limit", 9),
])
def test_node_depth_and_aggregate_text_bounds_release_every_acquired_child(monkeypatch, mode, nodes, chain, predicate, rows):
    native = BodyCOM(monkeypatch, mode=mode, nodes=nodes, chain=chain)
    result = native.run()
    assert not result["body"]["complete"] and result["error"]["predicate"] == predicate
    assert len(result["body"]["rows"]) == rows
    released = [event[1] for event in native.events if event[0] == "release" and type(event[1]) is int and event[1] > 0]
    assert sorted(released) == list(range(1, nodes + 1))


def test_cleanup_failure_preserves_warning_evidence_and_releases_remaining_objects(monkeypatch):
    native = BodyCOM(monkeypatch, mode="warning")
    original = p.native_call
    pending = True

    def call(code, action):
        nonlocal pending
        value = original(code, action)
        if pending and code == "passive.descendants.release" and native.events[-1] == ("release", 1):
            pending = False
            raise p.PassivePredicateFailure(code)
        return value

    monkeypatch.setattr(p, "native_call", call)
    result = native.run()
    assert result["error"]["predicate"] == "passive.descendants.release"
    assert result["body"]["warning_text"] and not result["body"]["complete"]
    assert {("release", "walker"), ("release", 0), ("release", "automation"), ("uninitialize",)} <= set(native.events)


def test_warning_fact_survives_independent_geometry_failure(monkeypatch):
    native = BodyCOM(monkeypatch, mode="geometry_type")
    native.names[1].value = "error"
    result = native.run()
    assert result["error"]["predicate"] == "passive.body.geometry"
    assert not result["body"]["complete"] and result["body"]["warning_text"]
    assert result["body"]["rows"][0]["name"]["text"] == "error"


def test_binding_change_after_root_name_blocks_child_name(monkeypatch):
    native = BodyCOM(monkeypatch)
    calls = 0

    def bound():
        nonlocal calls
        calls += 1
        return calls == 1

    result = native.run(private_binding_check=bound)
    assert result["private_name"]["state"] == "measured"
    assert result["body"]["rows"][0]["name"]["state"] == "not_read"
    assert not any(event[0] == "read" and event[1] > 0 and event[2] == 30005 for event in native.events)


def test_scope_without_no_global_input_keeps_focused_child_block(monkeypatch):
    native = BodyCOM(monkeypatch)
    result = native.run(operation_scope=None)
    assert not result["body"]["complete"] and result["error"]["predicate"] == "passive.descendants.warning_or_unknown"
    assert result["body"]["rows"][0]["properties"]["keyboard_focus"] is True


@pytest.mark.parametrize("mode", ["normal", "name_read", "geometry_read", "warning"])
def test_parent_body_validator_rejects_extra_private_keys(monkeypatch, mode):
    native = BodyCOM(monkeypatch, mode=mode)
    result = copy.deepcopy(native.run())
    result["body"]["rows"][0]["name"]["unexpected"] = "private raw text"
    with pytest.raises(p.PassivePredicateFailure) as caught:
        p.validate_private_body(result, 42, scalar_error)
    assert caught.value.code == "passive.body.schema"


@pytest.mark.parametrize("mutation", ["unknown_reason", "raw_error", "false_warning", "extra_body", "extra_witness", "wrong_owner"])
def test_parent_partial_validator_rejects_unbounded_or_forged_witness(monkeypatch, mutation):
    native = BodyCOM(monkeypatch, mode="warning")
    result = copy.deepcopy(native.run())
    row = result["body"]["rows"][0]
    if mutation == "unknown_reason":
        row["name"] = {"state": "not_read", "reason": "unrecognized_private_reason"}
    elif mutation == "raw_error":
        result["body"]["error"] = {"kind": "NativeFailure", "hresult": "0x00000000",
                                   "predicate": "passive.body.warning", "exception": "private raw exception"}
    elif mutation == "false_warning":
        result["body"]["warning_text"] = False
    elif mutation == "extra_body":
        result["body"]["raw_text"] = "private text"
    elif mutation == "extra_witness":
        result["descendant_witness"]["raw_text"] = "private text"
    else:
        row["properties"]["pid"] = 99
    with pytest.raises(p.PassivePredicateFailure) as caught:
        p.validate_private_body(result, 42, scalar_error)
    assert caught.value.code == "passive.body.schema"


@pytest.mark.parametrize("code,marker", [
    ("passive.descendants.release", ("release", "walker")),
    ("passive.uia.release_element", ("release", 0)),
    ("passive.uia.release_automation", ("release", "automation")),
    ("passive.uia.uninitialize", ("uninitialize",)),
])
def test_successful_scan_with_any_final_cleanup_failure_remains_valid_partial(monkeypatch, code, marker):
    native = BodyCOM(monkeypatch)
    original = p.native_call
    pending = True

    def call(predicate, action):
        nonlocal pending
        value = original(predicate, action)
        if pending and predicate == code and native.events[-1] == marker:
            pending = False
            raise p.PassivePredicateFailure(code)
        return value

    monkeypatch.setattr(p, "native_call", call)
    result = native.run()
    assert result["descendant_scan"]["complete"] is True
    assert result["body"]["complete"] is False
    assert result["body"]["error"]["predicate"] == result["error"]["predicate"] == code
    assert len(result["body"]["rows"]) == 2
    assert ("release", "automation") in native.events


def test_expired_observation_budget_validates_empty_partial_body(monkeypatch):
    native = BodyCOM(monkeypatch)
    result = native.run(deadline=p.time.monotonic() - 1)
    assert result["body"]["rows"] == [] and not result["body"]["complete"]
    assert result["error"]["predicate"] == "passive.descendants.budget"


def test_external_owner_mismatch_keeps_root_and_child_names_unread(monkeypatch):
    native = BodyCOM(monkeypatch)
    result = native.run(private_owner_pid=43)
    assert result["private_name"] == {"state": "not_read", "reason": "unbound_root"}
    assert result["body"]["rows"] == [] and result["error"]["predicate"] == "passive.body.binding"
    assert not any(event[0] == "read" and event[2] == 30005 for event in native.events)


@pytest.mark.parametrize("kind", [50018, 50033])
@pytest.mark.parametrize("role", ["terminal", "taskbar", "desktop", "performance"])
def test_bound_structural_unsupported_name_keeps_unknown_and_visits_children(monkeypatch, kind, role):
    native = BodyCOM(monkeypatch, mode="structural_unknown", nodes=3, chain=True)
    native.structural_kind = kind
    result = native.run(baseline_role=role)
    assert result["body"]["complete"] and not result["body"]["text_complete"] and "error" not in result
    assert len(result["body"]["rows"]) == 3 and result["descendant_scan"]["depth"] == 3
    witness = result["body"]["rows"][0]["name"]
    assert p.canonical_unsupported_name(witness) and "text" not in witness and "error" not in witness
    assert witness["bstr_units"] is None and result["body"]["rows"][1]["name"]["text"] == "Normal Item"
    assert set(event[1] for event in native.events if event[0] == "release") == {0, 1, 2, 3, "walker", "automation"}


@pytest.mark.parametrize("kind", [50025, 50032, 49999, 50041])
def test_unclassified_or_window_unknown_name_still_stops(monkeypatch, kind):
    native = BodyCOM(monkeypatch, mode="structural_unknown", nodes=3, chain=True)
    native.structural_kind = kind
    result = native.run(baseline_role="terminal")
    assert not result["body"]["complete"] and result["error"]["predicate"] == "passive.body.name"


@pytest.mark.parametrize("mode", ["structural_check", "structural_clear", "structural_modal", "structural_dialog", "structural_window_pattern", "structural_read_s_false", "structural_check_s_false", "structural_clear_s_false"])
def test_structural_unknown_never_masks_failure_or_dialog(monkeypatch, mode):
    native = BodyCOM(monkeypatch, mode=mode, nodes=3, chain=True)
    result = native.run(baseline_role="terminal")
    assert not result["body"]["complete"] and "error" in result


def test_warning_below_unknown_structural_container_still_stops(monkeypatch):
    native = BodyCOM(monkeypatch, mode="structural_unknown", nodes=3, chain=True)
    native.names[2].value = "warning"
    result = native.run(baseline_role="terminal")
    assert result["body"]["complete"] and result["body"]["warning_text"]
    assert result["descendant_scan"]["warning"] and "error" not in result
    assert not p.clear_descendants(result, operation_scope="silent-install")
    assert len(result["body"]["rows"]) == 3


@pytest.mark.parametrize("kwargs", [{}, {"operation_scope": None}, {"private_owner_pid": 99}])
def test_name_unknown_requires_explicit_bound_no_input_baseline_role(monkeypatch, kwargs):
    native = BodyCOM(monkeypatch, mode="structural_unknown")
    result = native.run(**kwargs)
    assert not result["body"]["complete"] and "error" in result



def test_unsupported_root_name_supplies_no_positive_performance_identity(monkeypatch):
    native = BodyCOM(monkeypatch, mode="root_unsupported")
    result = native.run(baseline_role="performance")
    assert p.canonical_unsupported_name(result["private_name"])
    assert result["body"]["complete"]
    assert not p.benign_performance_body(result)



@pytest.mark.parametrize("kind", sorted(set(range(50000, 50041)) - {50025, 50032}))
@pytest.mark.parametrize("role", ["terminal", "taskbar", "desktop", "performance"])
def test_entire_classified_nonwindow_matrix_preserves_name_unknown_and_scans_children(monkeypatch, kind, role):
    native = BodyCOM(monkeypatch, mode="structural_unknown", nodes=3, chain=True)
    native.structural_kind = kind
    result = native.run(baseline_role=role)
    assert result["body"]["complete"] and not result["body"]["text_complete"]
    assert p.canonical_unsupported_name(result["body"]["rows"][0]["name"])
    assert len(result["body"]["rows"]) == 3 and result["descendant_scan"]["depth"] == 3
    assert "error" not in result and not result["body"]["warning_text"]


def test_measured_warning_finishes_exact_body_but_never_admits_or_invokes(monkeypatch):
    native = BodyCOM(monkeypatch, mode="warning", nodes=3)
    result = native.run(baseline_role="performance")
    assert result["body"]["complete"] and result["body"]["text_complete"]
    assert result["body"]["warning_text"] and result["descendant_scan"]["warning"]
    assert len(result["body"]["rows"]) == 3 and "error" not in result
    assert not p.clear_descendants(result, operation_scope="silent-install")
    assert not p.clear_descendants(result)
    assert not p.benign_performance_body(result)
    assert {event[1] for event in native.events if event[0] == "release"} == {0, 1, 2, 3, "walker", "automation"}


def test_complete_warning_capture_never_masks_later_modal_descendant(monkeypatch):
    native = BodyCOM(monkeypatch, mode="actual_modal", nodes=3)
    native.names[1].value = "warning"
    result = native.run(baseline_role="performance")
    assert result["body"]["warning_text"] and not result["body"]["complete"]
    assert result["error"]["predicate"] == "passive.descendants.warning_or_unknown"


def test_optional_tooltip_window_pattern_is_observed_not_assumed_absent(monkeypatch):
    native = BodyCOM(monkeypatch, mode="structural_window_pattern")
    native.structural_kind = 50022
    result = native.run(baseline_role="terminal")
    assert result["body"]["rows"][0]["properties"]["window_pattern"] is True
    assert not result["body"]["complete"]
    assert result["error"]["predicate"] == "passive.body.name"
