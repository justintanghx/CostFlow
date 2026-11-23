"""FLOW bucket persistence inside the existing verified-cache transaction."""

import hashlib

from . import flow_prepared_block
from .flow_bucket_hash import FlowBucketIndex, bucket_id, bundle_root_context
from .flow_edit_routes import compact_flow_edit_routes
from .flow_row_store import FlowRowStore, freeze_flow_row, freeze_flow_value, identity_order_hash

REFERENCE = "_verified_flow_blocks_v1"
_BLOCK_CHECK_SCHEMA = "costflow.flow-block-decoder.v1"


def initialize(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS verified_flow_page_heads "
                 "(scope_key TEXT PRIMARY KEY,payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_validated_views "
                 "(scope_key TEXT PRIMARY KEY, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_prepared_blocks ("
                 "scope_key TEXT NOT NULL, bucket_id INTEGER NOT NULL, original_hash TEXT NOT NULL, "
                 "payload BLOB NOT NULL, PRIMARY KEY(scope_key,bucket_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_checked_page_directory "
                 "(scope_key TEXT PRIMARY KEY,payload BLOB NOT NULL)")
    for event, owner in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD")):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS flow_invalidate_directory_{event.lower()} "
                     f"AFTER {event} ON flow_prepared_blocks BEGIN DELETE FROM flow_checked_page_directory "
                     f"WHERE scope_key={owner}.scope_key; END")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_display_columns (scope_key TEXT NOT NULL, field TEXT NOT NULL,"
                 "binding TEXT NOT NULL,payload BLOB NOT NULL,PRIMARY KEY(scope_key,field))")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_prepared_metadata "
                 "(scope_key TEXT PRIMARY KEY, source_digest TEXT NOT NULL, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_display_head_parts "
                 "(scope_key TEXT NOT NULL, part TEXT NOT NULL, digest TEXT NOT NULL, payload BLOB NOT NULL, "
                 "PRIMARY KEY(scope_key,part))")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_display_fast_search "
                 "(scope_key TEXT PRIMARY KEY, source_digest TEXT NOT NULL, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_startup_frames ("
                 "scope_key TEXT NOT NULL, field TEXT NOT NULL, size INTEGER NOT NULL, "
                 "digest TEXT NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(scope_key,field))")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_display_layout "
                 "(scope_key TEXT PRIMARY KEY, binding TEXT NOT NULL, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS flow_display_search "
                 "(scope_key TEXT PRIMARY KEY, binding TEXT NOT NULL, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS verified_flow_block_checks "
                 "(scope_key TEXT PRIMARY KEY, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS verified_flow_blocks (scope_key TEXT NOT NULL, "
                 "bucket_id INTEGER NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(scope_key,bucket_id))")
    # A rewritten business bucket invalidates its prepared representation in
    # the very same transaction, including writes made by older clients.
    for event, scope in (("INSERT", "NEW"), ("DELETE", "OLD"), ("UPDATE", "OLD")):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS flow_drop_prepared_{event.lower()} "
                     f"AFTER {event} ON verified_flow_blocks BEGIN DELETE FROM flow_prepared_blocks "
                     f"WHERE scope_key={scope}.scope_key AND bucket_id={scope}.bucket_id; END")
    conn.execute("CREATE TABLE IF NOT EXISTS verified_flow_order (scope_key TEXT PRIMARY KEY, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS verified_flow_content_checks "
                 "(scope_key TEXT PRIMARY KEY, protected_digest BLOB NOT NULL)")


def clear(conn, scope_key):
    conn.execute("DELETE FROM flow_checked_page_directory WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM verified_flow_page_heads WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_validated_views WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_prepared_blocks WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_display_columns WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_display_head_parts WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_display_fast_search WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_startup_frames WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_prepared_metadata WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_display_layout WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM flow_display_search WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM verified_flow_block_checks WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM verified_flow_content_checks WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM verified_flow_blocks WHERE scope_key=?", (scope_key,))
    conn.execute("DELETE FROM verified_flow_order WHERE scope_key=?", (scope_key,))


