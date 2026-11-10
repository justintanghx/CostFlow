from copy import deepcopy

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex
from costflow.schema import Record
from costflow.services.budget_recognition import recognize_contract_scope, recognize_split_cost_code
from costflow.services.cost_code_utils import dictionary_cost_code, source_cost_code_items
from costflow.split_engine import SplitEngine

A="06-11-0010"
B="08-50-0030"
IDX=CostCodeIndex([CostCodeEntry(A,"Framing",desc_zh="Framing"),CostCodeEntry(B,"Window",desc_zh="Window"),CostCodeEntry("08-00-0000","Openings",desc_zh="Openings")])
@pytest.mark.parametrize("value,expected",[(B+" | Openings Material - Window - Window Subcontractor",[B]),(A+" | Framing | "+B+" | Window",[A,B]),([A+" | Framing",B+" | Window"],[A,B]),([A,A],[A,A]),("8-50-0030 | Window",["8-50-0030"]),("08-50-00300 | Window",["08-50-00300"])])
def test_items(value,expected):
 assert source_cost_code_items(value)==expected
@pytest.mark.parametrize("value",["99-99-9999 | Window","8-50-0030 | Window","08-50-00300 | Window"])
def test_unknown(value):
 assert dictionary_cost_code(value,IDX)==""
 assert recognize_split_cost_code(value,"Window",IDX)[2]=="unmatched"
 assert recognize_contract_scope(value,IDX)==[]
def test_scope():
 assert [x[0] for x in recognize_contract_scope(B+" | Openings Material - Window",IDX)]==[B]
 assert [x[0] for x in recognize_contract_scope(A+" | Framing | "+B+" | Window",IDX)]==[A,B]
@pytest.mark.parametrize("codes,expected",[(A+" | Framing | "+B+" | Window",[A,B]),(A+" | Framing | "+A+" | Framing",[A,A]),([A+" | Framing",B+" | Window"],[A,B])])
def test_actual_split(codes,expected):
 raw={"sw_project_addr":"975","sw_cost_code":codes,"amount":"27426.21","flow_split_amount":"26970.69 | 455.52"}
 record=Record(record_id=1,excel_row=2,raw=deepcopy(raw),effective=deepcopy(raw),record_key="test")
 rows=SplitEngine(ProjectIndex([]),IDX).auto_split(record)
 parents={r.parent_row_id for r in rows if r.parent_row_id}
 leaves=[r for r in rows if r.row_id not in parents]
 assert [r.cost_code for r in leaves]==expected
 assert [r.split_amount for r in leaves]==[26970.69,455.52]
 assert round(sum(r.split_amount for r in leaves),2)==27426.21
 assert record.raw==raw

def test_single_flow_label():
 raw={"sw_project_addr":"975","sw_cost_code":B+" | Openings Material - Window", "amount":"100"}
 rows=SplitEngine(ProjectIndex([]),IDX).auto_split(Record(record_id=2,excel_row=3,raw=raw.copy(),effective=raw.copy(),record_key="single"))
 assert len(rows)==1
 assert rows[0].cost_code==B
 assert rows[0].recognized_cost_code==B
 assert rows[0].split_amount==100

def test_malformed_suffix():
 assert dictionary_cost_code(B+"x | Window",IDX)==""
 assert recognize_split_cost_code(B+"x | Window","Window",IDX)[2]=="unmatched"

def test_explicit_empty_position():
 assert source_cost_code_items(A+"||"+B,preserve_empty=True)==[A,"",B]

def test_text_range_is_not_code():
 from costflow.services.cost_code_utils import source_has_code
 assert not source_has_code("Framing 1-2 days")


@pytest.mark.parametrize("suffix", ["-123", ".5", "123x", "x123", "-abc", "_abc"])
def test_real_index_rejects_whole_malformed_token(suffix):
    token = B + suffix
    assert source_cost_code_items(token + " | Window") == [token]
    assert dictionary_cost_code(token, IDX) == ""
    assert dictionary_cost_code(token, IDX.by_code) == ""
    assert recognize_contract_scope(token + " | Window", IDX) == []
    assert recognize_split_cost_code(token, "Window", IDX)[2] == "unmatched"


def test_space_separated_dash_label_keeps_identity():
    value = B + " - Window"
    assert source_cost_code_items(value) == [B]
    assert dictionary_cost_code(value, IDX) == B
    assert recognize_split_cost_code(value, "Window", IDX)[0] == B


def test_existing_two_segment_dictionary_code_is_not_rewritten():
    index = {"04-1400": {"description": "Material"}}
    assert dictionary_cost_code("04-1400 Material", index) == "04-1400"
    assert dictionary_cost_code("04-1400 Material", {"04-14-0000": {}}) == ""
