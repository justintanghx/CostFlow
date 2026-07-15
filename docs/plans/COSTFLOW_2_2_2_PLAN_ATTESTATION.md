# CostFlow 2.2.2 Plan Attestation

## Authority

- Plan: `docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`
- Plan SHA-256: `4A69DCF421D00E0387190D4CCEAF8DE8A34A371DCCDD789481427455414EDB97`
- User approval: explicit `PLEASE IMPLEMENT THIS PLAN` on 2026-07-13.
- Recovery revision approval: application-level restore remains a release hard
  gate; full Supabase platform bare-metal reconstruction is deferred to an
  independent post-release platform DR activity.
- Public-ingress revision approval: explicit pre-release public 8443 closure
  approval on 2026-07-14.
- Public-ingress policy revision: the user explicitly confirmed no real users
  since 2.2.0, no legacy compatibility need and no known external dependency;
  therefore no 24-hour log-audit gate applies. Real public-runner and Tencent
  provider/tool/readback/reopen evidence remains mandatory.
- Performance-authority revision approval: on 2026-07-14 the user made
  immutable fingerprint-bound projections, dependency-scoped incremental
  recompute, production/2x full-scale parity, strict edit/view latency,
  query-plan evidence and set-based bulk writes release hard gates.
- Exact development base: `f353dc1c0ccbcafdee6474a3076eca16656ee497`
- Base tree: `9da186cc3aee70bcd99009c443979b4a3949f202`
- Status: `ACTIVE_IMPLEMENTATION`

The plan hash is the canonical UTF-8 logical-text SHA-256 defined by the plan:
an optional BOM is removed and only CRLF/CR line endings normalize to LF. All
other characters, whitespace, ordering and content remain binding. Any change
to completion definition, local-authority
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
   cutover authority. Its `flow_transactions` authority is exactly 30,141 active
   records (`speed_lark=24,295`, `ramp=3,076`, `payment_lark=2,770`); the source
   table has no deletion field, so all three source groups are active-upserted
   and only cloud-only rows may be tombstoned. The four explicitly enumerated
   Golden fixture records are excluded from production parity and cleaned after
   acceptance, and fixture imports may not reuse real source keys. Cloud identity,
   access, session, configuration, diagnostics, and release state are preserved.
5. Cloud revisions are field/row/collection scoped; projection revision verifies
   snapshots only. No silent last-write-wins.
6. Realtime collaboration is cell-commit granularity, not keystroke CRDT.
7. Public production traffic uses `api.costflowx.com` with system trust and
   hostname verification; no silent old-IP fallback.
8. Host + Windows Sandbox are the two isolated Windows acceptance contexts and
   must not be described as two physical machines.
9. Three hours is a controlled-candidate milestone, not terminal-release proof.
10. The pre-release application recovery gate proves the restored CostFlow
    business database, 43 tables, CostFlow roles/RLS, UUID/MFA associations,
    permissions, ledger, counts/hashes and production rollback without touching
    production identities. For 2.2.2 the existing Business API role remains
    `costflow_business LOGIN` and must be proven `NOSUPERUSER`, `NOCREATEDB`,
    `NOCREATEROLE`, `NOREPLICATION` and `NOBYPASSRLS`; changing it to
    `NOLOGIN` is forbidden for this release. The separate LOGIN service role plus
    `costflow_business NOLOGIN`, full Supabase platform role/ACL/extension and
    auth/storage/graphql/cron/net bare-metal reconstruction are deferred to a
    post-release platform DR activity and do not block 2.2.2.
11. 2.2.2 has no public 8443 transition period and no 24-hour access-log audit
    gate. After every `api.costflowx.com` entry passes smoke, release validates
    exact close/reopen/readback operations with the real Tencent Lighthouse
    tool/version, secret-free principal fingerprint, original-rule hash and
    elapsed time, then closes only public 8443 while leaving internal container
    communication unchanged. A hash-bound public-Internet runner with a globally
    routable egress IP must prove the old entry unreachable and all new-domain
    entries healthy. Any post-close failure triggers the verified provider reopen
    command and readback; missing tool, runner, rollback or reachability evidence
    stops release.
