# CostFlow 2.2.2 Plan Attestation

## Authority

- Plan: `docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`
- Plan SHA-256: `831024E3E63DEBD30CAD48A102887CCBDA7993882691EC832A9B65E1D57A65F0`
- User approval: explicit `PLEASE IMPLEMENT THIS PLAN` on 2026-07-13.
- Exact development base: `f353dc1c0ccbcafdee6474a3076eca16656ee497`
- Base tree: `9da186cc3aee70bcd99009c443979b4a3949f202`
- Status: `ACTIVE_IMPLEMENTATION`

The plan hash is binding. Any change to completion definition, local-authority
boundary, conflict semantics, public endpoints, performance hard gates,
validation scope, release ordering, rollback, or explicit exclusions invalidates
this attestation and requires renewed user approval. Implementation detail may
change only when it preserves every binding outcome and does not widen scope.

## Locked semantics

1. PostgreSQL is the only shared business authority.
2. Ordinary runtime has zero local shared-business read/write/fallback/outbox/
   shared-compute paths.
3. A persistent local cache is allowed only when encrypted, online-validated by
   revision/hash, and never used as authority. Unvalidated/offline means empty
   business state and disabled editing.
4. Current-computer durable business facts and retained history are the one-time
   cutover authority. Cloud-only business rows are tombstoned. Cloud identity,
   access, session, configuration, diagnostics, and release state are preserved.
5. Cloud revisions are field/row/collection scoped; projection revision verifies
   snapshots only. No silent last-write-wins.
6. Realtime collaboration is cell-commit granularity, not keystroke CRDT.
7. Public production traffic uses `api.costflowx.com` with system trust and
   hostname verification; no silent old-IP fallback.
8. Host + Windows Sandbox are the two isolated Windows acceptance contexts and
   must not be described as two physical machines.
9. Three hours is a controlled-candidate milestone, not terminal-release proof.
10. Full Supabase platform role/ACL bare-metal reconstruction remains post-release.

## Release binding rule

Binding clarification approved by the user on 2026-07-14: this tracked file
defines the immutable rule but does not attempt to contain the SHA-1 of the Git
commit that contains itself.  Such a self-reference cannot be represented by a
Git commit without changing that commit's identity.

Terminal release identity is instead recorded in both of these immutable
release-time records:

1. the annotated `v2.2.2` tag, whose target is the final source commit; and
2. the immutable promotion manifest, which repeats the final commit, tree,
   source-archive SHA-256, version, signer and every promoted asset SHA-256.

The annotated tag message must also bind the full-gate JUnit, staging evidence,
promotion manifest, production smoke and post-promote smoke SHA-256 values.
Release tooling must fail closed unless the tag target, manifest source commit,
source tree, source archive, signed artifacts, deployed source and promoted feed
all resolve to the same final commit.  Until those two records exist and every
binding cross-check passes, this document remains `ACTIVE_IMPLEMENTATION` and
the product must not be called the final 2.2.2 release.
