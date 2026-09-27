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


@pytest.mark.parametrize("raw_payee", ["Recipient", "  RECIPIENT\u00a0", "Shared Alias"])
def test_confirmed_recipient_names_do_not_become_aliases_of_other_split_recipients(raw_payee):
    from business_api.financial_ledger_accounting import _flow_comparison_context

    rows = [{**_leaf("one", amount="80", payee="Recipient"), "payee": raw_payee,
             "recognized_vendor_id": "recipient"},
            {**_leaf("two", amount="80", payee="Other Recipient"), "payee": raw_payee,
             "recognized_vendor_id": "other"}]
    vendors = [{"vendor_id": "recipient", "vendor_name": "Recipient"},
               {"vendor_id": "other", "vendor_name": "Other Recipient"}]
    original = [dict(row) for row in rows]
    _, groups, aliases = _flow_comparison_context(rows, vendors)
    lines = [_line("paid", amount="-100", payee="Recipient"),
             _line("refund", amount="20", payee="Recipient")]
    results = compare_ledger(lines, groups, project_id="p1", complete=True, aliases=aliases)
    assert results[0].status == MATCHED and results[0].leaf_ids == ("one",)
    assert results[0].ledger_amount == results[0].flow_amount == Decimal("80")
    assert results[1].status == MISSING_PAYMENT and results[1].leaf_ids == ("two",)
    assert rows == original
    if raw_payee == "Shared Alias":
        _, single_group, unique_aliases = _flow_comparison_context(rows[:1], vendors)
        assert compare_ledger([_line("unique", amount="-80", payee=raw_payee)], single_group,
                              project_id="p1", complete=True, aliases=unique_aliases)[0].status == MATCHED
        ambiguous = compare_ledger([_line("alias", amount="-80", payee=raw_payee)], groups,
                                   project_id="p1", complete=True, aliases=aliases)
        assert ambiguous[0].status == PENDING and len(ambiguous[0].candidate_ids) == 2


def test_duplicate_confirmed_recipient_name_cannot_be_resolved_by_one_source_alias():
    from business_api.financial_ledger_accounting import _flow_comparison_context

    rows = [{**_leaf("one", payee="Recipient"), "payee": "Recipient", "recognized_vendor_id": "one"}]
    vendors = [{"vendor_id": "one", "vendor_name": "Recipient"},
               {"vendor_id": "two", "vendor_name": " RECIPIENT "}]
    _, groups, aliases = _flow_comparison_context(rows, vendors)
    assert "recipient" not in aliases
    assert compare_ledger([_line("paid", payee="Recipient")], groups,
                          project_id="p1", complete=True, aliases=aliases)[0].status == PENDING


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


def _decision_draft(rows=None, lines=None):
    """A verified complete candidate response, using the production DTO shape."""
    from dataclasses import asdict

    from costflow.services.financial_ledger import RULE_VERSION, ledger_group_content_hash
    from costflow.services.financial_ledger_candidates import (
        candidate_hash,
        candidate_request,
        verify_candidates,
    )
    from costflow.services.financial_ledger_decisions import refresh_candidates
    rows = [_leaf("one")] if rows is None else rows
    rows = [{"output_revision": 1, "vendor_revision": 1, "flag_revision": 0, **row} for row in rows]
    lines = [_line("payment")] if lines is None else lines
    draft = {"mode": "complete", "project_id": "p1", "lines": [asdict(line) for line in lines],
             "previous_lines": [], "currency": "USD", "currency_confirmed": True}
    groups = group_flow_leaves(rows)
    result = {"schema": "ledger_candidates.v1", "rule_version": RULE_VERSION, "complete": True,
        "scope": {"org_id": "local", "user_id": "user", "project_id": "p1", "visible_project_ids": ["p1", "p2"], "role": "editor"},
        "rows": rows, "groups": [{**asdict(g), "amount": str(g.amount)} for g in groups], "aliases": {},
        "read_scope": {"returned_leaf_count": len(rows)}, "content_hash": candidate_hash(rows),
        "request_hash": candidate_hash(candidate_request(draft)), "flow_content_hash": ledger_group_content_hash(groups),
        "source_versions": [{"source_key": source, "record_key": record, "revision": 1, "input_binding": "1/test"}
                            for source, record in sorted({(r["source_key"], r["record_key"]) for r in rows})],
        "ledger_revision": 0, "ledger_line_revisions": {}}
    result["candidate_revision"] = candidate_hash(result)
    verify_candidates(result, draft, org_id="local", user_id="user", project_id="p1")
    return refresh_candidates(draft, result)