def write(conn, scope_key, payload, encode, *, previous=None):
    """Return an encrypted-head payload; caller commits blocks and head together."""
    store = payload["rows"]
    if not isinstance(store, FlowRowStore) or store.context != bundle_root_context(store.context, payload):
        raise ValueError("FLOW cache requires a payload-bound row store")
    previous = previous or {}
    if previous and previous.get("scope_key") != scope_key:
        raise ValueError("FLOW cache base scope mismatch")
    manifest = store.bucket_index.manifest()
    previous_hashes = previous.get("manifest", {}).get("bucket_hashes", [None] * 256)
    changed = {number for number in range(256) if manifest["bucket_hashes"][number] != previous_hashes[number]}
    for number in changed:
        rows = [store.row(identity) for identity in store.bucket_index.row_ids(number)]
        conn.execute("INSERT OR REPLACE INTO verified_flow_blocks(scope_key,bucket_id,payload) VALUES(?,?,?)",
                     (scope_key, number, encode({"scope_key": scope_key, "bucket_id": number, "rows": rows})))
    identities, order_hash = store.identity_order, store.order_hash
    if order_hash != previous.get("order_hash"):
        conn.execute("INSERT OR REPLACE INTO verified_flow_order(scope_key,payload) VALUES(?,?)",
                     (scope_key, encode({"scope_key": scope_key, "identities": identities})))
    return {REFERENCE: {"scope_key": scope_key, "manifest": manifest, "order_hash": order_hash,
                        "context": {key: value for key, value in store.context.items() if key != "payload_metadata"}},
            "metadata": {key: value for key, value in payload.items() if key != "rows"}}


def _restore_bucket_index(conn, scope_key, reference, context, block_hashes, decode, *, proof=None):
    # Older caches and damaged optional proofs take the full verification path.
    # The actual encrypted bytes and every bucket position are checked on each read.
    try:
        if proof is None:
            record = conn.execute("SELECT payload FROM verified_flow_block_checks WHERE scope_key=?",
                                  (scope_key,)).fetchone()
            if record is None:
                return None
            proof = decode(bytes(record[0]))
        if (proof["schema"] != _BLOCK_CHECK_SCHEMA or proof["scope_key"] != scope_key
                or proof["blocks"] != block_hashes or proof["reference"] != reference):
            return None
        buckets = proof["row_hashes"]
        if type(buckets) is not list or len(buckets) != 256 or not all(type(b) is dict for b in buckets):
            return None
        index = FlowBucketIndex.from_verified_block_hashes(context, buckets)
        if index.manifest() == reference["manifest"]:
            return index
    except Exception:
        # A malformed auxiliary record is not evidence of corrupted business data.
        return None
    return None


def _freeze_block_rows(block, layouts, templates):
    _share_block_text(block["rows"], {})
    rows = []
    for row in block["rows"]:
        if "field_mutations" in row:
            row["field_mutations"] = compact_flow_edit_routes(row["field_mutations"], templates)
        rows.append(freeze_flow_row(row, layouts))
    return rows


def _share_block_text(value, strings):
    """Share equal JSON strings within the owned block, including edit identities."""
    if type(value) is dict:
        for key, item in value.items():
            if type(item) is str:
                value[key] = strings.setdefault(item, item)
            elif type(item) in (list, dict):
                _share_block_text(item, strings)
    elif type(value) is list:
        for index, item in enumerate(value):
            if type(item) is str:
                value[index] = strings.setdefault(item, item)
            elif type(item) in (list, dict):
                _share_block_text(item, strings)


class _PreparedBlockMismatch(ValueError):
    pass


def read(conn, scope_key, stub, decode, *, parsed_floats=False, encode_proof=None, encode_prepared=None,
         parallel_decode=False, head_digest=None):
    try:
        return _read(conn, scope_key, stub, decode, parsed_floats, encode_proof, encode_prepared, parallel_decode, head_digest)
    except _PreparedBlockMismatch:
        # A damaged derived record must never evict good authoritative blocks.
        return _read(conn, scope_key, stub, decode, parsed_floats, encode_proof, None, False)


