"""Strict COPY-text content projection; never executes SQL."""

import hashlib
import heapq
import json
import os
import re
import tempfile
import time

IDENT = r'(?:"(?:[^"]|"")*"|[a-z_][a-z0-9_]*)'
ROW_ENCODER = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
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
    if b"\\" not in raw:
        return raw.decode("utf-8", "strict")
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
        escape = raw.find(b"\\", i)
        if escape < 0:
            out.extend(raw[i:])
            break
        out.extend(raw[i:escape])
        i = escape + 1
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
        self, spec, max_rows=500000, max_line=32 * 1024 * 1024, max_hash_bytes=64 * 1024 * 1024
    ):
        self.spec = spec
        self.max_rows = max_rows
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
                self._complete_table(table)
                return
            cells = raw.split(b"\t")
            if len(cells) != len(cols):
                raise ValueError("column_count_mismatch")
            values = [unescape(cells[i]) for i in indexes]
            encoded = ROW_ENCODER.encode(values).encode("utf-8")
            self._append_hash(table, hashlib.sha256(encoded).digest())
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

    def _append_hash(self, table, digest):
        self.hashes[table].append(digest)
        self.total_hash_bytes += 32
        if len(self.hashes[table]) > self.max_rows or self.total_hash_bytes > self.max_hash_bytes:
            raise ValueError("row_or_hash_memory_limit")

    def _complete_table(self, table):
        pass

    def _fingerprint(self, table):
        hashes = self.hashes[table]
        return len(hashes), hashlib.sha256(b"".join(sorted(hashes))).hexdigest()

    def finish(self, require_dump_marker=True):
        if self.active:
            raise ValueError("truncated_copy")
        if self.seen != set(self.spec):
            raise ValueError("missing_table")
        if require_dump_marker and not self.completed_marker:
            raise ValueError("missing_dump_completion")
        result = {}
        for table, cols in self.spec.items():
            count, digest = self._fingerprint(table)
            result[table] = {
                "columns": cols,
                "count": count,
                "sorted_rows_sha256": digest,
                "numeric_bounds": self.bounds[table],
            }
        return result

class DigestSpoolError(ValueError):
    """A fixed, non-sensitive refusal from the bounded digest sorter."""


class SpillExtractor(Extractor):
    """Exact sort across anonymous runs of row hashes, one COPY section at a time."""

    DIGEST_SIZE = 32
    RUN_ROWS = 65536
    MAX_RUNS = 384
    READ_BYTES = 32768

    def __init__(self, spec, *, directory, max_spill_bytes, check_space, deadline):
        super().__init__(spec)
        if type(max_spill_bytes) is not int or not 0 < max_spill_bytes <= self.MAX_RUNS * self.RUN_ROWS * 32:
            raise DigestSpoolError("invalid_spill_limit")
        self.directory = directory
        self.max_spill_bytes = max_spill_bytes
        self.check_space = check_space
        self.deadline = deadline
        self.pending = []
        self.runs = []
        self.summaries = {}
        self.spill_bytes = 0
        self.allocated_bytes = 0
        self.peak_spill_bytes = 0
        self.peak_run_count = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        for run in self.runs:
            run.close()
        self.runs.clear()
        self.pending.clear()
        self.spill_bytes = 0
        self.allocated_bytes = 0

    def _time_guard(self):
        if time.monotonic() >= self.deadline:
            raise DigestSpoolError("digest_sort_deadline")

    def _append_hash(self, table, digest):
        self.pending.append(digest)
        if len(self.pending) == self.RUN_ROWS:
            self._flush()

    def _flush(self):
        self._time_guard()
        size = len(self.pending) * self.DIGEST_SIZE
        if self.spill_bytes + size > self.max_spill_bytes or len(self.runs) >= self.MAX_RUNS:
            raise DigestSpoolError("digest_spill_limit")
        self.check_space(size + 4096)
        self.pending.sort()
        run = tempfile.TemporaryFile(dir=self.directory, buffering=0)
        try:
            if run.write(b"".join(self.pending)) != size:
                raise DigestSpoolError("digest_spill_short_write")
            run.seek(0)
            allocated = getattr(os.fstat(run.fileno()), "st_blocks", (size + 511) // 512) * 512
        except BaseException:
            run.close()
            raise
        self.runs.append(run)
        self.pending.clear()
        self.spill_bytes += size
        self.allocated_bytes += allocated
        self.peak_spill_bytes = max(self.peak_spill_bytes, self.allocated_bytes)
        self.peak_run_count = max(self.peak_run_count, len(self.runs))

    def _records(self, run):
        while block := run.read(self.READ_BYTES):
            if len(block) % self.DIGEST_SIZE:
                raise DigestSpoolError("digest_spill_truncated")
            for offset in range(0, len(block), self.DIGEST_SIZE):
                yield block[offset : offset + self.DIGEST_SIZE]

    def _complete_table(self, table):
        self._time_guard()
        if not self.runs:
            self.pending.sort()
            self.summaries[table] = len(self.pending), hashlib.sha256(b"".join(self.pending)).hexdigest()
            self.pending.clear()
            return
        if self.pending:
            self._flush()
        expected = self.spill_bytes // self.DIGEST_SIZE
        digest, count = hashlib.sha256(), 0
        try:
            for row in heapq.merge(*(self._records(run) for run in self.runs)):
                if count % self.RUN_ROWS == 0:
                    self._time_guard()
                digest.update(row)
                count += 1
            if count != expected:
                raise DigestSpoolError("digest_spill_row_count")
            self.summaries[table] = count, digest.hexdigest()
        finally:
            self.close()

    def _fingerprint(self, table):
        return self.summaries[table]
