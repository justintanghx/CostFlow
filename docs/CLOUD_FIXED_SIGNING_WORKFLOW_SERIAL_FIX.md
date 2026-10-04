# Fixed signing workflow serial correction — source preparation only

Parent/local reports installed v2 `a7086a9305e18471a106773bd97844c955284cee`,
tree `fc938e731c482f57c1706dcb82b69e73bd99d462`. Run `37214845558` failed
after a successful SDK observation: the preparation step reported success but
the next step could not read `costflow-fixed-api/request-policy.json`, before
the Root wrapper or private handoff. Its diagnostic step reported
`PUBLIC_DIAGNOSTIC_PROCESS_FAILED`, leaving zero artifacts. These are forwarded
owner observations, not a Recovery read of Signing. Job wall time was reported
as 109 seconds, with API run duration 114000 ms; neither establishes USD cost.

Recovery does not access the excluded Signing connector, change installed
Signing, dispatch a workflow, or qualify native signing. Source workflow and
policy remain disabled. Existing immutable v1/v2 tags must remain unchanged.

## Root causes and exact changes

1. The pinned SDK helper succeeds by returning from its PowerShell script. It
   does not execute an external application or explicitly set/exit zero on that
   path. Calling it directly with `&` does not refresh the caller's
   `$LASTEXITCODE`. The next `if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}` can
   treat null as failure and `exit $null` as process success. Preparation is then
   skipped even though its step is green. The unchanged Python `prepare` path
   already writes `request-policy.json`; its generator is never reached in the
   complete old-workflow reproduction. The forwarded Windows logs do not record
   the actual `$LASTEXITCODE` value, so that specific value is not claimed.
   Run that same pinned SDK script in a `pwsh -File` child, so the parent receives
   an actual process exit status. Do not reinterpret the original SDK receipt.
2. Before exporting frozen hashes, require `input_consistent=true`, the three
   closed SHA256 values, and the actual policy/approval/internal manifest files
   with matching hashes. Require both context handoffs and normalized inventory
   files as well. The real approval CLI remains the next gate, before the step
   carrying PFX values. A zero-exit prepare with missing or changed output now
   fails visibly before private scope.
3. The publication CLI still compared raw signed-file bytes against the upload
   cap. Use its existing 1GiB unpacked boundary instead. Upload remains governed
   by `pack-result`'s **250478592-byte physical ZIP** cap, 1MiB Actions-wrapper
   reserve, 131072-byte diagnostic reserve and controller/API **251658240-byte
   aggregate** limit. Do not expand the upload, disk, runtime or retention budget.
4. `Get-Command python -CommandType Application` returns multiple application
   matches when PATH contains multiple Pythons. Invoking the array's `.Source`
   fails. Select the first application in PATH, as the normal command lookup
   does. If the trusted diagnostic source/runtime/process is unavailable, write
   one fixed, create-new `costflow-signing-diagnostic-failure.json` of at most
   8192 bytes, with an allowlisted code and all qualification/retry flags false.
   Set the existing readiness output so the failure-only upload can retain it.
   Do not overwrite existing evidence or save an exception message, environment,
   native stderr, original input, screenshot, token or private bytes. Existing
   diagnostic ZIP and replay receipt handling remain; a fallback is not proof
   of native cleanup or a safely rejected duplicate.

Only the installed workflow and `cloud_fixed_signing_runtime.py` differ from
the previous complete v2 37-member proposal; the other 35 members, native helper,
Root supervisor/observer, C# ownership, private PFX checks, chain/revocation,
readback and positive cleanup predicates remain byte-identical. The disabled
source workflow mirrors the command correction; its carrier hash is updated.
No new route, framework, grant, secret, build or release behavior is introduced.

## Actual order and path dependencies

All workflow command bodies run from `entry-code`, except diagnostics, which
runs from the workspace and uses its explicit trusted `entry-code` script path.

| Stage | Required producer and consumer | Validation exercised offline |
| --- | --- | --- |
| Source/profile | Exact entry, signer and intake Git checkouts; secret-free profile | Real Git identities/module pins; unavailable Windows profile explicitly modeled |
| Intake metadata | Real metadata reader creates `costflow-fixed-api/{request,authority,run,artifact,history,source-proof}.json` and native API run/artifact | Actual reader and authority/history CLIs; literal API observations modeled, with no transport calls |
| Download/SDK | One raw outer ZIP under `costflow-fixed-download`; pinned SDK child creates `costflow-signing-api/sdk.json` | Actual child exit semantics; SDK observation and download explicitly modeled |
| Prepare | Actual `prepare --outer` creates policy/approval/context and `costflow-prepared-input/{internal-input,normalized-input}.json`, source ZIP and payload | All original outer/inner hashes, source Git data/CI, unsigned PE parser, inventory and policy derivation run as real code against synthetic bytes |
| Public approval | Actual `approval` CLI consumes those exact files before PFX environment is present | Real authority, request, source, SDK and handoff validators; no mocked gate |
| Native scope | Existing supervisor receives the same Version/Approval/Policy/InputRoot/OutputRoot parameters; private adapter uses `cloud_internal_signing.py` | Original supervisor parameter binding and secret-free rejection observed; actual adapter approval/input/history CLIs run; private PFX/native Root/key/signing/TSA/observer observations and cleanup explicitly modeled |
| Cleanup/publication | Native helper must finish owned key/cert cleanup and supervisor Root/observer cleanup before fresh publication metadata and byte/native/trust gates | Actual fresh metadata, publication CLI, native-result predicates, `cloud_signing_trust.py`; negative modeled cleanup rejected |
| Compression/upload | Actual `pack-result` reads the same 13 public receipts and signed payload, creates one compressed ZIP; upload uses level 0 and one-day retention | Real deflate, every readback hash and physical ZIP cap; Actions outer wrapper modeled, real controller extraction/positive consistency gates run |
| Always diagnostics | Explicit trusted script runs regardless of earlier success; failure-only upload contains available ZIP/replay/fallback JSON | Actual diagnostic code with multiple PATH applications; process failure injection retains the bounded fallback |

