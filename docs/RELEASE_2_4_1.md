# CostFlow 2.4.1 desktop patch

Status: published on 2026-09-28 with an explicit full-Gate exception. User
authorized packaging and publication with related Gate only and no repeated
full Gate. This is a desktop patch, not completion of V2 performance acceptance.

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

The automatic main-push CI run [36389997489](https://github.com/justintanghx/CostFlow/actions/runs/36389997489)
did not start its Windows/PostgreSQL jobs: GitHub reported an account payment or
spending-limit restriction. No quota increase, purchase or CI rerun was requested.
This environment block is separate from the passing focused checks and the
explicit full-Gate exception.

The slow serial GitHub desktop download remains incomplete and unqualified.
The first parallel attempt also remains failed after a transport timeout. Its
contiguous 169869312-byte prefix was preserved and resumed, with the complete
result still required to pass the original full-file hash.
Final readback uses bounded parallel HTTPS ranges from the actual GitHub asset
CDN through the existing finalizer's runner seam. Every response range and byte
count is checked, ranges are written in order, and the complete file SHA-256 is
checked against the signed manifest and independently rehashed by the finalizer.
Attempt 03 completed four full-file hashes but stopped with a sanitized
RuntimeError while downloading the full package; its precise transport cause
was not established. Its contiguous 134217728-byte full-package prefix was
preserved. Attempt 04 reuses and rehashes the four complete actual GitHub
downloads and resumes that prefix with a fresh GitHub CDN redirect. It caps
workers at 12, batches at 6 MiB, transport attempts per range at three and the
remaining download at 12 minutes. Short reads remain transport failures;
range-identity or complete-file hash mismatches are never accepted. The finalizer
independently rehashes every complete file. A read-only server throughput probe
is diagnostic only and does not qualify any release asset.

## Verified release result

- Frozen candidate: `df75ef4f9c159d5ffc7a4797c454c46f0d9b527b`; tree `8201f762406ad107b3caf8cce4c48acd6c14930a`.
- Evidence root: `C:/Users/thuai/AppData/Local/Temp/CostFlow-241-release-20260928/`.
- Additional release checks: 272 passed, no failure/error/skip; touched Ruff and generated-document consistency pass. Product code differs from the 748-test candidate only by the version stamp.
- Packaged self-test exited 0 with SELFTEST_OK. Application, Setup and Full Setup signatures are Valid with signer `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`.
- All five COS assets passed independent complete public download and hash verification; feed was written last and the channel lock released.
- Real Sandbox 2.4.0-to-2.4.1 login-page delta update passed at 2026-09-28T07:05:38.4809311Z. Downloaded delta, reconstructed package content, native apply process lineage, automatic restart, installed EXE hash/signature, self-test exit 0 and second-launch activation/exit 0 all passed.
- First Sandbox attempt remains failed at its pre-client feed network request (timeout). Second attempt used the same unchanged product, signed bytes, timeout and assertions; its display connection was reconnected, and its complete terminal passed.
- Fresh post-canary public version and container environment both retain floor 2.4.0; server image remains `sha256:9abff2effd64af7a63416e8ca6c00fc4dcc31f36ea7544b9fe1a7e5a86ffbcb8`. No restart, migration or business-data mutation occurred.
- COS feed SHA-256: `575265342f9ced61170d87dd879d9eabb163451f0f046c397e261c23647cab73`.
- GitHub [v2.4.1](https://github.com/justintanghx/CostFlow/releases/tag/v2.4.1) is published and immutable. Remote main and the annotated v2.4.1 tag target the frozen candidate above; tag object is `e6fd5a6fa9f21cdf3ddbaa99e239d5e7d830df83`.
- All five actual GitHub complete downloads passed full-file hashes, independently rechecked by the retained finalizer. Attempt 04 completed the remaining full-package download and verification in 103.23 seconds. Readbacks are in `github-finalization-04/`; no asset was rebuilt, re-signed or overwritten.
- Independent final release validation returned `terminal_status=passed` in `terminal.json`, SHA-256 `41dbe139c4b22a2deb6a161420417efdaa398eb3126ad089f28410f932369b05`. The signed manifest continues to record `full_gate.status=waived`; the terminal release result does not turn that exception into a full-Gate pass.
- Release notes were read back and matched after newline normalization. The repository remains private; the COS installer/update channel is the end-user distribution path.
- Sandbox environments are stopped; no user-profile application installation, new service or paid resource remains. Failed attempts and raw release evidence are retained for audit under the existing retention policy. User `.codex/` and `.costflow-release/` files remain untouched.

| Asset | Bytes | SHA-256 |
|---|---:|---|
| CostFlow-win-Setup-2.4.1.exe | 184095648 | `579e03e5172429ac5c17b7260cf6078579a35e9fefe90efa93f94a77ada3e1ce` |
| CostFlow-win-Portable-2.4.1.zip | 179624542 | `3554b19e6cc702d2c8261637f6e1fb3346b73a0fbec36c1104d2c62239340403` |
| CostFlow-Full-Setup-2.4.1.exe | 181138224 | `dcba67003785e985d20d94c41fb452a748a000ad3effdc769202ff7a76ef09f5` |
| CostFlow-2.4.1-58dec57c067f-full.nupkg | 179625752 | `58dec57c067f4553f3c24b3d554caa2a1df34d6f79f9bf9c3897f02978be66e8` |
| CostFlow-2.4.1-a8b5b27ea015-delta.nupkg | 1263603 | `a8b5b27ea0155588b11a9bbddd048bc9623a4b6cc3556dd4dccc0e776fb408f4` |