def _confirm(draft, **kwargs):
    from costflow.services.financial_ledger_decisions import make_decision
    return make_decision(draft, line_ids=["payment"], leaf_ids=["one"], cost_basis="ledger",
        allocations=[{"leaf_id": "one", "project_id": "p1", "amount": "100.00"}], **kwargs)


def test_versioned_decision_retains_unrelated_changes_and_copy_forward_metadata():
    from copy import deepcopy

    from costflow.services.financial_ledger_decisions import revalidate_decisions
    draft = _decision_draft([_leaf("one"), _leaf("unrelated", number="OTHER", record="other")])
    decision = _confirm(draft)
    changed = deepcopy(draft)
    changed["match_decisions"] = [decision]
    changed["candidate_revision"] = "next-generation"
    changed["candidate_ledger_revision"] = 17
    changed["candidate_ledger_lines"]["unrelated-payment"] = "new"
    changed["candidate_rows"][0]["vendor_revision"] = 50
    changed["candidate_rows"][1]["split_amount"] = "333"
    changed["candidate_source_versions"][0 if changed["candidate_source_versions"][0]["record_key"] == "other" else 1]["revision"] = 7
    result = revalidate_decisions(changed)[0]
    assert result["status"] == "confirmed"
    assert result["candidate_revision"] == decision["candidate_revision"]
    assert result["validated_candidate_revision"] == "next-generation"
    assert result["expected_ledger_revision"] == 0 and result["validated_ledger_revision"] == 17
    assert result["expected_leaf_revisions"] == decision["expected_leaf_revisions"]


@pytest.mark.parametrize("change", ["amount", "flag", "leaf_version", "source_version", "alias", "role", "permissions", "permission_revision", "payment", "ledger_line", "deleted", "competitor"])
def test_versioned_decision_invalidates_relevant_proof_and_keeps_original(change):
    from copy import deepcopy

    from costflow.services.financial_ledger_decisions import revalidate_decisions
    draft = _decision_draft()
    old = _confirm(draft)
    changed = deepcopy(draft)
    if change == "amount":
        changed["candidate_rows"][0]["split_amount"] = "99"
    if change == "flag":
        changed["candidate_rows"][0]["include_in_dynamic"] = "no"
    if change == "leaf_version":
        changed["candidate_rows"][0]["output_revision"] = 2
    if change == "source_version":
        changed["candidate_source_versions"][0]["revision"] = 2
    if change == "alias":
        changed["aliases"]["abc"] = "new-vendor"
    if change == "role":
        changed["candidate_scope"]["role"] = "viewer"
    if change == "permissions":
        changed["candidate_scope"]["visible_project_ids"] = ["p1"]
    if change == "permission_revision":
        changed["candidate_permission_revision"] = "new"
    if change == "payment":
        changed["lines"][0]["raw_amount"] = "-90"
    if change == "ledger_line":
        changed["candidate_ledger_lines"]["payment"] = "new-version"
    if change == "deleted":
        changed = _decision_draft([])
    if change == "competitor":
        changed = _decision_draft([_leaf("one"), _leaf("new", source="other", record="other")])
    changed["match_decisions"] = [old]
    value = revalidate_decisions(changed)[0]
    assert value["status"] == "needs_review"
    assert value["leaf_ids"] == old["leaf_ids"] and value["allocations"] == old["allocations"]
    assert value["candidate_revision"] == old["candidate_revision"]
    # Changes cannot self-confirm later, even if they happen to revert.
    draft["match_decisions"] = [value]
    assert revalidate_decisions(draft)[0]["status"] == "needs_review"


def test_no_match_proof_includes_new_candidates_and_ramp_duplicates():
    from costflow.services.financial_ledger_decisions import make_decision, revalidate_decisions
    for kind, number, source in (("Bank", "001", "speed_lark"), ("Ramp", "", "ramp")):
        lines = [_line("payment", kind=kind, number=number)]
        draft = _decision_draft([], lines)
        decision = make_decision(draft, line_ids=["payment"], action="no_match")
        fresh = _decision_draft([_leaf("a", number=number, source=source),
                                 _leaf("b", number=number, source=source, record="second")], lines)
        fresh["match_decisions"] = [decision]
        assert revalidate_decisions(fresh)[0]["status"] == "needs_review"
        assert len(fresh["candidate_rows"]) == 2