Native cleanup precedes publication/upload. Compression is performed only after
the existing signature/cleanup gates pass; it re-hashes each source while packing.
Every failing normal step suppresses subsequent signing/result/upload steps.
The always diagnostic path cannot turn any failure into success or native proof.

## Serial evidence and limits

[Serial simulation evidence](signing-owner-approval/fixed-workflow-serial-fix-20261004/serial-simulation-evidence.json)
records the complete final 37-file descriptors, exact command bodies/exit statuses,
actual Git fixture identity and the explicit dependency substitutions. The actual
PowerShell callers reproduce both null and stale SDK exit cases. The full old
workflow reproduces SDK success without preparation and zero diagnostic artifacts;
the old publication CLI separately rejects the full 3106-file/421692477-byte
synthetic payload after the rest of the serial path.

The corrected full-scale serial path runs preparation, approval/private adapter,
fresh publication, cleanup consistency, compression, modeled level-0 upload,
real controller extraction/positive consistency and always diagnostics in order.
SDK failure, missing preparation files, altered preparation hash, diagnostic
process failure and negative key/Root cleanup are injected separately and rejected.
The retained archive suite also checks actual 240MiB incompressible overflow and
owned-output cleanup; the archive budget was not reduced merely to pass a test.

The final related gate passed **769 tests, zero failures/errors/skips**, exit 0,
in 224.381 seconds, including all 11 serial/control cases. The full-scale success
contains 3106 unsigned files totaling 421692477 bytes. Actual `pack-result`
produced a 1670094-byte ZIP (3119 members, 422978579 unpacked bytes), SHA256
`e2bcf087b6163b782535c854089f77050e51b73f0b3518ddcfd761ec96d2602c`.
The explicitly modeled level-0 Actions wrapper is 1670497 bytes. These repetitive
synthetic resources prove the raw-size handoff and compressed-byte checks, not
the original artifact's compressibility. Independent `git apply --check` and
application of the two-file delta to the complete old candidate reproduced all
37 final file descriptors exactly.

The first gate failed (706 passed, four failures, 59 errors) after `/tmp` quota
exhaustion and two prior diagnostic assertions expected stdout-only failure.
Its log/material and byte-verified literal transfer/removal manifest are retained.
Focused recovery then had 110 passed and one old assertion still loaded. The
corrected final gate above passed; no native safety assertion was relaxed.

| Review artifact | Bytes | SHA256 |
| --- | ---: | --- |
| Two-file review delta | 6528 | `e7640175a86b085339b08797d3795ce2422a47d31ad68b17864905d7b3cde2f8` |
| Complete 37-file candidate manifest | 12426 | `db305130f3809f1929529bb89d77d876f8199e8b3b9a3c7cb889cf809b4cc5b5` |
| Full serial/control evidence | 324555 | `98ee6e1c437cc11b0722d8f50c94d7a3994c8ea765e661182d557e849d28938f` |
| Final JUnit evidence (workspace cache) | 125357 | `b8aefafd211e4229e98e6eacc4c645caae4171f50b8b387b3f5efd2513374994` |

These fixtures use synthetic batch/run/artifact observations and simulated native
receipts. Their positive booleans test the closed consistency contracts only.
They are **not native acceptance**, original artifact verification, owner authority
for a new batch, a real upload, a cost bill, or permission to reuse/move v2.

[Two-file review delta](signing-owner-approval/fixed-workflow-serial-fix-20261004/review-only-v2-workflow-runtime-delta.patch)
and [exact candidate manifest](signing-owner-approval/fixed-workflow-serial-fix-20261004/serial-candidate-manifest.json)
are source review material. They use the existing v2 route solely to exercise the
reported installation's command path offline. They are **not an install packet**
for the already immutable v2 tag. Any subsequent installed candidate needs its
own reviewed immutable route/commit/tree and newly bound owner materials, without
moving v1/v2 or relaxing the closed route set. No such route or Signing update is
performed here.

Still required in the separately authorized real environment: current owner
baseline/all-file/tag readback, a fresh exact installed identity and authority,
current original-artifact availability and full byte verification, actual hosted
Windows SDK/private PFX/CNG/Root consent/signing/TSA/chain/revocation/readback,
positive owned cleanup/observer shutdown, actual uploaded API length/digest and
aggregate budget readback. None is inferred from these simulations.
