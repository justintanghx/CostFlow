"""Prepare payment edits for the existing acknowledged desktop mutation queue."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation

from .i18n import t
from .off_process_cost import payment_id_for


def payment_actions(parent_id: str, row_id: str, payments: Sequence[Mapping[str, object]], *, delete=False) -> list[dict]:
    if not parent_id or not row_id:
        raise ValueError(t("status.cloud.selected_row_version_missing"))
    actions = []
    for payment in payments:
        payment_id = str(payment.get("payment_id") or "").strip()
        revision = payment.get("revision")
        if payment_id and revision in (None, ""):
            raise ValueError(t("status.cloud.selected_row_version_missing"))
        if delete:
            if not payment_id:
                continue
            payload = {"source_window": "off_process_payment_dialog"}
        else:
            key = str(payment.get("idempotency_key") or "").strip()
            if payment_id and (not key or payment_id_for(parent_id, key) != payment_id):
                raise ValueError(t("dlg.off_process_payment.identity_missing"))
            key = key or uuid.uuid4().hex
            try:
                amount = Decimal(str(payment.get("amount", "")).strip())
                if not amount.is_finite():
                    raise InvalidOperation
            except InvalidOperation as exc:
                raise ValueError(t("dlg.off_process_payment.invalid_amount")) from exc
            payload = {
                "off_process_cost_id": parent_id, "idempotency_key": key,
                "amount": str(amount), "source_window": "off_process_payment_dialog",
                **{field: str(payment.get(field) or "").strip() for field in ("paid_at", "payee", "source_link")},
            }
        actions.append({
            "operation": "delete" if delete else "upsert", "entity_type": "off_process_payment",
            "entity_id": payment_id or payment_id_for(parent_id, key),
            "metadata_row_id": row_id, "expected_revision": revision,
            "create": not payment_id, "payload": payload,
        })
    return actions
