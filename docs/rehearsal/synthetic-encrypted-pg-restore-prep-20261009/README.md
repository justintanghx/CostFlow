# One synthetic encrypted PostgreSQL chain — preparation only

This dedicated branch starts at integration commit
`11418620385e51b38ae11ff988fbe9fca05d64ae`, tree
`2d8ecd83d006f8316c76b5cfa82bdec488218980`. It changes four files: the
specialized probe, its offline contracts, this note, and the existing registered
`.github/workflows/native-minimum-diagnostic.yml` (workflow ID `375069873`).
The frozen successful Windows branch and integration branch are unchanged.
No workflow dispatch or actual restore was performed while preparing this source.

## Admission and dependencies

The earlier cloud-container attempt stopped at the unmodified
`real_auth_recovery.fresh_headroom()` error
`fresh_cluster:hidden_memory_ancestors`, before any PG container, key or dump.
That environment is not retried and the original check is not relaxed.

[GitHub's standard hosted runner documentation](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
describes private-repository `ubuntu-24.04` as an x64 VM with 2 CPUs, 8 GiB RAM
and 14 GiB SSD. The
[official Ubuntu image inventory](https://raw.githubusercontent.com/actions/runner-images/main/images/ubuntu/Ubuntu2404-Readme.md)
includes Docker. This makes the original admission check plausible on the VM;
it does not prove the actual cgroup visibility or available headroom. The probe
calls that same check before downloads, image acquisition, keys or PG mutation.
Hidden ancestors, unreadable controls, effective available memory below 4 GiB,
`/tmp` free space below 1 GiB or inadequate descriptors still stop execution.
The existing encrypted producer/intake independently retain their 3 GiB disk
reserve. No container job, sudo, root container, host namespace change or daemon
configuration change is used.

Python remains exactly 3.13.7. A temporary requirements file copies nine existing
version-and-hash blocks from `requirements/cloud-dev.lock`: anyio, certifi, h11,
httpcore, httpx, idna, packaging, psutil and typing-extensions. This is the
import/dependency closure for the retained helpers; no Qt, Tencent SDK, pytest
or psycopg is installed. Hash-only binary installation uses `--no-deps`,
`--retries 0`, no pip cache, then `pip check` and exact installed-version checks.
Repository dependency inputs and lock manifests stay unchanged.

Task-local native tools use official release archives and exact binary hashes;
no tool is installed globally and no existing identity/config is reused:

| Material | SHA-256 |
| --- | --- |
| [age 1.3.2 Linux amd64 archive](https://github.com/FiloSottile/age/releases/download/v1.3.2/age-v1.3.2-linux-amd64.tar.gz) | `cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10` |
| age | `eb7dd1b518f0a307c99cd97782623c5321da049154b04acd2d98d21aa7bc9b2c` |
| age-keygen | `0a0009db842259d6717f7eeb30acb6b90d2a2eb924c6acd0a0db0ca1f1537899` |
| [rclone 1.60.1 Linux amd64 archive](https://github.com/rclone/rclone/releases/download/v1.60.1/rclone-v1.60.1-linux-amd64.zip) | `fd6bc19cc7fadb13538cc109128bf92ef47762a83a3eaf2ab699b03bb2a1fe32` |
| rclone | `12d24cb3af17f37a5ad2af37e1b3555a71eb745136dbc82e2d5622b3a36478c8` |

The rclone archive hash is bound to the official release's
[SHA256SUMS](https://github.com/rclone/rclone/releases/download/v1.60.1/SHA256SUMS).
Downloads are one bounded attempt, archive cap 24 MiB, selected binary cap 64 MiB.
Only fixed member bytes are written; archives are not extracted to arbitrary paths.
The official PG image is fixed to
`registry-1.docker.io/library/postgres@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb`,
image ID `sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d`,
and server version 150008. A positively absent image may be acquired once;
preexisting images are preserved. Missing-image evidence must distinguish
absence from Docker access failure. Partial pulls cannot certify cache cleanup.

## One micro chain

1. Retain the original admission and 180-second work / 300-second total budgets.
2. Create two distinct PG15.8 clusters through existing `OwnedStack`: separate
   owned internal networks, no host port, UID/GID 999, read-only root,
   768 MiB memory/no swap, 1 CPU, bounded tmpfs/pids/descriptors, no restart,
   no container logging or persistent volume.
3. Create only `cf_probe`, NOLOGIN roles `probe_owner`/`probe_reader`, one table,
   three predefined rows, primary key and amount index. Prove empty target and
   distinct system identifiers. The independent oracle requires exact IDs and
   amounts, count 3, sum 25.00, both indexes, owner `probe_owner`, reader SELECT
   allowed and INSERT denied. The table owner differs from the restore admin.
4. Produce a real `pg_dump -Fc`, bounded to 1 MiB. Generate one ephemeral native
   age identity in a private directory. Invoke only existing
   `admin_service/backup.sh --encrypted-copy`, with explicit synthetic recipient,
   private rclone config and `type=local` simulated remote. Validate its retained
   ciphertext receipt/readback.
5. Invoke existing `encrypted_backup_restore.prepare(fetch=True)` to download,
   verify ciphertext, decrypt and bind the original plaintext hash/size/format.
6. Feed its held, verified private dump descriptor into the target's actual
   `pg_restore --exit-on-error`, retaining owner and ACL. The
   [PG15 CLI supports standard input](https://www.postgresql.org/docs/15/app-pgrestore.html).
   This follows the existing fresh-cluster restore flags and managed binary
   process mechanism; it adds no PG bind mount and does not change the
   `phase9_local_dump_restore` accepted-path or business-manifest gates.
7. Read the target oracle, then require existing ownership/identity/absence
   cleanup for both PG clusters, processes, networks and configurations, plus
   literal cleanup of task tool/dump/cipher/identity leaves. Unknown files,
   symlinks, unexpected hard links, cleanup errors, source drift or exhausted
   total budget prevent qualification. No recursive deletion or prune.

This is a helper-level synthetic chain. It does not qualify the formal business
manifest, provider identities, OneDrive retention, real backup recovery,
Windows, ten-service behavior, full CI, staging, signing or production.
`real_backup_restore_qualified` always remains false.

## Runtime controls and review still required

The registered manual entry has one `ubuntu-24.04` job, hard maximum 10 minutes,
no automatic retry and attempt 1 only. The exact prep branch, workflow SHA,
source commit/tree, owner actor and clean checkout must match. Checkout,
setup-python and upload-artifact are pinned by full action commits. No Secrets
are referenced; Docker uses a new empty task config for every invocation and
the helper environment whitelist rejects routing/transfer overrides.

Preparation must finish within 90 seconds before entering the 6-minute probe
step. That guard is budget arithmetic, not a prediction of install/restore
speed: 90 seconds + a 6-minute step + two 1-minute report/upload ceilings leave
30 seconds inside the 10-minute job. The script itself retains the original
180/300-second work/cleanup deadlines. It publishes sanitized stage status as
work proceeds. Only `safe-summary.json` (maximum 16 KiB, one-day retention) is
uploaded; keys, dumps, tool bytes, private configs and raw process/install logs
are excluded. A hard runner loss can still leave cleanup unknown; report
fallback cannot turn that state into success.

Before one separately authorized dispatch, the owner must review the final
commit/tree and provide all eight workflow inputs: `source_commit`,
`source_tree`, `zero_spend_evidence_sha256`, UTC `budget_reviewed_at` (at most
one hour old), `included_standard_minutes_remaining` (at least 12 unreserved
Linux minutes), `included_artifact_bytes_remaining` (at least 2 MiB unreserved),
`confirm_zero_incremental_spend=true`, and
`confirm=RUN ONE SYNTHETIC ENCRYPTED PG RESTORE`. No future run is authorized by
this preparation. Hosted cgroup admission, public dependency/tool/image access,
actual crypto-to-PG restore and verified terminal cleanup remain real-run
preconditions, not offline test results.
