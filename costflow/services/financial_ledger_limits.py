"""Shared limits for local ledger analysis and its bounded accounting upload."""

import json

MAX_LEDGER_ROWS = 20_000
MAX_LEDGER_SCAN_ROWS = 200_000
MAX_LEDGER_MAPPINGS = 64
MAX_LEDGER_FIELD_CHARS = 16_000
MAX_LEDGER_REQUEST_BYTES = 16 * 1024 * 1024
LEDGER_REQUEST_PATHS = frozenset({"/financial-ledgers/candidates", "/financial-ledgers/preview", "/financial-ledgers/commit"})


class LedgerCapacityError(ValueError):
    code = "ledger_capacity_exceeded"


def check_ledger_rows(count):
    if count > MAX_LEDGER_ROWS:
        raise LedgerCapacityError("the resulting project ledger exceeds 20000 payment rows")


def check_ledger_fields(values):
    if any(len(str(value or "")) > MAX_LEDGER_FIELD_CHARS for value in values.values()):
        raise LedgerCapacityError("a ledger field exceeds 16000 characters")


def encode_ledger_request(payload):
    """Stop encoding before retaining an oversized request or sending any bytes."""
    encoded = bytearray()
    for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(payload):
        chunk = chunk.encode("utf-8")
        if len(encoded) + len(chunk) > MAX_LEDGER_REQUEST_BYTES:
            raise LedgerCapacityError("ledger accounting request exceeds 16 MiB")
        encoded.extend(chunk)
    return bytes(encoded)