def test_decision_allocations_are_exact_local_and_preserve_signed_payments():
    from copy import deepcopy

    from costflow.services.financial_ledger_decisions import make_decision
    rows = [_leaf("one", amount="30"), _leaf("two", amount="50", record="second")]
    draft = _decision_draft(rows, [_line("payment", amount="-100"), _line("refund", amount="20")])
    before = deepcopy(draft)
    allocations = [{"leaf_id": leaf, "project_id": "p1", "amount": amount} for leaf, amount in (("one", "33.33"), ("two", "46.67"))]
    decision = make_decision(draft, line_ids=["payment", "refund"], leaf_ids=["one", "two"], allocations=allocations)
    assert decision["cost_amount"] == "80.00" and draft == before
    for amount in ("46.66", "46.6701", "NaN", "Infinity"):
        with pytest.raises(ValueError):
            make_decision(draft, line_ids=["payment", "refund"], leaf_ids=["one", "two"],
                          allocations=[allocations[0], {**allocations[1], "amount": amount}])
    foreign = _decision_draft([_leaf("one", project="p2")])
    with pytest.raises(ValueError, match="cross_project"):
        make_decision(foreign, line_ids=["payment"], leaf_ids=["one"])
    decision = make_decision(foreign, line_ids=["payment"], leaf_ids=["one"], allow_cross_project_cost=True)
    assert decision["allocations"] == []
    with pytest.raises(ValueError):
        make_decision(foreign, line_ids=["payment"], leaf_ids=["one"], allow_cross_project_cost=True,
                      allocations=[{"leaf_id": "one", "project_id": "p2", "amount": "100"}])


def test_private_decision_rejects_conflicting_references_and_different_recipients():
    from costflow.services.financial_ledger_decisions import make_decision
    draft = _decision_draft(lines=[_line("payment"), _line("second")])
    draft["match_decisions"] = [_confirm(draft)]
    for ids in (["payment"], ["second"]):
        with pytest.raises(ValueError, match="duplicate"):
            make_decision(draft, line_ids=ids, leaf_ids=["one"],
                          allocations=[{"leaf_id": "one", "project_id": "p1", "amount": "100"}])
    draft = _decision_draft([_leaf("one", payee="Different")])
    with pytest.raises(ValueError, match="recipient"):
        _confirm(draft)


def test_private_categories_unlink_exclude_and_partial_leaf_flow_only():
    from costflow.services.financial_ledger_decisions import (
        CATEGORIES,
        USER_EXCLUDED,
        category,
        decision_comparisons,
        effective_lines,
        make_decision,
    )
    draft = _decision_draft([_leaf("one"), _leaf("two", record="second", amount="30")])
    for action, expected in (("unlink", PENDING), ("no_match", UNKNOWN_FLOW), ("exclude", USER_EXCLUDED)):
        previous = draft.get("match_decisions", [])
        decision = make_decision(draft, line_ids=["payment"], action=action,
            decision_id=previous[0]["decision_id"] if previous else None)
        draft["match_decisions"] = [decision]
        results = decision_comparisons(draft, effective_lines(draft)[0], group_flow_leaves(draft["candidate_rows"]), complete=True, legacy_decisions={})
        assert next(r for r in results if r.line_ids).status == expected
    draft["match_decisions"] = []
    draft["match_decisions"] = [_confirm(draft)]
    result = decision_comparisons(draft, effective_lines(draft)[0], group_flow_leaves(draft["candidate_rows"]), complete=True, legacy_decisions={})
    assert next(r for r in result if r.line_ids).leaf_ids == ("one",)
    only = next(r for r in result if not r.line_ids)
    assert only.leaf_ids == ("two",) and only.flow_amount == Decimal("30")
    assert len(CATEGORIES) == 8 and category(NO_NUMBER) == category(UNKNOWN_FLOW)


def test_old_ramp_decision_is_retained_as_visible_review_not_silently_cleared():
    from costflow.services.financial_ledger_decisions import refresh_candidates
    draft = _decision_draft([_leaf("one", source="ramp")], [_line("payment", kind="Ramp")])
    draft["decisions"] = {"payment": draft["groups"][0]["group_id"]}
    result = {"groups": draft["groups"], "rows": draft["candidate_rows"], "aliases": {},
              "flow_content_hash": "new", "candidate_revision": "changed", "scope": draft["candidate_scope"]}
    updated = refresh_candidates(draft, result)
    assert updated["decisions"] == {} and updated["legacy_decision_archive"] == draft["decisions"]
    assert updated["match_decisions"][0]["legacy_choice"] == draft["decisions"]["payment"]
    assert updated["match_decisions"][0]["status"] == "needs_review"


