from dataclasses import replace
from decimal import Decimal

import pytest
from openpyxl import Workbook

from costflow.services.financial_ledger import (
    EXCLUDED,
    MATCHED,
    MISMATCH,
    MISSING_PAYMENT,
    NO_NUMBER,
    OTHER_PROJECT,
    PENDING,
    UNKNOWN_FLOW,
    PaymentLine,
    compare_ledger,
    comparison_text,
    group_flow_leaves,
    identifier,
    merge_ledger_lines,
    money,
)
from costflow.services.financial_ledger_draft import LedgerDraftStore
from costflow.services.financial_ledger_import import SheetMapping, parse_ledger_file


def _line(identity, *, amount="-100", payee="ABC", number="001", kind="Speed"):
    return PaymentLine(identity, "Details", 3, amount, flow_no=number, payee=payee,
                       ledger_type=kind, payment_date="2026-09-01")


def _leaf(identity, *, amount="100", payee="ABC", number="001", source="speed_lark",
          project="p1", included="yes", record="record-1"):
    return {"row_id": identity, "record_key": record, "source_key": source,
            "recognized_project_id": project, "recognized_project_name": project,
            "request_no": number, "recognized_vendor_name": payee,
            "split_amount": amount, "include_in_dynamic": included}


def test_ledger_capacity_covers_all_sheets_and_retained_partial_rows(tmp_path, monkeypatch):
    from costflow.services import financial_ledger_limits as limits

    monkeypatch.setattr(limits, "MAX_LEDGER_ROWS", 2)
    book = Workbook()
    book.active.title = "One"
    book.active.append([-1])
    book.active.append([None])
    book.active.append([-1])
    book.create_sheet("Two").append([-1])
    path = tmp_path / "capacity.xlsx"
    book.save(path)
    book.close()
    mappings = [SheetMapping("One", 1, 3, {"raw_amount": 1})]
    assert len(parse_ledger_file(path, mappings).lines) == 2
    with pytest.raises(limits.LedgerCapacityError):
        parse_ledger_file(path, [*mappings, SheetMapping("Two", 1, 1, {"raw_amount": 1})])
    old = [_line("a"), _line("b")]
    incoming = [_line("c", number="another")]
    with pytest.raises(limits.LedgerCapacityError):
        merge_ledger_lines(incoming, old, mode="partial")
    assert merge_ledger_lines(incoming, old, mode="complete").effective == tuple(incoming)
    corrected = merge_ledger_lines([_line("replacement")], old, mode="partial", links={"replacement": "a"})
    assert len(corrected.effective) == 2


def test_ambiguous_prior_payment_references_are_bounded_before_expansion(monkeypatch):
    from costflow.services import financial_ledger as ledger

    monkeypatch.setattr(ledger, "MAX_COMPARISON_LINKS", 8)
    with pytest.raises(ValueError, match="Too many ambiguous prior"):
        merge_ledger_lines([_line(str(i)) for i in range(3)], [_line(f"old-{i}") for i in range(3)], mode="partial")
    resolved = merge_ledger_lines([_line(str(i)) for i in range(3)], [_line(f"old-{i}") for i in range(3)],
                                  mode="partial", links={str(i): f"old-{i}" for i in range(3)})
    assert len(resolved.effective) == 3


def test_ten_recipients_remain_ten_groups_and_payments_sum_only_within_recipient():
    leaves = [_leaf(str(i), amount="100", payee=f"Person {i}") for i in range(10)]
    # A repeated presentation of the same leaf cannot increase the flow total.
    groups = group_flow_leaves([*leaves, leaves[0]])
    lines = [_line(str(i), payee=f"Person {i}") for i in range(10)]
    lines[0] = replace(lines[0], raw_amount="-140")
    lines.append(_line("refund", amount="40", payee="Person 0"))
    results = compare_ledger(lines, groups, project_id="p1", complete=True)
    assert len(groups) == len(results) == 10
    assert {result.status for result in results} == {MATCHED}
    assert sum((result.flow_amount for result in results), Decimal(0)) == Decimal(1000)
    assert len(results[0].line_ids) == 2


def test_distinct_sources_same_number_and_payee_require_confirmation():
    groups = group_flow_leaves([_leaf("a"), _leaf("b", source="payment_lark")])
    result = compare_ledger([_line("one")], groups, project_id="p1", complete=True)
    assert len(result) == 1
    assert result[0].status == PENDING
    assert len(result[0].candidate_ids) == 2


