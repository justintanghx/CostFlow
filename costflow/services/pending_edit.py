"""Durable identity for an uncertain interactive edit, shared with history moves."""

from dataclasses import asdict

from .cloud_runtime import MutationCommand, _validate_mutation, canonical_content_hash

DEFINITIVE_REJECTION_STATUSES = frozenset({400, 403, 404, 405, 409, 410, 413, 422})
FORWARD_EDIT_KINDS = frozenset({"mutation_single", "mutation_batch"})


class PendingEditInProgress(RuntimeError):
    """Another window reserved the slot before this command was sent."""


def pending_batch_request(commands):
    return {"kind": "mutation_batch", "idempotency_key": "batch-" + canonical_content_hash(
        [command.idempotency_key for command in commands]), "commands": [asdict(command) for command in commands]}


def pending_edit_request(commands):
    commands = tuple(commands)
    if len(commands) == 1:
        return {"kind": "mutation_single", "idempotency_key": commands[0].idempotency_key,
                "commands": [asdict(commands[0])]}
    return pending_batch_request(commands)


def edit_commands(request):
    if request.get("kind") not in FORWARD_EDIT_KINDS or not isinstance(request.get("commands"), list):
        raise ValueError("pending edit identity is invalid")
    commands = tuple(MutationCommand(**value) for value in request["commands"])
    expected = pending_batch_request(commands) if request["kind"] == "mutation_batch" else pending_edit_request(commands)
    if not commands or expected != request:
        raise ValueError("pending edit content does not match its identity")
    for command in commands:
        _validate_mutation(command)
    return commands


def submit_pending_edit(runtime, request, store, identity):
    commands = edit_commands(request)
    submit = getattr(runtime, "submit_mutation" if request["kind"] == "mutation_single" else "submit_mutations", None)
    if not callable(submit):
        raise RuntimeError("cloud editing is unavailable; no edits were submitted")
    claimed = store.claim(identity, request)
    if claimed != request:
        raise PendingEditInProgress("another edit result must be confirmed first")
    try:
        results = ((submit(commands[0], expected_user_id=identity[1]),) if request["kind"] == "mutation_single"
                   else submit(commands, expected_user_id=identity[1]))
    except Exception as error:
        if getattr(error, "status_code", None) in DEFINITIVE_REJECTION_STATUSES:
            store.clear(identity, request)
        raise
    store.clear(identity, request)
    return results