def test_all_eight_private_categories_keep_both_sides_and_distinct_exclusions():
    from costflow.services.financial_ledger_decisions import (
        CATEGORIES,
        category,
        decision_comparisons,
        effective_lines,
        make_decision,
    )
    rows = [_leaf("match", number="1"), _leaf("difference", number="2", amount="110", record="2"),
        _leaf("excluded", number="3", included="no", record="3"),
        _leaf("foreign", number="4", project="p2", record="4"),
        _leaf("flow-only", number="6", record="6"),
        _leaf("ambiguous-a", number="7", source="a", record="7a"),
        _leaf("ambiguous-b", number="7", source="b", record="7b")]
    lines = [_line(str(i), number=str(i)) for i in (1, 2, 3, 4, 5, 7, 8)]
    draft = _decision_draft(rows, lines)
    draft["match_decisions"] = [make_decision(draft, line_ids=["8"], action="exclude")]
    result = decision_comparisons(draft, effective_lines(draft)[0], group_flow_leaves(rows), complete=True, legacy_decisions={})
    assert {category(r.status) for r in result} == set(CATEGORIES)
    assert next(r for r in result if r.line_ids == ("3",)).status == EXCLUDED
    assert next(r for r in result if r.line_ids == ("8",)).status != EXCLUDED
    assert next(r for r in result if r.line_ids == ("2",)).difference == Decimal("-10.00")
    assert next(r for r in result if r.status == MISSING_PAYMENT).leaf_ids == ("flow-only",)
    assert sum(len(r.line_ids) for r in result) == len(lines)


def test_private_intent_edits_and_missing_proof_never_remain_confirmed():
    from copy import deepcopy

    from costflow.services.financial_ledger_decisions import revalidate_decisions
    draft = _decision_draft()
    decision = _confirm(draft)
    for change in ("cost", "action", "proof"):
        altered = deepcopy(draft)
        altered["match_decisions"] = [deepcopy(decision)]
        if change == "cost":
            altered["match_decisions"][0]["cost_amount"] = "999"
        elif change == "action":
            altered["match_decisions"][0]["action"] = "exclude"
        else:
            altered["candidate_proof_version"] = 0
        assert revalidate_decisions(altered)[0]["status"] == "needs_review"


def test_fuzzy_private_match_needs_explicit_identity_confirmation_without_merging_vendors():
    from costflow.services.financial_ledger_decisions import make_decision
    draft = _decision_draft([_leaf("one", source="ramp", number="", payee="ABC Plumbing Inc")],
                            [_line("payment", number="", kind="Ramp", payee="ABC Plumbng")])
    with pytest.raises(ValueError, match="recipient_confirmation"):
        _confirm(draft)
    value = _confirm(draft, confirm_recipient_identity=True)
    assert value["confirm_recipient_identity"] and draft["candidate_rows"][0]["recognized_vendor_name"] == "ABC Plumbing Inc"
    # A manual naming confirmation never overrides two known vendor identities.
    draft["lines"][0]["vendor_id"] = "vendor-one"
    draft["candidate_rows"][0]["recognized_vendor_id"] = "vendor-two"
    draft["groups"][0]["vendor_id"] = "vendor-two"
    with pytest.raises(ValueError, match="recipient_confirmation"):
        _confirm(draft, confirm_recipient_identity=True)
    multiple = _decision_draft([_leaf("one"), _leaf("two", payee="Different", record="two")])
    with pytest.raises(ValueError, match="recipient"):
        make_decision(multiple, line_ids=["payment"], leaf_ids=["one", "two"], confirm_recipient_identity=True)


def test_all_cost_bases_keep_exact_totals_without_mutating_source():
    from copy import deepcopy

    from costflow.services.financial_ledger_decisions import make_decision
    draft = _decision_draft([_leaf("one", amount="80")])
    original = deepcopy(draft)
    for basis, custom, amount in (("recognized", None, "80.00"), ("ledger", None, "100.00"), ("custom", "123.45", "123.45")):
        value = make_decision(draft, line_ids=["payment"], leaf_ids=["one"], cost_basis=basis, custom_amount=custom,
                             allocations=[{"leaf_id": "one", "project_id": "p1", "amount": amount}])
        assert value["cost_amount"] == amount and value["cost_basis"] == basis
        assert draft == original
