"""Lossless storage for repeated immutable values in a prepared FLOW metadata head."""
import json
import struct
from threading import Lock

from .flow_row_store import FlowValueDict, FlowValueList


def _pack(metadata):
    """Share exact typed values and ordered object shapes within this head."""
    shapes = {}
    nodes = {}
    values = []

    def encode(value):
        if isinstance(value, dict):
            keys = tuple(value)
            shape = shapes.setdefault(keys, len(shapes))
            children = tuple(encode(child) for child in value.values())
            key = ("map", shape, children)
            entry = [shape, *children]
        elif isinstance(value, list):
            children = tuple(encode(child) for child in value)
            key = ("list", children)
            entry = [-1, *children]
        else:
            key = (type(value), struct.pack(">d", value) if type(value) is float else value)
            entry = value
        index = nodes.get(key)
        if index is None:
            index = nodes[key] = len(values)
            values.append(entry)
        return index

    root = encode(metadata)
    return [list(shapes), values, root]


def _unpack(data):
    """Rebuild ordinary read-only JSON mappings and lists in dependency order."""
    shapes, nodes, root = data
    values = []
    for node in nodes:
        if isinstance(node, list):
            shape, *children = node
            if shape == -1:
                value = FlowValueList(map(values.__getitem__, children))
            else:
                value = FlowValueDict(zip(shapes[shape], map(values.__getitem__, children), strict=True))
        else:
            value = node
        values.append(value)
    return values[root]


class _DeferredFlowMap(FlowValueDict):
    """Keep exact ordered keys while a verified, unopened metadata section stays packed."""
    def __init__(self, keys, load):
        if type(keys) is not list or not all(type(key) is str for key in keys):
            raise ValueError("invalid FLOW metadata directory")
        super().__init__(dict.fromkeys(keys))
        if len(self) != len(keys):
            raise ValueError("duplicate FLOW metadata key")
        self._load = load
        self._lock = Lock()

    def _contents(self):
        if self._load is not None:
            from .flow_row_store import freeze_flow_value

            with self._lock:
                if self._load is not None:
                    values = self._load()
                    if not isinstance(values, dict) or tuple(values) != tuple(self):
                        raise ValueError("FLOW metadata keys differ from their protected source")
                    dict.update(self, freeze_flow_value(values))
                    self._load = None
        return self

    def __iter__(self):
        return dict.__iter__(self)

    def __getitem__(self, key):
        return dict.__getitem__(self._contents(), key)

    def get(self, key, default=None):
        return self[key] if key in self else default

    def items(self):
        return dict.items(self._contents())

    def values(self):
        return dict.values(self._contents())

    def copy(self):
        return dict.copy(self._contents())

    def __eq__(self, other):
        if other is self:
            return True
        if isinstance(other, _DeferredFlowMap):
            other._contents()
        return dict.__eq__(self._contents(), other)

    def __ne__(self, other):
        equal = self.__eq__(other)
        return NotImplemented if equal is NotImplemented else not equal

    def __or__(self, other):
        return self.copy() | other

    def __ror__(self, other):
        return other | self.copy()

    def __repr__(self):
        return dict.__repr__(self._contents())


def _diagnostics(metadata):
    return metadata["presentation"]["metadata"]["financial_contract"]["budget_diagnostics"]


def _with_diagnostics(metadata, diagnostics):
    presentation = metadata["presentation"]
    fields = presentation["metadata"]
    contract = FlowValueDict({**fields["financial_contract"], "budget_diagnostics": diagnostics})
    fields = FlowValueDict({**fields, "financial_contract": contract})
    return FlowValueDict({**metadata, "presentation": FlowValueDict({**presentation, "metadata": fields})})


