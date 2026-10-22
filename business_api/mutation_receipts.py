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
