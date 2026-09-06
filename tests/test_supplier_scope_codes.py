import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.services.supplier_scope_codes import parse_supplier_codes, suggest_supplier_codes


def _index():
    return CostCodeIndex([
        CostCodeEntry("06-11-0000", "Wood Framing", "木结构框架", level=2),
        CostCodeEntry("06-11-0010", "Framing Labor", "框架人工", level=3),
        CostCodeEntry("22-00-0000", "Plumbing", "给排水", level=1),
        CostCodeEntry("26-00-0000", "Electrical", "电气", level=1),
    ])


def test_supplier_code_list_is_exact_normalized_and_deduplicated():
    index = _index()
    assert parse_supplier_codes("06–11–0000；22-00-0000\n06-11-0000", index) == ("06-11-0000", "22-00-0000")
    assert parse_supplier_codes("006-1110", index) == ("06-11-0010",)
    assert parse_supplier_codes("06-11-0000 Wood Framing", index) == ("06-11-0000",)
    assert parse_supplier_codes("22-00-0000 给排水", index) == ("22-00-0000",)
    assert parse_supplier_codes("", index) == ()


@pytest.mark.parametrize("value", ["22-00-0099", "22-00-00001", "22-00-0000 garbage", "Plumb", "22-00-0000;unknown"])
def test_paste_never_guesses_a_code_or_silently_drops_invalid_content(value):
    with pytest.raises(ValueError, match="cost_code_not_in_dictionary"):
        parse_supplier_codes(value, _index())


def test_scope_suggestions_allow_multiple_trades_without_forcing_labor():
    assert set(suggest_supplier_codes("Plumbing; Electrical", _index())) == {"22-00-0000", "26-00-0000"}
    assert suggest_supplier_codes("Wood Framing", _index()) == ("06-11-0000",)


def test_scope_keeps_ambiguous_same_label_codes_for_user_confirmation():
    index = CostCodeIndex([CostCodeEntry("06-11-0000", "Framing", level=2),
                           CostCodeEntry("05-40-0000", "Framing", level=2)])
    assert set(suggest_supplier_codes("Framing", index)) == {"06-11-0000", "05-40-0000"}
