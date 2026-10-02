# DEFAULT bundle read profile — 2026-10-01

## Construction-time canonical admission review

A later read-only architecture review rejected a narrow construction-time
admission certificate for DEFAULT rows. Its intended benefit was to reuse the
64KiB/4096-node bound across the three required snapshot hashes, while keeping
all three hashes and both ordered FLOW hashes. The existing row representation
does not support that certificate safely: `FlowValueDict` and `FlowValueList`
subclass mutable builtins, whose base mutators bypass their overridden methods;
`freeze_flow_value` accepts existing instances; `FlowEditBindings` expands
logical descriptors from backing tuples; and the bundle passes a mutable row
list and payload between the reader, runtime and view boundaries. A certificate
could become stale and admit an oversized `encoder.encode` allocation even if a
later hash rejects the changed content. A private certificate alone does not
solve ownership.

Truly immutable composed rows would require reviewed changes to consumers and
canonical encoding, because current view validation requires a list of dict
rows and dict edit descriptors. No narrow product implementation or alternating
benchmark was justified, and no new benchmark was run. A future proposal must
first prove private construction, no mutable aliases or stale metadata, exact
logical descriptor expansion and canonical bytes, bounded allocation, and safe
fallback for unknown, mutable and deserialized values. Cancellation must still
return no candidate, and every existing hash, authority check and manual-cell
concurrency rule must remain. Only after that proof should paired full-path
1.5k/45k timing include construction cost, with at least 20% median improvement,
consistent pairs and no material memory regression before retaining a change.

Measure cache activation separately next. The existing 33-second figure stops
before normal cache activation, whose DEFAULT page compaction currently performs
an `INSERT OR IGNORE` and a `SELECT` per row (about 90,000 statements at 45k),
then serializes and protects the stored page. This is code-level accounting,
not a measured runtime or a promise of a cache optimization. No cache work was
changed in this review.

No product optimization was accepted. Product files, clean-start instructions,
verified foundation, and previous rejected CPU optimization remain unchanged.
The initial profile ran after product source
`a32b1b99c91da55323f38f2711ade2e0c3400616`. The 45k report records
the later local harness checkpoint `b3641290c8a0dd895ad40a5d27d52f4f19199131`;
all measured product-file hashes remained unchanged. This is not full
cloud/release qualification. No push, GitHub CI, registry pull, paid resource
or production operation occurred in this profiling batch.

## Current 45k local result and transport scope

The repository-owned small-stack workload now requests both explicitly named
paths for each of two independent observers: `compatibility-json` and
`default-bundle-v6`. The DEFAULT adapter enables bundles, row profiles, grouped
edits and structure aliases, with root negotiation off. It uses the owned real
HTTP client and calls `fetch_snapshot_manifest`, `fetch_snapshot`, runtime
`_verify_snapshot` and view `validate_view_snapshot`. Each read retains exact
row identity, amounts, manual notes and amounts, then compares its full payload,
revision and content hash to the first observer. Coverage records requested,
attempted and completed reads separately; DEFAULT is marked verified only after
both DEFAULT reads and all cross-path comparisons succeed. The in-process native
workload explicitly records that it ran the compatibility path only.

Four focused tests passed over an actual isolated 127.0.0.1 HTTP server using
the shipping v6 encoder and client. The tests check both paths and two actors,
row identities, amounts, manual-note data, revisions and edit descriptors. A
modified amount with recomputed gzip/body digest is rejected by authoritative
hash checks; a mismatched manifest revision is rejected; cancellation of a
stalled DEFAULT transfer returns no candidate and leaves a second reader able
to complete. These are local transport-contract checks. No Docker/PG smoke or
remote DEFAULT qualification was executed on the modified harness.
Together with the retained network cancellation tests, 11 focused cases passed
on this local harness revision.

The new representative 45,000-row corpus exercises DEFAULT v6 and the
production `snapshot_canonical.v1` path. It was built from shipping row
authority and presentation helpers; it is not the missing historical production
payload or the 30,000-source/45,000-leaf business distribution. Three
repetitions per stage without cProfile, with a 20ms RSS sampler, yielded:

| Operation | Median seconds |
|---|---:|
| Bundle read + runtime verification + view validation | 33.00 |
| Reader with integrity checks | 13.27 |
| Runtime verification | 5.73 |
| View validation with integrity checks | 10.32 |
| Strict JSON frame decode | 3.78 |
| Row validation and normalization | 2.49 |
| Representative row/value/edit-descriptor copy probe | 3.62 |
| Bounded per-row size probe | 3.49 |
| One canonical snapshot encoding | 5.68 |
| One full canonical snapshot hash | 5.61 |
| SHA256 of already encoded snapshot bytes | 0.11 |

