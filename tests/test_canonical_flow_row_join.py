"""Frozen pre-join bca8 canonical row bytes; retain exact content, not only digests."""
import base64
import hashlib
from collections import UserDict

import pytest

from costflow.services.cloud_runtime import _canonical_flow_row_bytes, canonical_flow_content_hash
from costflow.services.flow_column_values import pack_flow_values

CASES = [
    ({}, b'0:0:0:0:0:0:0:0:5:false9:split_row0:0:0:0:0:0:0:0:3:yes0:0:0:0:0:0:0:0:2:no19:split.row_type.none0:0:0:7:0 / \xe2\x80\x94'),
    ({'row_key': 'r', 'values': {'remark': '汉字😀\n\t\x00', 'flow_amount': 12.5, 'split_amount': -0.0, 'payer': True, 'flow_status': None, 'contract_ids': [' A ', 'B'], 'allocation_line_id': 'alloc😀'}}, b'1:r0:0:0:0:0:0:0:5:false9:split_row0:0:5:A | B0:0:0:4:12.54:-0.03:yes4:true0:0:0:0:0:0:0:2:no19:split.row_type.none0:13:\xe6\xb1\x89\xe5\xad\x97\xf0\x9f\x98\x80\n\t\x000:7:0 / \xe2\x80\x94allocation_line_id:9:alloc\xf0\x9f\x98\x80'),
    ({'values': {'recognized_cost_code_state': 'user', 'recognized_cost_code_key': '', 'sw_cost_code': '01', 'flow_cost_code_description': 'Name', 'desc_reason': 'a', 'desc_details': 'b', 'desc_project': 'c', 'attachment_count': '2', 'include_in_dynamic': 'no'}}, b'0:0:0:0:0:0:0:0:5:false9:split_row0:0:0:7:01 Name0:5:a\nb\nc0:0:2:no0:0:0:0:0:0:0:0:3:yes19:split.row_type.none0:0:0:7:0 / \xe2\x80\x94'),
    ({'values': {'flow_amount': float('inf'), 'split_amount': float('nan'), 'remark': ['a', None, True]}}, b'0:0:0:0:0:0:0:0:5:false9:split_row0:0:0:0:0:0:3:inf3:nan3:yes0:0:0:0:0:0:0:0:2:no19:split.row_type.none0:15:a | None | True0:7:0 / \xe2\x80\x94'),
]

@pytest.mark.parametrize("row, expected", CASES)
@pytest.mark.parametrize("mapping", [dict, UserDict, "columns"])
def test_canonical_row_exact_bytes_and_hash(row, expected, mapping):
    row = dict(row)
    values = dict(row.get("values", {}))
    if mapping == "columns":
        row["values"] = pack_flow_values(values, {})
    else:
        row["values"] = mapping(values)
    assert _canonical_flow_row_bytes(row) == expected
    assert canonical_flow_content_hash([row]) == hashlib.sha256(base64.b64encode(expected) + b"\n").hexdigest()


def test_mutable_mapping_is_read_again_without_cached_bytes():
    values = UserDict({"remark": "before"})
    row = {"values": values}
    before = _canonical_flow_row_bytes(row)
    values["remark"] = "after"
    assert _canonical_flow_row_bytes(row) != before
    assert _canonical_flow_row_bytes(row) == _canonical_flow_row_bytes({"values": dict(values)})


@pytest.mark.parametrize("row, error", [({"level": "bad"}, ValueError), ({"values": {"attachment_count": "²"}}, ValueError)])
def test_canonical_row_rejects_invalid_values(row, error):
    with pytest.raises(error):
        _canonical_flow_row_bytes(row)
