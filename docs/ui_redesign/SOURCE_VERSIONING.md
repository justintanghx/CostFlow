# Source Versioning and Authoritative Import

This document defines the CostFlow 2.2.2 source-version contract. PostgreSQL is
the sole shared-business authority. Clients upload source artifacts through
`/imports/files`; they do not create authoritative local source rows, download
another client’s source independently, or synchronize source facts through
SQLite.

The Phase 0–9 master plan in
`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md` is the only execution authority.

## Shared Import Contract

Every preview binds:

- source/import type and parser profile;
- file SHA-256 and input row count;
- current source collection revision;
- canonical snapshot/multiset hash;
- impacted source keys and manual-overlay state; and
- a single-use preview token.

Confirm locks and revalidates the bound state. A stale revision, changed file,
changed overlay or unresolved ambiguity produces zero business writes.
Successful business changes atomically append audit/change events, advance the
authoritative revision and enqueue only the required server compute jobs.

An identical retransmission may append an import-attempt/audit receipt, but it
must not add source rows, change canonical content/snapshot hashes, advance the
business revision or enqueue projection work.

## Speed and Payment Sources

Speed and Payment keep their existing approved source identity and import modes.
They use the same server preview/confirm, revision, idempotency, audit and
PostgreSQL-authority boundary. This document does not silently convert those
sources to Ramp identity v2 or change their established overwrite/lifecycle
rules.

## Ramp Is Always `complete_form`

The user selects one form and uploads the complete file:

- `other_ramp`
- `construction_ramp`

Each file is validated by its own header adapter, then normalized to
`CanonicalRampRow`. Both forms are one logical Ramp collection. `form_key` is
used only for header selection, provenance and the retirement scope:

- missing prior rows from the uploaded form may be tombstoned;
- rows from the other form are not retired by that upload;
- occurrence allocation and record identity are coordinated globally across
  both forms.

Ramp has no user-facing incremental/snapshot choice.

## Ramp Identity v2

`Receipts Link` is required and supplies the payment-parent boundary:

```text
transaction_parent_hash = SHA-256(trim(Receipts Link))
```

The complete URL is never placed in `record_key`. A different Link can never
automatically match the old row. The same Link does not prove row identity
because a single payment may contain several fee rows. `Transaction Link` is
optional; when supplied it must exactly equal `Receipts Link`.

Within the Link parent:

```text
canonical_fingerprint = SHA-256(approved nine stable canonical fields)

record_key =
  ramp:txn:<transaction_parent_hash>
  :line:<canonical_fingerprint>
  :occ:<persistent_ordinal>
```

The fingerprint excludes amount, External ID, Link, file name, row number,
column position and unknown columns. Persistent ordinals preserve duplicate
multisets: an existing ordinal is never renumbered, reused or reassigned.

## Three Hashes, Three Responsibilities

| Hash | Input | Responsibility |
| --- | --- | --- |
| `raw_row_hash` | Original header order and all values, including unknown columns | Audit and byte/logical-row retransmission evidence |
| `canonical_content_hash` | Versioned canonical business content, including amount and visible business fields | Business revision, idempotency and parity |
| `canonical_fingerprint` | Approved stable identity fields only | Match grouping before persistent occurrence assignment |

Unknown-column-only change updates raw audit evidence without creating a
business revision or compute job.

## Ramp Reconciliation

Matching occurs within the same Link parent:

1. Match exact `canonical_content_hash` multisets to existing occurrences.
2. Group remaining rows by `canonical_fingerprint`.
3. Permit a content-change match only when it is mechanically one-to-one and
   Link evidence does not conflict.
4. Send one-to-many, many-to-one, many-to-many and duplicate ambiguity to
   preview resolution.
5. Allow the user to pair rows explicitly, treat an incoming row as new, or
   cancel.
6. Block confirm until every ambiguity is resolved.
7. Allocate a new maximum ordinal only for a truly new row.

## Manual Overlays and Retirement

Imports never overwrite or physically delete user-authored overlays, splits,
recognition corrections, adjustments, audit, revision or recovery history.

Amount-only proportional rebasing is offered only when all of these hold:

- same Link parent and fingerprint;
- mechanically unique one-to-one match;
- amount is the only canonical business change;
- old amount is non-zero;
- active manual leaf amounts exactly conserve the old amount;
- no duplicate ambiguity; and
- the user confirms the preview.

The server applies the mature 2.2.0 Decimal rounding and residual-allocation
rule and audits every old/new leaf amount. All other cases fail closed; manual
state is not silently migrated.

A row absent from a confirmed complete form may be tombstoned and leave active
projections/totals. Its overlay becomes
`inactive_due_to_source_retirement` and remains recoverable. Exact original
identity reappearance may reactivate the same row and overlay.

One boundary remains deliberately fail-closed: when an absent legacy row has an
active manual overlay and no incoming row to pair, confirmation does not retire
it until the product owner approves an explicit retire-resolution UI. The
backend must preserve the history either way; no current client may infer that
choice.

## Client Read and Refresh

The client validates online at session-ready, reconnect, SSE gap or revision
change. Switching views, filtering, sorting and formatting within the same
verified revision uses the already validated snapshot without another manifest
request. If the revision cannot be verified, the manifest/hash is invalid or
the client is offline, it does not display stale shared-business data and
disables business edits/import confirmation.

## Required Verification

- header validation for each Ramp form;
- required/mismatched Link rejection;
- duplicate multiset and persistent occurrence stability;
- unchanged retransmission as audit-only;
- form-scoped retirement and exact reactivation;
- raw-only versus canonical-content change;
- amount-only overlay rebase and ambiguity refusal;
- OCC/stale-preview refusal with zero writes;
- Qt → preview → confirm → API → PostgreSQL → job → revision/SSE repaint; and
- second-client count/revision/hash equality.