The probes overlap and must not be summed. A focused cProfile run records
45,023 size-probe calls and 630,000 lazy edit-binding expansions for one
canonical traversal. Those instrumented function seconds are not a wall-time
savings estimate. Compressed v6 wire was 3,646,837 bytes and decoded frames
47,568,821 bytes. The harness also retained 180,839,195 preencoded canonical
bytes outside product timing. Maximum sampled process RSS was 1,666,334,720
bytes, including raw fixture, decoded oracle and retained buffers. It neither
measures incremental production-client memory alone nor establishes a 4GB
machine qualification. See
`/workspace/costflow-bundle-profile-20261001/default-45k/profile.json`
for all wall/CPU samples, stage RSS observations, source hashes, failure checks
and the focused profile.

One new design was tested outside product files: materialize edit descriptors
only within an admitted, bounded fact, then discard the fact after encoding.
Independent review found no obvious bound or override-precedence violation;
negatives covered oversized backing mappings, hidden overridden fields,
cycles, subclasses, Unicode escaping, numeric keys, float edges, exact bytes
and immutable source identity. Three alternating 45k canonical-hash pairs
returned **5.505s baseline versus 7.873s candidate** (43% slower). Reject this
design. The earlier unsafe frozen-dictionary shortcut and its weak corrected
variant also remain rejected. Product canonical code and every hash/guard are
unchanged.
The prototype, negatives and paired measurements are retained locally under
`/workspace/costflow-bundle-profile-20261001/owned_fact_experiment.py`,
`owned-fact-negatives.json` and `owned-fact-45k.json`.

The measured root cause is repeated bounded traversal and descriptor expansion
at distinct trust boundaries, with serialization much costlier than digesting
preencoded bytes. A future proposal needs a new bounded streaming data flow that
keeps exact canonical bytes and performs every reader, runtime and view check;
there is no accepted optimization in this batch. A later Docker smoke would
first target the modified dual-path harness at 1k under separate authorization,
then any 30k qualification requires its own capacity and cost plan. The prior
successful foundation run exercised compatibility observers only.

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
The first harness pass constructed1500 deterministic rows with shipping authority
and presentation normalization, different revisions, signed decimal-string
amounts, Unicode manual-note payloads and real edit descriptors. Test reference
carrier metadata/financial summary setup runs before measurement; it is not a
production-distribution fixture or a financial transaction qualification.

From a checkout with the Python3.13.7 locked environment described in
`docs/CLOUD_PERFORMANCE_FOUNDATION.md`, set `costflow_profile_venv` to that
new or existing virtual environment's absolute path:

```bash
timeout --signal=TERM --kill-after=10s 120s \
  "$costflow_profile_venv/bin/python" -m scripts.profile_flow_bundle \
  --rows 1500 --repeats 3 --output /tmp/costflow-bundle-profile-NEW
```

Use a new output. Supported bounded sizes are100/1500/4500/45000; repetitions3/5/7,
but45k requires three samples and `--profile-target canonical`. Example:

```bash
timeout --signal=TERM --kill-after=10s 420s \
  "$costflow_profile_venv/bin/python" -m scripts.profile_flow_bundle \
  --rows 45000 --repeats 3 --profile-target canonical \
  --output /tmp/costflow-bundle-profile-NEW-45k
```
The profiler itself has no HTTP, database or Docker calls. The separate loopback
contract tests exercise actual HTTP. The setup requires the same locked development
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
key accounting. Cryptographic SHA256 itself is small. A future design would need to reduce traversal/allocation while producing
byte-for-byte identical canonical data and retaining64KiB chunk/node limits,
cycle/unsupported-value rejection and every existing trust-boundary hash. No speculative persistent
cache, root-protocol switch or removal of duplicate verification is authorized
by this finding. The bounded materialization design just measured is not that improvement.

No remote qualification is necessary for a rejected product experiment. After
an accepted future product change, the precise first remote target should be
one Linux PG15.8 initialized1000-source/1500-leaf/four-editor run with both
observer adapters explicitly using DEFAULT bundle/profiles/edit-groups/aliases,
root negotiation off, plus runtime verification and view validation. The earlier successful foundation source omitted these flags, so its HTTP run
remains prerequisite infrastructure evidence rather than DEFAULT bundle-network
qualification. The modified local harness has not yet run against that stack. Preserve100/1000-row changes, both observers,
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
