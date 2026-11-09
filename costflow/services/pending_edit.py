"""Durable identity for an uncertain interactive edit, shared with history moves."""

from dataclasses import asdict

from .cloud_runtime import (
    CloudRuntimeAuthError,
    MutationCommand,
    _validate_mutation,
    canonical_content_hash,
)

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


def pending_requests_conflict(first, second, *, project_aliases=None):
    """Fence the unresolved target, not unrelated explicit edits."""
    if first.get("kind") not in FORWARD_EDIT_KINDS or second.get("kind") not in FORWARD_EDIT_KINDS:
        return True
    first_commands, second_commands = edit_commands(first), edit_commands(second)
    if first["idempotency_key"] == second["idempotency_key"]:
        return True
    aliases = project_aliases or {}

    def target(command):
        # Compare verified aliases only; never rewrite/rebase the saved request.
        project = command.payload.get("project_id")
        if command.entity_type == "project_profile":
            project = project or command.entity_id
            return (command.entity_type, aliases.get(project, project))
        if command.entity_type == "cost_code_override" and project:
            return (command.entity_type, aliases.get(project, project),
                    command.payload.get("cost_code"), command.payload.get("field_key"))
        return (command.entity_type, command.entity_id)

    return bool({target(item) for item in first_commands} & {target(item) for item in second_commands})


def reconcile_pending_edits(runtime, store, identity, *, active=None):
    """Only a matching read-only commit confirmation can retire an old request."""
    read = getattr(runtime, "get_mutation_receipt", None)
    if not callable(read):
        return (), (), False
    commands, results = [], []
    for request in store.read_all(identity):
        if request == active or request.get("kind") not in FORWARD_EDIT_KINDS:
            continue
        try:
            receipt = read(request, expected_user_id=identity[1])
        except Exception as error:
            if isinstance(error, CloudRuntimeAuthError) or getattr(error, "status_code", None) == 401:
                raise
            # Unsupported old server, timeout, failed lookup, and a receipt
            # identity conflict do not establish whether the original committed.
            continue
        if receipt.get("state") != "committed":
            continue
        original = edit_commands(request)
        confirmed = tuple(receipt.get("results") or ())
        if len(confirmed) != len(original) or any(not str(getattr(item, "revision", "") or "") for item in confirmed):
            raise ValueError("pending receipt omitted confirmed revisions")
        if store.clear(identity, request):
            commands.extend(original)
            results.extend(confirmed)
    return tuple(commands), tuple(results), True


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
            store.reject(identity, request, error)
        raise
    store.clear(identity, request)
    return results
