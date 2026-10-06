# Minimal complete capacity preparation proposal

Proposal only: no code change, Actions run, server call or automatic retry. Keep the existing controller, canonical stat walker, private capture and symlink-resistant deletion. Freeze the same source/image bindings. Parent reviews the scope/time changes before implementation and any later single launch.

## Cause supported by this actual run

The 60-second internal SDK alarm was an implementation choice, not a user limit. The workflow already gives capacity preparation two minutes; the whole job remains25 minutes and the internal absolute deadline24 minutes. The present controller selects all11 children and deeply scans all of them before any deletion.

[checkpoint-timeline.json](checkpoint-timeline.json) aligns49 fixed diagnostic timestamps with the exact5467 controller's checkpoint order. There are exactly46 preterminal checkpoints: initial snapshot, direct-child snapshot,11 preflight starts, completed plan, three capture/removal checkpoints for each of10 completed children, and two for the pending final child. Operation labels are derived from immutable code order, not explicit native operation telemetry.

| Code-derived interval | Observed seconds |
| --- | ---: |
| First10 preflight |6.8801694|
| `platforms` first preflight, through completed capacity plan |44.0796754|
| All11 preflight |50.9598448|
| First10 capture, metadata recheck and deletion |4.9489236|
| `platforms` captured metadata recheck |2.8049990|
| Final platforms removal interval to timeout receipt |0.9068244|

Thus the dominant measured interval is the initial253,339-entry platforms metadata scan. The scan completed; the timeout came after its captured recheck, with removal_pending. The last interval includes predelete guards and exception/finalization overhead; the exact interrupted syscall is not exposed. Do not report44 seconds as rmtree time or infer the time required to finish platforms deletion.

Ten children were fully deleted; platforms was captured and its removal did not complete. SDK/ancestor identities are preserved. Final root free increased9,110,007,808 B, but this is an observed filesystem delta, not an exact per-subtree reclamation receipt. Finally only closes FDs: there is no capture rollback, resume or positive residual-capture removal proof. Public cleanup complete covers only no image/container mutation admitted. No ten-service or production cleanup qualified.

## One capacity plan, only enough freshly verified candidates

1. Read the existing bounded direct-child snapshot, preserve all root/ancestor identities and existing permission/device/mount/type/source guards. Keep64 children,16KiB metadata, depth128 and256MiB memory bounds. Do not recursively open or enumerate unselected children.
2. Use this run's observed `ndk`, `build-tools`, `extras` as an ordering hint, then deterministic remaining names if needed. Names and old bytes never authorize deletion or supply capacity credit. In a fresh runner, stream and validate one candidate at a time and stop expanding the plan when fresh conservative allocated capacity covers the current measured deficit to **20GiB+64MiB**. Before the first mutation, require a complete immutable plan for the selected set, fresh namespaces/identities and sufficient predicted capacity. If no sufficient verified set fits the deadline, fail before deletion.
3. Capture and delete only that selected set using the existing run-owned0700 private capture. Retain captured metadata/identity rechecks, hardlink/owner/device/mount/sticky/type guards and fresh directory completeness. Record elapsed time by candidate and by `preflight`, `capture_recheck`, `delete`, `finalize` as bounded numeric summary fields; retain fixed error codes. Do not duplicate the traversal or add a new framework.
4. Success requires every selected child removed, no pending child, capture absent, SDK/ancestor identity preserved, untouched direct-child identities and remaining namespace exactly equal to the original unselected set, actual root free at least20GiB+64MiB, and enough absolute time for the existing subsequent chain. The current empty-SDK predicate must become this explicit scoped namespace assertion. This is a deliberate reviewed scope change; do not describe all old admission predicates as semantically unchanged.
5. A timeout records the exact active operation/candidate, pending capture and SDK cleanup incomplete. No second deletion/rollback loop extends the deadline, no automatic retry, and no admission based on free bytes alone. Runtime/image cleanup retains its separate scope and cannot overwrite the SDK incomplete state. Ephemeral runner teardown is not counted as controller cleanup evidence.

On the observed image, those three candidates had **49,839 entries**,8,604,323,840 allocated bytes and **8,604,311,552 conservative bytes** after excluding direct directory blocks. They alone predict21,748,285,440 B root free, **206,340,096 B above target**. Their observed preflight intervals sum4.9302886 seconds and capture/recheck/delete intervals sum4.2004872 seconds. This avoids the311,347-entry all-child scan, including platforms'44.08-second first scan. The9.13-second sum is a historical projection, not a guaranteed fresh-run throughput; fresh cold caches, allocation, identities and remaining time must be remeasured.

The hint is useful for scan ordering only; discovering the largest current subtree still requires measuring it. Do not run a second full `du`, assume top-directory `st_blocks` represents subtree size, or trust cached historical bytes. Missing or changed candidates fall back to fresh verification, not guessed reclamation or a privilege repair.

## Time within the existing job

Keep workflow25-minute timeout,24-minute absolute deadline, current capacity-step two-minute timeout and the subsequent **1170-second minimum** unchanged. Replace the unrelated fixed60-second SDK ceiling with one shared capacity deadline derived from those existing budgets:

```text
capacity_started = monotonic time at capacity entry
sdk_end = min(capacity_started + 110,
              existing_absolute_deadline - 1170 - 10)
```

The110-second maximum uses the existing120-second capacity step while reserving10 seconds for final identity/namespace/root checks and durable summary output. It is not an additional110 seconds per candidate, scan or deletion. This run entered capacity with1407 seconds remaining:237 seconds beyond the unchanged1170-second chain reserve, so the existing capacity-step ceiling is the tighter limit. This run's final timeout receipt to completed capacity step was under one second; all post-capacity job finalization took about five seconds. Ten seconds is an explicit bounded finalization margin, not a measured universal guarantee.

All preflight, captured rechecks and deletion share that one absolute alarm; retain before-operation deadline checks. If bootstrap/queue/other work has consumed the reserve, the derived deadline shrinks or fails before mutation. Final admission rechecks the1170-second remaining gate. Do not double acquisition, runtime, cleanup, workflow or account reservations. Do not give each tree another timeout or release unknown ledger reservations. Billing still reserves one25-minute run only after parent authorizes a later launch; no launch is part of this proposal.

## Review/verification before any next launch

Prepare one narrow controller/workflow review, preserving frozen source, image/config identities, zero-spend inputs and safe deletion primitives. Offline synthetic checks must cover sufficient-subset selection with untouched remainder, changing selected or unselected identities/namespaces, misleading historical hints, insufficient verified capacity, operation-specific deadline diagnostics, partial capture/deletion failure with SDK incomplete, and existing external/internal/cycle/dangling symlink/completeness negatives. Use a311,347-entry topology case where relevant, but distinguish synthetic throughput from hosted cold-cache I/O. No full stack or new resource is needed for these checks. Parent gets the complete reviewed method before deciding on another Actions run.
