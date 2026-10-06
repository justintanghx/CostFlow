# Component receipt delivery repair — offline acceptance

2026-10-04. The disabled preparation now attempts to retain original bounded
synthetic diagnostics even when strict validation fails. No new native CI run,
server invocation, production access, resource, grant, key or transfer was made.
The consumed activation ref remains unchanged and cannot be reused.

Run37195408031 returned native success, then validator failure
`receipt_sql_operation_contract`. Its old upload expression was
`always() && steps.receipt.outcome == 'success'`; the second condition excluded
failed receipts. Artifact count was0, so the original PG15 catalog/TOC/SQL/cleanup
values remain unavailable. The [immutable attempt](../components-template0-native-attempt-20261004/README.md)
still records that custody gap.

The [existing runner](../../../tests/native_same_host_components_recovery.py)
adds only `--preserve-receipt` and an in-memory validator entry point. It reads
only fixed `receipt.json`, through no-follow held ancestor/directory/file FDs,
checks owner/mode/link count and full file/path identity, and captures at most
64KiB plus one overflow byte. Original receipts within the cap are byte-exact,
including rejected labels, catalog/TOC fields, SQL stderr and detailed cleanup;
no extra redaction or JSON reserialization is applied. Oversize inputs retain a
marked64KiB prefix. Missing inputs retain a delivery summary alone; empty,
malformed, truncated, invalid-scope and changed inputs stay unqualified.
Metadata contains constant error/type/errno and JSON positions, no exception
messages. This is a synthetic-producer delivery route, not a production scrubber.

The [workflow](../../../.github/workflows/same-host-components-synthetic.yml)
keeps strict validator failure visible. Preservation and upload use literal
`always()`. Preservation creates new0700 staging and0600 files, fsyncs them and
hands ownership to the checkout owner through held FDs. Only after successful
preservation does one shell append publish both exact file paths. Upload has no
fixed-path fallback or directory glob. Stale/unsafe staging or partial write
failure supplies no upload target. Neighboring SQL/config/dump files are never
selected. Existing128KiB/one-day/$0 bounds, image pins, serial container caps,
one-job15-minute cap, default `false &&`, blank authorization fields and
activation protections remain.

`native_components_qualified=true` additionally requires accepted raw bytes,
matching independently expected frozen source/tree, passed native status and
success of both actual native/validator steps. Raw validity cannot override
failed/cancelled/skipped/unknown workflow outcomes. Consumers must recompute the
raw size/SHA, rerun the raw validator and apply trusted source/tree/outcomes;
the summary flag alone is not acceptance evidence. Production and full-stack
qualification remain false.

## Verification and evidence limits

[117 focused tests](validation.json) pass under the preserved Python3.13.7:
81 retained component checks plus36 delivery checks. Ruff, compile and whitespace
checks pass. [Delivery tests](../../../tests/test_native_components_delivery.py)
execute the actual validator CLI and preservation workflow shell locally, then
package/download only the declared paths through a local ZIP roundtrip. They
cover success, the actual frozen label containing0, validator rejection, missing,
empty, original JSON truncation, capture-size truncation, invalid UTF8/schema/type/
scope, blocked/cleanup-incomplete receipts, outcome/source/tree mismatch, unsafe
links/FIFO/modes, source replacement/content drift, staging replacement, stale
output, partial write failure, FD closure and private ownership/modes.

The complete replay joins retained actual PG17 catalog/TOC and three case SQL
journals with explicitly marked native producer-contract source/target/injection
fixture events, plus the native v2 result fields. Its88-event journal preserves
actual SQL failure stderr/input hashes and cleanup observations. Bootstrap uses
the declared PG17 hstore surrogate; file-member and native container cleanup
fields are fixture contracts. It does **not** reconstruct unavailable PG15
receipt values, run SQL again, or establish native image/ten-service recovery.
The initial regression caught two absent native injection labels in the replay;
they were added as explicit contract fixtures before the117-test final gate.

Representative successful fixture:29022 raw bytes; its delivery contract flag is
true only within this synthetic offline fixture. Actual frozen-label fixture:
29030 raw bytes; validator fails with the original error, preservation succeeds,
the raw receipt survives byte-for-byte, and delivery qualification isfalse.
The validation report binds both local ZIPs/manifests/raw files and all eleven
missing/abnormal scenarios. Independent acceptance is recorded in the report.

No real pinned Actions upload/download was invoked. `always()` attempts delivery
after step failure; hard job timeout, runner/VM loss, or preservation failure can
still prevent it. The old lost receipt remains lost. A future native acceptance
needs a separately reviewed unused ref, exact repaired source/tree and fresh
one-run authorization. This candidate grants none; there is no automatic CI.

Private outputs under `/workspace/costflow-components-delivery-repair-20261004`
and the specifically recorded sticky-path regression directories expire seven
days after creation. Earlier attempts/evidence stay immutable. The clean prep
branch remains for integration-owner review; saved e7a82530, Python3.13.7,
production helper/runtime and accepted single-DB base remain unchanged.
Owner-selected encrypted offhost destination/custody and actual production
backup coverage, capacity, migration, deployment and rollback acceptance are
still separate outstanding gates.
