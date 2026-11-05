# Amount receipts after navigation

This independent desktop candidate is not deployed and is not part of the
2.4.7 release. It changes neither the server protocol nor persisted amounts.

## Reproduction and behavior

In the installed 2.4.6 source (`095e488d85ac9c5540d8383992054922af42d2c0`),
editing a split amount and navigating before the response arrives can report
`mutation_failed` even when the server returned a valid successful receipt.
The receipt handler checked the new view's scope and metadata against the old
view's command, so navigation alone made the receipt appear invalid.

The handler now verifies a late receipt against the original submission's
snapshot and field authority. If the user has navigated, it retires that
receipt without patching rows or granting editability in the new surface, then
revalidates the current view. This also covers a new scope whose load is still
in progress. Hash, entity, revision and sequence validation remain mandatory.
Ordinary same-view receipts, scoped dialogs and explicit failures retain their
existing behavior.

Waiting for publication remains a separate state: a successful write may be
followed by a read-only last-known display with a pending banner. A later
authoritative publication replaces that display. This fix does not make an
old cached value current, and does not establish the cause of any particular
production incident.

## Focused verification

`tests/test_amount_ack_navigation.py` uses real offscreen Qt widgets,
`HttpCloudRuntime`, and isolated SQLite application/cache data with a synthetic
server adapter. It covers editing then immediately navigating, a delayed
successful receipt, invalidation of the retained view, read-only last-known
display during publication wait, and recovery to the new amount. It also
checks that malformed retired receipts cannot use the original authority to
bypass validation or modify unrelated metadata.

The retained split/flow amount tests cover normal ACKs, corrupt ACKs, aliases,
scoped dialogs, SSE supersession and consecutive revision rebasing. These are
desktop protocol checks; no real PostgreSQL, Lark, second device, production
mutation, or complete release Gate is claimed. Before release, verify the
signed desktop package with an authorized existing server session and two
isolated clients, then run the relevant release checks. No migration, server
feature flag change, or replay of an earlier amount edit is required by this
patch.