def _page_head(conn, scope_key, head_digest, order_blob, block_hashes, decode):
    record = conn.execute("SELECT payload FROM verified_flow_block_checks WHERE scope_key=?", (scope_key,)).fetchone()
    if record is None:
        return None, None, False
    proof = record[0]
    binding = ["flow.checked-pages.v2", scope_key, head_digest, hashlib.sha256(order_blob).hexdigest(),
               hashlib.sha256(proof).hexdigest(), hashlib.sha256("".join(block_hashes).encode("ascii")).hexdigest()]
    previous = conn.execute("SELECT payload FROM verified_flow_page_heads WHERE scope_key=?", (scope_key,)).fetchone()
    try:
        matches = previous is not None and decode(previous[0]) == binding
    except Exception:
        matches = False
    return binding, proof, matches


def _verified_delta_pages(conn, scope_key, previous, reference, context, hashes, raw_pages, decode_block):
    """Recheck changed canonical bytes and retain proofs for byte-identical sibling buckets."""
    if (not isinstance(previous, dict) or previous.get("schema") != _BLOCK_CHECK_SCHEMA
            or previous.get("scope_key") != scope_key):
        return None
    old = previous["reference"]
    old_manifest, target = old["manifest"], reference["manifest"]
    hashes_before = previous.get("blocks")
    old_buckets = previous.get("row_hashes")
    if (old.get("scope_key") != scope_key or old == reference
            or old_manifest.get("row_hash_schema") != target.get("row_hash_schema")
            or len(old_manifest["bucket_hashes"]) != 256 or len(target["bucket_hashes"]) != 256
            or not isinstance(hashes_before, list) or len(hashes_before) != 256
            or not isinstance(old_buckets, list) or len(old_buckets) != 256
            or any(not isinstance(bucket, dict) for bucket in old_buckets)):
        return None
    changed = {i for i, (before, after) in enumerate(zip(
        old_manifest["bucket_hashes"], target["bucket_hashes"], strict=True)) if before != after}
    # Only the original bytes of changed buckets are checked below. A
    # separately prepared copy must earn its own proof via the regular reader.
    if not changed <= raw_pages or any(hashes_before[i] != hashes[i] for i in range(256) if i not in changed):
        return None
    buckets = list(old_buckets)
    for number in changed:
        record = conn.execute("SELECT payload FROM verified_flow_blocks WHERE scope_key=? AND bucket_id=?",
                              (scope_key, number)).fetchone()
        block = decode_block(record[0])
        if block.get("scope_key") != scope_key or block.get("bucket_id") != number:
            return None
        actual = FlowBucketIndex(context, block["rows"], parsed_floats=True)
        entries = actual.row_hashes(number)
        if len(entries) != len(block["rows"]) or actual.bucket_hashes[number] != target["bucket_hashes"][number]:
            return None
        buckets[number] = dict(entries)
    index = FlowBucketIndex.from_verified_block_hashes(context, buckets)
    return (index, buckets) if index.manifest() == target else None


def _pinned_page_directory(conn, scope, head_digest, order_blob, decode):
    directory = conn.execute("SELECT payload FROM flow_checked_page_directory WHERE scope_key=?", (scope,)).fetchone()
    if directory is None:
        return None
    try:
        binding, entries = decode(directory[0])
        if (not isinstance(entries, list) or len(entries) != 256 or len(binding) != 5
                or binding[:4] != ["flow.fact-pages.v1", scope, head_digest, hashlib.sha256(order_blob).hexdigest()]):
            return None
        proof = conn.execute("SELECT payload FROM verified_flow_block_checks WHERE scope_key=?", (scope,)).fetchone()
        if proof is None or hashlib.sha256(proof[0]).hexdigest() != binding[4]:
            return None
        originals, hashes = zip(*entries, strict=True)
        if any(len(bytes.fromhex(value)) != 32 for pair in entries for value in pair):
            return None
        blobs = []
        for number, origin, blob in conn.execute(
                "SELECT bucket_id,original_hash,payload FROM flow_prepared_blocks WHERE scope_key=? ORDER BY bucket_id",
                (scope,)):
            if number != len(blobs) or number >= len(originals) or origin != originals[number]:
                return None
            blobs.append(blob)
        if len(blobs) == len(entries):
            return proof[0], originals, hashes, blobs
    except (ValueError, KeyError, TypeError, IndexError, OSError):
        pass
    return None


