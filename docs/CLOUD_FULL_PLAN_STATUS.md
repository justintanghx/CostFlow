# Full cloud qualification — local preparation, 2026-10-01

**Cost limit: USD 0 additional charges.** Reuse already paid resources or
verified included allowances only. No new VM, paid staging, certificate service,
CI overage, storage overage or production experiment is authorized. Cloud CI
still consumes metered minutes: [GitHub's billing rules](https://docs.github.com/en/actions/concepts/billing-and-usage)
say private repositories receive plan-dependent included minutes/storage and
charge beyond them. Verify the actual account's remaining allowance and an
existing overage block before any run; do not infer free capacity from a timing
API returning zero. If either is unverified, the run stays blocked. Local
THUAIXIN hardware already paid for can look cheaper because its marginal
hardware charge is hidden; the user authorized only one read-only signing
inspection there, not local development. That inspection failed before opening
the machine, so it established no current certificate fact.

The user ordered the complete cloud plan before any further performance work.
Current product candidate and local harness checkpoint: branch
`local/costflow-regression-restore-20261001`, commit
`5aa8328926ce3b1076210d16fbb5e494945e9e4c`, tree
`a07b1323b4e28ea4243c01c4aa2d7973009ba7f1`. The one uncommitted
performance-document review and its exact patch are preserved at
`/workspace/costflow-bundle-profile-20261001/cloud-plan-stop-checkpoint.json`.
It records a rejected design, not an accepted product change. No new benchmark,
CI, push, resource creation, authentication or production action followed.

| Gate | Repository preparation | Operational status |
|---|---|---|
| Cloud development foundation | Python 3.13.7 hash locks, reproducible entry, isolated Linux 1k/1.5k four-editor smoke; targeted hosted Windows/PG finance runs | Those scoped runs passed; full cloud plan incomplete |
| Complete A/B/C | Exact-node lane and C orchestration in [regression/restore plan](CLOUD_REGRESSION_RESTORE_NEXT.md) | Collected locally on earlier source, not executed as one complete final-candidate gate; historical failures remain |
| Isolated staging | Existing PG migration/restore and runtime tooling; disposable API+PG on an included Linux runner is the first zero-charge candidate, with synthetic data and loopback TLS | Included quota/overage block and actual runner execution unverified; a persistent separate staging host is unavailable unless an already paid isolated resource exists |
| Interactive Windows | Existing signed GUI/Sandbox generator, Full Setup checks and unsigned build entry; included Windows runner can run native/offscreen and package checks | No verified licensed interactive cloud session; hosted automation cannot be called visible GUI/UAC acceptance, and no new paid VM is planned |
| Signing | Signed-build manifest, Authenticode and signer matching tooling | Current certificate, subject/service eligibility, existing custody and current-candidate signed bytes unverified; no new signing service is planned |
| Production backup → isolated restore | Existing read-only backup inventory, migration/reapply, business restore and application restore gates | Shanghai Lighthouse identity is visually suggested but unbound to authorized access; exact DB backup coverage and no-charge isolated restore target unknown |
| Formal performance / release | Workload and release controls exist | Exploratory performance work is frozen. Formal performance remains in the master plan before release-final signing; no release or production readiness claim |

## One local evidence-binding entry

Copy [the template](cloud_full_plan_manifest.template.json) to a new private
location outside the repository. Fill it with **identifiers and evidence files
only**: no DSN, password, key, certificate private material, backup dump, real
source file or browser profile. Each evidence entry has an absolute local path
and its actual SHA-256. The source commit/tree must equal a clean checkout and
`lock_sha256` must match `requirements/cloud-locks.json`. The staging endpoint
must use a separate HTTPS hostname, which may be loopback on a disposable CI
stack with its own verified TLS certificate. `cost_policy` fixes incremental
spending at zero and requires external evidence of included usage and an
existing overage block. The Windows VM and isolated restore target
must have different identities from production. Source evidence should identify
the resource, approved scope and exact target; a path/hash by itself does not
prove its content true.

Run locally, with a new output path:

```text
python scripts/cloud_full_plan_preflight.py --manifest <private-manifest.json> --output <new-report.json>
```

Missing fields, unreadable or changed evidence, dirty source and absent approval
records yield exit 2 with field names only. A complete set yields
`evidence_bound_unverified` and exit 3, **never a PASS or authority to execute**.
Both outcomes are nonzero so a shell chain cannot treat this inventory as an
execution gate. Operator review and the existing executable gates remain
necessary. The provided blank
template is deliberately blocked.

## Existing execution and acceptance owners

- Staging: verify the provider/account/resource identity and independent DB,
  network and TLS scope before running the retained migration, rollback and
  application readback tools. `scripts/phase9_application_restore_gate.py`
  requires `--apply`, an exact expected manifest/database/source identity and
  separate business/migration evidence outputs; it must target an authorized
  isolated database. The retained Docker recovery partition is distinct from
  an actual backup restore. Never infer production backup coverage from a
  managed-DB policy when PG may run in a Lighthouse container.
- Windows: use `scripts/phase9_windows_sandbox_config.py` with the exact
  candidate/fixture/runtime/operation manifests once signed artifacts exist.
  Historical 2.2.2 retains `costflow.signed_build.v1` and host/Sandbox support.
  Explicit 2.4.6 uses `costflow.product_recovery_signed_build.v1`, full executed
  BUSINESS inputs and a source-pinned v2 plan on an isolated Windows host;
  current full evidence paths are not supported by Sandbox mapping. The script
  verifies actual launched image hash/signature and fresh Full Setup login.
  Separately record interactive focus/paint, two-client convergence, UAC,
  baseline-to-candidate upgrade, cancellation, uninstall and rollback. The
  cloud VM's license and test-account approval are operator gates; offscreen
  hosted tests do not cover them. Reject an old-writer downgrade until its
  manual-cell behavior is proven safe.
- Signing: identify the eligible subject/service and current certificate before
  any signing. Reuse the signed-build/promotion manifest and Authenticode
  validators; compare signer thumbprint, actual bytes, launched image and
  source/archive identity. Prior-release signatures do not certify this build.
- Backup: first inspect the existing Shanghai Lighthouse/PG backup references
  read-only against the exact instance and database fingerprint. Restore only
  to a separately identified isolated target. Use the existing application
  restore gate for migration rollback/reapply, roles/RLS, business facts and
  application readback. `phase9_ops_backup_restore_monitoring.py` has a
  read-only default; its `--run-restore-drill` and monitoring-install options
  are actions and are not part of this preparation.

### Candidate producer compatibility (local unit qualification only)

The existing `phase9_product_behavior_runner.py collect` and
`phase9_product_behavior_parity.py evaluate` commands now accept explicit
`--release-version 2.4.6`; omitting it preserves 2.2.2. Current evaluation also
requires `--source-commit` and `--source-tree` matching `--current-ref`.
Collection retains its exact clean-checkout requirement. The version and source
pins pass through BUSINESS binding, loopback runtime validation (including child
process selection), and report revalidation. Runner/report v1 schemas remain;
the report copies the validated evidence identity, never relabels old evidence.
Nonexecuted/unverified receipts, changed bytes, source/version mismatch and
missing oracle provenance remain failures.

Synthetic unit fixtures verify producer-to-report-to-v2-GUI binding and the full
unit action/import manifests. They do not certify real signed bytes, PostgreSQL,
interactive Windows, installation/update or release readiness. The remote
`v2.2.0-phase9` oracle tag remains missing, so the shipped oracle gate stays
blocked. The v2 host acceptance aggregate remains unverified with manual Windows
gates pending. Complete cloud-chain setup under **USD 0 incremental monetary
spend** before any performance or broad A/B/C run; this compatibility work grants
no execution, signing, trust-store, resource or publication authority.

## Existing Shanghai Lighthouse and connection path

The user's console screenshot shows Shanghai zone 2, instance ID displayed as
`lhins-aj1j9uqu`, Ubuntu 22.04/Docker 26, running, 4 CPU/4 GiB, 40 GiB SSD,
and a 300 GiB/month transfer bundle at 3 Mbps. These are visual observations,
not a live identity or capacity readback. The key field says “前往绑定”; it does
not establish whether an SSH key is already authorized inside the OS. This is
the **production** host, so its apparent spare CPU/disk or included transfer
cannot justify staging tests, GUI work or a backup restore on it.

For future read-only inspection, first confirm the exact instance ID and
authorized route in Tencent's console. Tencent documents login to an existing
Lighthouse Linux instance by [SSH with an associated key or password](https://cloud.tencent.com/document/product/1207/44643);
[CAM](https://cloud.tencent.com/document/product/598/18564) can separately
scope console/API metadata visibility. The preferred persistent cloud route is
an existing approved SSH identity in an approved secret store/agent, bound to
this instance's verified host key and a read-only OS role. Confirm reachability
from the chosen cloud workspace before relying on it. Do not put an SSH key in
Git, CI artifacts or chat, reuse a production DSN, bind a new key, alter the
firewall or probe the public host under this preparation. Console-only read
access can inventory provider backup metadata but cannot by itself prove
Docker PostgreSQL backup coverage or restore success. Any new OS account/key,
network rule or resource needs a separate exact approval and zero-cost check.

Previous release documents show genuine signed 2.4.6 application bytes and
Windows Sandbox updater acceptance with signer thumbprint
`91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`; 2.4.0 records a validated
signer chain. This proves the historical signing route existed. It does not
prove a current certificate, private-key availability, legal subject/service
eligibility, or that the new candidate was signed. The attempted read-only
THUAIXIN inspection did not reach the host, so those facts remain unknown.

Before any later execution, bind the final candidate commit/tree/locks and
recollect the retained node inventory on each OS. Runner versions, included
minute/storage headroom, zero-overage setting and short artifact retention
need verified readback. The older C-only $1.96 calculation predates the later
foundation compute and is superseded by the USD 0 incremental-charge rule.
If included headroom or an isolated resource is absent, stop that gate and
report the remaining coverage gap. All failed and skipped coverage remains
visible.
Signing preparation can proceed now, but the master plan places the formal
performance gate before the final signed build. This handoff does not reorder
that release sequence.
