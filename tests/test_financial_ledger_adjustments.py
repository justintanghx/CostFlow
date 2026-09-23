from copy import deepcopy
from dataclasses import asdict

import pytest

from costflow.services.financial_ledger import PaymentLine
from costflow.services.financial_ledger_adjustments import review_payments


def _change(line, action, **values):
    return {"change_id": action + line.line_id, "line_id": line.line_id, "action": action,
            "values": values, "source_signature": line.content_signature()}


def test_correction_and_delete_are_overlays_and_do_not_mutate_source():
    first, second = PaymentLine("a", "Payments", 2, "-10.01"), PaymentLine("b", "Payments", 3, "5")
    draft = {"lines": [asdict(first), asdict(second)], "mode": "complete",
        "payment_changes": [_change(first, "correct", raw_amount="-12.01"), _change(second, "delete")]}
    original = deepcopy(draft)
    review = review_payments(draft)
    assert draft == original and review.originals == (first, second)
    assert str(review.merged.effective[0].cost) == "12.01"
    assert len(review.merged.effective) == 1 and review.adjustments["b"]["deleted"]


@pytest.mark.parametrize("mode", ["partial", "complete"])
def test_reimport_cannot_overwrite_or_resurrect_manual_rows_and_requires_explicit_review(mode):
    previous = PaymentLine("old", "Old", 2, "-10", payee="Vendor", payment_date="2026-09-01")
    incoming = PaymentLine("new", "New", 9, "-20", payee="Vendor", payment_date="2026-09-01")
    draft = {"lines": [asdict(incoming)], "previous_lines": [asdict(previous)], "mode": mode,
        "published_adjustments": {"old": {"values": {"raw_amount": "-15"}, "deleted": True}}}
    assert review_payments(draft).merged.unresolved == {"new": ("old",)}
    draft["prior_links"] = {"new": "old"}
    review = review_payments(draft)
    assert review.conflicts["old"]["reason"] == "deleted" and not review.merged.effective
    draft["payment_changes"] = [{"change_id": "resolve", "line_id": "old", "action": "keep", "values": {},
        "source_signature": incoming.content_signature()}]
    assert not review_payments(draft).conflicts and not review_payments(draft).merged.effective
    draft["payment_changes"][0]["action"] = "source"
    review = review_payments(draft)
    assert not review.conflicts and len(review.merged.effective) == 1 and review.merged.effective[0].cost == 20


def test_missing_complete_row_requires_review_partial_retains_and_confirmed_links_are_protected():
    line = PaymentLine("old", "Old", 2, "-10")
    draft = {"lines": [], "previous_lines": [asdict(line)], "mode": "complete",
        "published_adjustments": {"old": {"values": {"other": "manual"}, "deleted": False}}}
    review = review_payments(draft)
    assert review.conflicts["old"]["reason"] == "missing" and review.merged.effective[0].other == "manual"
    draft["mode"] = "partial"
    assert not review_payments(draft).conflicts and len(review_payments(draft).merged.effective) == 1
    draft.update(mode="complete", published_adjustments={}, published_decisions=[{"line_ids": ["old"]}])
    assert review_payments(draft).conflicts["old"]["reason"] == "missing"
    draft["payment_changes"] = [{"change_id": "accept-missing", "line_id": "old", "action": "source",
        "values": {}, "source_signature": "missing"}]
    review = review_payments(draft)
    assert not review.conflicts and not review.originals and review.merged.retired_line_ids == ("old",)


def test_stale_and_subcent_changes_rejected_and_duplicate_payments_survive():
    first, second = PaymentLine("a", "P", 2, "-10"), PaymentLine("b", "P", 3, "-10")
    draft = {"lines": [asdict(first), asdict(second)], "mode": "complete"}
    assert len(review_payments(draft).merged.effective) == 2
    draft["payment_changes"] = [_change(first, "correct", raw_amount="-10.001")]
    with pytest.raises(ValueError, match="bad_amount"):
        review_payments(draft)
    draft["payment_changes"] = [{**_change(first, "delete"), "source_signature": "stale"}]
    with pytest.raises(ValueError, match="stale"):
        review_payments(draft)


def test_unpublished_correction_and_deletion_survive_next_import_and_server_rebuild():
    from costflow.services.financial_ledger_adjustments import (
        bind_published_review,
        stage_private_review,
    )

    first, second = PaymentLine("a", "P", 2, "-10"), PaymentLine("b", "P", 3, "-20")
    old = {"lines": [asdict(first), asdict(second)], "mode": "complete", "previous_lines": [],
        "payment_changes": [_change(first, "correct", raw_amount="-12"), _change(second, "delete")]}
    staged = stage_private_review(old)
    incoming = PaymentLine("c", "Next", 2, "-30")
    request = {"lines": [asdict(incoming)], "mode": "partial", "private_base": staged}
    bound = bind_published_review(request, {})
    review = review_payments(bound)
    assert {line.line_id: str(line.cost) for line in review.merged.effective} == {"a": "12.00", "c": "30.00"}
    assert {line.line_id: line.raw_amount for line in review.originals} == {"a": "-10", "b": "-20", "c": "-30"}
    assert review.adjustments["b"]["deleted"] and not review.conflicts


@pytest.mark.parametrize("protocol", [None, True, "1", 2])
def test_payment_changes_require_the_exact_supported_protocol(protocol):
    from business_api.financial_ledger_accounting import _reject_private_decisions
    from business_api.repository import MutationRejected
    with pytest.raises(MutationRejected):
        _reject_private_decisions({"payment_edit_protocol": protocol, "payment_changes": [{"action": "delete"}]})