def read_ready_facts(conn, scope_key, load_head, decode, decode_prepared, head_digest, *, encode_proof=None, recover_original=None):
    """Pin the scope, verified order and encrypted pages of a single read transaction."""
    from .flow_row_store import FlowFactPages

    record = conn.execute("SELECT payload FROM verified_flow_order WHERE scope_key=?", (scope_key,)).fetchone()
    if record is None:
        return None
    order_blob = record[0]
    domain = flow_prepared_block.SCHEMA.encode("ascii")

    def checked_blocks(records, first=0):
        blobs, hashes, originals = [], [], []
        for number, original, blob in records:
            if number != first + len(blobs):
                break
            try:
                origin = bytes.fromhex(original)
            except (TypeError, ValueError):
                break
            if len(origin) != 32:
                break
            hashes.append(hashlib.sha256(domain + origin + hashlib.sha256(blob).digest()).hexdigest())
            originals.append(original)
            blobs.append(blob)
        return blobs, hashes, originals

    # SQLite reads remain on the transaction owner. Decrypting the independent
    # order and hashing the pinned block bytes can overlap decoding the head.
    directory = (_pinned_page_directory(conn, scope_key, head_digest, order_blob, decode)
                 if recover_original is not None else None)
    if directory is not None:
        proof, originals, hashes, blobs = directory
        order = decode(order_blob)
        stub = load_head()
    else:
        records = conn.execute("SELECT bucket_id,original_hash,payload FROM flow_prepared_blocks "
                               "WHERE scope_key=? ORDER BY bucket_id", (scope_key,))
        if len(order_blob) >= 65536:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="flow-facts") as pool:
                ordered = pool.submit(decode, order_blob)
                pending = []
                first = 0
                while batch := records.fetchmany(64):
                    pending.append(pool.submit(checked_blocks, batch, first))
                    first += len(batch)
                stub = load_head()
                order = ordered.result()
                blobs, hashes, originals = [], [], []
                for future in pending:
                    part, digests, sources = future.result()
                    blobs.extend(part)
                    hashes.extend(digests)
                    originals.extend(sources)
        else:
            stub = load_head()
            order = decode(order_blob)
            blobs, hashes, originals = checked_blocks(records)
    reference = stub.get(REFERENCE)
    if not isinstance(reference, dict) or reference.get("scope_key") != scope_key or order["scope_key"] != scope_key:
        return None
    identities = order["identities"]
    payload = {k: freeze_flow_value(v) for k, v in stub["metadata"].items()}
    context = bundle_root_context(reference["context"], payload)
    raw_pages = set()
    checked = directory is not None
    if not checked and len(blobs) == 256:
        _binding, proof, checked = _page_head(conn, scope_key, head_digest, order_blob, hashes, decode)
    if not checked:
        # The authenticated page head already checks the actual order ciphertext
        # against the previously verified canonical order. Recompute its JSON
        # hash on every new, missing or mismatching generation.
        if identity_order_hash(identities) != reference["order_hash"]:
            return None
        blobs.clear()
        hashes.clear()
        originals.clear()
        cursor = conn.execute(
            "SELECT b.bucket_id,b.payload,p.original_hash,p.payload AS prepared FROM verified_flow_blocks b "
            "LEFT JOIN flow_prepared_blocks p ON b.scope_key=p.scope_key AND b.bucket_id=p.bucket_id "
            "WHERE b.scope_key=? ORDER BY b.bucket_id", (scope_key,))

        def verify(record):
            original = hashlib.sha256(record["payload"]).digest()
            original_hex = original.hex()
            prepared = record["prepared"]
            if prepared is None or original_hex != record["original_hash"]:
                return record["bucket_id"], original_hex, original_hex, True, record["payload"]
            pair = hashlib.sha256(domain + original + hashlib.sha256(prepared).digest()).hexdigest()
            return record["bucket_id"], original_hex, pair, False, prepared

        for number, original, digest, raw, blob in _map_cache_records(
                cursor, verify, workers=2 if len(identities) > 1000 else 0):
            if number != len(blobs):
                return None
            originals.append(original)
            hashes.append(digest)
            blobs.append(blob)
            if raw:
                raw_pages.add(number)
        if len(blobs) != 256:
            return None
        _binding, proof, checked = _page_head(conn, scope_key, head_digest, order_blob, hashes, decode)
    if checked:
        from types import MappingProxyType

        def load_hashes():
            data = decode(proof)
            return tuple(MappingProxyType(items) for items in data["row_hashes"])

        index = FlowBucketIndex.from_checked_page_manifest(reference["manifest"], load_hashes)
        # The protected head above matches the previously verified order, original
        # blocks and prepared blocks byte for byte. Resolve a row's bucket only
        # when a caller actually needs its business facts.
        by_identity = None
    else:
        if proof is None:
            return None
        previous = decode(proof)
        index = _restore_bucket_index(conn, scope_key, reference, context, hashes, decode, proof=previous)
        refreshed = None
        if index is None:
            refreshed = _verified_delta_pages(conn, scope_key, previous, reference, context,
                                              hashes, raw_pages, decode_prepared)
            if refreshed is None:
                return None
            index, buckets = refreshed
        by_identity = {k: number for number in range(256) for k in index.row_hashes(number)}
    if index.row_count != len(identities) or (not checked and set(identities) != by_identity.keys()):
        return None

    if not checked and encode_proof is not None:
        try:
            if refreshed is not None:
                updated = dict(previous, reference=reference, blocks=hashes, row_hashes=buckets)
                conn.execute("INSERT OR REPLACE INTO verified_flow_block_checks VALUES (?,?)",
                             (scope_key, encode_proof(updated)))
            binding, _, matches = _page_head(conn, scope_key, head_digest, order_blob, hashes, decode)
            if binding is not None and not matches:
                conn.execute("INSERT OR REPLACE INTO verified_flow_page_heads VALUES (?,?)",
                             (scope_key, encode_proof(binding)))
        except Exception:
            pass  # A read-only cache still serves the verified transaction.

    if directory is None and checked and encode_proof is not None and not raw_pages and recover_original is not None:
        # Write only after all real page bytes, the original order and the
        # canonical proof have matched in this transaction.
        binding = ["flow.fact-pages.v1", scope_key, head_digest, hashlib.sha256(order_blob).hexdigest(),
                   hashlib.sha256(proof).hexdigest()]
        import sqlite3

        try:
            conn.execute("INSERT OR REPLACE INTO flow_checked_page_directory VALUES (?,?)",
                         (scope_key, encode_proof([binding, list(zip(originals, hashes, strict=True))])))
        except (sqlite3.Error, OSError):
            pass

    def open_bucket(number, layouts):
        data = blobs[number]
        raw = number in raw_pages
        if directory is not None:
            origin = bytes.fromhex(originals[number])
            pair = hashlib.sha256(domain + origin + hashlib.sha256(data).digest()).hexdigest()
            if pair != hashes[number]:
                data = recover_original(number)
                if data is None or hashlib.sha256(data).hexdigest() != originals[number]:
                    raise ValueError("FLOW fact page and its recovery source failed verification")
                raw = True
        if raw:
            block = decode_prepared(data)
            if block.get("scope_key") != scope_key or block.get("bucket_id") != number:
                raise ValueError("FLOW original bucket belongs to a different authority")
            rows = _freeze_block_rows(block, layouts, {})
            return {row["row_key"]: row for row in rows}
        header, packed = decode_prepared(data)
        if header != [flow_prepared_block.SCHEMA, scope_key, number, originals[number]]:
            raise ValueError("FLOW prepared bucket belongs to a different authority")
        values = {row["row_key"]: row for row in flow_prepared_block.unpack(packed, layouts)}
        if not checked and values.keys() != index.row_hashes(number).keys():
            raise ValueError("FLOW prepared identities changed")
        return values

    pages = FlowFactPages(open_bucket)
    payload["rows"] = FlowRowStore.from_verified_pages(context, index, identities, reference["order_hash"],
                                                        by_identity, pages)
    return payload


