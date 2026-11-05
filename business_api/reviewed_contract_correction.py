"""Server-only correction of 65 specifically reviewed, self-created duplicates.

No route, web identity, grant, hard delete, or implicit retry is provided. The
operator must retain the common deployment/import lock and verify its exact
runtime and backup before calling this entry. A committed receipt can be read
again without advancing revisions or scheduling work again. Source tombstones
and the original import audit remain intact.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from decimal import Decimal, InvalidOperation

from .reviewed_contract_import import digest, load_ledger_snapshot, target_project_hash

SCHEMA = "costflow.reviewed_contract_correction.v1"
ORIGINAL_AUDIT_ID = "f13e7db035f44b7fae24277daada4a69"
ORIGINAL_OPERATION_ID = "sfh-contract-registration-d5b1b32591635b0f9a95bf38bf7fde64"
# Explicit business evidence, not a name/amount heuristic. Hampton is excluded.
CERTIFICATE_SHA256 = "d71f9e535e2fd580790ceda678bca74697c170e2b52c45927f3eabb11933cc3b"
REVIEWED_IDENTITIES = {
    'recuAOO2xRbIC8': ('117f539e-9314-50fd-9ba6-2f27f3eeeceb', 'eec256f2859aec3681cedf3831627458'),
    'recuDLhgd4OFBo': ('3165dbdd-2e10-5e44-9437-32e209076922', 'deeadd688aa1716c31e63d5362ca564e'),
    'recuDLpkWOpzLc': ('94ce6ac6-da70-57c0-b773-e73b3965e113', 'fd50de44dcc01b13332a2d496279b232'),
    'recuDuqR5kev4t': ('b022bf35-0ea3-5c39-8e64-10e646d471c1', '1ddaabfbcbed32952c15f119bc0fde95'),
    'recuE2MUDtB4Tg': ('90e75b65-aa84-5d11-8ccf-c1626d798f01', '2811413061cf4ba84a8fd3cbda5dd1ee'),
    'recuE2Q4LxyooB': ('24e77b34-ab6f-5470-9d71-3c70514879c3', '26b299b31112fb19b635c69537009c72'),
    'recuE2QRbW08Xh': ('b912de80-11e1-5164-ae75-6218fa945727', '5d7e0e1e2cc255e02e71c8acf030fbb3'),
    'recuE2RhMJzuzZ': ('bcc27d66-cfeb-552e-be05-5736650bd90b', 'f1c4790a8424acd3d09fb083245337ce'),
    'recuE341Eo3uow': ('18b9c002-7f06-5457-9205-651703415a0c', '8c6596f64843505c8b3370840f54b930'),
    'recuE35knVItNJ': ('587ea6eb-3d3f-5b32-86d6-945df2822fef', '71ab65c910fca73773758549d014a6ce'),
    'recuE3j3YHw8cK': ('92e6f7eb-4fb5-5ea2-a780-562e0e472c46', 'ff20bd8c20a18a83e7b53636d6faeff1'),
    'recuE3vybx8BrP': ('26637411-c856-57bf-9650-bcbdc273a63b', 'cbb2255f85f191120f2f6d16136d2169'),
    'recuFIJVphjNnP': ('c9b31f1c-3d03-564e-b1ac-0c24027c49d7', 'cfd5637044af7ec856fd61480bb50a1d'),
    'recuFa9JQWljvh': ('5e2471e6-6686-5d9c-b715-77da2adfadf9', 'e61142c990d210434bc444863d6a1995'),
    'recuFbSiMZWUpR': ('0e067af9-c067-5277-91e9-10f0260b8394', '0b50be61c9132254c81901cd89298867'),
    'recuFhlRDOoqha': ('590ccf77-e0aa-5f51-bd08-77e0be5b5f71', '13e885ce6b116cea30b6d4ddc025c736'),
    'recuHmdJ5erNnm': ('19061a2e-2228-588c-bd42-ec1471c09bd9', 'c0b51c1fc6447ed165037a9e77497880'),
    'recuHmgQVbqch0': ('9a266b26-1c9c-5da3-a839-2b51f7086c49', '82a359416c340d5af0207d92c3a2bfff'),
    'recuJMzew2oHWz': ('0cb7c974-e0d3-513c-975c-b4984e125e67', 'd7c652f739faab281aaf50e2115407d4'),
    'recuJeXic6WdJf': ('89bbd8ce-b6c8-5633-8604-7fa2bd1b1c13', 'c7e80593adfee08dda7adf488abd4eea'),
    'recuK4wGzkFaCE': ('baec63c3-121d-59de-a4e2-e12d272d78d4', '11328a55cdcea91e74e5349fde9348f0'),
    'recuKpW2aivG7d': ('df253d13-4234-5af5-afdb-6f313bc28b97', '1c971b8674a1fe9761ac66c34f7da071'),
    'recuLc28fDQgIa': ('b70f7f8b-7ab6-5f67-b1eb-f4bc46fc2577', '74619c5f2d8c4b64506b712a9a71dc9e'),
    'recuMqDcRSC5U7': ('701ded05-3c80-5a68-b72a-30f637c63860', '40510388b12ceba2941506915ab9adb6'),
    'recuN76pypLFyG': ('b2855a86-48ca-5ecb-8b2c-3bf8272d5994', '93e6c74bc41cccd04c1b188bbd986bc6'),
    'recuNFa6oGv8OQ': ('2e267ec4-914a-5b6c-81a3-fe5f1dde49d3', '6b682eaeab84f79d7cff047b35b5a726'),
    'recuO2vwvfDNZ4': ('0ac705ca-7097-5192-a423-d4c2d2510e11', '8080bbffed0cdb8f7743c86d1b44bb2a'),
    'recuOBaRU3eDKJ': ('39a5dc06-5e3b-58ac-a227-cadab7ddd395', '0c7e537926f9b6da216a30837d76a671'),
    'recuOqAgTnq5Aw': ('afd0fb0f-4cde-563a-957a-97abcb63e16f', '9e992d6d14e32f445d61d7a46e1ca4d0'),
    'recuOr1ED4qWiz': ('3ecd2789-2bcb-5c51-aff4-550f55067195', 'f8bf54e64acd342c6036b5f781baac7c'),
    'recuPJzMG0ic1q': ('cfe0b0d3-4697-5de8-8845-43f78cf09dcb', 'bd9330cc473cd32613a0c47e54e3def9'),
    'recuPOd1NLrCBk': ('fafd2be6-8dcf-5289-9bfa-14435141520e', '8b97f562ddc32d70e79b69fd3612543e'),
    'recuPfZoRaN6fy': ('bf4b890b-af4e-5f0a-b989-5e8aca12e705', 'feb32459fd99f8711d178c48d568b790'),
    'recuQGzjjLjH0S': ('61fb5735-02ad-5964-8080-a055e351656f', '1894444420e724a733a32ee17fa27e62'),
    'recuRYF0Bo5PEb': ('51aa119b-b6a2-5add-abf5-4a8e909ea6ed', 'bbcca4e87767fd5d2b23d36afccec91c'),
    'recuTNyOtjrAzO': ('86a9d1c7-a182-5670-9c35-946301206f49', '1c122c624899dcf39bafd1b86472eb5d'),
    'recuUDBts9Gvi4': ('1e648cc0-3f73-5c2e-8d97-97a59945176a', 'f76661855895059d306aae4064184b28'),
    'recuWfDhp46GrQ': ('abf1da76-7d05-54e3-9869-6f245cb0ba46', '8da0e6299e3dfcd5bf93f95491968f3e'),
    'recuyR3WltpiyX': ('50ce2856-05b3-55e2-9e11-2dc6da075e5d', 'ca162327f4ffeddf4ff92363e429bf56'),
    'recuyzX5yTW4It': ('0da1b1bc-0ea0-51e9-8d9c-d8a1a51fb23f', '5972e1302ffe8a711ebab51e94342097'),
    'recuzZJZiyO0QF': ('d3829b3a-33fa-500b-8212-9d2d247cf1c6', 'a42330fd10e81e13d0532bad50626064'),
    'recuzZPJ5ZnHKK': ('3a59a7ae-4c5e-5223-9839-366fd726e07e', '6a1f80eef64a688a12bcebfc9b7b062e'),
    'recuzZVKoaWKhS': ('6671a118-0797-57a8-ac00-6e68113452ca', '3c8326a5a7b2f6975201ab66331a936e'),
    'recuzqmMKwiLhg': ('f65d8c56-679c-5657-bc83-b07796be6580', 'd9c3ddb20f0123d7dfe616c37868cb30'),
    'recuzxctkdOLqZ': ('f55a6758-7243-52dd-8c71-b6e3e213e008', '4e8d403985e3fe8aa6c43168313040d9'),
    'recv50ocLHDFd3': ('7eea63c0-6795-5723-994b-c8e526b4620f', 'e72437271670da1e401e8805f21bcbac'),
    'recv5AqNozcJiL': ('e7e1362e-a497-5788-b1b2-97c8c435a23f', 'e7433467e274a475476df4b819ef47b1'),
    'recv5Ay6qiC7lg': ('fc62142a-07be-5826-8e93-b81a0cf41abe', '7b460e4b76a69c328396c5db1d98486c'),
    'recv5Ay79ddrha': ('b12c1d04-a954-50f1-b77f-5f5767d8ca11', '3f8feae1b7ea817b7c3056e1a7bb1bbc'),
    'recv8oYWFMPYpr': ('a398e4e4-c8ae-5d86-b3ff-4a71d33ce468', '03bec6beedd73f0c0d8018d1f2d0ccc3'),
    'recvaj91f21LyO': ('afa72484-213a-5e14-9133-42354ead4208', '8e1f97028440c8fca9f39fabd62cfbd8'),
    'recvat2aSWBwYJ': ('bcd2ee5e-c95f-55dd-be76-8a1cebaf1e0c', '77062d335bca06c544def45229562e09'),
    'recvbak4jCz2dI': ('b37a6d91-bc89-5267-a32d-0bad5b8d49aa', '43084735f9df6c3c9b94fd14253f389c'),
    'recvdLxUgEGt5l': ('639cc436-3436-5c40-948e-47b8d733d628', 'be2b6e46da99eecda9351aa76b49a95d'),
    'recve3fcgBA4Ua': ('32e05942-ed73-5c98-a4b9-04cb5eb46bfe', 'f6767df11baac2c6a8c0a52d98127acb'),
    'recve4nMzaRWq0': ('8fdb681d-2b56-5b0c-b1e0-a71a3b0cf8db', 'c930942fa062a998a61c3af38cb3caf8'),
    'recvelEKtbXSFo': ('66b4b6d8-5ce6-5565-ac0c-9ddda164b46c', '6a0c9c8e344f42bb1e87557fc86141e5'),
    'recvfndvKmuokC': ('91687dff-5532-55dd-a368-481d112b1554', 'f36eba6afc12b0a51337a33dc994bd75'),
    'recvg28UbKxC0q': ('b99ac6de-b96f-5a95-b50e-35f4ea9cabc4', '97546e692c6c18cf8188bcccc9dbd20b'),
    'recvg9D9anhVqV': ('84f6a838-d1fb-5668-b33d-fe71320712a1', '7cb770ae4cacab3fdc0e64c03924a380'),
    'recvg9E9A1J5cZ': ('a87f7d21-2e68-522f-9b52-ea49d03d6d16', '3b2eb44499ea8788183bc8bf51aad55c'),
    'recvhKr6M6HU9a': ('dda1ffd2-0180-5174-97a4-16c5704195b8', '1834a1b049e5c57ddbfc74eb50f16bcc'),
    'recvi16DDnJjDV': ('747e06dc-3d2b-5f17-b22b-abc46860f2e3', '9900310cfa96a279762b44df0840bd60'),
    'recvi1RmMKiOWc': ('483d799f-4e7b-5f2a-b827-98519d4eb03f', 'e472b03f3499f0988409b1b74477f9ce'),
    'recviN5XTgnOqX': ('ad3bceef-ff01-548b-a698-e8b59d9b9733', '21fec7ce3328b851b3e5f58911684a94'),
}
_COMMAND_KEYS = {"schema", "original_audit_id", "original_operation_id", "expected_ledger_hash",
                 "evidence_sha256", "items"}
_ITEM_KEYS = {"source_record_id", "contract_id", "retained_contract_id", "head_sha256",
              "line_sha256", "retained_snapshot_sha256"}
_TOMBSTONE_FIELDS = {"is_deleted", "deleted_at", "updated_at", "revision"}
_JOBS = {"recalculate_contract_rollups", "recalculate_project_rollups"}


class CorrectionError(ValueError):
    """Only a fixed diagnostic code is exposed; source/audit data stays local."""


def _require(condition, code):
    if not condition:
        raise CorrectionError("reviewed_contract_correction_" + code)


def _object(value):
    value = json.loads(value) if isinstance(value, str) else value
    _require(isinstance(value, dict), "object_required")
    return value


def _is_hash(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _same_amount(left, right):
    if left is None or right is None:
        return left is right
    if isinstance(left, bool) or isinstance(right, bool):
        return False
    try:
        first, second = Decimal(str(left)), Decimal(str(right))
        return first.is_finite() and second.is_finite() and first == second
    except InvalidOperation:
        return False


def validate_correction_command(command):
    """Freeze only an explicitly reviewed subset of the 65 named identities."""
    _require(isinstance(command, dict) and set(command) == _COMMAND_KEYS, "command_shape")
    _require(command["schema"] == SCHEMA and command["original_audit_id"] == ORIGINAL_AUDIT_ID
             and command["original_operation_id"] == ORIGINAL_OPERATION_ID, "original_identity")
    _require(_is_hash(command["expected_ledger_hash"]) and command["evidence_sha256"] == CERTIFICATE_SHA256, "evidence_hash")
    items = command["items"]
    _require(isinstance(items, list) and 0 < len(items) <= len(REVIEWED_IDENTITIES), "item_count")
    sources, lines = set(), set()
    for item in items:
        _require(isinstance(item, dict) and set(item) == _ITEM_KEYS, "item_shape")
        source = item["source_record_id"]
        _require(isinstance(source, str) and source in REVIEWED_IDENTITIES, "unreviewed_source")
        _require((item["contract_id"], item["retained_contract_id"]) == REVIEWED_IDENTITIES[source],
                 "unreviewed_contract_identity")
        _require(source not in sources, "duplicate_source")
        sources.add(source)
        _require(_is_hash(item["head_sha256"]) and _is_hash(item["retained_snapshot_sha256"]), "row_hash")
        line_hashes = item["line_sha256"]
        _require(isinstance(line_hashes, dict) and len(line_hashes) <= 1, "line_shape")
        for identity, value in line_hashes.items():
            _require(isinstance(identity, str) and re.fullmatch(r"[a-f0-9-]{36}", identity)
                     and _is_hash(value) and identity not in lines, "line_identity")
            lines.add(identity)
    result = copy.deepcopy(command)
    result["items"].sort(key=lambda item: item["source_record_id"])
    return result


def correction_identity(command):
    command_hash = digest(validate_correction_command(command))
    return {"command_sha256": command_hash,
            "operation_id": "sfh-contract-correction-" + command_hash[:32],
            "idempotency_key": "sfh-reviewed-contract-correction:" + command_hash,
            "entity_key": "contract_correction:" + command_hash}


def _contains_identity(value, identities):
    if isinstance(value, dict):
        return any(key in identities or _contains_identity(item, identities) for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_identity(item, identities) for item in value)
    if isinstance(value, str) and value.lstrip().startswith(("[", "{")):
        try:
            return _contains_identity(json.loads(value), identities)
        except json.JSONDecodeError:
            pass
    return isinstance(value, str) and value in identities


def validate_owned_snapshot(command, rows, audit, snapshot):
    """Check current full rows against the original receipt and fresh proof.

    The audit and raw records are inspected only inside the server transaction;
    none is returned to the caller. A fresh hash alone is not ownership proof.
    """
    command = validate_correction_command(command)
    _require(target_project_hash(snapshot) == command["expected_ledger_hash"], "ledger_changed")
    _require(audit.get("audit_id") == ORIGINAL_AUDIT_ID
             and audit.get("operation_id") == ORIGINAL_OPERATION_ID
             and audit.get("operation") == "import" and audit.get("entity_type") == "contract_ledger"
             and audit.get("user_id") == "postgres-role:costflow_business", "original_audit_identity")
    result = _object(_object(audit["payload"]).get("reviewed_contract_result"))
    _require(result.get("audit_id") == ORIGINAL_AUDIT_ID and result.get("operation_id") == ORIGINAL_OPERATION_ID,
             "original_receipt_identity")
    mappings = result.get("created_source_contracts", [])
    row_map = {row["source_record"]["record_id"]: row for row in rows}
    _require(len(row_map) == len(rows), "original_source_duplicate")
    heads = {row["id"]: row for row in snapshot["heads"]}
    selected_ids = {item["contract_id"] for item in command["items"]}
    line_ids = {identity for item in command["items"] for identity in item["line_sha256"]}
    _require(selected_ids <= set(result.get("created_contract_ids", []))
             and line_ids <= set(result.get("created_line_ids", [])), "original_receipt_ownership")
    for item in command["items"]:
        source, identity = item["source_record_id"], item["contract_id"]
        row, head = row_map.get(source), heads.get(identity)
        _require(row is not None and head is not None and row["contract_id"] == identity, "source_head_missing")
        _require(head.get("org_id") == "local" and head.get("revision") == 1
                 and head.get("is_deleted") == 0 and head.get("deleted_at") is None, "head_edited_or_deleted")
        _require(digest(head) == item["head_sha256"], "head_changed")
        raw = _object(head["raw_json"])
        _require(raw.get("user_edited") is False and raw.get("source_identity") == row["source_identity"]
                 and raw.get("source_record") == row["source_record"]
                 and raw.get("source_record_sha256") == digest(row["source_record"]) == row["source_record_sha256"]
                 and raw.get("source_snapshot_sha256") == row["source_snapshot_sha256"] == result.get("source_snapshot_sha256")
                 and raw.get("source_provider_key") == row["provider_key"]
                 and raw.get("source_binding_mode") == "contract_raw_and_mutation_audit"
                 and not raw.get("source_identity_aliases") and not raw.get("source_alias_records"), "head_source_changed")
        _require(sum(mapping == {"source_record_id": source, "contract_id": identity,
                                  "provider_key": row["provider_key"],
                                  "source_record_sha256": row["source_record_sha256"]}
                     for mapping in mappings) == 1, "original_source_mapping")
        for head_key, row_key in (("contract_name", "contract_name"), ("vendor_id", "vendor_id"),
                                  ("vendor_name", "vendor_name"), ("project_id", "project_id")):
            _require(digest(head.get(head_key)) == digest(row.get(row_key)), "imported_value_changed")
        _require(_same_amount(head.get("contract_amount"), row.get("final_amount")), "imported_value_changed")
        owned_lines = [line for line in snapshot["lines"] if line["contract_id"] == identity]
        expected_lines = {row["line_id"]} if row["line_id"] else set()
        _require({line["id"] for line in owned_lines} == set(item["line_sha256"]) == expected_lines,
                 "unexpected_lines")
        for line in owned_lines:
            line_raw = _object(line["raw_json"])
            _require(line.get("org_id") == "local" and line.get("revision") == 1
                     and line.get("is_deleted") == 0 and line.get("deleted_at") is None
                     and line_raw == {"source_identity": row["source_identity"], "user_edited": False}
                     and line["scope_cost_code"] == row["cost_code"] and line["project_id"] == row["project_id"]
                     and _same_amount(line["split_amount"], row["final_amount"])
                     and digest(line) == item["line_sha256"][line["id"]], "line_edited_or_changed")
        retained = heads.get(item["retained_contract_id"])
        _require(retained is not None and retained.get("org_id") == "local" and retained.get("is_deleted") == 0,
                 "retained_head_missing")
        retained_lines = sorted((line for line in snapshot["lines"] if line["contract_id"] == retained["id"]),
                                key=lambda line: line["id"])
        _require(digest({"head": retained, "lines": retained_lines}) == item["retained_snapshot_sha256"],
                 "retained_contract_changed")
    for override in snapshot["overrides"]:
        parsed = {**override, "contract_ids_json": json.loads(override.get("contract_ids_json") or "[]"),
                  "raw_json": _object(override.get("raw_json") or {})}
        _require(not _contains_identity(parsed, selected_ids | line_ids), "manual_override_present")


def validate_correction_delta(before, after, head_ids, line_ids):
    """The finalizer permits only exact soft tombstones; all other bytes survive."""
    _require(set(before) == set(after) == {"heads", "lines", "overrides"}, "delta_shape")
    normalized = copy.deepcopy(after)
    for table, selected in (("heads", set(head_ids)), ("lines", set(line_ids))):
        old = {row["id"]: row for row in before[table]}
        new = {row["id"]: row for row in normalized[table]}
        _require(len(old) == len(before[table]) and len(new) == len(after[table])
                 and set(old) == set(new) and selected <= set(old), "delta_identity_changed")
        for identity in selected:
            left, right = old[identity], new[identity]
            _require(left.get("revision") == 1 and left.get("is_deleted") == 0
                     and right.get("revision") == 2 and right.get("is_deleted") == 1
                     and right.get("deleted_at") is not None and right.get("updated_at") is not None,
                     "delta_not_exact_tombstone")
            _require(set(left) == set(right), "delta_columns_changed")
            for field in _TOMBSTONE_FIELDS:
                right[field] = left[field]
    _require(target_project_hash(before) == target_project_hash(normalized), "unrelated_ledger_changed")


async def _correction_receipt(cur, repository, identity, principal):
    audit = await repository._mutation_by_idempotency_key(cur, identity["idempotency_key"])
    if audit is None:
        return None
    payload = _object(audit["payload"])
    _require(audit["operation"] == "delete" and audit["entity_type"] == "contract_ledger"
             and audit["entity_key"] == identity["entity_key"] and audit["user_id"] == principal.user_id
             and audit["operation_id"] == identity["operation_id"]
             and payload.get("correction_schema") == SCHEMA
             and payload.get("command_sha256") == identity["command_sha256"], "receipt_conflict")
    result = _object(payload.get("reviewed_contract_correction_result"))
    _require(result.get("audit_id") == audit["audit_id"] and result.get("operation_id") == identity["operation_id"]
             and result.get("command_sha256") == identity["command_sha256"] and result.get("business_committed") is True,
             "receipt_incomplete")
    return result


async def _check_additional_authority(cur):
    # Authenticate checks the retained import privilege/RLS set. Corrections
    # additionally need existing line UPDATE and manual-cell SELECT privileges.
    await cur.execute("""select has_table_privilege(current_user,'cloud_contract_ledger','UPDATE') as head_update,
        has_table_privilege(current_user,'cloud_contract_ledger_lines','UPDATE') as line_update,
        has_table_privilege(current_user,'cloud_custom_cell_values','SELECT') as custom_select""")
    rights = dict(await cur.fetchone() or {})
    _require(set(rights) == {"head_update", "line_update", "custom_select"}
             and all(value is True for value in rights.values()), "existing_privilege_required")


async def _check_no_manual_or_foreign_changes(cur, ids):
    await cur.execute("select count(*) as n from cloud_custom_cell_values where org_id='local' and row_key=any(%s::text[])",
                      (ids,))
    _require((await cur.fetchone())["n"] == 0, "custom_cell_present")
    # Scan each audit once on the server, not 92 repeated SQL JSON
    # serializations per audit. Keep older timestamps too: now() can reflect a
    # transaction started before import but acquiring the writer gate later.
    await cur.execute("""select entity_id,payload,authoritative_result from business_mutations
        where audit_id<>%s order by created_at,audit_id""", (ORIGINAL_AUDIT_ID,))
    selected = set(ids)
    while audits := await cur.fetchmany(128):
        for audit in audits:
            # Include nested serialized JSON and undo/history payloads. Do not
            # export raw audits, persist this scan, or match names/amounts.
            _require(not _contains_identity(dict(audit), selected), "foreign_mutation_present")
    keys = ["contract_ledger:" + identity for identity in ids]
    keys += ["contract_ledger_line:" + identity for identity in ids]
    await cur.execute("select entity_key,revision from business_revisions where entity_key=any(%s::text[]) for update", (keys,))
    _require(all(row["revision"] == 1 for row in await cur.fetchall()), "business_revision_changed")


async def correct_reviewed_contracts_via_existing_app_state(app, *, command, original_rows, recover_only=False):
    """Atomically retract only unedited own heads and persist a replayable receipt.

    The host's exact-runtime/common-lock/backup guards remain mandatory. This
    function performs no source download, publication execution, or retry. Its
    return contains aggregate counts and job/event identities, never raw sources.
    """
    from psycopg.types.json import Jsonb

    from .contract_edit_history import lock_contract_parents, publish_cascade_line_revisions
    from .dependency_scopes import lock_global_scope, lock_source_import_inputs
    from .file_imports import _queue_jobs
    from .models import MutationDryRunRequest
    from .postgres_repository import _append_change_event, _authoritative_content_hash
    from .server_database_principal import (
        authenticate_server_database_principal,
        verify_server_database_principal,
    )

    command = validate_correction_command(command)
    identity = correction_identity(command)
    repository = app.state.repository
    impact = app.state.impact_graph.resolve("delete", "contract_ledger")
    _require(impact.operation == "delete" and impact.entity_type == "contract_ledger"
             and len(impact.compute_jobs) == 2 and set(impact.compute_jobs) == _JOBS, "impact_rule_changed")
    head_ids = sorted(item["contract_id"] for item in command["items"])
    line_ids = sorted(line for item in command["items"] for line in item["line_sha256"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            principal = await authenticate_server_database_principal(cur, original_rows)
            await _check_additional_authority(cur)
            await repository._lock_mutation_idempotency_key(cur, identity["idempotency_key"])
            # Receipt precedes target/source checks and any dependency write.
            recovered = await _correction_receipt(cur, repository, identity, principal)
            if recovered is not None:
                return recovered
            _require(not recover_only, "receipt_not_found_no_retry")
            await lock_source_import_inputs(cur, org_id=principal.org_id)
            # Keep the existing dependency-before-contract lock ordering. Any
            # subsequent failed guard rolls this revision advance back too.
            await lock_global_scope(cur, org_id=principal.org_id)
            bodies = [MutationDryRunRequest(operation="delete", entity_type="contract_ledger", entity_id=key,
                                           base_revision=1, client_mutation_id=identity["idempotency_key"])
                      for key in head_ids]
            await lock_contract_parents(cur, bodies, principal)
            await cur.execute("select id from cloud_contract_ledger_lines where org_id='local' and contract_id=any(%s::text[]) order by id for update",
                              (head_ids,))
            await cur.fetchall()
            before = await load_ledger_snapshot(cur, org_id=principal.org_id)
            await cur.execute("select * from business_mutations where audit_id=%s", (ORIGINAL_AUDIT_ID,))
            original_audit = dict(await cur.fetchone() or {})
            validate_owned_snapshot(command, original_rows, original_audit, before)
            await _check_no_manual_or_foreign_changes(cur, head_ids + line_ids)
            await verify_server_database_principal(cur, principal, original_rows)
            changed = {}
            for table, entity_type, ids in (("cloud_contract_ledger", "contract_ledger", head_ids),
                                             ("cloud_contract_ledger_lines", "contract_ledger_line", line_ids)):
                # Identifiers are constants above, values always parameters.
                await cur.execute(f"update {table} set is_deleted=1,deleted_at=now(),updated_at=now(),revision=revision+1 "
                                  "where org_id='local' and id=any(%s::text[]) and revision=1 and is_deleted=0 and deleted_at is null "
                                  "returning id,revision,project_id,is_deleted", (ids,))
                changed[entity_type] = [dict(row) for row in await cur.fetchall()]
                _require({row["id"] for row in changed[entity_type]} == set(ids)
                         and all(row["revision"] == 2 for row in changed[entity_type]), "update_count_changed")
                await publish_cascade_line_revisions(cur, changed[entity_type], entity_type=entity_type)
            after = await load_ledger_snapshot(cur, org_id=principal.org_id)
            validate_correction_delta(before, after, head_ids, line_ids)
            audit_id, diagnostics_id = uuid.uuid4().hex, uuid.uuid4().hex
            payload = {"correction_schema": SCHEMA, "command_sha256": identity["command_sha256"],
                       "command": command, "database_authority": principal.audit_identity,
                       "original_audit_id": ORIGINAL_AUDIT_ID, "original_operation_id": ORIGINAL_OPERATION_ID}
            await cur.execute("""insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,
                client_mutation_id,actor_session_id,idempotency_key,operation,entity_type,entity_id,
                base_revision,revision,guard_revisions,payload,impact)
                values(%s,%s,%s,%s,%s,%s,%s,%s,'delete','contract_ledger',%s,0,1,%s,%s,%s)""",
                              (audit_id, identity["operation_id"], diagnostics_id, principal.user_id,
                               identity["entity_key"], identity["idempotency_key"], principal.actor_session_id,
                               identity["idempotency_key"], identity["entity_key"], Jsonb({}), Jsonb(payload), Jsonb(impact.model_dump())))
            await cur.execute("insert into business_revisions(entity_key,revision) values(%s,1)", (identity["entity_key"],))
            sequences = []
            for entity_type, records in changed.items():
                for record in sorted(records, key=lambda row: row["id"]):
                    await cur.execute("select revision from business_revisions where entity_key=%s",
                                      (entity_type + ":" + record["id"],))
                    revision = (await cur.fetchone())["revision"]
                    _require(revision == 2, "published_revision_changed")
                    body = MutationDryRunRequest(operation="delete", entity_type=entity_type, entity_id=record["id"],
                                                 base_revision=1, client_mutation_id=identity["idempotency_key"],
                                                 payload={"project_id": record["project_id"]})
                    sequences.append(await _append_change_event(
                        cur, body=body, user=principal, audit_id=audit_id, operation_id=identity["operation_id"],
                        diagnostics_id=diagnostics_id, revision=revision, authoritative=record,
                        content_hash=_authoritative_content_hash(record)))
            # Unassigned source contracts can affect recognized project rollups.
            # Existing empty-project scope means global; do not invent a UID.
            jobs = await _queue_jobs(cur, impact, audit_id=audit_id, operation_id=identity["operation_id"],
                                     diagnostics_id=diagnostics_id, source_detail=SCHEMA,
                                     rows_imported=0, rows_skipped=0, project_ids=[])
            result = {"ok": True, "business_committed": True, "audit_id": audit_id,
                      "operation_id": identity["operation_id"], "diagnostics_id": diagnostics_id,
                      "command_sha256": identity["command_sha256"], "rows_imported": 0,
                      "heads_soft_deleted": len(head_ids), "lines_soft_deleted": len(line_ids),
                      "retained_contracts_unchanged": True, "other_ledger_rows_unchanged": True,
                      "before_ledger_hash": target_project_hash(before), "after_ledger_hash": target_project_hash(after),
                      "queued_jobs": [job.model_dump() for job in jobs], "change_event_sequences": sequences,
                      "publication_status": "pending"}
            await cur.execute("update business_mutations set payload=payload || %s where audit_id=%s",
                              (Jsonb({"reviewed_contract_correction_result": result}), audit_id))
            validate_correction_delta(before, await load_ledger_snapshot(cur, org_id=principal.org_id), head_ids, line_ids)
            _require(await _correction_receipt(cur, repository, identity, principal) == result, "receipt_not_persisted")
    return result