def read_head(conn, scope_key, protected, digest, decode, protector):
    """Use a lossless derivative only for this exact transaction's source ciphertext."""
    if len(protected) < 262144:
        return decode(protected)
    try:
        from compression import zstd
    except ImportError:
        return decode(protected)

    import hashlib
    import sqlite3

    from .business_api_read_cache import ReadCacheProtectionError

    prefix = b"CostFlow FLOW metadata v3\0" + scope_key.encode("utf8") + b"\0" + bytes.fromhex(digest)
    errors = (sqlite3.Error, ValueError, TypeError, IndexError, KeyError, OSError,
              ReadCacheProtectionError, zstd.ZstdError)
    try:
        row = conn.execute("SELECT payload FROM flow_prepared_metadata WHERE scope_key=? AND source_digest=?",
                           (scope_key, digest)).fetchone()
        if row is not None:
            packet = protector.unprotect(row[0])
            if packet.startswith(prefix):
                size = int.from_bytes(packet[len(prefix):len(prefix) + 4], "big")
                start = len(prefix) + 4
                if size < 1 or start + size > len(packet):
                    raise ValueError("invalid FLOW metadata section length")
                head, graph, keys, catalog = json.loads(zstd.decompress(packet[start:start + size]))
                metadata = _unpack(graph)
                if catalog is not None:
                    catalog_keys, checksum = catalog
                    packed = packet[start + size:]

                    def load_catalog():
                        try:
                            if hashlib.sha256(packed).hexdigest() == checksum:
                                values = _unpack(json.loads(zstd.decompress(packed)))
                                if isinstance(values, dict) and list(values) == catalog_keys:
                                    return values
                        except errors:
                            pass
                        return decode(protected)["metadata"]["candidate_sources"]

                    metadata = FlowValueDict({**metadata, "candidate_sources": _DeferredFlowMap(catalog_keys, load_catalog)})
                if keys is not None:
                    # The original ciphertext stays pinned to this generation even
                    # when an increment replaces the on-disk snapshot.
                    deferred = _DeferredFlowMap(keys, lambda: _diagnostics(decode(protected)["metadata"]))
                    metadata = _with_diagnostics(metadata, deferred)
                head["metadata"] = metadata
                return head
    except errors:
        pass

    head = decode(protected)
    if not isinstance(head, dict) or not isinstance(head.get("metadata"), dict):
        return head
    try:
        metadata = head["metadata"]
        keys = None
        try:
            diagnostics = _diagnostics(metadata)
        except (KeyError, TypeError):
            diagnostics = None
        if isinstance(diagnostics, dict) and diagnostics:
            keys = list(diagnostics)
            metadata = _with_diagnostics(metadata, FlowValueDict())
        sources = metadata.get("candidate_sources")
        catalog = None
        packed = b""
        if isinstance(sources, dict) and sources:
            raw = json.dumps(_pack(sources), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")
            packed = zstd.compress(raw, level=8)
            catalog = [list(sources), hashlib.sha256(packed).hexdigest()]
            metadata = {**metadata, "candidate_sources": {}}
        data = [{k: v for k, v in head.items() if k != "metadata"}, _pack(metadata), keys, catalog]
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")
        primary = zstd.compress(raw, level=8)
        packet = protector.protect(prefix + len(primary).to_bytes(4, "big") + primary + packed)
        # Source and derivative are read/written through the same SQLite snapshot.
        # An intervening writer makes an upgrade fail without invalidating business data.
        conn.execute("INSERT OR REPLACE INTO flow_prepared_metadata(scope_key,source_digest,payload) VALUES(?,?,?)",
                     (scope_key, digest, packet))
    except errors:
        pass
    return head


class DeferredHeadValues:
    """Read one indexed identity column from the same protected display generation."""

    def __init__(self, size, load):
        self.size = size
        self.load = load
        self.values = None
        self._lock = Lock()

    def at(self, position):
        if self.values is None:
            with self._lock:
                if self.values is None:
                    column = self.load()
                    if type(column) is not list or len(column) != self.size:
                        raise ValueError("invalid FLOW identity column length")
                    self.values = column
                    self.load = None
        return self.values[position]


def read_display_head(store, scope_key, digest, original, original_head):
    """Keep the record and source identifiers independently readable after a cold open."""
    import hashlib
    import sqlite3
    import zlib

    from .business_api_read_cache import ReadCacheProtectionError
    from .flow_ready_grid import HEAD

    columns = {name: HEAD.index(name) for name in ("record_key", "source_row_id")}
    prefix = b"CostFlow display head v2\0" + scope_key.encode("utf8") + b"\0" + bytes.fromhex(digest)
    errors = (sqlite3.Error, ReadCacheProtectionError, ValueError, TypeError, KeyError, IndexError, OSError, zlib.error)
    original_values = None

    def source():
        nonlocal original_values
        if original_values is None:
            original_values = original_head(original)
        return original_values

    def read(part):
        with store._connect() as conn:
            row = conn.execute("SELECT payload FROM flow_display_head_parts WHERE scope_key=? AND part=? AND digest=?",
                               (scope_key, part, digest)).fetchone()
        if row is None:
            raise ValueError("missing FLOW display head part")
        packet = store._protector.unprotect(row[0])
        tag = prefix + part.encode("ascii") + b"\0"
        if not packet.startswith(tag):
            raise ValueError("FLOW display head part changed")
        start = len(tag)
        plain = zlib.decompress(packet[start + 32:])
        if hashlib.sha256(plain).digest() != packet[start:start + 32]:
            raise ValueError("FLOW display head content changed")
        return json.loads(plain)

    def identity_column(part, size):
        try:
            vector = read(part)
            if type(vector) is list and len(vector) == size:
                return vector
        except errors:
            pass
        return source()[columns[part]]

    try:
        heads, sizes = read("structure")
        if (type(heads) is not list or len(heads) != len(HEAD) + 2 or type(sizes) is not dict
                or not sizes or not sizes.keys() <= columns.keys()):
            raise ValueError("invalid FLOW display head structure")
        for part, size in sizes.items():
            if type(size) is not int or size < 1 or heads[columns[part]] is not None:
                raise ValueError("invalid FLOW display head column")
            heads[columns[part]] = DeferredHeadValues(size, lambda name=part, n=size: identity_column(name, n))
        return heads
    except errors:
        pass

    heads = source()
    if type(heads) is not list or len(heads) != len(HEAD) + 2:
        return heads
    parts = {name: heads[index] for name, index in columns.items() if type(heads[index]) is list and heads[index]}
    if not parts:
        return heads
    structure = heads.copy()
    for name in parts:
        structure[columns[name]] = None
    sizes = {name: len(value) for name, value in parts.items()}
    parts["structure"] = [structure, sizes]
    try:
        records = []
        for part, value in parts.items():
            data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")
            packet = prefix + part.encode("ascii") + b"\0" + hashlib.sha256(data).digest() + zlib.compress(data, 3)
            records.append((scope_key, part, digest, store._protector.protect(packet)))
        with store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT payload FROM flow_display_columns WHERE scope_key=? AND field='head'",
                                   (scope_key,)).fetchone()
            if current is not None and current[0] == original:
                conn.executemany("INSERT OR REPLACE INTO flow_display_head_parts VALUES(?,?,?,?)", records)
    except errors:
        pass
    return heads
