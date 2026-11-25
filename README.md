<p align="right">English · <a href="README.zh-CN.md">简体中文</a></p>

![CostFlow X — project cost management from budget to payment](docs/assets/costflow-overview.svg)

# CostFlow X

**Cost management for California residential development and construction.**

Integrates project budgets, contracts, approvals, and payments to support cost tracking, multidimensional analysis, and reconciliation.

<!-- release:start -->
**Published desktop release: [2.4.26](https://github.com/justintanghx/CostFlow/tree/v2.4.26) · Windows x64**

[Download Windows installer (Full Setup)](https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/velopack/CostFlow-Full-Setup-2.4.26.exe) · [Source tag](https://github.com/justintanghx/CostFlow/tree/v2.4.26)

For a new installation, use Full Setup above. For an existing installation, use the in-app update prompt.
<!-- release:end -->

## One project, connected cost records

Built for residential developers, construction project managers, cost managers, and finance teams who need to review a project's budget, commitments, approval records, and payments together.

CostFlow brings exported Lark and Ramp records into a shared cost workbench. Teams can trace a summary back to its source, review uncertain classifications, and compare costs across projects, cost codes, contracts, suppliers, and time.

![Budget-to-payment cost review workflow](docs/assets/costflow-workflow-en.svg)

Approval and payment records come from connected source data; CostFlow supports their cost review and reconciliation. Approval execution and payment processing remain in the originating systems.

## What the workbench covers

| Area | Work supported |
|:--|:--|
| **Budgets** | Import project budget workbooks, retain versions, and compare budget detail with project costs. |
| **Contracts** | Review commitments and contract attribution; allocate contract costs across projects and cost codes. |
| **Approvals & payments** | Import Lark and Ramp source records, preview source differences, and review payment timing and detail. |
| **Dynamic cost** | Inspect incurred, pending, and dynamic cost by project and cost-code hierarchy, with source detail behind the totals. |
| **Multidimensional analysis** | Move between Cost Summary, cost-code detail, Contract Ledger, Payment Timeline, supplier views, and cost reports. Filter, search, and export for further review. |
| **Reconciliation** | Compare imported ledger records, investigate differences, and retain explicit manual decisions and corrections. |

## A practical review workflow

1. **Establish the project baseline.** Organize project information, cost codes, suppliers, budgets, and contracts.
2. **Bring in source records.** Collect or import supported Lark and Ramp exports; inspect the change preview before confirming an import.
3. **Review attribution.** Check project, supplier, contract, and cost-code matches; resolve uncertain records and adjust allocations with the required permissions.
4. **Follow cost movement.** Compare budget and dynamic cost, inspect payment periods, and trace differences to the underlying records.
5. **Reconcile and report.** Record review decisions, retain change history, and export or save cost reports for the next review.

## Desktop interaction, shared data authority

![Desktop, Business API, shared database and background workers](docs/assets/costflow-architecture-en.svg)

The server calculates shared financial results. The Windows installer includes a complete business database as of its release. After the first organization sign-in, users can open projects, FLOW, budgets, and contracts locally. During an outage or a background update, they can continue to browse, search, and filter the last verified data. The desktop retrieves changed records and results from the server.

Browser sessions used to collect third-party records and download attachments stay on the desktop. Legacy SQLite modules remain in the repository for migration and tests; they are not the shared business database for the released cloud runtime.

## Collaboration and data protection

- **Organization access.** Signed-in organization members can read all business data. Edits still require the existing server-side role and project permissions.
- **Concurrent work.** Server revision checks reject conflicting edits; change notifications refresh other clients. An uncertain request requires recovery or retry rather than an assumed success.
- **Traceable changes.** Source records, manual attribution, and business change history support investigation and reconciliation.
- **Local and shared data have different boundaries.** Settings, verified caches, browser profiles, and downloaded files reside on the device; shared records are sent to the configured business service. Use company-managed devices and approved storage locations.

Optional AI services depend on deployment configuration. Review the selected provider and the data sent before enabling them.

## Install and update

Use the **Windows x64 Full Setup** linked above. Sign in with the account and project access supplied by your organization. Third-party source collection also requires access to the relevant Lark or Ramp workspace.

Existing installations can use the application's update prompt. If an older installation cannot update or reach the login screen, use the verified Full Setup. Windows may show a trust warning for the current internally signed distribution; follow your organization's software approval process.

The repository is private, so source and GitHub release pages require repository access. The official installer link is provided separately for users.

## Published version and direction

<!-- highlights:start -->
**Available in 2.4.26**

- Make Lark primary sign-in; move native password login into About.
- Hide native password changes for Lark sessions without changing account permissions.
- Refresh project type and cost-owner display without recomputing financial facts.
- Use verified small grid deltas for Project Info and Cost Summary when the matching API is deployed; keep safe full-response fallback.
- Recover budget preview results after timeouts or lost replies using the original request, with no duplicate import or automatic confirmation; preserve batch progress and diagnostics.

Published source: [`36f55ef607eb`](https://github.com/justintanghx/CostFlow/commit/36f55ef607eb120d8b7337203f5581efa480f212).
<!-- highlights:end -->

**Planned work:** continue improving review clarity, large-data responsiveness, integration reliability, and account experience. Version 3.0 work is in development; it is not included in the published capabilities described here. Priorities and release timing remain subject to verification.

The homepage version is generated from the official update feed, checked against its Git tag and tagged source version. Each release requires an English/Chinese feature review and a review of these diagrams. See [README release maintenance](docs/README_RELEASE_MAINTENANCE.md).

## Source guide: standard project names (2.4.10 client)

In Project Info, choose Import → Review API project names. Review complete previous and standard names, source parents, and existing-project candidates. Leave unselected entries pending; historical entries whose source changed or disappeared cannot be submitted. Keep the existing project identity when the match is explicit, and choose a new project only when it is genuinely new. Review the original import preview before confirmation.

The existing server collects and imports source data. After a review decision is saved, the background task updates calculations and views; a saved decision and completed calculations are shown separately. A software upgrade does not confirm pending projects for the user.

## For contributors

Start with [AGENTS.md](AGENTS.md), [Development](docs/DEVELOPMENT.md), and [Storage lifecycle](docs/STORAGE_LIFECYCLE_RUNBOOK.md). [CHANGELOG.md](CHANGELOG.md) contains development history, including candidate entries; the published block above identifies the homepage release.

```powershell
python -m pip install -r requirements.txt
python -m costflow
```

Source execution also needs the organization's approved service configuration and account access. Release builds and production changes follow the existing release gates; documentation maintenance does not replace them.

© 2026 Huaixin Tang · Cost Studio. All rights reserved.