def test_unconfirmed_recipient_punctuation_is_not_an_identity_match():
    groups = group_flow_leaves([_leaf("a", payee="A-B")])
    result = compare_ledger([_line("one", payee="AB")], groups, project_id="p1", complete=True)
    assert result[0].status == PENDING
    exact = compare_ledger([_line("one", payee=" Ａ-ｂ ")], groups, project_id="p1", complete=True)
    assert exact[0].status == MATCHED


def test_shared_candidate_protection_does_not_need_foreign_project_identity():
    groups = group_flow_leaves([{**_leaf("a", included="no"), "shared_record": True}])
    assert groups[0].record_project_ids == ("p1",)
    result = compare_ledger([_line("one")], groups, project_id="p1", complete=True)
    assert result[0].status == PENDING
    assert result[0].reason == "dynamic_change_affects_other_projects"


def test_candidate_content_and_scope_binding_rejects_modified_response():
    from copy import deepcopy

    from costflow.services.financial_ledger import RULE_VERSION
    from costflow.services.financial_ledger_candidates import (
        candidate_hash,
        candidate_request,
        verify_candidates,
    )

    request = {"project_id": "p1", "lines": [], "previous_lines": []}
    response = {"schema": "ledger_candidates.v1", "rule_version": RULE_VERSION,
                "scope": {"org_id": "local", "user_id": "user", "project_id": "p1", "visible_project_ids": ["p1"]},
                "complete": True, "rows": [], "groups": [], "read_scope": {"returned_leaf_count": 0},
                "content_hash": candidate_hash([]), "request_hash": candidate_hash(candidate_request(request))}
    response["candidate_revision"] = candidate_hash(response)
    assert verify_candidates(response, request, org_id="local", user_id="user", project_id="p1") == response
    for key, value in (("complete", False), ("candidate_revision", "old"), ("groups", [{"leaf_ids": ["missing"]}]),
                       ("content_hash", "wrong"), ("request_hash", "other-request")):
        changed = {**response, key: value}
        with pytest.raises(ValueError, match="candidate"):
            verify_candidates(changed, request, org_id="local", user_id="user", project_id="p1")
    changed = deepcopy(response)
    changed["scope"]["project_id"] = "unauthorized"
    changed["candidate_revision"] = candidate_hash({k: v for k, v in changed.items() if k != "candidate_revision"})
    with pytest.raises(ValueError, match="candidate"):
        verify_candidates(changed, request, org_id="local", user_id="user", project_id="p1")


def test_ambiguous_candidate_and_annotation_reference_products_are_bounded(monkeypatch):
    from business_api import ledger_comparison_refresh as refresh
    from business_api.read_models import ReadModelUnavailable
    from costflow.services import financial_ledger as ledger

    groups = group_flow_leaves([_leaf(str(i), source="ramp", record=str(i)) for i in range(4)])
    lines = [_line(str(i), kind="Ramp", payee="Unconfirmed") for i in range(4)]
    results = compare_ledger(lines, groups, project_id="p1", complete=True)
    monkeypatch.setattr(ledger, "MAX_COMPARISON_LINKS", 12)
    with pytest.raises(ValueError, match="Too many ambiguous"):
        compare_ledger(lines, groups, project_id="p1", complete=True)
    with pytest.raises(ValueError, match="Too many ledger row references"):
        compare_ledger([_line(str(i), number="missing") for i in range(4)], (), project_id="p1", complete=True)
    monkeypatch.setattr(refresh, "MAX_COMPARISON_LINKS", 12)
    with pytest.raises(ReadModelUnavailable, match="references exceed"):
        refresh._annotations(results, lines, groups, {}, set(), "p1")


def test_many_payments_claiming_one_candidate_keep_every_reference_once():
    from business_api.ledger_comparison_refresh import _annotations
    from business_api.ledger_projection import comparison_content_hash
    from costflow.services.financial_ledger import Comparison

    groups = group_flow_leaves([_leaf("leaf", source="ramp")])
    lines = [_line(str(i), kind="Ramp") for i in range(20000)]
    results = [Comparison(PENDING, (line.line_id,), candidate_ids=(groups[0].group_id,)) for line in lines]
    rows = _annotations(results, lines, groups, {}, set(), "p1")
    assert len(rows) == 1
    assert rows[0]["reason"] == "candidate_claimed_by_multiple_payments"
    assert {ref["line_id"] for ref in rows[0]["line_refs"]} == {line.line_id for line in lines}
    assert len(rows[0]["line_refs"]) == len(lines)
    reordered = [{**rows[0], "line_refs": list(reversed(rows[0]["line_refs"]))}]
    assert comparison_content_hash(rows) == comparison_content_hash(reordered)


