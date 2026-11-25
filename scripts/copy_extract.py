"""Strict COPY-text content projection; never executes SQL."""

import hashlib
import json
import re

IDENT = r'(?:"(?:[^"]|"")*"|[a-z_][a-z0-9_]*)'
HEADER = re.compile(r"^COPY (" + IDENT + r")\.(" + IDENT + r") \((.+)\) FROM stdin;$")


def ident(s):
    if not re.fullmatch(IDENT, s):
        raise ValueError("identifier_invalid")
    return s[1:-1].replace('""', '"') if s.startswith('"') else s


def columns(s):
    # SQL names may contain commas only inside quoted identifiers.
    out = []
    i = 0
    start = 0
    quoted = False
    while i < len(s):
        if s[i] == '"':
            if quoted and i + 1 < len(s) and s[i + 1] == '"':
                i += 2
                continue
            quoted = not quoted
        elif s[i] == "," and not quoted:
            out.append(ident(s[start:i].strip()))
            start = i + 1
        i += 1
    if quoted:
        raise ValueError("columns_unclosed_quote")
    out.append(ident(s[start:].strip()))
    if len(set(out)) != len(out):
        raise ValueError("columns_duplicate")
    return out


def unescape(raw):
    if raw == b"\\N":
        return None
    out = bytearray()
    i = 0
    escapes = {
        ord("b"): 8,
        ord("f"): 12,
        ord("n"): 10,
        ord("r"): 13,
        ord("t"): 9,
        ord("v"): 11,
        92: 92,
    }
    while i < len(raw):
        b = raw[i]
        i += 1
        if b != 92:
            out.append(b)
            continue
        if i == len(raw):
            raise ValueError("dangling_copy_escape")
        c = raw[i]
        i += 1
        if c in escapes:
            out.append(escapes[c])
        elif 48 <= c <= 55:
            seq = bytes([c])
            for _ in range(2):
                if i < len(raw) and 48 <= raw[i] <= 55:
                    seq += raw[i : i + 1]
                    i += 1
                else:
                    break
            v = int(seq, 8)
            if v > 255:
                raise ValueError("octal_escape_overflow")
            out.append(v)
        elif c == ord("x"):
            seq = b""
            for _ in range(2):
                if i < len(raw) and raw[i] in b"0123456789abcdefABCDEF":
                    seq += raw[i : i + 1]
                    i += 1
                else:
                    break
            if not seq:
                raise ValueError("hex_escape_empty")
            out.append(int(seq, 16))
        else:
            raise ValueError("unsupported_copy_escape")
    return out.decode("utf-8", "strict")


class Extractor:
    def __init__(
        self, spec, max_rows=500000, max_line=32 * 1024 * 1024, max_hash_bytes=64 * 1024 * 1024,
        *, table_row_limits=None,
    ):
        self.spec = spec
        self.max_rows = max_rows
        self.table_row_limits = dict(table_row_limits or {})
        self.max_line = max_line
        self.max_hash_bytes = max_hash_bytes
        self.active = None
        self.seen = set()
        self.hashes = {t: [] for t in spec}
        self.bounds = {t: {} for t in spec}
        self.total_hash_bytes = 0
        self.completed_marker = False
        self.line_count = 0

    def feed(self, line):
        self.line_count += 1
        if len(line) > self.max_line:
            raise ValueError("line_limit")
        if not line.endswith(b"\n"):
            raise ValueError("unterminated_line")
        raw = line[:-1]
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        if self.active:
            table, cols, indexes = self.active
            if raw == b"\\.":
                self.active = None
                return
            cells = raw.split(b"\t")
            if len(cells) != len(cols):
                raise ValueError("column_count_mismatch")
            values = [unescape(cells[i]) for i in indexes]
            encoded = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.hashes[table].append(hashlib.sha256(encoded).digest())
            self.total_hash_bytes += 32
            if (
                len(self.hashes[table]) > self.table_row_limits.get(table, self.max_rows)
                or self.total_hash_bytes > self.max_hash_bytes
            ):
                raise ValueError("row_or_hash_memory_limit")
            for name, value in zip(self.spec[table], values, strict=False):
                if (
                    name
                    in (
                        "revision",
                        "input_revision",
                        "event_sequence",
                        "delivery_sequence",
                        "previous_scope_sequence",
                        "output_revision",
                        "financial_revision",
                    )
                    and value is not None
                ):
                    if not re.fullmatch(r"-?\d+", value):
                        raise ValueError("numeric_watermark_invalid")
                    n = int(value)
                    b = self.bounds[table].setdefault(name, [n, n])
                    b[0] = min(b[0], n)
                    b[1] = max(b[1], n)
            return
        text = raw.decode("utf-8", "strict")
        if text.startswith("COPY "):
            m = HEADER.fullmatch(text)
            if not m:
                raise ValueError("copy_header_invalid")
            schema, table = ident(m[1]), ident(m[2])
            cols = columns(m[3])
            if schema != "public" or table not in self.spec:
                raise ValueError("unexpected_table")
            if table in self.seen:
                raise ValueError("duplicate_table_section")
            if not set(self.spec[table]) <= set(cols):
                raise ValueError("required_column_missing")
            self.seen.add(table)
            self.active = (table, cols, [cols.index(x) for x in self.spec[table]])
        elif text == "-- PostgreSQL database dump complete":
            self.completed_marker = True
        elif (
            text == ""
            or text.startswith("--")
            or text.startswith("SET ")
            or text.startswith("SELECT pg_catalog.set_config(")
            or text.startswith("\\restrict ")
            or text.startswith("\\unrestrict ")
        ):
            pass
        else:
            raise ValueError("unexpected_sql_or_text")

    def finish(self, require_dump_marker=True):
        if self.active:
            raise ValueError("truncated_copy")
        if self.seen != set(self.spec):
            raise ValueError("missing_table")
        if require_dump_marker and not self.completed_marker:
            raise ValueError("missing_dump_completion")
        result = {}
        for table, hashes in self.hashes.items():
            hashes.sort()
            digest = hashlib.sha256()
            for row_hash in hashes:
                digest.update(row_hash)
            result[table] = {
                "columns": self.spec[table],
                "count": len(hashes),
                "sorted_rows_sha256": digest.hexdigest(),
                "numeric_bounds": self.bounds[table],
            }
        return result
