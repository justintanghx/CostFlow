# CostFlow 2.4.4 source delta patch candidate

Status: local repair and focused qualification passed; packaging preparation,
not published. Production deployment capacity preflight remains unsatisfied.
The user requested repair, minimum related Gate and release, and explicitly
included Speed Lark, Payment Lark and Ramp. No full Gate or broad V2 performance
implementation is resumed. No paid capacity or migration is planned.

The affected 2.4.3 desktop logged `source delta request exceeds 8 MiB` for
diagnostics ID `1d612163ca1e4b618b5cb7099f0df713`. The public inventory succeeded,
but the desktop encoder rejected the commit before transport. The preceding
2.4.3 ingress patch fixed the separate Nginx 1 MiB rejection and did not qualify
the user's complete large-delta path.

Read-only production inspection found 25,227 active Speed Lark and 4,411 Payment
Lark rows with no content-fingerprint cache entries. The old comparator requested
all uncached bodies. The candidate compares stored content without writes when
that cache is missing/stale, retaining authoritative hash/version/scope checks.
This alone cannot cover genuine large differences: old rows also lack newly
required Lark source identity/timestamp metadata. Those differences are preserved.

Two available original older exports reproduced the size problem independently:
Construction Cost Request, 24,078 rows, 52,343,995 JSON bytes; Payment Request,
4,347 rows, 10,329,428 JSON bytes. They are not the new file from the affected PC.
The candidate lossless envelopes are 5,939,716 and 1,309,284 bytes; complete decoded
payload equality passed. Both remain below the unchanged 8 MiB wire limit.

The inventory advertises compression support. Large commits use bounded
gzip/base64 only after that negotiation. Import authorization precedes server
expansion, capped at 128 MiB; corrupt, trailing and truncated streams fail closed.
Decoded requests use the existing validated model and single atomic transaction.
No row truncation, partial commits, raw-value rewriting or retry workaround occurs.
Ramp retains its dedicated raw-file preview/confirmation and reconciliation path.

Evidence lives in `.codex/source-413-20260929/`, including failed-before-fix
reproductions, original-file size/roundtrip probes, focused JUnit and private
original-file rehearsals. No original artifact or earlier receipt is overwritten.
Production deployment and feed promotion require completed candidate validation,
fresh capacity/backup/rollback preflight and signed immutable assets.

Focused verification: **375 passed**. This includes the bounded encoder/API and
real PostgreSQL regressions, three 40,000-row cold-cache comparisons with exactly
200 changed rows, preserved Lark identity/manual-edit/concurrency rules, both
original Ramp forms through Qt/HTTP/PostgreSQL and an independent complete client,
real Nginx boundaries, and the updated release tooling. Ruff, diff checks and
generated-document consistency passed. The full Gate remains explicitly waived.

Original older Lark files passed the desktop worker/API/PostgreSQL path and all
five authority jobs, followed by two independent complete FLOW readers with
matching rows, presentation, revision, content root and event sequence. Speed
saved 24,076 rows and preserved two source conflicts; Payment saved all 4,347 rows.
Their actual delta requests were 5,939,736 and 1,309,420 bytes. This is isolated
correctness evidence, not production import, real-network GUI performance or
V2 latency qualification. Neither production source data nor its fingerprints
were modified during diagnosis.

Read-only production capacity on 2026-09-29: 14,698,754,048 available bytes
(about 13.69 GiB), 64% root usage, and 608,556,590 backup-directory bytes.
`scripts/production_deploy_gate.py` requires 15 GiB free before an application
deployment and 12 GiB projected free afterward. No deployment, paid expansion,
data deletion or silent capacity-threshold exception has been performed.
