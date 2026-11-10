"""Hash original input locally; receipt polls never carry editable values."""
import hashlib
import json


def compact_receipt_query(request):
    # These defaults mirror the versioned server MutationDryRunRequest wire
    # contract. Do not mutate/rebase the durable original while normalizing it.
    commands = []
    for original in request["commands"]:
        command = {"entity_id": None, "base_revision": 0, "expected_revision": None,
                   "revision_scope": "row", "field_key": None, "guard_revisions": {},
                   "payload": {}, "idempotency_key": "", **original}
        command.pop("actor_session_id", None)
        if command["expected_revision"] is not None:
            command["expected_revision"] = int(command["expected_revision"])
        commands.append(command)
    value = commands if request["kind"] == "mutation_batch" else {
        key: commands[0][key] for key in ("operation", "entity_type", "entity_id", "payload",
            "idempotency_key", "client_mutation_id", "expected_revision", "revision_scope", "field_key")}
    if request["kind"] == "mutation_single":
        value["field_key"] = value["field_key"] or value["payload"].get("field_key") or ""
        value["expected_revision"] = (value["expected_revision"] if value["expected_revision"] is not None
                                      else commands[0]["base_revision"])
    digest = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return {"kind": request["kind"], "idempotency_key": request["idempotency_key"], "request_hash": digest,
            "commands": [{key: command[key] for key in ("idempotency_key", "client_mutation_id")}
                         for command in commands]}
