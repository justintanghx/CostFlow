# CostFlow 2.4.2 cached FLOW patch

Status: preparation; publication is not yet complete. The product owner authorized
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
2.4.1-to-2.4.2 update canary and release readbacks remain required.

Focused qualification: 380 tests passed (35 cache/UI, 44 FLOW view, 42 runtime,
259 release-tool checks). Touched Python Ruff and diff whitespace checks passed.
Generated development structure and symbol documentation were refreshed once.
The full product Gate is explicitly waived for this patch by the product owner;
historical V2 and full-Gate exceptions remain, and this does not close them.
