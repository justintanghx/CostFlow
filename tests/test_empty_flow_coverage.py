"""Only an explicit deletion bound to this source can justify zero leaves."""

import json

from business_api.authority_jobs import _hash
from business_api.empty_flow_coverage import SOURCE_FINGERPRINT_FIELDS, _proofs
from business_api.source_identity import record_id_for_key


def test_foreign_tombstone_and_system_retirement_do_not_prove_user_deletion():
    source = {"source_key": "ramp", "record_key": "ramp:current", "revision": 2, "source_batch_id": "batch"}
    record_id = record_id_for_key(source["record_key"])
    candidate = {"source_row": source, "row_fingerprint": _hash({key: source.get(key) for key in SOURCE_FINGERPRINT_FIELDS})}
    current = {"row_id": f"{record_id}-L1", "record_id": record_id, "record_key": source["record_key"],
               "is_deleted": 1, "is_user_modified": 0, "raw_json": None}

    def prove(rows):
        return _proofs([candidate], [{"record_key": source["record_key"], "input_rows": rows}], "local")

    assert prove([current])
    assert not prove([{**current, "record_key": "ramp:foreign"}])
    assert not prove([{**current, "record_id": record_id + 1}])
    retired = {**current, "row_id": "123-L1", "raw_json": json.dumps({"superseded_by_projection": {
        "materialized_from": "flow_projection", "source_key": "ramp", "record_key": source["record_key"],
        "output_revision": 1, "row_id": current["row_id"]}})}
    assert not prove([retired, {**current, "record_key": "ramp:foreign"}])
