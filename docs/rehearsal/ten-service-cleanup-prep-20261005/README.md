# Whole wrapper cleanup review

Branch `prep/cloud-ten-cleanup-20261005`, parent
`ff1d62e24aefba6628045578da85ff3fa3c32a06`. Source for the two-checkout manual
workflow stays that published CPU-fixed commit, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`; construction commit/tree are reported
after publication. No main/product change, registration, dispatch or server call.

The wrapper now includes registered new base images in its child-to-parent
deletion graph. Baseline IDs and foreign image/container/reference users
protect shared ancestors. All removals are literal IDs, `--no-prune`, without
force, with fresh owner/reference readback. Private journals record the actual
plan. Unknown ownership, concurrent reference conflicts and incomplete pulls
remain incomplete. Build tag collisions cannot overwrite a previous image.
The null-Labels metadata format was corrected against the actual cached PG
image; only selected identity/parent/reference/owner fields are read, never Env.

Cleanup has its own0.5s resource sampler from entry through final inventory.
Faults latch while bounded release/readback continues. Root>=8GiB, effective
memory>=1GiB, added peak<=1GiB, clock order and gaps<=2.1s remain required.
Core/outer recovery share one<=90s/absolute deadline. TERM/KILL/reap gets an
explicit4s command margin; sampler shutdown is checked. All failures retain
`cleanup_incomplete`; no image absence or retry masks a resource failure.
Late controller/journal exceptions, pending signals, an unqualified runtime
result or a cleanup exception cannot promote a run. Missing journals cannot
certify closure, and repeated recovery tolerates a positively absent owned
directory while preserving earlier resource errors.

| Path | Verification / failure terminal |
| --- | --- |
| Manual authority, source/tree, CPU hierarchy | Retained typed input, source, affinity/root/ancestor and pre-pull rejection cases |
| Pull before/after ambiguous completion | Complete graph cleanup; partial backend transfer stays unverified |
| Cached/base/build/reference ownership | Exact IDs, foreign refs and ancestry model tests; collision before overwrite |
| Helpers, archive, build, post-PG/runtime readbacks | Real controller orchestration fixtures close resources and fail visibly |
| Runtime/oracle exception, failed/unqualified result | Cleanup always executes; qualification false |
| Late journal error, pending signal, cleanup exception | No success promotion; handlers restored; bounded diagnostics |
| Resource floor, missing readback, cadence/clock, deadline | Fault latches; `cleanup_incomplete`, even when images are gone |
| Always recovery, second retry, missing journal | Shared live sampler/deadline; prior faults retained; never qualification |
| TERM-ignoring local CLI child | Real owned ELF process is killed/reaped within6s, sampler covers it |
| Tiny real Docker ancestry and shared layers | Two actual local cases, no registry or running containers; original baseline restored |

[Focused JUnit](focused-junit.xml) covers174passed/40deselected:31new cleanup
cases,28retained cloud cases,27CPU cases and88retained ten-service cases.
Controller protocol/provider functions and capacity inputs are explicit models;
these tests cannot establish native ten-service qualification. No full provider
gate or historical qualified run was repeated. Ruff/compile/YAML checks passed.

[Actual fixture evidence](native-evidence.json) comes from
[the explicit tiny fixture](../../../tests/ten_service_cloud_cleanup_fixture.py).
It imports8synthetic bytes, performs metadata-only, no-network builds on the
existing vfs daemon and invokes the actual wrapper cleanup. Baseline includes
the original six images and one temporary shared fixture ancestor. The closed
case removes five new images (12→7); the foreign-child case removes four while
preserving the acquired base and foreign child (13→9). Image IDs/parents,
shared RootFS layers, per-case before/after and all deletion flags are recorded.
The fixture's own literal teardown then restores the original six-image,
zero-container/volume and unchanged-network baseline. All image removals use
`--no-prune` without force; no registry requests occurred.

The first tiny attempt exposed null-Labels formatting and restored the original
baseline through its attested literal teardown. The corrected small fixture
passed both cases. The current local cgroup mount hides memory ancestors:
the actual sampler records unknown effective memory and correctly reports
`cleanup_incomplete` in both cases. The image closure/protection oracle passed;
full resource admission and native ten-service qualification did not pass and
are not claimed. Runtime/TLS/SQL/worker oracles await the separately admitted
hosted job. No production data, credential, grant, key, paid resource or extra
destination was used. Saved e7a82530/native3.13.7 remain unchanged.

[Budget/registration](../../../deployment/server-reference/TEN_SERVICE_MANUAL_WORKFLOW.md)
retains the25minute job, actual13GiB admission/8GiB reserve, one-day<=64KiB
public evidence and current included allowance requirement. Integration owns
the approved main registration route avoiding ordinary product CI; this prep
does not solve it by skipping or disabling checks. Owned local test output
expires2026-10-12; no broad filesystem cleanup was performed.
