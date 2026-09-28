# CostFlow 2.4.1 desktop patch

Status: preparation, not yet published. User authorized packaging and publication
on 2026-09-28, with related Gate only and no repeated full Gate.

Scope: complete local FLOW column-filter values and automatic access-token
renewal after an explicit server rejection. Revocation, disabled accounts and
rejected refresh credentials still fail closed. Existing verified cache and
idempotency/scope identities survive a successful renewal.

The related product Gate passed 748 tests, zero failures/errors/skips, at
`e7ec4793fef07eba7c9abc6ed65b996afd908e7f`. Raw JUnit is retained in
`C:/Users/thuai/AppData/Local/Temp/CostFlow-session-related-gate-20260928/`.
A previous full Gate at `17c16a71` remains failed: 8395 passed, two failures
(cloud recalc reload observation; 30000-row PostgreSQL source cancellation
entry timeout), one existing opt-in skip and 35 subtests. The isolated reload
check subsequently passed; that does not replace the failed full run.
The current release therefore has an explicit full-Gate exception, not a
new all-green full-Gate qualification.

Desktop-only scope retains the 2.4.0 server, migration 086 and minimum version
2.4.0 after source comparison and fresh health/version/image readbacks. No
production database writes, deployment, restart, infrastructure expansion or
new paid service is needed. 2.4.0 installers/packages/feed snapshot are the
immutable rollback inputs. Restore only the bound previous feed through the
locked release adapter if publication fails; preserve all later user data.

Required release checks: version/feed/canary/finalization focused checks; one
immutable signed build; packaged self-test; signature/hash/content readback;
locked COS publication with feed last; genuine 2.4.0-to-2.4.1 Sandbox update;
retained floor readback; fast-forward main, annotated tag and GitHub asset
full-download verification. Historical V2 performance and external-environment
qualifications remain unchanged.
