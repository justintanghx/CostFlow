# Full cloud qualification — local preparation, 2026-10-01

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
| Isolated staging | Existing PG migration/restore and runtime tooling; machine-readable binding template below | Provider/resource/account, separate API+PG, isolation, hostname/TLS, synthetic/deidentified data and approval evidence missing |
| Interactive Windows | Existing signed GUI/Sandbox generator, Full Setup checks and unsigned build entry | No licensed interactive VM, actual current-candidate installer, baseline/rollback identity or GUI/install/upgrade/uninstall receipt |
| Signing | Signed-build manifest, Authenticode and signer matching tooling | Current certificate, approved subject/service eligibility, custody and current-candidate signed bytes unverified |
| Production backup → isolated restore | Existing read-only backup inventory, migration/reapply, business restore and application restore gates | Shanghai Lighthouse instance/authorized read-only route and exact DB backup coverage unknown; no isolated target or restore/readback receipt |
| Formal performance / release | Workload and release controls exist | Exploratory performance work is frozen. Formal performance remains in the master plan before release-final signing; no release or production readiness claim |

## One local evidence-binding entry

Copy [the template](cloud_full_plan_manifest.template.json) to a new private
location outside the repository. Fill it with **identifiers and evidence files
only**: no DSN, password, key, certificate private material, backup dump, real
source file or browser profile. Each evidence entry has an absolute local path
and its actual SHA-256. The source commit/tree must equal a clean checkout and
`lock_sha256` must match `requirements/cloud-locks.json`. The staging endpoint
must use a separate HTTPS hostname. The Windows VM and isolated restore target
must have different identities from production. Source evidence should identify
the resource, approved scope and exact target; a path/hash by itself does not
prove its content true.

Run locally, with a new output path:

```text
python scripts/cloud_full_plan_preflight.py --manifest <private-manifest.json> --output <new-report.json>
```

Missing fields, unreadable or changed evidence, dirty source and absent approval
records yield exit 2 with field names only. A complete set yields
`evidence_bound_unverified`, **never a PASS or authority to execute**. Operator
review and the existing executable gates remain necessary. The provided blank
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
  `costflow.signed_build.v1` manifest and candidate/fixture/runtime/operation
  manifests once signed artifacts exist. Its generated host/Sandbox script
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

Before any later execution, bind the final candidate commit/tree/locks and
recollect the retained node inventory on each OS. Budget, runner versions,
artifact retention and each paid/action scope require a new reviewed entry;
the older C-only $1.96 calculation predates the later foundation compute and
must be recalculated. All failed and skipped coverage remains visible.
Signing preparation can proceed now, but the master plan places the formal
performance gate before the final signed build. This handoff does not reorder
that release sequence.
