# Reviewed d3c2 candidate: existing single D25 budget packet

[Eight exact inputs](inputs.json) bind construction `d3c2f9abbfc8384acfd8015b54c6de7be42ce8cd`, source `7734008073f6f17ae635a41310136186648213df` and source tree `ec30963b7642064ab25d2e981066a370d016566d` to the parent's fresh official observations and completed C review. [Fresh evidence](fresh-budget-evidence.json) SHA-256 is `3016f6d9551ed5a31ea723016f928f3c4fb30a83fa34f6f583577a65a1a97892`. This is a sanitized receipt hash, not a private browser-page hash. [Budget receipt](budget-receipt.json) and [exact packet](packet.json) retain the observation, review and sole-ledger provenance.

The original owner's authenticated GitHub billing read at **2026-10-06T01:06:04Z** reports used1373/2000, remaining627, billable USD0, consumed and discounted USD8.24. The 01:06:25Z usage view reports Windows663, Linux268 and storage6.04GB-hours, all SKUs billed USD0 and no alarm. At 01:06:39Z the budget is USD0, spent USD0, and Stop Usage is enabled. D received these observations from the parent and did not access private billing pages.

Use **alloc200** and **2097152 artifact bytes** as workflow inputs. Official remaining627 is recorded separately. The next D25/2MiB is **already reserved once** in the parent's unified ledger; integration V4 resource preserves that same reservation. This packet reuses it and creates no second row. Producer80, sign70 and D25 each occur once inside alloc200: the D25 projection leaves175, including the protected150 and an unassigned25. Do not pre-subtract80+70 from the200 input, subtract D25 twice, or automatically reduce the ceiling by30 for each attempt. D does not mutate any ledger.

Prior D run37395296403/job112049722926 lasted322 seconds. The parent confirms actual6 units and artifact11383017920 of3281 bytes, replacing the old25/2MiB reservation **once**. The difference19 units/2093871 bytes releases a reservation; it is not provider credit. Neither the old25 nor actual6 is subtracted again from alloc200. Earlier actual5/3161B from run37389646787 remains reconciled history and is not applied again.

The parent's **01:08 UTC complete CostFlow enumeration** read97 items and reports nonexpired artifacts56940957 bytes, stage34 items/47825432 bytes, and Signing0. This supersedes the previous rolling artifact estimate. D did not repeat the inventory. Retain the older deletion-history upper bound31846224 bytes as history; it is not new reclamation or additional free storage. The displayed6.04GB-hours is not current occupancy, and no provider free-storage balance is invented.

The completed C review is parent-attested:102 focused tests,123 archive inputs, six actual import checks, and root/canonical checks all passed. Review SHA-256 is `614be40873e3a049440c02843fee18a14f2c8248d5dce4fdde3024ea68d98102`. D's existing99 source and26 construction tests remain sealed, with zero failures and skips; none were repeated for this packet. [Source correction evidence](../ten-service-seed-source-paths-20261006/README.md) retains the exact root-path failure, bounded correction and qualification limits.

Select **`prep/cloud-ten-seed-code-20261006`** as the workflow dispatch ref. Its remote HEAD equals the input construction SHA:

- K / ref HEAD: `d3c2f9abbfc8384acfd8015b54c6de7be42ce8cd`
- K tree: `c13278d8bac7306db4351928152447668b38c17c`
- S: `7734008073f6f17ae635a41310136186648213df`
- T: `ec30963b7642064ab25d2e981066a370d016566d`

The documentation branch `prep/cloud-ten-d3c2-budget-packet-20261006` carries this packet. The parent checks the exact code ref/head/tree, unchanged workflow and sole ledger immediately before its one launch. **Actual job entry must be at or before2026-10-06T01:41:04Z** to preserve the full25-minute window; submission alone is insufficient. Evidence freshness ends **2026-10-06T02:06:04Z**. Refresh the packet if queued entry cannot preserve that window.

Only this packet was prepared and published. No code, workflow, permission or production change, repeated test, ledger mutation or Actions operation occurred. No integration/main merge or additional authorization was requested. Native ten-service and real-data production recovery qualification remain pending actual execution and their existing gates.
