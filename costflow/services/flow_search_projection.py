"""Normalized display cells for the complete local FLOW search surface."""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache

from costflow.services.cloud_view_authority import snapshot_presentation_identity
from costflow.services.runtime_presentation import DISPLAY_DERIVATION_VERSION
from costflow.text_utils import normalize_for_search

_QUERY_FRAME = b"CostFlow encrypted FLOW query v1\0"


def protect_query_frame(frame, binding, protector):
    """Protect a single-use data key with the existing Windows user protector."""
    import os

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = AESGCM.generate_key(bit_length=256)
    wrapped = protector.protect(key)
    nonce = os.urandom(12)
    header = _QUERY_FRAME + len(wrapped).to_bytes(4, "big") + wrapped + nonce
    return header + AESGCM(key).encrypt(nonce, frame, header + binding)


def open_query_frame(record, binding, protector):
    """Authenticate the ciphertext, its exact source and scope before decompressing."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    start = len(_QUERY_FRAME) + 4
    if not record.startswith(_QUERY_FRAME) or len(record) < start:
        raise ValueError("unrecognized FLOW query frame")
    size = int.from_bytes(record[start - 4:start], "big")
    end = start + size
    if not 0 < size <= 65536 or end + 12 + 16 > len(record):
        raise ValueError("invalid FLOW query key envelope")
    key = protector.unprotect(record[start:end])
    if len(key) != 32:
        raise ValueError("invalid FLOW query data key")
    nonce = record[end:end + 12]
    try:
        return AESGCM(key).decrypt(nonce, memoryview(record)[end + 12:], record[:end + 12] + binding)
    except InvalidTag as exc:
        raise ValueError("FLOW query frame authentication failed") from exc


def search_binding(snapshot, context):
    # The snapshot binds the authority-supplied catalog. The fallback catalog
    # and the local presentation options can change independently of that hash.
    identity = (
        "flow.display.search.v1", DISPLAY_DERIVATION_VERSION, snapshot_presentation_identity(snapshot),
        context.language, context.is_admin, sorted(context.hidden_keys),
        [(c.key, c.is_amount, c.is_percent) for c in context.columns], context.candidate_sources,
    )
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()


def layout_binding(snapshot, context):
    """Bind cached group membership to the verified base order and display settings."""
    return hashlib.sha256(json.dumps([
        "flow.grouped-layout.v2", search_binding(snapshot, context), snapshot.rows.order_hash,
        context.group_by_cost_code, context.hide_split_rows,
    ], separators=(",", ":")).encode()).hexdigest()


def valid_group_layout(groups, count):
    from decimal import Decimal, InvalidOperation

    if type(groups) is not list:
        return False
    seen_codes = set()
    used = bytearray(count)
    try:
        for code, indices, stats in groups:
            if (not isinstance(code, str) or not code or code in seen_codes or type(indices) is not list
                    or not indices or type(stats) is not list or len(stats) != 4
                    or type(stats[2]) is not int or not 0 < stats[2] <= len(indices)
                    or not isinstance(stats[3], str)
                    or not all(isinstance(total, str) and Decimal(total).is_finite() for total in stats[:2])):
                return False
            seen_codes.add(code)
            for index in indices:
                if type(index) is not int or not 0 <= index < count or used[index]:
                    return False
                used[index] = 1
    except (TypeError, ValueError, InvalidOperation):
        return False
    return True


class PackedFlowSearch:
    """Sequential UTF-8 cell records with stable row positions and no GridRow dependency."""
    def __init__(self, data, positions):
        from array import array
        from struct import unpack_from
        from sys import byteorder

        if len(data) < 4:
            raise ValueError("truncated FLOW search header")
        count = unpack_from("<I", data)[0]
        cut = 4 + 4 * (count + 1)
        if count != len(positions) or cut > len(data):
            raise ValueError("FLOW search row count changed")
        offsets = array("I")
        offsets.frombytes(data[4:cut])
        if byteorder != "little":
            offsets.byteswap()
        if (offsets[0] != 0 or offsets[-1] != len(data) - cut
                or any(right < left for left, right in zip(offsets, offsets[1:], strict=False))):
            raise ValueError("invalid FLOW search offsets")
        self.offsets, self.data, self.base, self.positions = offsets, data, cut, positions

    @staticmethod
    def encode(rows, keys):
        from array import array
        from struct import pack
        from sys import byteorder

        offsets = array("I", [0])
        text = bytearray()
        for row in rows:
            reader = getattr(row.cells, "search_text", None)
            value = reader(keys) if reader is not None else None
            if value is None:
                value = "\0".join(normalize_for_search(row.cells.get(key, "")) for key in keys)
            if value.count("\0") != len(keys) - 1:
                raise ValueError("FLOW search column count changed")
            text.extend(value.encode("utf8"))
            offsets.append(len(text))
        if byteorder != "little":
            offsets.byteswap()
        return b"".join((pack("<I", len(rows)), offsets.tobytes(), text))

    def append_matches(self, position, query, destination, offset):
        """Match a normalized UTF-8 query inside the indexed row and its individual cells."""
        start = self.base + self.offsets[position]
        limit = self.base + self.offsets[position + 1]
        column = 0
        while (hit := self.data.find(query, start, limit)) >= 0:
            column += self.data.count(b"\0", start, hit)
            destination.append(offset + column)
            end = self.data.find(b"\0", hit, limit)
            if end == -1:
                break
            start = end + 1
            column += 1

    def __getitem__(self, identity):
        i = self.positions[identity]
        return self.data[self.base + self.offsets[i]:self.base + self.offsets[i + 1]].decode("utf8")


def read_search_index(store, snapshot, context, identities):
    """Read the complete protected query surface before building display rows."""
    keys = tuple(column.key for column in context.columns)
    saved = store.read_flow_search(snapshot.scope, search_binding(snapshot, context))
    if not isinstance(saved, list) or len(saved) != len(identities):
        return None
    index = {}
    for identity, pair in zip(identities, saved, strict=True):
        if (type(pair) is not list or len(pair) != 2 or pair[0] != identity
                or type(pair[1]) is not str or pair[1].count("\0") != len(keys) - 1
                or identity in index):
            return None
        index[identity] = pair[1]
    return keys, index


def prepare_search_rows(store, snapshot, context, rows, cancelled, *, checked_disk=False):
    """Build a missing protected index from the established display semantics."""
    from .flow_column_values import FlowDisplayCells

    if not rows or not all(type(row.cells) is FlowDisplayCells for row in rows):
        return
    keys = tuple(column.key for column in context.columns)
    if not checked_disk:
        saved = read_search_index(store, snapshot, context, [row.row_id for row in rows])
        if saved is not None:
            for row in rows:
                row.cells.bind_search(keys, saved[1][row.row_id])
            return

    normalize = lru_cache(maxsize=8192)(normalize_for_search)
    packed = []
    for row in rows:
        if cancelled is not None and cancelled.is_set():
            return
        text = "\0".join(normalize(row.cells.get(key, "")) for key in keys)
        row.cells.bind_search(keys, text)
        packed.append((row.row_id, text))
    store.write_flow_search(snapshot.scope, search_binding(snapshot, context), packed,
                            revision=snapshot.revision, content_hash=snapshot.content_hash)