12. Authoritative compute projections are immutable and bind input revision/hash,
    master-data revision and rules version. Startup, login, view navigation,
    sorting/filtering and unrelated edits never trigger full recomputation.
    Production-scale (30,141 source rows and 43,315 existing split rows) and 2x
    rebuilds, exact result/revision/hash parity, strict edit/view/propagation
    latency, production/2x `EXPLAIN ANALYZE BUFFERS`, and COPY/set-based writes
    are release hard gates; scoped Golden evidence cannot substitute for them.
    Production and distribution-preserving 2x datasets run on the same 4-core/
    8-GB environment, exact H and database configuration after one warm-up each;
    three measured runs use their medians for the 15-second/30-second targets
    and the scale ratio, while every individual production run must remain at
    or below 30 seconds and every individual 2x run at or below 60 seconds. A
    single measured-run hard-limit breach is release-blocking RED. The
    2x/production median ratio is
    GREEN at most 2.2, AMBER above 2.2 through 2.5, and release-blocking RED above
    2.5. AMBER remains releasable only when the 30-second/60-second absolute and
    every result/hash/parity gate pass, and the terminal report records both
    medians, the unrounded ratio and a warning. Ratio status remains separate
    from overall performance status: missed 15-second/30-second median targets
    make the overall result AMBER/PASS WITH WARNING even when the ratio is GREEN;
    any measured-run, result, hash or parity failure makes it RED. Inflating the production baseline,
    rounding the ratio or changing the 2x distribution to evade the gate is
    prohibited.
13. `BUSINESS_SEMANTIC_PARITY_GATE` is a code-and-PostgreSQL release gate, not a
    documentation substitute.  It compares the complete cloud API/job/persisted
    path with the shared mature business semantics record by record and split
    leaf by split leaf.  Uncovered rules, unauthorized changes, missing/extra
    leaves, field drift, non-conservation, duplicate persistence and recognition
    drift must all be zero.
14. `PRODUCT_BEHAVIOR_AND_PERFORMANCE_GATE` uses the confirmed local oracle
    `08a6e0c0662752ee8797a8a0af288ae02d3932a2` (tree
    `4edf410f21026441a88e772648a331e3187629db`, version 2.1.27) only as a
    read-only feature catalogue and mature-semantic reference.  It is never a
    performance target or implementation reference, is not modified or rebuilt,
    and cannot restore any local-authority architecture.  Performance profiling,
    repair and threshold evidence target only the current 2.2.2 exact H and bind
    its commit/tree.  The same inventory-derived real-Qt entry matrix covers the
    complete Qt-to-cloud path, four data/network dimensions, P95 and maximum
    latency limits, empty-result races, revision/hash correctness and second-
    client propagation, and reports
    `performance_target=2.2.2_exact_h` with
    `oracle_performance_usage=REFERENCE_ONLY_NOT_MEASURED`.

## Release binding rule

Binding clarification approved by the user on 2026-07-14: this tracked file
defines the immutable rule but does not attempt to contain the SHA-1 of the Git
commit that contains itself.  Such a self-reference cannot be represented by a
Git commit without changing that commit's identity.

Terminal release identity is instead recorded in immutable release-time
records.  The immutable promotion manifest is a two-file protocol: the terminal manifest
never rewrites the prepared manifest and records the prepared file's SHA-256.

The automated compliance checks and release sequence are:

1. after the application-restore, focused/static evidence and real PostgreSQL
   `STAGING_STABLE` pass, exactly one pre-freeze compliance check records staging
   as passed and verifies the completion definition and remaining hard-gate
   schedule; intermediate work runs affected tests only and performs no package
   build;
2. the final commit/tree/source archive is frozen, then exactly one no-maxfail
   full gate, one clean signed build and one independent GUI acceptance run
   against that same final identity;
3. after deployed-source/production smoke and the public-ingress cutover gate,
   a prepared manifest binds the final identity and defines feed-last upload;
4. versioned assets are uploaded and verified, with `releases.win.json` last;
5. update verification and post-promote smoke complete, `main` is fast-forwarded,
   the annotated `v2.2.2` tag is created, and the matching immutable GitHub
   Release identity is created and read back; and
6. without rerunning plan compliance, a new terminal manifest binds the
   unchanged prepared-manifest SHA-256, post-promote evidence, `main` and
   annotated tag to the same final identity. It never rewrites prepared and only
   `terminal.ready=true` completes release. The sole automated plan-compliance
   check is the pre-freeze check in step 1.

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
