# Exact-source native consumer check: disabled preparation

Base: commit cf5017c9d0b76cfb2f8d550754a8b48b346c8e30, tree
b6c3fffe89732113db1eac5d7ad4cc7d7f8a2bd4. The integrated reader remains unchanged:
9699 bytes, SHA-256
528543441f59ef10c94cbdfd838a77692be91559748a3df2eda02d2d1325d0c0.
[plan.disabled.json](plan.disabled.json) fixes all relevant public source/input
bytes and limits. Its enabled, ready, signing, installer execution and promotion
flags are false. This branch provides no CLI or active workflow changes.

## Smallest next native check

Reuse the successful fixed-tool source 4f4aec62417c92d3ef4c4030d32f13b666b32e11,
tree 068069d9b108af4f72c6c6431a7aa186f4adfd4f, qualified by run38000991945.
Retain its native-minimum-diagnostic.yml hosted Windows job structure: exact
checkout, Python 3.13.7, hash-locked psutil wheel, owner/budget/ref/attempt guards,
existing owned_command, public fixed acquisition worker, literal cleanup and
small always-uploaded one-day report. No new tool build is required.

The fixed extractor is 2241051 bytes / SHA-256
666bbba852b5428e1d2dc502c48cc9df96cade556271dca349f3fcc6115985d3.
Its complete 11-member distribution and the official 6225328-byte Inno 6.4.0
installer are pinned in the plan. Use the retained exact 95-member expected
inventory (15554931 unpacked bytes, including all 93 compiler members).

Replace the previous diagnostic's parallel consumer listing/extraction path
with one call to the new native-inno-consumer-readback.py phase. It invokes the
actual scripts.read_inno_payload.extract_known implementation and retains its
data-version, safe-listing, exact name/size coverage, CRC, two complete disk
readbacks and final tool/installer drift gates. Its adapter passes the actual
listing text to the reader, requires a backslash listing to have been observed,
and never reconstructs or normalizes a listing itself.

One official extraction directory is enough for this changed-consumer check.
Do not repeat the prior two-directory tool qualification or micro compile
merely to reprove unchanged tool inputs. The 95-file complete disk proof
exercises actual output flushing across varied file sizes. Keep the existing
diagnostic exact-directory and final source/input checks as additional gates.

## Dependency map and fail-closed boundary

| Dependency | Current state | Next requirement |
| --- | --- | --- |
| Integrated reader byte source | Fixed cf5017c9 bytes; untouched here | New phase checks source bytes before and after readback. |
| Native extractor/compiler evidence | Tools qualified only at fixed 4f4 source | Fetch that exact tool source with credentials disabled; compare every member. |
| Expected 95-file inventory | Fixed original fixture already in cf5017c9 | Use its complete manifest and installer pin unchanged. |
| Owned runner and cleanup | Existing diagnostic mechanisms | Keep shared deadline, process membership-zero proof and literal deletion manifest. |
| Windows lock/source-root intake | Current operational locks are pending and reject | Separate author's exact binding preparation must first be reviewed; no root or ready-flag workaround here. |
| Diagnostic source/manifest binding | Old manifest binds old reader and old tool-only source | Separately amend the driver/manifest to bind prepared consumer and fixed tool roots independently. |
| Optional outer content | Offline fixture only; excluded by default | Admit only explicit small public fixture and owned paths within the same budget. |
| Full Setup controller | Requires a live signed inner pack and real native signatures | Not reachable with unsigned fixture authority. |

The phase deliberately provides no root override, temporary ready-lock writer,
host approval, process launcher or cleanup implementation. With the actual
committed pending Windows lock it rejects before any command or output. Offline
positive tests use the already established test-only temporary lock namespace;
these synthetic flags are not operational approval.

This preparation does not solve or consume the other author's CLI path-binding
or disabled wrapper-intake changes. The source pin must reject any later reader
bytes until a new exact source is explicitly reviewed. No moving branch HEAD is
substituted.

## Exact changes and future wiring

This branch adds only four files:

- .github/diagnostics/native-inno-consumer-readback.py: narrow actual-reader phase,
  optional actual nested-content call, source rechecks and false readiness claims.
