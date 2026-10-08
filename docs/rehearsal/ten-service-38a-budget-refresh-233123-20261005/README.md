# Same D25/2MiB reservation: 23:31:23 budget refresh

[Eight exact inputs](inputs.json) bind unchanged K38a/S7df/T599 to the original
owner's 23:31:23 quota, 23:31:47 usage, and 23:32:10 zero-budget/Stop Usage reads,
relayed by the parent. [Fresh evidence](fresh-budget-evidence.json) is a sanitized
receipt, not a raw page hash. [Budget receipt](budget-receipt.json) supersedes the
undispatched 23:00 packet; historical evidence remains unchanged.

The input remains conservative alloc230 and 2097152 artifact bytes. Official
remaining638 is separate. Reuse the existing D25/2MiB row and retain signing70.
V3's old80 reservation was already replaced with actual4 and zero artifacts;
neither old80 nor actual4 is reserved or deducted again here. Other parent-ledger
reservations are not recomputed or changed by D.

Dispatch ref remains `prep/cloud-ten-pg-quoted-config-20261005`, with construction
`38a7156cb82e9c34673f9291924c4a0be4afeaae`, source
`7df871b0c5a6a3bef1042006cb8711fa150bb7c2`, and tree
`599e302dafbea4ad5c3d84ef0de48c3251fc0f39`. The documentation branch is not the target.

Actual job entry must be no later than **2026-10-06T00:06:23Z** for the full
25-minute window. Evidence freshness ends **2026-10-06T00:31:23Z**. The parent
rechecks the target and actual entry immediately before its single launch.
No tests were repeated, code or permissions changed, reservation added, Actions
operation performed, or production resource accessed. [Static seal](validation.json)
checks the refreshed bytes, bindings, inputs, times and unchanged code.
