# Original ledger reopen failures: directed native validation

This independent preparation ref runs the two original failures from product CI
37292908847 against repaired product `5a1548a0ffa903d6ea7ef8a6637cc9e63a2cbf64`,
tree `495a21abfdc6e36146d1edfb74e498aa1af9aa48`. It keeps the real Windows DPAPI,
Qt/API/PostgreSQL assertions, data scale, persistence and waits unchanged.

The entry is `.github/workflows/native-minimum-diagnostic.yml`, already registered
on the default branch. GitHub supports selecting another branch for a manual
workflow and supplying its inputs:
[official manual workflow procedure](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow).
This preparation requires no main edit or new registration.

Open the [registered workflow](https://github.com/justintanghx/CostFlow/actions/workflows/native-minimum-diagnostic.yml),
select **`prep/product-native-reopen-directed-20261005`**, and confirm all five
inputs below are visible before the owner dispatches once. The existing main
entry runs the old 105-case diagnostic; selecting main would run the wrong source
and cases. Check the final published preparation head/tree and workflow bytes
against the private publication receipt before dispatch.

| Required input | Value from the fresh private owner review |
| --- | --- |
| `zero_spend_evidence_sha256` | SHA256 of the complete reviewed private budget receipt |
| `budget_reviewed_at` | UTC timestamp at most one hour old, with timezone |
| `included_standard_minutes_remaining` | Unreserved included allowance after pending and planned allocations; at least 40 |
| `included_artifact_bytes_remaining` | Unreserved included storage allowance; at least 2097152 bytes |
| `confirm_zero_incremental_spend` | `true` after the owner verifies included allowance and zero paid overage |

The private `native-reopen-owner-dispatch-request.json` records exact proposed
inputs. Its billing data is owner-reported; Recovery has no billing administration
access. Reserve unbooked existing runs and the producer/signing/Linux rehearsals
before this allocation. A future full product gate needs its own fresh review.

The single `windows-2025` job has a 20-minute ceiling (40 standard minutes under
the retained Windows multiplier), uses Python 3.13.7 and the hash-locked setup,
and creates only a disposable loopback PostgreSQL instance. The retained
execution preflight must measure PostgreSQL `170011` and the clean exact source.
The eight-minute test step begins only with eleven minutes left in the internal
deadline, retaining three minutes for cleanup and report handling. Attempt 1,
the owner actor and this exact preparation ref are required.

The selection file SHA256 is
`54096f67c57c6716140344527a8b7f63915b6b59be305b2c8e2a7a2c512ec352`:

```text
tests/test_financial_ledger_desktop_postgres.py::test_file_mapping_private_reopen_then_accounting_reaches_postgres[40000-438-projects-086]
tests/test_financial_ledger_desktop_postgres.py::test_real_qt_private_decisions_preview_atomic_accounting_and_display[086]
```

Success requires both exact JUnit parents, zero failures/errors/skips, the actual
pytest zero exit, successful real PG preparation and positive owned cleanup
(postmaster PID absent and the loopback port refused). JUnit uses the retained
XML sanitizer; plain logs use the retained text redactor with bounded reads and
preserve their original local bytes. Oversize reports fail without trimming.

The ZIP must be at most 960KiB, with at most 900KiB of expanded payload; the
upload reservation is 1MiB for one day, with no caches. ZIP members are read back
byte for byte. Failure remains visible in the original logs and report summary.
This is directed product integration validation. Its summary explicitly leaves
the full product gate and complete cloud acceptance unqualified. No retry or
new full CI follows automatically from this preparation or a successful run.
