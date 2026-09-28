# CostFlow 2.4.2 cached FLOW patch

Status: published on 2026-09-28; release-tail terminal passed. Qualification
remains **passed with exception** (focused Gate only; automatic CI not started).
The product owner authorized
a quick repair, focused Gate only, and another signed patch release on 2026-09-28.
No new full Gate pass or V2 performance acceptance is claimed.

The complete disk cache is read and verified locally. Its device-local grouping,
display-child copies and amount aggregation now run on the existing snapshot
worker before the cached preview is published. The GUI installs that prepared
display only for the same scope/generation, snapshot content and display context.
Cloud freshness checks continue in the background; a complete visible cache can
be filtered and searched while they are pending. Business writes remain fenced
until current authority is verified; revoked scope, corrupted content and stale
callbacks remain rejected.

The new test uses a real Qt window, persisted root-verified cache and a loopback
HTTP server that deliberately withholds response headers. At 40003 rows, the
cache was fully verified and painted in 13412.90 ms while that HTTP response was
still withheld; maximum measured event-loop gap was 570.28 ms. The earlier local
diagnostic with main-thread grouping measured 3819.46–4080.26 ms event-loop gaps.
These are local diagnostic figures with synthetic data, not the other business
computer's measurements, an original reference-environment acceptance, or a
claim to meet the 150 ms UI performance budget. Small outage verification also
retains visible cache, content identity and the write fence after failure.

Keep the deployed server, migration 086 and floor 2.4.0. Upgrade and rollback
inputs are immutable 2.4.1 assets/feed. Do not rebuild or overwrite those assets.
Build/sign/hash/self-test, feed-last publication under the existing lock, a real
2.4.1-to-2.4.2 update canary and full COS/GitHub binary readbacks all passed.

Focused qualification: 380 tests passed (35 cache/UI, 44 FLOW view, 42 runtime,
259 release-tool checks). Touched Python Ruff and diff whitespace checks passed.
Generated development structure and symbol documentation were refreshed once.
The full product Gate is explicitly waived for this patch by the product owner;
historical V2 and full-Gate exceptions remain, and this does not close them.

Release source: `58b2863548709537aed93bde1d31910b03f17713`; tree
`028101497962acad0bc8b4115b49b3eb837524c5`. GitHub `main` and annotated
`v2.4.2` bind that source. The task branch remains
`codex/costflow-data-path-repair-v2`; the later documentation closeout does not
rebuild or relabel the signed source. Primary user files, `.codex/` and
`.costflow-release/` are retained; no registered worktree was created.

[GitHub Release](https://github.com/justintanghx/CostFlow/releases/tag/v2.4.2)
is published, immutable and non-draft. All five GitHub binaries were downloaded
in full and independently hashed, in addition to the earlier complete COS
readbacks. Independent draft assets were uploaded concurrently after holding the
original orchestrator; strict finalizer preflight then resumed against the
observed exact asset set. No asset was overwritten.

The genuine signed 2.4.1 GUI downloaded the delta, reconstructed and verified its
2.4.2 contents, applied the update and automatically restarted the signed 2.4.2
GUI. Installed-image hash/signature, packaged self-test, second-launch activation
and guest process cleanup passed. Sandbox listing was empty after completion.
Prior failed attempts are preserved: an operator-selected 2.4.0 updater failed
the 2.4.1 baseline hash; the host PowerShell/CIM monitor timed out; and the legacy
Sandbox RDP connection failed. The successful run used the existing runner's
native process-inventory seam and the already-installed modern Sandbox. Its
missing LogonCommand execution was confirmed, then the unchanged staged script
was launched in that same guest through `wsb exec ExistingLogin`. All shipping
update assertions remained enabled. No business login or business-data write
was needed.

Automatic GitHub CI run
[36405878588](https://github.com/justintanghx/CostFlow/actions/runs/36405878588)
could not start any test steps because GitHub reported an account payment or
spending-limit restriction. It is not a pass. No spending limit or infrastructure
capacity was increased. No manual full Gate was run, as explicitly authorized.
The affected business computer has not been re-tested here; local reproduction
and signed update evidence do not replace its post-update observation. Original
V2 environment/performance targets and historical exceptions remain open.

Local immutable release evidence is retained at
`C:/Users/thuai/AppData/Local/Temp/CostFlow-242-release-20260928/`.
Keep it until successor acceptance under the normal retention policy; this task
performed no broad cleanup. Key receipts: `signed-build/release/signed-build-2.4.2.json`,
`focused-qualification.json`, `feed-readback.json`, `canary.json`,
`canary-attempts-final.json`, `floor.json`, `github-parallel-upload.json`,
`github-finalization/github-release-readback.json`, and `terminal.json`.

Terminal receipt SHA-256: `ed66e46eefe32988f688519bcb32ff978b5dc2f596e67790d2c4f137a2ea6e67`.
Feed SHA-256: `e6888c80fca3308dacae1319b4cab7a2e7102f9be844ccb08c1f29ab12f1815a`.

| Published asset | Bytes | SHA-256 |
| --- | ---: | --- |
| CostFlow-win-Setup-2.4.2.exe | 184097840 | `562691d6c8685f22441a132ff9e8bcdf3c25e16d0420fb3450b7bf4f3ffec118` |
| CostFlow-win-Portable-2.4.2.zip | 179626727 | `0ecd99bb1ced336d6fecc416c177eb6ed51bf3bb3a516ddcaad02bb9db0f3e1e` |
| CostFlow-Full-Setup-2.4.2.exe | 181142024 | `a71180cbc4e602270bae6e0b55b21ea5f80c977f5323611950d07764885f0065` |
| CostFlow-2.4.2-32b845d9b22c-full.nupkg | 179627937 | `32b845d9b22c91699ee15a64658a0246a4cd58883cbd4895ca2c0f038519bbb4` |
| CostFlow-2.4.2-e602fbd67454-delta.nupkg | 1401128 | `e602fbd6745401ca15c7819e83dadb37ce594caf63e4cfe9d2b3549c0de937bc` |
