# CostFlow 2.4.3 source ingress patch

Status: preparation. The product owner authorized diagnosis, minimum related
Gate, packaging and release on 2026-09-29. No full Gate or V2 performance
qualification is claimed.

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
application image, database, migration, infrastructure capacity or fee changes.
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
Signing, feed-last, actual 2.4.2-to-2.4.3 update and asset readbacks must still
complete before this document can report publication.

Focused Gate: **275 passed** (9 real Nginx, 7 source/API bounds, 259 release
checks), touched Ruff and generated-doc consistency passed. Public requests at
3,312,857 bytes and 8 MiB now reach API authentication (401 without credentials);
8 MiB+1 and ordinary-route 1 MiB+1 remain 413. This is safe boundary readback,
not a claim that a real production business import was committed.
