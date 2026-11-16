# Stage 4: reviewed source capture binding (unpublished source)

Stage 3 remains sealed. This increment adds a source_capture path/SHA reference to
qualification using the original costflow.source-contract-import.v1 artifact and
original parser, target, digest, replacement ID and durable preview fingerprint.
It does not create a new Lark capture schema or replace fresh server Lark rereads.

Static capture/hash/shape and the existing interactive non-reset execution profile
are checked before probe or changes. Historical reset remains supported by the
original parser and its dedicated authorized execution channel, not this run-once
controller profile. Scheduled/source-bound requests are not silently converted.
Before confirm, the original actor/org/run/rebuild, token hash and base revision,
file hash/byte count, parsed rows and metadata are checked in one RO/RR snapshot.
Terminal status must be succeeded and the same source proof must match the original
receipt. Applying/unknown states are not replayed.

Only this operation gets two fixed SQL families: header and locally derived byte
chunks. Caller SQL/offsets are not accepted. The global session line cap remains
16 MiB and original upload limit remains 50 MiB. A bound derived from the original
ParsedImportFile shape and PostgreSQL JSON text expansion controls total bytes;
base64 blocks are strict, concatenated before UTF-8 decoding, and fully validated.
No token, bearer, source-reference private values or raw metadata are logged.

## Verified evidence

- 147 adjacent tests passed, exit 0 (source-preflight-tests-r3.xml).
- Final bounded-read/static-rejection revision: 43 tests passed, exit 0
  (source-preflight-final.xml); Ruff exit 0. Earlier failed test reports retained.
- source-preview-pg-r1: actual isolated PostgreSQL exit 0, small 1,949-byte and
  18,876,257-byte synthetic uploads, including a split UTF-8 character; original
  SQL transport and validator agree before/terminal. Wrong identity/hash rejected.
  All 822 dependency hashes unchanged before/after, session and PG cleanup passed,
  stopped owned container exit 0/no OOM; minimum available memory 1,741,348 KiB.
- Initial system-Python missing-psycopg failure and launch correction remain in
  their original evidence location. No test was rerun merely to seal this stage.

These are synthetic persisted records, NOT a real Lark upload/preview/confirm,
production qualification, full source-record batch coverage or production rollout.
The original production guard and unconditional facade gate remain unchanged.
Real reviewed capture, original fresh Lark/API authorization, independent production
render reference, four public-owner acceptance and business recovery qualification
remain unverified. No GUI installer inclusion, push or production changes claimed.
