# Unpublished contract controller source integration

This working copy is based on the 1,883-file frozen r5 client manifest. It has no
Git publication or production approval. The desktop client change is preserved;
no business API source or original SQL callsite was changed by this integration.

Controller adapters live in `scripts/`; the 16 hash-bound native protocol,
readback and source-client harness files live in `scripts/native_export_bridge/`.
The facade accepts only that packaged bridge directory, never a historical
workspace fallback. Production qualification must still supply exact reviewed
module hashes, client source identity and an independent production reference.

The tools require the matching `business_api/`, `costflow/` and source-client
`tests/` dependencies (the Qt harness requires pytest, PyQt6 and openpyxl).
They are a controller/source-client tools package, **not** files automatically
included by the existing desktop PyInstaller/installer configuration. No installer,
image, signed artifact, release, service or deployment was built here.

The live-r5 isolated evidence exercised `_bind_capture` from facade 11230062 and
`_NativeExportState` from facade 1172f65f, plus the fixed query 7aa27fa5. Their
preserved AST/source bindings are recorded under `integration/`. The assembled
public facade/callback/production admission closure has focused tests only:
production owner/reference/four-public-entry qualification remains unverified.
The unconditional production gate and the unconnected production main remain.

The sole business-tree difference against the fixed-query original source is
`costflow/services/cloud_financial_display.py`, already present in the frozen r5
client. The fixed query whole-tree hash is rebound explicitly; its SQL callsites,
parameter-pair authorization and timestamp restoration semantics are unchanged.
This hash change is not a claim of a new production or PostgreSQL run.


## Stage 2: fail-closed owner hook
The default contract backend now constructs the fixed one-parameter callback from
`contract_transition_callback.make_owner_bound_transition(io)`. This is safe
construction and rejection wiring, NOT a complete production terminal adapter.
The original production facade gate is unchanged. The hook validates the original
owner/identity and existing preflight without reading another probe, and refuses
before any confirm. Offline `run_transition` evidence is never projected to
`result=passed` or release-readback booleans.

Remaining CODE work: a reviewed positive terminal-receipt contract deriving every
LocalReleaseIO required field from original receipt/manual-choice/ledger/
reidentification/native evidence, and actual four-public-entry production-owner
validation. The current hook intentionally has no positive return path.
Remaining EXTERNAL inputs: valid independent production admission and render
reference, current real Lark source/preview/session authorization, final image and
retained-schema/business recovery qualification. These are distinct from unfinished
code. No production run or deployment was performed.

Stage 1 manifests and callback/controller source are retained under
`integration/stage1-sealed`. Stage 2 manifests supersede their source identity;
301 tests + 10 subtests belong to stage 1, and 70 focused adapter/adjacent tests
belong to stage 2. No whole-suite or Qt/PG rerun was performed for stage 2.


## Stage 3: positive terminal-proof code (production gate unchanged)
Stage 3 supersedes the Stage 2 hook's unconditional terminal-adapter refusal. The
fixed hook now uses a private execution sequence, then derives the original release
fields from reverified evidence. The public `run_transition` wrapper still returns
only its original offline scope and is never used as production success evidence.

Evidence mapping:
- Manual preservation: all seven fixed protected count/hash projections equal the
  independently reviewed before baseline in a fresh RO/RR transaction.
- Ledger replacement: exact current ledger and line projections equal the reviewed
  terminal projections, with original actor/run/rebuild/journal/source/receipt/jobs.
- Reidentification: exact final attribution and FLOW-leaf semantic projections,
  not an arbitrary succeeded job. Three original unconditional rollups are required;
  split/vendor jobs remain conditional on source records, preserving the legitimate
  empty-source case. This is final semantic readback, NOT source-record batch coverage.
- Summary/export: original financial-current projection plus the public facade's
  retained actual capture, original publication links, raw XLSX reverification,
  independent reference/input binding and completed EOF. Preferences remain explicitly
  unverified; no new preferences qualification rule is introduced.
- Migration versions: actual complete ledger and runtime schema are read and passed
  to the original validators before confirmation and after terminal verification.
  Versions are selected from those observed rows against original migration contracts.
  The exact original phase/owner/database/io and candidate-pending state are required;
  progress is never reconciled or mutated by this readback.

87 targeted adapter/callback/readback tests passed (exit 0); after import/style-only
correction, all 36 terminal tests passed again. These use explicitly synthetic
external authority seams and do NOT establish production qualification. Original
facade guards, qualification checks and the unconditional production gate remain
byte-for-byte unchanged from Stage 1. No actual confirm, SQL service, Qt or deployment
was run in Stage 3.

Remaining real integration: four public production-owner entrypoints and real
Lark source/preview/confirm. Current qualification has no independently reviewed
Lark source_hash field; the terminal proof proves journal/receipt consistency, not
an independent audited Lark capture or per-batch source_records coverage. That input
must be connected to the original real preview/source qualification, not fabricated
from a nonempty 64-hex value. Production render reference and recovery qualification
remain external inputs. No claim that these source tools are included in a GUI EXE.
