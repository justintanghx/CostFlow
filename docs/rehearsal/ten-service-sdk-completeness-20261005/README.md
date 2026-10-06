# Minimal SDK completeness repair after C's blocking review

Branch prep/cloud-ten-sdk-completeness-20261005, based on
9f47708671aba4572706bf1a7984752e44ca2813/tree
ee5641d7f6993ad7eefb599b084f401be627f525. **Old9f is blocked and must not be
dispatched.** Parent relayed C's exact three-line repair and two real owned-file
regressions; no C-thread files or shared workspace were assumed/read.
C's blocking-review evidence SHA256 is parent-reported
594c84d9b8f2a0b04125b765a41a1ad1982c938c616c990b9dc51e2f9e506331.
It is provenance, not approval of this new candidate.

## Cause and minimal correction

The pinned Python3.13.7 fwalk catches DirEntry.is_dir classification errors and
can omit a directory without invoking onerror. Two scans can omit the same
subtree, match short capacity aggregates and then allow stdlib rmtree to remove
an unchecked payload. The original successful-shape tests did not establish
completeness under this failure.

[C's original patch](c-minimal-completeness-repair.patch) independently enumerates
each yielded directory and compares its current names with the names returned
by fwalk. The exact received check and both original regression phases are
incorporated. They passed locally before the supplementary correction.

Local pinned-stdlib inspection and four further owned probes found two quiet
paths not covered by name equality alone: a real directory classified into the
file list, and the stdlib inode comparison returning without yielding a subtree.
With only C's three lines, the two preflight probes did not refuse and removed
unchecked synthetic contents; the two capture probes were already stopped by
the capacity-difference guard. No production/installed SDK was involved.

The final controller adds only11 lines relative to9f. Two integer counters bind
the number of actual no-follow directories discovered to the number yielded;
the per-directory ephemeral name set prunes symlink entries from recursion.
The received independent enumeration check remains exact. All omission paths
return fixed sdk_scan_directory_incomplete before accepting the scan.
There is no per-leaf identity/hash map, whole-tree FD list or new framework.

Roots/direct candidates, owner/GID/device/type/hardlink/sticky/write-search,
mount/capture/ancestor identities, captured capacity recheck, fixed unused-SDK
source proof, natural permissions and FD-safe stdlib deletion remain intact.
Resource/admission limits and all other controller functions are byte-identical
to9f:256MiB SDK address space,60s alarm,128depth,64 direct children,
16KiB metadata/2KiB reserve,8GiB floor and actual20GiB+64MiB readback.
Workflow/eight inputs/actions/permissions, canonical inventory tool, frozen
source/runtime/images/migrations/CPU/cleanup/planner remain unchanged.

## Final offline evidence

Final focused suite: **303passed,40deselected,0skipped**; Ruff/whitespace pass.
[focused-junit.xml](focused-junit.xml) is the executed final suite.
Its six real-file negative cases cover C's classification error, false directory
classification and silent identity skip in both preflight and capture. Every
case refuses with the fixed incomplete reason, removes0 and preserves payload.
The earlier additional-probe failures were deliberate reproduction on the C-only
repair and were fixed before the final suite.

[native-scale.json](native-scale.json) is extracted from the final JUnit:

| Owned native shape | Entries | Peak FD | Peak RSS | Cleanup time | Result |
|---|---:|---:|---:|---:|---|
|wide|2050|10|19419136B|0.091s|all owned contents removed|
|actual_eleven_large|99482|10|26669056B|1.322s|all owned contents removed|
|depth128|130|137|19087360B|0.015s|all owned contents removed|
|depth129|unfinished|136|18960384B|0.005s|sdk_scan_depth_bound|

All scale subprocesses were UID1000 with kernel256MiB address-space/256FD limits
and60s alarm, root/ancestor identities and outside targets preserved, final FD
count back at baseline. Capacity admission is explicitly modeled. Fixture names
match the actual11-item SDK snapshot and its verified58,008-entry prefix; neither
real installed-SDK permission/reclamation nor full hosted ten-service qualification
is claimed by these fixtures.

## Handoff and limits

New candidate requires the parent's independent review. C's old blocking review
and repaired-copy result are not new-ref approval. No dispatch, retry, server,
production credential/data access, permission repair, grant/key/storage/paid
resource or main/integration mutation occurs here. The existing workflow's two
/srv sudo-install operations are unchanged; SDK code adds no privilege.

Any future owner trial requires fresh official unified-budget evidence;17:18's
full-ceiling entry window has passed. Actual run37350993621 remains a capacity
failure with0 SDK deletion and skipped ten-service acquisition/runtime:
[original readback](../ten-service-run37350993621-readback-20261005/README.md).
Native hosted ten-service/SQL/TLS/restore/cleanup and production recovery remain
unqualified. Saved e7a82530/Python3.13.7 and five worktrees are preserved.

[validation.json](validation.json) binds C provenance, received patch, final code,
exact negative/scale test cases and unchanged resource/source files. New ordinary
test/temp output expires2026-10-12; no broad cleanup authority is implied.
