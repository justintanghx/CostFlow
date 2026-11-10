"""Shared bounded original-form continuation rules for desktop and server."""


def original_form_chunk_size(source_key):
    if source_key not in {"payment_lark", "speed_lark"}:
        raise ValueError("original_form_source_invalid")
    return 25 if source_key == "payment_lark" else 250


def require_original_form_receipt(receipt, record_keys):
    if sorted(receipt.get("original_form_record_keys") or []) != sorted(record_keys):
        raise ValueError("original_form_receipt_scope_mismatch")
