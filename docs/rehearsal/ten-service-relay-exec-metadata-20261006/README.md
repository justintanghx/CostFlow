# Relay exec metadata race closed on the logging repair candidate

The prior K `d868ef549b90d55c7c16aaec3d6294e790e2ce2f` is superseded as a
dispatch candidate. Its retained relay failure is not dismissed by the single
passing recheck. C independently observed a live child with unchanged creation
time and simultaneously empty `/proc` argv and owner marker; the same identity
was complete 1 ms later. The parent forwarded the full reviewed patch, whose
SHA-256 was verified as
`b3f425a73f93d0888b61829f1d041c4378e7d30bb8246bf9b7088534eeb0d415`.

That exact patch adds twelve lines to `OwnedStack.owned_loopback_port` after
the child is registered. It waits only while argv and the owner marker are both
empty, for at most one second and no later than the existing owner deadline.
Exit and creation-time guards run during the wait. Partial metadata or foreign
identity is rejected immediately; `AccessDenied` remains uncaught. The retained
`verify_relays` identity, owned endpoint, listener checks and cleanup methods
are unchanged. There is no general retry or readiness framework.

## Sealed candidate

- S: `f350e35bc60ebcf440fa103e14789b09b71e0a0a`
- T: `e186e6663ac335da14c78097587bcac6621428fa`
- K: published preparation-branch completion; the commit cannot self-embed.
- Branch: `prep/cloud-ten-local-log-diagnostics-20261006`
- Helper SHA-256:
  `d2d6906fd4f546672639e480a0684f4530783c6cc5c9ff41a9632a6d50b78f09`
- Construction controller SHA-256:
  `87903e5dc392e61be8395b466b7a81d6d3793560b2ac8d04c6c4d5322a3da260`

S changes exactly the helper and C's 87-line, ten-case regression file relative
to the prior K. K's only additional code change is its immutable S/T tuple.
The `compress=false` repair, `16k/max-file=1` bounds, sanitized 1024-character
Docker/State.Error diagnostics and recovery reduction from the prior candidate
remain unchanged. So do image pins, shipping argv, resource budgets, PG/migration
safeguards, workflow and canonical inventory-only tool.

## Verification

- C regressions before the patch: 3 failed, 7 passed; after: all 10 passed.
- Retained 232 source cases plus the ten regressions: **242 passed**, zero
  failures, errors or skips, in 82.93 seconds of pytest wall time.
- **50 consecutive real relay fixtures passed** in 2.89 seconds. Each uses the
  retained actual child and loopback socket to check raw bytes, half-close,
  identity/listener verification, destination drift rejection and owned cleanup.
  The repetition ran under a 60-second bound with a 5-second kill reserve; it
  made no Docker, HTTP, PG or server calls.
- Construction binding plus logging and relay regressions: **60 passed**, zero
  failures, errors or skips. Ruff passed.
- The earlier cached Ubuntu `/bin/true` logging pair was not repeated. Its
  bounded positive/negative evidence and limitations remain in the preceding
  [logging repair packet](../ten-service-local-log-diagnostics-20261006/README.md).

The old failed JUnit and the old packet remain historical evidence. The current
source aggregate has an uninterrupted clean pass; it does not rely on replacing
a failed case with a single passing rerun.

Exact Supabase/helper image execution, PG startup, the complete ten-service
window and production recovery remain unqualified. The new S/T/K binding still
requires independent review and a later exact cloud run with fresh owner budget
evidence. Nothing here authorizes or starts that run. No Actions, production
access, credentials, paid resources, integration/main mutation or full product
gate occurred. Python 3.13.7, saved clean e7a82530 and five worktrees are preserved.

Inspect `C-reviewed.patch`, the before/after, source, native and construction
JUnit files, `candidate-bindings.json`, `validation.json` and `review-handoff.json`.
Scratch evidence expires after seven days; published evidence follows the
repository lifecycle policy.
