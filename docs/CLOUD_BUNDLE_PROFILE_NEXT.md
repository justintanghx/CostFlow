# DEFAULT bundle read profile — 2026-10-01

No product optimization was accepted. Product files, clean-start instructions,
verified foundation, and previous rejected CPU optimization remain unchanged.
This is local profiling on product source
`a32b1b99c91da55323f38f2711ade2e0c3400616`, not full cloud/release qualification.
No push, GitHub CI, registry pull, paid resource or production operation occurred.

## Actual path and bounded reproduction

`build_cloud_runtime` enables complete bundles, profiles, grouped edits and
structure aliases: `normalized-row-arrays.v6`. It leaves root negotiation off,
so DEFAULT uses `snapshot_canonical.v1`; this is not compatibility JSON or an
experimental bucket-root read. The profiled path is shipping `read_flow_bundle`
→ independently fetched preference attachment → runtime `_verify_snapshot`
→ `validate_view_snapshot`. It excludes network/cache/UI latency. Profile callers
confirm three full snapshot canonical hashes (one per boundary) and two ordered
33-field FLOW hashes (reader and view validator). These are distinct contracts;
none is waived, reused as authority, or replaced by a cache.

The referenced historical45k payload directory is absent in this environment.
The harness instead constructs1500 deterministic rows with shipping authority
and presentation normalization, different revisions, signed decimal-string
amounts, Unicode manual-note payloads and real edit descriptors. Test reference
carrier metadata/financial summary setup runs before measurement; it is not a
production-distribution fixture or a financial transaction qualification.

From this checkout, with the existing Python3.13.7 locked environment:

```bash
timeout --signal=TERM --kill-after=10s 120s \
  /workspace/qualification-venv/bin/python -m scripts.profile_flow_bundle \
  --rows 1500 --repeats 3 --output /tmp/costflow-bundle-profile-NEW
```

Use a new output. Supported bounded sizes are100/1500/4500; repetitions3/5/7.
No HTTP, database or Docker runs. The setup requires the same locked development
packages plus checked-in test carrier helper; no GUI instance is started.

## Measured costs

Final1500-row local run: three uninstrumented samples per stage; seconds below
are medians. Isolated probes overlap and **must not be summed**. In particular,
row normalization already includes copying and validation; the separate copy
probe isolates representative allocation work, not an additive product stage.

| Operation | Seconds |
|---|---:|
| Read + runtime verification + view validation |0.81390|
| Reader, including integrity checks |0.35348|
| Runtime verification |0.17777|
| View validation, including integrity checks |0.26806|
| Strict JSON frame decode |0.02590|
| Gzip decode |0.00416|
| Freeze and column packing probe |0.05577|
| Shallow row/value/edit-descriptor copy probe |0.02575|
| Row validation and normalization |0.04376|
| One ordered33-field FLOW canonical hash |0.03585|
| One full canonical snapshot hash |0.18077|
| Canonical snapshot encoding without digest |0.16983|
| Bounded per-row size probe |0.10738|
| SHA256 of already encoded snapshot bytes |0.00340|

Harness equality/identity/amount/note/revision/edit-descriptor assertions are
outside product timing: median0.04551s. Full payload equality also verifies
footer and presentation metadata. Encoded bundle132412 bytes, decoded1565133
bytes. Content hash:
`40e16b6a40000ccb3d0eb5df811e2053508f850d31af89d715c7d19f62972f6c`.
33-field full-content hash:
`512e00861f44f75e0dc6c58acb0aec0966a0908c652896cff735ac4e42adab61`.

A separate cProfile invocation records4570 size-probe calls,3000 canonical FLOW
row serializations and94626 lazy edit-binding expansions. Size probing has the
largest profiled own cost. Instrumentation magnifies Python traversal costs;
its seconds are not recoverable wall-time estimates. Raw wall/CPU samples,
caller attribution, function counts and product source hashes are retained in
`/workspace/costflow-bundle-profile-20261001/final-1500/profile.json` and
`product.prof`. Earlier complete five-sample run measured0.86680s overall;
first three-sample run0.94282s. These variations prohibit precise speed promises.

## Evaluated candidate and correctness

An external runtime-only experiment admitted exact `FlowValueDict` into native
dictionary bulk key-size accounting. `FlowEditBindings` and custom subclasses
kept their existing virtual `items()` behavior. Independent review found the
first experiment could incorrectly admit a129-entry frozen dictionary with
1.29MB of values through the flat fallback. That unsafe experiment was never
applied to product files. Its evidence remains retained.

The corrected experiment preserves False on frozen-dictionary node overflow.
Five alternating1500 pairs:0.88402s baseline vs0.75770s candidate median (14.3%
reduction, but one pair regressed). Five4500 pairs:2.68968s vs2.60300s (3.2%
reduction, two pairs regressed). The benefit is insufficiently reproducible;
**reject the product change**. Independent review agrees.

Corrected experimental bounds checks passed huge/nested/cyclic values, Unicode
and escape-heavy strings, shared aliases, numeric canonical/noncanonical keys,
and custom subclass iteration. Existing `tests/test_flow_bundle.py` passed all
208 cases in12.24s, including strict corruption, alias detachment and immutable
values. Harness negatives reject truncated/trailing/corrupt gzip, negotiated
version mismatch and a modified post-read payload; cancellation propagates
without returning a candidate. Reviewer independently ran the100-row harness
successfully. These local checks do not prove real financial writes, HTTP
cancellation, Windows GUI, whole-machine4GB or30k performance.

## Exact next factor and later qualification

Target the repeated **bounded size-probe and canonical encoding traversal**,
especially expansion of identical static edit-descriptor structure and per-row
key accounting. Cryptographic SHA256 itself is small. A next local experiment
should reduce traversal/allocation while producing byte-for-byte identical
canonical data and retaining64KiB chunk/node limits, cycle/unsupported-value
rejection and every existing trust-boundary hash. No speculative persistent
cache, root-protocol switch or removal of duplicate verification is authorized
by this finding. Use the same alternating1500/4500 workload and negatives before
accepting any algorithmic change.

No remote qualification is necessary for a rejected product experiment. After
an accepted future product change, the precise first remote target should be
one Linux PG15.8 initialized1000-source/1500-leaf/four-editor run with both
observer adapters explicitly using DEFAULT bundle/profiles/edit-groups/aliases,
root negotiation off, plus runtime verification and view validation. Current
foundation observer constructors omit these flags, so the retained successful
small-stack HTTP run is prerequisite infrastructure evidence, not DEFAULT
bundle-network qualification. Preserve100/1000-row changes, both observers,
manual-note/amount assertions, all four bootstrap types, failure/OCC/replay
checks and owned teardown. Do not silently substitute its compatibility route.

Any later job needs separate explicit CI/spending approval and a source-bound
entry. A45-minute Linux ceiling costs at most$0.270 compute; with the existing
maximum artifact reserve and$0.50 buffer the cumulative estimate is$1.86198/$2.
Retain artifacts seven days, at most32MiB raw/31MiB archive. This ceiling is an
operational bound, not a new runtime prediction. Full30000-source/45000-leaf
qualification remains separate: the retained90-minute workload ceiling alone
would exhaust current headroom after the buffer, before setup. Do not project
microbench timing onto it or call partial/timed-out coverage complete. No job
was created or launched.

Ordinary local profiling evidence expires after seven days. Preserve failed
experiments and exact ownership; no broad cleanup or Docker pruning. Actual
billing remains unknown and the ledger is unchanged.