def test_reconciliation_classifies_without_changing_amounts_or_foreign_flows():
    groups = group_flow_leaves([
        _leaf("a", amount="120"),
        _leaf("b", number="002", included="no", record="record-2"),
        _leaf("c", number="003", project="p2", record="record-3"),
        _leaf("d", number="004", record="record-4"),
    ])
    lines = [_line("a"), _line("b", number="002"), _line("c", number="003"),
             _line("e", number="005"), _line("f", number="")]
    results = compare_ledger(lines, groups, project_id="p1", complete=True)
    assert [item.status for item in results] == [MISMATCH, EXCLUDED, OTHER_PROJECT,
                                               UNKNOWN_FLOW, NO_NUMBER, MISSING_PAYMENT]
    assert results[0].difference == Decimal(-20)
    assert comparison_text(results[0]) == "流程与流水金额不一致，流程金额为120.00，流水金额为100.00"
    assert comparison_text(results[2]) == "流程号不属于本项目流水，该流程号属于p2项目"
    assert not results[2].leaf_ids
    assert groups[0].amount == Decimal(120)


def test_missing_recipient_allocation_and_cross_project_dynamic_change_block():
    groups = group_flow_leaves([
        _leaf("a", included="no"),
        _leaf("b", included="no", project="p2"),
        _leaf("c", number="002", record="record-2", payee="Another person"),
    ])
    results = compare_ledger([_line("a"), _line("b", number="002")], groups,
                             project_id="p1", complete=True)
    assert results[0].status == PENDING
    assert results[0].reason == "dynamic_change_affects_other_projects"
    assert results[1].status == PENDING
    assert results[1].reason == "recipient_or_source_ambiguous"


def test_ramp_duplicate_claims_are_not_dropped_or_counted_twice():
    groups = group_flow_leaves([_leaf("r1", number="", source="ramp")])
    payments = [_line("one", kind="Ramp", number=""),
                _line("two", kind="Ramp - Pending", number="")]
    results = compare_ledger(payments, groups, project_id="p1", complete=True)
    assert len(results) == 2
    assert {item.status for item in results} == {PENDING}
    assert {item.reason for item in results} == {"candidate_claimed_by_multiple_payments"}
    assert {identity for item in results for identity in item.line_ids} == {"one", "two"}


def test_foreign_flow_requires_a_unique_recipient_identity():
    groups = group_flow_leaves([_leaf("foreign", project="p2", payee="Bob")])
    result = compare_ledger([_line("payment", payee="Alice")], groups,
                            project_id="p1", complete=True)[0]
    assert result.status == PENDING
    assert result.reason == "recipient_or_source_ambiguous"
    assert not result.group_ids
    matched = compare_ledger([_line("payment", payee="Bob")], groups,
                             project_id="p1", complete=True)[0]
    assert matched.status == OTHER_PROJECT
    assert matched.project_names == ("p2",)


def test_ramp_fuzzy_candidate_requires_confirmation_and_revalidates_identity():
    groups = group_flow_leaves([_leaf("r1", number="", source="ramp", payee="ABC Plumbing Inc")])
    line = _line("one", kind="Ramp - Pending", number="", payee="ABC Plumbng")
    pending = compare_ledger([line], groups, project_id="p1", complete=True)[0]
    assert pending.status == PENDING
    assert pending.candidate_ids == (groups[0].group_id,)
    confirmed = compare_ledger([line], groups, project_id="p1", complete=True,
                               decisions={"one": groups[0].group_id})
    assert confirmed[0].status == MATCHED
    stale = compare_ledger([line], (), project_id="p1", complete=True,
                           decisions={"one": groups[0].group_id})
    assert stale[0].status == PENDING
    assert stale[0].reason == "selected_candidate_is_stale"


def test_incomplete_global_authority_never_means_flow_not_found():
    results = compare_ledger([_line("one"), _line("ramp", kind="Ramp", number="")], (),
                             project_id="p1", complete=False, decisions={"ramp": "no_match"})
    assert {item.status for item in results} == {PENDING}
    assert {item.reason for item in results} == {"scope_incomplete"}