def _prepared_records(cursor, scope_key, decode, parallel_decode):
    """Overlap DPAPI reads for a bounded window of independent immutable buckets."""
    def decode_bound(record):
        original_hash = hashlib.sha256(record["payload"]).hexdigest()
        prepared = record["prepared"]
        binding = [flow_prepared_block.SCHEMA, scope_key, record["bucket_id"], original_hash]
        if prepared is not None and original_hash == record["original_hash"]:
            try:
                header, packed = decode(prepared)
                if header == binding:
                    return record, original_hash, packed
            except Exception:
                pass  # Use the authoritative block on the owning SQLite thread.
        return record, original_hash, None

    yield from _map_cache_records(cursor, decode_bound, workers=4 if parallel_decode else 0)


def _map_cache_records(cursor, transform, *, workers):
    """Keep SQLite on its owning thread and pin at most four independent blocks in flight."""
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor

    if not workers:
        yield from map(transform, cursor)
        return
    pending = deque()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="flow-cache") as pool:
        for record in cursor:
            pending.append(pool.submit(transform, record))
            if len(pending) == 4:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()


def _read(conn, scope_key, stub, decode, parsed_floats, encode_proof, encode_prepared, parallel_decode, head_digest=None):
    reference = stub[REFERENCE]
    if reference.get("scope_key") != scope_key:
        raise ValueError("FLOW cache scope mismatch")
    order_record = conn.execute("SELECT payload FROM verified_flow_order WHERE scope_key=?", (scope_key,)).fetchone()
    if order_record is None:
        raise ValueError("FLOW cache order is missing")
    order = decode(bytes(order_record["payload"]))
    identities = order["identities"]
    if order.get("scope_key") != scope_key or identity_order_hash(identities) != reference["order_hash"]:
        raise ValueError("FLOW cache order binding mismatch")
    # Keep ciphertext residency bounded while the verified rows accumulate in
    # the caller's existing SQLite read transaction.
    rows = {}
    value_layouts, edit_templates = {}, {}
    seen_buckets = set()
    prepared_numbers = set()
    block_hashes = [""] * 256 if encode_proof is not None else None
    query = ("SELECT b.bucket_id,b.payload,p.original_hash,p.payload AS prepared FROM verified_flow_blocks b "
             "LEFT JOIN flow_prepared_blocks p ON p.scope_key=b.scope_key AND p.bucket_id=b.bucket_id "
             "WHERE b.scope_key=?" if encode_prepared else
             "SELECT bucket_id,payload FROM verified_flow_blocks WHERE scope_key=?")
    cursor = conn.execute(query, (scope_key,))
    records = (_prepared_records(cursor, scope_key, decode, parallel_decode) if encode_prepared else
               ((record, None, None) for record in cursor))
    for record, prepared_hash, packed_record in records:
        number = record["bucket_id"]
        if type(number) is not int or not 0 <= number < 256 or number in seen_buckets:
            raise ValueError("FLOW cache bucket coverage is incomplete")
        seen_buckets.add(number)
        protected = bytes(record["payload"])
        original_hash = prepared_hash or (hashlib.sha256(protected).hexdigest() if block_hashes is not None else None)
        binding = [flow_prepared_block.SCHEMA, scope_key, number, original_hash]
        block_rows = None
        prepared = record["prepared"] if encode_prepared else None
        block_commitment = original_hash
        if packed_record is not None:
            try:
                block_rows = list(flow_prepared_block.unpack(packed_record, value_layouts))
                prepared_numbers.add(number)
                block_commitment = hashlib.sha256(flow_prepared_block.SCHEMA.encode("ascii") + bytes.fromhex(original_hash)
                                                   + hashlib.sha256(prepared).digest()).hexdigest()
            except Exception:
                block_rows = None
        if block_rows is None:
            block = decode(protected)
            if block.get("scope_key") != scope_key or block.get("bucket_id") != number:
                raise ValueError("FLOW cache bucket binding mismatch")
            block_rows = _freeze_block_rows(block, value_layouts, edit_templates)
            del block
            if encode_prepared is not None:
                packed = flow_prepared_block.pack(block_rows)
                if packed is not None:
                    try:
                        conn.execute("INSERT OR REPLACE INTO flow_prepared_blocks VALUES (?,?,?,?)",
                                     (scope_key, number, original_hash, encode_prepared((binding, packed))))
                    except Exception:
                        pass  # The independently verified original remains usable.
        if block_hashes is not None:
            block_hashes[number] = block_commitment
        for row in block_rows:
            identity = row["row_key"]
            if identity in rows or bucket_id(identity) != number:
                error = _PreparedBlockMismatch if prepared_numbers else ValueError
                raise error("FLOW cache row identity mismatch")
            rows[identity] = row
    if len(seen_buckets) != 256:
        raise ValueError("FLOW cache bucket coverage is incomplete")
    if len(identities) != len(rows) or len(set(identities)) != len(identities) or set(identities) != rows.keys():
        error = _PreparedBlockMismatch if prepared_numbers else ValueError
        raise error("FLOW cache row order coverage mismatch")
    payload = {key: freeze_flow_value(value) for key, value in stub["metadata"].items()}
    context = bundle_root_context(reference["context"], payload)
    index = (_restore_bucket_index(conn, scope_key, reference, context, block_hashes, decode)
             if block_hashes is not None else None)
    checked_index = index
    if checked_index is None:
        checked_index = FlowBucketIndex(context, rows.values(), parsed_floats=parsed_floats)
        actual = checked_index.manifest()
        expected = reference["manifest"]
        if actual != expected:
            differences = {i for i, digest in enumerate(actual["bucket_hashes"])
                           if digest != expected["bucket_hashes"][i]}
            if differences and differences <= prepared_numbers:
                raise _PreparedBlockMismatch("prepared FLOW rows failed content verification")
            raise ValueError("FLOW row store bucket manifest mismatch")
    payload["rows"] = FlowRowStore(context, (rows[identity] for identity in identities),
                                   expected_manifest=reference["manifest"], parsed_floats=parsed_floats,
                                   _cache_value_layouts=value_layouts, _cache_bucket_index=checked_index)
    if (index is not None and head_digest is not None and encode_proof is not None
            and all(n in prepared_numbers or not checked_index.row_hashes(n) for n in range(256))):
        # Only a fully checked canonical index can authorize this shorter future
        # read. Every lookup compares the actual head, order, proof and 256 pairs
        # of original/prepared ciphertexts from the same SQLite transaction.
        try:
            binding, _, matches = _page_head(conn, scope_key, head_digest, order_record["payload"], block_hashes, decode)
            if binding is not None and not matches:
                conn.execute("INSERT OR REPLACE INTO verified_flow_page_heads VALUES (?,?)", (scope_key, encode_proof(binding)))
        except Exception:
            pass
    if index is None and encode_proof is not None:
        # The ordinary decoder has now recomputed every actual row hash and
        # matched the full manifest. Retain those hashes for delta operations.
        verified = payload["rows"].bucket_index
        proof = {"schema": _BLOCK_CHECK_SCHEMA, "scope_key": scope_key, "reference": reference,
                 "blocks": block_hashes, "row_hashes": [dict(verified.row_hashes(n)) for n in range(256)]}
        try:
            conn.execute("INSERT OR REPLACE INTO verified_flow_block_checks(scope_key,payload) VALUES (?,?)",
                         (scope_key, encode_proof(proof)))
        except Exception:
            pass  # The verified business result remains available on a read-only cache.
    return payload
