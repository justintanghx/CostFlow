# Complete visible CPU hierarchy gate

Independent branch `prep/cloud-ten-cpu-hierarchy-20261005`, parent construction
`d99d893b8b163b76995870a37d722a81eb7c1ee7`. Commit/tree are reported after remote
publication. Select this corrected immutable commit/tree as the source and
construction inputs; the old ad1f source cannot pass the new wrapper API gate.
No default-branch registration or Actions dispatch was performed.

The retained observer previously skipped `cpu.max` at the visible mount root.
For `0::/`, the loop read no quota, so a one-CPU limit could be treated as
multiple CPUs. The shared reader now reads leaf, every ancestor and root,
combines the quota minimum with actual process affinity and Docker's upper
bound, and never substitutes host CPU count for a verified hierarchy.
Root quotas are measured even when the current group is `/`. Their presence
identifies a namespace/bind view with unverifiable hidden ancestors, so that
view remains inadmissible. An initial root without `cpu.max` requires its CPU
controller. Missing, malformed, unreadable or misbound controls fail closed.
The cloud wrapper uses the same reader before its first image pull; subsequent
acquisition and runtime use the corrected retained observer.

[Focused JUnit](focused-junit.xml):143passed/40deselected. This includes27new
CPU cases,28retained cloud-controller cases and88retained ten-service cases.
Actual small cgroup-file fixtures prove the one-CPU root and tighter ancestor
minimum, complete-root controller handling, malformed/unknown hierarchies,
observer-to-admission rejection, pre-pull wrapper rejection and refusal of the
legacy source API. A real child restricts only its own affinity to one CPU and
returns1000millicores despite the supplied64CPU upper bound. No real cgroup or
Docker daemon is mutated. Unrelated resource readbacks are explicit fixtures;
these tests cannot qualify a native ten-service run.

The first test attempt used the current `/tmp` tmpfs and the retained runtime
fixture correctly failed its same-filesystem check. The final owned test root
is on `/workspace`, which satisfies that existing guard; no assertion or
runtime gate was weakened. Ruff, compile and diff checks passed. No full or
native provider gate was rerun and no dependency was installed.

[Live readback](live-cpu-readback.json) reads only this execution environment:
the mount root is `/..`, local root quota is400000/100000 and affinity has5CPUs.
The reader correctly blocks the unverified hierarchy. It neither infers usable
capacity from those counts nor establishes GitHub/Lighthouse capacity.

The [manual workflow budget/registration](../../../deployment/server-reference/TEN_SERVICE_MANUAL_WORKFLOW.md)
still requires actual13GiB admission,8GiB reserve and25minute job bounds with
fresh included allowance. The integration owner's approved registration route
that avoids ordinary product CI is a separate unresolved blocker. No skip,
bypass, main/product change, production call or Actions run occurred here.
Saved e7a82530 and native Python3.13.7 remain unchanged. Native ten-service and
production recovery qualification remain false. Owned test output expires
2026-10-12; no broad cleanup was performed.