- tests/test_native_inno_consumer_readback.py: offline fixtures and negative gates.
- This README.
- plan.disabled.json: immutable sources/tools, disabled scope and inherited caps.

No production script, lock, checkpoint, workflow, tag or main change is made.
Before a separately approved native run, the existing diagnostic driver's
readback body would delegate as follows after the reviewed lock binding exists:

    proof = consumer_phase.readback(
        tool, reviewed_lock, path, inventory, work / phase,
        run=run, label=phase)
    exact_inventory(work / phase, inventory, report, phase + '-payload')
    report['consumer_readbacks'].append(proof)

The existing labelled run closure remains responsible for input rechecks,
owned_command exit/membership-zero checks, log cap and shared deadline. Load the
phase from the prepared control source; bind both phase and integrated imports
in the driver manifest. Preserve the old diagnostic tool source in its own
exact checkout, including licenses. Update only the diagnostic input hash after
that amended manifest and source-root handling have been reviewed. This is a
wiring proposal, not an executable dispatch configuration on this branch.

The driver's final success must require all consumer proofs, final source/tool
readbacks, process cleanup, filesystem cleanup and any compiler registry cleanup.
The phase itself reports native_consumer_qualified=false and
cleanup_verified_by_this_phase=false. The native host-bound final report may
establish those narrow claims only after all terminals actually succeed.

## Optional unsigned Full Setup content

The same bounded job can technically compile the existing unmodified Full
Setup .iss with small inert public inputs, then pass the real resulting
unsigned Inno envelope through the actual reader. Call the phase with
label='outer-readback' and inner_package pointing to the explicit fixture
nupkg. It requires exactly the three tmp members and invokes the actual
verify_velopack_setup_bound on the extracted inner Setup. Complete outer
inventory and tool/installer pins are rechecked after the nested proof.

Reuse build_full_setup.stage_public_inputs and compiler_arguments, and the
verified 93-member compiler distribution from the mandatory official readback.
No model bundle, vpk invocation, certificate generation/import, signing,
private key, Setup execution or [Run]/[Code] action is needed for compilation
and extraction. Cap fixture inputs at 1 MiB and unsigned output at 4 MiB.
Explicitly add every staging/compiled/extracted/log file to the existing literal
cleanup ownership list before running the optional phase.

This proves unsigned envelope packaging and exact nested bundle bytes only.
It does not authenticate a placeholder CA, a real Velopack-produced Setup,
wrapper callback/intake or any signature. The real fixed signer root hash is
never overridden by the content-only fixture. verify_inno_payload_bound still
rejects that placeholder CA. A genuine known public CA at the existing fixed
SHA would be required to reach that full public-input gate.

The existing Full Setup assembled fixture uses compiler/extractor/native
signature doubles and synthetic signed PE bytes. Its actual reader/nested
content functions and filesystem cleanup can be exercised offline, but its
full_setup_signature_import_verified=true field is explicitly a double's
result. It cannot qualify native signatures or execute the real Full Setup
controller without the separately required signed inner/outer inputs.
Optional content therefore remains included=false in this plan.

## Time, retention and readiness

Keep the existing 10-minute hard job cap and deadline fixed 390 seconds after
the first workflow step. Within the maximum 300-second diagnostic window,
reserve 60 seconds for cleanup; limit owned work to at most 240 seconds and
each command to at most 60 seconds using the same shared deadline. Optional
compile/readback consumes that same operation window; it must never renew it.
If it cannot complete, fail and preserve cleanup/report evidence.

Keep the 32768-byte summary cap, 65536-byte upload reserve and one-day retention.
There is no justified new completion-time estimate: the prior 96-second tool
run does not predict this consumer/optional envelope's duration. The limits are
failure/cleanup bounds, not a promise that both scopes finish.

A later native pass would establish the exact changed reader's Windows listing,
CRC and complete known payload readback plus actual cleanup. Optional success
adds unsigned three-file outer and nested bundle content proof. Neither scope
enables tools/operational flags, rebinds checkpoints, qualifies CLI/intake,
authenticates native signatures/CA, nor accepts Full Setup, installation,
upgrade or the complete product/cloud chain. Keep the full-product test deferred
until the missing tool binding, wrapper and signing prerequisites are sound.
