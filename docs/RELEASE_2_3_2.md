# CostFlow 2.3.2

This patch repairs cloud-read recovery and contract-based project costs.

- Share historical publication-job coverage checks across projects; the observed
  438-project check falls from over five seconds to about 0.21 seconds.
- During a multi-project publication, read shared dropdown directories and
  historical failed-job coverage once inside the protected transaction. Filter
  contract choices for each project's own contract lines; never reuse this
  capture across jobs or acknowledge an unrelated unpublished cost change.
- Retry a failed safe read once, then revalidate a cached read-only view with
  bounded backoff. Editing resumes only after fresh authority is verified.
- Retract all hover-opened navigation panels when the pointer leaves their area.
- Add an editable/exportable Attributed Contract column after Project Name in
  off-process costs. The subject view edits the same cost identity and relation;
  real flow leaves retain the same contract assignment across their two views.
- Calculate each signed contract separately against its linked flow and
  off-process amounts, then include all unassigned costs. Preserve unresolved
  contract scope amounts and manual pending-cost edits. The financial schema
  update republishes existing project facts and edit authority after deployment.
- Preserve typed contract identity when a contract name contains a vertical bar.

Financial-ledger refunds retain their original positive source amount and use a
negative derived cost where accounting creates an off-process entry. Existing
flow matches participate in net comparison without creating duplicate costs.

Verification reuses the focused PostgreSQL, Qt, HTTP and financial checks recorded
for this repair; release binding and the final dropdown edge case receive only
their affected checks. The product owner requested no repeated full product gate.
The production-data rehearsal exposed repeated directory and terminal-job reads;
the additional fix receives focused real-PostgreSQL scope and coverage checks.
Signing, backup/rollback, deployment readback and the real shipping-client update
remain separate release requirements; this document is not a release receipt.

The 2.3.2-only capacity exception retains a 6 GiB minimum with monitoring and
current-data-safe recovery. The original 12 GiB threshold is not claimed. Existing
2.3.1 assets and release evidence remain immutable. General storage cleanup is
deferred until after the release.
