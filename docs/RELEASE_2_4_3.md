# CostFlow 2.4.3 source ingress patch

Status: published on 2026-09-29; release-tail terminal passed. Qualification
remains **passed with exception** (focused Gate only; automatic CI not started).
The product owner authorized diagnosis, minimum related Gate, packaging and
release. No full Gate or V2 performance qualification is claimed.

The reported `http_413` is an HTML response from public Nginx before the Business
API. The production access/error logs at 09:29:21 show a 3,312,857-byte chunked
POST to `/business-api/source/inventory` rejected by the default 1 MiB limit.
The screenshot diagnostics ID has no corresponding Business API diagnostic
record; the proxy log, path, size and independently reproduced public 413 are
the root-cause evidence. The existing desktop and deployed API already allow
8 MiB for source inventory and delta. Earlier API-only limit checks missed the
public ingress boundary.

`business_api/nginx-source-delta.snippet.conf` installs two exact locations,
each bounded at 8 MiB with the existing forwarded-header contract. Ordinary
requests retain their prior limit. Complete identity inventories still detect
deletions; only changed row bodies are uploaded. Business parsing, permission,
OCC, idempotency, money and authoritative publication are unchanged. No server
application image, business-data, migration, infrastructure capacity or fee changes.
The fix also benefits existing 2.4.2 clients without waiting for an upgrade.

Before production reload, the isolated real-Nginx test reproduced HTTP 413 and
then passed after the fix. Tests cover the actual failing size, content-length
and chunked transport, exact 8 MiB acceptance, 8 MiB+1 rejection and unchanged
ordinary routes. Existing API checks cover 40,000 identities/200 changed bodies,
authorization rejection and streaming bounds. These are boundary/correctness
checks, not a new end-to-end source latency or business-computer acceptance.

Production recovery retains `/etc/nginx/costflow-243-rollback-20260929.conf`.
Restore its exact bytes to `/etc/nginx/sites-available/costflowx.conf`, verify
`nginx -t`, then reload Nginx. Original SHA-256:
`bf3ee8fb4d676e4887c5054aacbbd762e8a3569e673a9d3806d8dcf84db8b89b`;
new SHA-256: `fb0f9f546d88693c3a69a081044b3a01f8a22e5ba3c785859f2f64cdf81738c7`.
Disk reserve exceeded 10 GiB; the existing 09:00 hourly backup (189,663,028
bytes) passed zstd checksum validation before reload. Nginx syntax and service
readback passed. API/server-image compatibility and the 2.4.0 floor remain
independent of this recorded ingress configuration mutation.

Immutable evidence root:
`C:/Users/thuai/AppData/Local/Temp/CostFlow-243-release-20260929`.
The original config, failed preflight (Windows newline hash mismatch before any
mutation), successful reload, pre/post public probes and focused JUnit are
retained. Public probes carry no credentials and cannot import business data.
Signing, feed-last, actual 2.4.2-to-2.4.3 update and complete COS/GitHub asset
readbacks passed. The release is immutable and non-draft:
[GitHub Release](https://github.com/justintanghx/CostFlow/releases/tag/v2.4.3).

Focused Gate: **275 passed** (9 real Nginx, 7 source/API bounds, 259 release
checks), touched Ruff and generated-doc consistency passed. Public requests at
3,312,857 bytes and 8 MiB now reach API authentication (401 without credentials);
8 MiB+1 and ordinary-route 1 MiB+1 remain 413. This is safe boundary readback,
not a claim that a real production business import was committed.

One additional real PostgreSQL source worker/API regression passed: preview,
identity and permission/stale rejection, commit, idempotent replay, result
recovery and cancel/no-commit. Total focused checks: **276 passed**. Its local
shadow database is separate from production; the frozen preparation receipt
records the initial 275 checks and the supplemental JUnit is retained.

Release source: `d5560dcf0e0a7fba8450fa9b2c9d51ba388f75b4`; tree
`dfef398cc7b2f632605733771f0c47ea997dd939`. GitHub `main` and annotated
`v2.4.3` bind that source (tag object
`7f56a8f1f53c51a903939180dff00a896e6580f8`). Task branch:
`codex/costflow-data-path-repair-v2`. Later documentation closeout does not
rebuild or relabel signed assets. User files, `.codex/` and `.costflow-release/`
are retained; no registered worktree was created.

The genuine installed 2.4.2 GUI entered its shipping updater once. Delta
reconstruction hit the existing 300-second timeout; it then downloaded and
verified the signed Full package, installed 2.4.3 and automatically restarted.
Installed image/hash/signature, SELFTEST_OK, second-launch activation and
cleanup passed. This is **Full fallback update success**, not proof that delta
reconstruction passed or that this delay occurs on business computers. No
timeout or assertion was relaxed. The first invalid Sandbox attempt retained
two overlapping baseline installer PIDs after delayed LogonCommand and manual
invocation. The successful fresh guest used one automatic LogonCommand only.
Sandbox inventory and windows were empty after completion.

All five GitHub files were downloaded in full and independently hashed, in
addition to the complete COS readbacks. The initial upload helper queried a
draft through the published-tag API and stopped before any asset upload. The
authenticated draft was read back by numeric identity, then missing assets
were uploaded concurrently without clobbering. Final receipts reside under
`github-finalization-02`; the standalone terminal command consumed that exact
directory after correcting the helper's stale final receipt path. Earlier logs
are retained; no remote asset or historical receipt was overwritten.

Standard Setup: 184098432 bytes; SHA-256
`41f258d8be0e53055e2cb0f2edcfcefa59e60c6770babba374e32772b6a8fad4`.
Full Setup: 181144784 bytes; SHA-256
`f83f9a7d2ade9a809ae55c29e8d101da3452e4d4f965f4bfe3a3676e81980359`.

Automatic GitHub CI run
[36512878650](https://github.com/justintanghx/CostFlow/actions/runs/36512878650)
could not start test steps due to an account billing/spending-limit restriction.
It is not a pass; no billing or infrastructure capacity was changed. The
approved focused-Gate exception remains explicit. The affected business
computer and its real source file were not re-imported by this task.
