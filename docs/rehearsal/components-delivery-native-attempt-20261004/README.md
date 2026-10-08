# Native component restore and original receipt delivery accepted

2026-10-04. The single parent-approved fresh attempt completed successfully.
[Run37198736182](https://github.com/justintanghx/CostFlow/actions/runs/37198736182),
attempt1, job111425857948 ran on standard `ubuntu-24.04` from
11:26:18–11:28:37UTC, **139seconds**. Qualification, strict receipt validation,
original-byte preservation and artifact upload all succeeded; the connected
branch query returned exactly one run. [run.json](run.json) binds the actual
terminal readback, steps, timing and artifact identity.

The frozen source is `917d452001ea9d5643ebe1bb222ec4d7e584ce7d`, tree
`48df02dad1e2e8194223452879ca7dd73ef0e4b7`. The seven-line activation is
`72bffa29479a5aa78fbc87182d7b7c6071bff0bf`, tree
`87b0d4711adcf13704a6174b3f05074d72940a6a`. The exact source/ref rebinding was
explicitly accepted by the parent after the [preflight correction](../components-delivery-fresh-ref-preflight-20261004/README.md).
The normal preparation workflow remains disabled, with blank authorization
fields. The consumed `refs/heads/cloud/same-host-components-delivery-20261004`
and all previous native refs remain intact; no retry, dispatch or attempt2 occurs.

## Retrieved original bytes and actual case results

Artifact11302037026, `synthetic-components-text-receipt`, is **5,742bytes**;
its ZIP SHA256 is
`6f48b51ed9f80c38dc386d51bcdc732978fac1f206b77d5cfb79548de0fc65ff`.
The actual binary ZIP was downloaded through the connected artifact action.
Its size/hash match both the artifact API and actual upload log. It contains
exactly two regular members, no dump or neighboring file:

| Original member | Bytes | SHA256 |
| --- | ---: | --- |
| [receipt.json](receipt.json) | 55,149 | `a4ad590e023c1f8855dc29f18e104f871cb1b52fef45b5f516ca4f5e7746d973` |
| [delivery.json](delivery.json) | 542 | `55773e317b10f6696a2f0897806a3560ffdedba058a1c4a09e44fc3db8002c40` |

The uncompressed total is55,691bytes, within128KiB; raw receipt is within64KiB
and delivery within4KiB. Both Git copies preserve the original retrieved bytes.
The frozen strict validator accepts the raw receipt. Size/hash, externally known
source/tree and actual successful qualification/validation steps were checked
independently of the delivery flag. No truncation or source drift was observed.
The [observations](observations.json) are extracted from this actual native
receipt, with no PG17 surrogate substitution.

| Case | Actual terminal and observable expectation |
| --- | --- |
| components_positive | Helper exit0; two37-row fixture DBs, six file members, globals/DB/file/final-tree oracles and two sequence drift/replay probes accepted; both targets restored. |
| corrupt_secondary_dump | Helper exit2, `component_database_restore_failed`; primary target restored before secondary `pg_restore` exit1;60byte stderr reports unsupported archive version(0.0), SQLSTATE null. Expected rejection accepted. |
| late_primary_oracle_drift | Helper exit2, `component_independent_oracle_mismatch`; both DBs restored and actual late injection executed; final primary oracle query returned0 with no stderr, but its independent expected content mismatched. SQLSTATE null. Expected rejection accepted. |

Each case records `cleanup=passed`, `expectation=passed` and
`owned_cleanup_and_reserve_verified=true`; final owned-container cleanup is true.
All eight required checks are true. The complete bounded SQL journal has88events
(source19, positive28, corrupt15, late26) and retains the actual failure facts.
Redundant stage/command displays dropped133events to fit the bounded receipt;
this does not replace the complete SQL journal or required case observations.
Fixture/private file disposal relies on ephemeral VM teardown, which was **not
observed**; owned-container cleanup is the observed terminal.

## Actual public bootstrap and clean fixture metadata

The pinned Supabase image bootstrap has `pg_graphql`1.5.11, owned by
`supabase_admin`. Its `graphql_public.graphql` routine is extension-member-owned
by the same role. The schema-only bootstrap dump TOC has198entries:
one wrapper ACL, zero standalone wrapper definitions and one ownerless
`pg_graphql` extension entry. It is metadata evidence; the bootstrap DB was
neither seeded nor data-dumped by this lane.

Both actual template0 fixture baselines have only `plpgsql` and `public`, with
zero routines, relations, types and event triggers before seeding. Each fixture
dump TOC has10entries and zero wrapper-definition/ACL/pg_graphql counts. Full
dump/TOC byte counts, SHA256 and selected public bootstrap lines are retained
in the original receipt. These observations qualify this synthetic clean-source
route, not production extension inventory or archive portability.

Observed source PGDATA was56,552,038bytes and positive restored PGDATA
56,505,844bytes. These are fixture measurements, not production size policy.
The existing one-pull, serial one1CPU/768MiB/no-swap PostgreSQL container,
256MiB PGDATA and8MiB file tmpfs, no network/ports/production mounts and pinned
image ID remain bound by the actual receipt and unchanged source.

## Authorization, custody and limits

[Parent authorization](parent-budget-authorization.json),
[activation](activation.json), [exact diff](activation.diff),
[activation review](activation-review.json) and [immediate preactivation](preactivation.json)
bind the15minute/128KiB/one-day/$0 reservation and creation-only fresh-ref push.
This is the parent's existing free allowance and stop-usage reservation; no
current billing API or instantaneous storage snapshot was read, no GB-hour
value was converted into free bytes and no budget setting changed. The artifact
expires2026-10-05T11:28:35Z. Original ZIP, full API/log records and the literal
retirement manifest remain private0700/0600 ordinary output, expiring
2026-10-11T11:23:56.419756+00:00. Public Git holds only this synthetic text
evidence and authorization/activation summaries.

[validation.json](validation.json) binds independent review and archive hashes.
No additional native/full-product/PG17 suite was run after this terminal;
the retained117 delivery checks and84 fresh-ref checks remain their separately
bound offline evidence. Raw receipt revalidation here is read-only.
Native validation succeeded; delivery after validator rejection remains covered
by the offline replays, without a new failing CI run.
The activation worktree was retired after reviewed archive publication, using
only its literal reviewed file list. [Retirement readback](retirement.json)
records fresh identity/hash checks, deletion of the seven exact Python caches
and two empty directories, and normal worktree removal without force/prune.
The local historical branch and remote consumed activation ref are preserved.

This accepts native **synthetic component restore and receipt delivery**. Real
production data, complete extension/global/config/attachment coverage, existing
encrypted offhost destination/custody, actual host resource fit, ten-service
startup, Auth/pooler migrations, application deployment and rollback remain
unqualified and require their concrete owner-bound operations. No production
credential/data access, server invocation, grant/key/storage creation, paid
resource, migration, deployment, rollback or offhost transfer occurred.
