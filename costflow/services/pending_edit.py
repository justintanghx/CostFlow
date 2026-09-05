"""Durable identity for one uncertain interactive batch, shared with history moves."""

from dataclasses import asdict

from .cloud_runtime import MutationCommand, canonical_content_hash

DEFINITIVE_REJECTION_STATUSES = frozenset({400, 403, 404, 405, 409, 410, 413, 422})


def pending_batch_request(commands):
    return {"kind": "mutation_batch", "idempotency_key": "batch-" + canonical_content_hash(
        [command.idempotency_key for command in commands]), "commands": [asdict(command) for command in commands]}


def batch_commands(request):
    if request.get("kind") != "mutation_batch" or not isinstance(request.get("commands"), list):
        raise ValueError("pending batch identity is invalid")
    commands = tuple(MutationCommand(**value) for value in request["commands"])
    if not commands or pending_batch_request(commands) != request:
        raise ValueError("pending batch content does not match its identity")
    return commands


def submit_pending_batch(runtime, request, store, identity):
    commands = batch_commands(request)
    claimed = store.claim(identity, request)
    if claimed != request:
        raise RuntimeError("another edit result must be confirmed first")
    try:
        results = runtime.submit_mutations(commands)
    except Exception as error:
        if getattr(error, "status_code", None) in DEFINITIVE_REJECTION_STATUSES:
            store.clear(identity, request)
        raise
    store.clear(identity, request)
    return results
