# Native source PostgreSQL auth milestone — 2026-10-02

[Run37054229004](https://github.com/justintanghx/CostFlow/actions/runs/37054229004)
passed on its sole attempt with one standard ubuntu24.04 job. The job took276
seconds; the run timing endpoint reported281 seconds. The combined runtime
receipt reports196.56 seconds, including official artifact acquisition, the
source build, real providers/shipping APIs and cleanup. PG Make build142.53
seconds is recorded separately. No repeat or PG-only qualification was launched.

Execution used clean frozen implementation
`1df303c5f864471b5d1881a930b42fe0f2d462e7`, tree
`1f13d825fae96ba5847c81d11f59a951db2b6c87`. Activation was
`84cb31c09a4ea9b8c0e23d59c04c6e017325a5c0`, tree
`2b7f682e756a8e92ae7245f44099b5fd10b509c8`, first referenced directly on the
absent activation branch through the existing GitHub app. A Git transport push
had failed before publication because credentials were unavailable; its local
draft8397298 was not the activation. The app commit had the identical reviewed
tree and published preparation parent. No credentials or permissions changed.

The exact three original sanitized runtime JSON receipts are preserved in
`records/`, byte-for-byte, along with a separate connector-derived run/timing/
artifact identity record. [INDEX.json](INDEX.json) lists every size and SHA256.
Artifact11247846615 was10,587 ZIP bytes, SHA256
`d1019e6d1eec70771b34daaa0199edf10ba9928a5d064b29e7ef69f23b632eef`,
expires2026-10-03T19:31:59Z. Its three raw JSON files total41,716 bytes. No binary,
credential, private key, signed download URL or raw provider log is retained.
Runtime paths/PIDs are historical metadata, not resource inputs.

The combined receipt verifies ten PG source/identity/SCRAM/crypto checks, six
real GoTrue/PostgREST/Admin/SQL component checks, all15 retained shipping session
checks,69auth migrations, six least-privilege roles and five owned native
processes. Native processes/listeners are absent; the PG supervisor was reaped,
PG foreground/groups/detached workers/listener are absent, and both private PG
and artifact roots were deleted under literal manifest proofs. All cleanup
components are complete, with native services stopped before PG shutdown.

This accepts only the bounded official-source PG15.8 plus official-native
GoTrue2.189.0/PostgREST14.12 shipping auth/session protocol profile. The component
PG receipt deliberately retains `auth_integration_qualified=false`; the combined
result provides this profile's acceptance. Kong, exact-container, Supabase-image,
full-stack, production, release and Windows qualifications remain false. The
original [PG-only archive](../2026-10-02-private-postgres-source/README.md) and
native-Docker historical receipts remain unchanged.

Fresh parent billing evidence at19:21Z confirmed GitHubFree and account-wide
$0Actions Stop usage. Guards used conservative1600 included minutes and2MiB
artifact headroom; rounded storage display was not an exact free-space reading.
Timing API returned zero billable milliseconds, which is not a post-run account
bill or proof of zero included minutes; account reporting may lag. No purchase
or automatic retry occurred. Five rounded job minutes is an allowance-planning
bound; post-run account usage was not queried here.

Preserve these records and identities; do not rewrite receipts or recreate/rerun
the consumed activation branch. Later documentation publication is not another
runtime qualification. No further CI is required to repeat this passed milestone.
