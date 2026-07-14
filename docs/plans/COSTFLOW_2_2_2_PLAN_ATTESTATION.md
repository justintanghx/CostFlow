# CostFlow 2.2.2 Plan Attestation

## Authority

- Plan: `docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`
- Plan SHA-256: `F8BB3A3796BADFC00E5DFB6C22F05757DC5CCA005FCCDD01993B2F4783CB7888`
- User approval: explicit `PLEASE IMPLEMENT THIS PLAN` on 2026-07-13.
- Scope revision approval: explicit pre-release Supabase reconstruction hard gate
  approval on 2026-07-14.
- Public-ingress revision approval: explicit pre-release public 8443 closure
  approval on 2026-07-14.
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
10. Full Supabase platform role/ACL/extension/data reconstruction is a
    pre-release hard gate. It runs only in a disposable local Docker/WSL
    environment bound to the exact Supabase image and matching initialization
    chain, never against production and never by deleting or rebuilding real
    user accounts. It must wait for the final database instance to be stably
    healthy and prove roles/ACL, auth/storage/graphql/cron/net, RLS,
    `costflow_business NOLOGIN`, 43 business tables, account UUID/MFA,
    permissions, counts and hashes before cleanup. Any unproved provenance,
    restore, permission or parity boundary stops release.
11. 2.2.2 has no public 8443 transition period. After every
    `api.costflowx.com` entry passes smoke and a bounded recent access-log audit
    proves no external 8443 dependency, release must close only the public 8443
    ingress while leaving internal container communication unchanged. A
    verifiable reopen procedure must exist, and the gate must prove the old
    public entry unreachable and the new domain entries healthy. Missing
    dependency, rollback or reachability evidence stops release.

## Release binding rule

Binding clarification approved by the user on 2026-07-14: this tracked file
defines the immutable rule but does not attempt to contain the SHA-1 of the Git
commit that contains itself.  Such a self-reference cannot be represented by a
Git commit without changing that commit's identity.

Terminal release identity is instead recorded in immutable release-time
records.  The immutable promotion manifest is a two-file protocol: the terminal manifest
never rewrites the prepared manifest and records the prepared file's SHA-256.

The sequence is:

1. a prepared manifest binds the final commit/tree/source archive, full gate,
   staging, signed GUI build, deployed source and production smoke, and defines
   the feed-last upload order;
2. versioned assets are uploaded and verified, with `releases.win.json` last;
3. update verification and post-promote smoke complete, `main` is fast-forwarded,
   and the annotated `v2.2.2` tag is created; and
4. a new terminal manifest binds the unchanged prepared-manifest SHA-256,
   post-promote evidence, `main` and annotated tag to the same final identity.

Every prepared and post-promote evidence input uses the machine-readable
`costflow.release_evidence.v1` schema with `terminal_status=passed`, `ready=true`
and the exact final commit/tree/source-archive binding. Placeholder JSON,
cross-commit evidence and changed evidence files fail closed. Each envelope
also binds and re-hashes at least one underlying machine result (for example
the full-gate JUnit or staging verdict); the envelope alone is not proof.

The two terminal identity anchors are:

1. the annotated `v2.2.2` tag, whose target is the final source commit; and
2. the immutable terminal promotion manifest, which repeats the final commit,
   tree, source-archive SHA-256, version, signer, prepared-manifest SHA-256 and
   every promoted asset and terminal evidence SHA-256.

The annotated tag message must also bind the full-gate JUnit, staging evidence,
prepared-manifest, signed GUI/deployed-source, production smoke, promoted asset
and post-promote smoke SHA-256 values.
Release tooling must fail closed unless the tag target, manifest source commit,
source tree, source archive, signed artifacts, deployed source and promoted feed
all resolve to the same final commit.  Until those two records exist and every
binding cross-check passes, this document remains `ACTIVE_IMPLEMENTATION` and
the product must not be called the final 2.2.2 release.
