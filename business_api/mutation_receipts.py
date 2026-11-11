"""Read committed identities without replay, publication, or business writes."""
from .mutation_batches import batch_request_hash
from .repository import MutationRejected, _assert_idempotent_replay_matches


async def read_mutation_receipt(repository, request, *, user):
    unknown = {"state": "unknown", "idempotency_key": request.idempotency_key, "confirmations": []}
    async with repository._pool.connection() as connection:
        async with connection.cursor() as cur:
            await cur.execute("set transaction isolation level repeatable read read only")
            if request.kind == "mutation_batch":
                await cur.execute("select request_hash,result from business_mutation_batches "
                                  "where org_id=%s and user_id=%s and idempotency_key=%s",
                                  (user.org_id, user.user_id, request.idempotency_key))
                row = await cur.fetchone()
                if row is None:
                    return unknown
                if row["request_hash"] != batch_request_hash(request):
                    raise MutationRejected(409, "idempotency_payload_mismatch", "receipt must identify the original request")
                results = (row["result"] or {}).get("mutations", [])
                if len(results) != len(request.commands):
                    raise MutationRejected(503, "mutation_receipt_incomplete", "the original atomic receipt is unavailable")
                revisions = [item.get("revision") for item in results]
            else:
                command = request.commands[0]
                row = await repository._mutation_by_idempotency_key(cur, request.idempotency_key)
                if row is None:
                    # Absence is not a rejection: an original request could
                    # still be awaiting its transaction. Never clear/replay it.
                    return unknown
                _assert_idempotent_replay_matches(row, command, user=user)
                expected = command.expected_revision if command.expected_revision is not None else command.base_revision
                stored_expected = row.get("expected_revision")
                if stored_expected is None:
                    stored_expected = row.get("base_revision")
                if (str(row.get("client_mutation_id") or "") != command.client_mutation_id
                        or str(row.get("field_key") or "") != str(command.field_key or command.payload.get("field_key") or "")
                        or str(row.get("revision_scope") or "row") != command.revision_scope
                        or str(stored_expected) != str(expected)):
                    raise MutationRejected(409, "idempotency_payload_mismatch", "receipt must identify the original edit")
                revisions = [row["revision"]]
    if any(value is None or int(value) < 1 for value in revisions):
        raise MutationRejected(503, "mutation_receipt_incomplete", "the committed revision is unavailable")
    # These are confirmations, not delivery cursors or cached authoritative
    # values. The desktop must reread its currently authorized view afterward.
    return {"state": "committed", "idempotency_key": request.idempotency_key, "confirmations": [
        {"idempotency_key": command.idempotency_key, "client_mutation_id": command.client_mutation_id,
         "revision": str(revision)} for command, revision in zip(request.commands, revisions, strict=True)]}


async def read_compact_mutation_receipt(repository, request, *, user):
    """Read transaction-bound evidence; unknown never authorizes replay."""
    import hashlib
    import json

    from .financial_ledger_accounting import accounting_mutation_projects
    from .models import MutationDryRunRequest
    from .repository import _job_project_ids

    unknown = {"state": "unknown", "idempotency_key": request.idempotency_key, "confirmations": []}
    mismatch = MutationRejected(409, "idempotency_payload_mismatch", "receipt must identify the original request")
    incomplete = MutationRejected(503, "mutation_receipt_incomplete", "the original receipt evidence is unavailable")
    async with repository._pool.connection() as connection:
        async with connection.cursor() as cur:
            await cur.execute("set transaction isolation level repeatable read read only")
            batch_results = None
            if request.kind == "mutation_batch":
                await cur.execute("select request_hash,result from business_mutation_batches "
                                  "where org_id=%s and user_id=%s and idempotency_key=%s",
                                  (user.org_id, user.user_id, request.idempotency_key))
                batch = await cur.fetchone()
                if batch is None:
                    return unknown
                if batch["request_hash"] != request.request_hash:
                    raise mismatch
                batch_results = (batch["result"] or {}).get("mutations", [])
                if len(batch_results) != len(request.commands):
                    raise incomplete
            confirmations = []
            for index, identity in enumerate(request.commands):
                row = await repository._mutation_by_idempotency_key(cur, identity.idempotency_key)
                if row is None:
                    if batch_results is not None:
                        raise incomplete
                    return unknown
                if (str(row["user_id"]) != user.user_id
                        or row["client_mutation_id"] != identity.client_mutation_id):
                    raise mismatch
                # The historical audit schema has no org_id. Events are inserted
                # in the SAME transaction and bind this audit to its organization.
                # Never infer tenancy from caller-provided project identifiers.
                await cur.execute("select event_sequence,org_id,scope_key from business_change_events where audit_id=%s "
                                  "union select event_sequence,org_id,scope_key from business_mutation_event_receipts where audit_id=%s",
                                  (row["audit_id"], row["audit_id"]))
                events = await cur.fetchall()
                if not events:
                    raise incomplete
                if any(event["org_id"] != user.org_id for event in events):
                    raise mismatch
                if batch_results is not None:
                    result = batch_results[index]
                    if result.get("audit_id") != row["audit_id"] or str(result.get("revision")) != str(row["revision"]):
                        raise mismatch
                else:
                    expected = row.get("expected_revision")
                    value = {key: row[key] for key in ("operation", "entity_type", "entity_id", "payload",
                        "idempotency_key", "client_mutation_id", "revision_scope", "field_key")}
                    value["expected_revision"] = expected if expected is not None else row["base_revision"]
                    value["field_key"] = value["field_key"] or value["payload"].get("field_key") or ""
                    digest = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                                       allow_nan=False).encode()).hexdigest()
                    if digest != request.request_hash:
                        raise mismatch
                if user.role not in {"admin", "super_admin"}:
                    # Legacy receipts have no scope. Only the same retained
                    # event can bind it; today's row may have moved projects.
                    # Explicit __org__ is valid, but absent evidence stays pending.
                    bound_events = {event["event_sequence"] for event in events if event["scope_key"]}
                    if any(event["event_sequence"] not in bound_events for event in events):
                        raise incomplete
                # Resolve scope from saved server input AND current authoritative
                # rows, so omitted/changed client scope cannot bypass read access.
                command = MutationDryRunRequest.model_validate({key: row[key] for key in (
                    "operation", "entity_type", "entity_id", "payload", "idempotency_key", "client_mutation_id")})
                projects = set(_job_project_ids(command)) | await accounting_mutation_projects(cur, command, user)
                projects.update(event["scope_key"] for event in events if event["scope_key"] != "__org__")
                projects.discard("")
                projects.discard(None)
                if user.role not in {"admin", "super_admin"} and not projects.issubset(set(user.project_ids)):
                    raise MutationRejected(403, "project_access_denied", "current project read access is required")
                if row.get("revision") is None or int(row["revision"]) < 1:
                    raise incomplete
                confirmations.append({"idempotency_key": identity.idempotency_key,
                    "client_mutation_id": identity.client_mutation_id, "revision": str(row["revision"])})
    return {"state": "committed", "idempotency_key": request.idempotency_key, "confirmations": confirmations}