@pytest.mark.parametrize("value", [None, "", "#VALUE!", "NaN", "Infinity", True])
def test_invalid_amount_never_becomes_zero(value):
    with pytest.raises(ValueError):
        money(value)


def test_excel_identifiers_preserve_leading_zeros_without_scientific_notation():
    assert identifier("001234") == "001234"
    assert identifier(1234.0) == "1234"
    assert identifier(1234, number_format="000000") == "001234"
    with pytest.raises(ValueError, match="precision"):
        identifier(1234567890123456)


def test_local_parser_excludes_outside_range_skips_only_blank_and_keeps_duplicates(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "Details "
    sheet.append(["Total", -300, None, None])
    sheet.append(["Type", "Amount", "No", "Payee"])
    sheet.append(["Speed", -100, 123, "ABC"])
    sheet["C3"].number_format = "00000"
    sheet.append([None, None, None, None])
    sheet.append(["Speed", -100, "00123", "ABC"])
    sheet.append(["Speed", 20, "00123", "ABC"])
    sheet.append(["Speed", "=SUM(B3:B6)", "00123", "ABC"])
    path = tmp_path / "ledger.xlsx"
    book.save(path)
    book.close()
    mapping = SheetMapping("Details ", 3, 7,
                           {"ledger_type": 1, "raw_amount": 2, "flow_no": 3, "payee": 4})
    parsed = parse_ledger_file(path, [mapping])
    assert parsed.blank_rows == 1
    assert len(parsed.lines) == 4
    assert len({line.line_id for line in parsed.lines}) == 4
    assert [line.row_number for line in parsed.lines] == [3, 5, 6, 7]
    assert parsed.lines[0].flow_no == "00123"
    assert parsed.lines[2].cost == Decimal(-20)
    assert "raw_amount:formula_result_missing" in parsed.lines[-1].issues
    with pytest.raises(InterruptedError):
        parse_ledger_file(path, [mapping], cancelled=lambda: True)


def test_draft_is_encrypted_and_scoped_to_account_and_project(tmp_path):
    # The production protector is exercised on the supported Windows desktop.
    import os

    if os.name != "nt":
        pytest.skip("production DPAPI draft path requires Windows")
    store = LedgerDraftStore(root=tmp_path)
    draft = {"lines": [{"bank_card": "0011223344556677"}], "mode": "partial"}
    store.save(org_id="org", user_id="alice", project_id="p1", draft=draft)
    assert b"0011223344556677" not in store.path.read_bytes()
    reopened = LedgerDraftStore(root=tmp_path)
    assert reopened.load(org_id="org", user_id="alice", project_id="p1") == draft
    assert reopened.load(org_id="org", user_id="bob", project_id="p1") is None
    assert reopened.load(org_id="org", user_id="alice", project_id="p2") is None


def test_partial_import_preserves_unmentioned_and_requires_duplicate_identity_review():
    old = [_line("old-1"), _line("old-2", number="002")]
    incoming = [_line("new-1")]
    unresolved = merge_ledger_lines(incoming, old, mode="partial")
    assert unresolved.unresolved == {"new-1": ("old-1",)}
    assert not unresolved.effective
    correction = merge_ledger_lines([replace(incoming[0], raw_amount="-80")], old,
                                    mode="partial", links={"new-1": "old-1"})
    assert {line.line_id: line.cost for line in correction.effective} == {
        "old-1": Decimal(80), "old-2": Decimal(100),
    }
    duplicate = merge_ledger_lines(incoming, old, mode="partial", links={"new-1": "new"})
    assert len(duplicate.effective) == 3
    assert sum((line.cost for line in duplicate.effective), Decimal(0)) == Decimal(300)


def test_full_import_reordering_retains_confirmed_identity_and_reports_only_own_retirements():
    old = [_line("old-1"), _line("old-2", number="002")]
    incoming = [replace(_line("new-1"), row_number=100)]
    merged = merge_ledger_lines(incoming, old, mode="complete", links={"new-1": "old-1"})
    assert merged.effective[0].line_id == "old-1"
    assert merged.effective[0].row_number == 100
    assert merged.retired_line_ids == ("old-2",)
    with pytest.raises(ValueError, match="same prior payment"):
        merge_ledger_lines([_line("a"), _line("b")], old, mode="complete",
                           links={"a": "old-1", "b": "old-1"})
