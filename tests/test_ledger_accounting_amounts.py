from business_api.financial_ledger_accounting import accounting_amounts
from costflow.services.financial_ledger import PaymentLine


def test_preview_cost_delta_preserves_refund_sign_and_never_adds_payment_children():
    lines = [PaymentLine("paid", "Sheet", 2, "-100"), PaymentLine("refund", "Sheet", 3, "20")]
    context = {"links": {
        "update": {"cost_id": "1", "amount": "50", "payment_amount": "50"},
        "retire": {"cost_id": "2", "amount": "-10", "payment_amount": "-10"},
        "deleted": {"cost_id": "3", "amount": "500", "cost_deleted": True},
    }, "rows": [
        {"row_id": "a", "record_id": 10, "split_amount": "15"},
        {"row_id": "b", "record_id": 10, "split_amount": "25"},
    ]}
    changes = [
        {"kind": "cost", "line_id": "paid", "amount": "100"},
        {"kind": "cost", "line_id": "refund", "amount": "-20"},
        {"kind": "cost", "line_id": "update", "amount": "30"},
        {"kind": "retire_cost", "line_id": "retire"},
        {"kind": "retire_cost", "line_id": "deleted"},
        {"kind": "include_flow", "record_id": 10},
        {"kind": "include_flow", "record_id": 10},
    ]
    assert accounting_amounts(changes, context, lines) == {
        "payments": "100.00", "refunds": "20.00", "ledger_net": "80.00",
        "created_cost": "80.00", "updated_cost_delta": "-20.00", "retired_cost": "-10.00",
        "included_flow_cost": "40.00", "detail_amount_delta": "110.00",
    }
