# One existing D25/2MiB allocation: reviewed K38a/S7df/T599

This documentation packet binds the unchanged reviewed candidate to the original
owner's fresh budget observations relayed by the parent. It creates no new D
reservation and performs no dispatch. Use [the exact eight inputs](inputs.json)
only after the parent's immediate target and actual-entry-time recheck.

| Binding | Value |
| --- | --- |
| Dispatch ref | `prep/cloud-ten-pg-quoted-config-20261005` |
| K | `38a7156cb82e9c34673f9291924c4a0be4afeaae` |
| K tree | `9007fa7265e8a62875f826ab3b5d4ea8d1171fc3` |
| S | `7df871b0c5a6a3bef1042006cb8711fa150bb7c2` |
| T | `599e302dafbea4ad5c3d84ef0de48c3251fc0f39` |
| Parent-attested final C review SHA-256 | `2ee6be1b1cd74853d2769481790d11cfb34cbe5532a9e7514602631cb68ca0be` |

The documentation branch is `prep/cloud-ten-38a-budget-packet-20261005`; it is
not the dispatch target. C's final review reports 21 tests, 42 checks, zero skips,
and byte-equal patch application. Its raw review file is not available to D.
The runtime's previously sealed local 194 tests and 17 binding checks are
unchanged; no code, workflow or permissions changed for this packet.

[Fresh evidence](fresh-budget-evidence.json) preserves the original owner-browser
observation times: 23:00:37 quota used 1358.7 /remaining 641.3; 23:00:59 Windows661,
Linux257, storage5.94 GB-hours and no alarm; 23:01:14 budget0, spent0, Stop UsageYes.
The dispatch input is the parent's **conservative alloc230**, not official641.3.
The input artifact allowance is the already reserved **2097152 bytes**, not a
claim about exact provider free storage. GB-hours are not current occupancy.

The 23:02:44 complete artifact read is 95/95, active56934515 bytes, including
the stage subset32/47818990 bytes and signing0. The conservative historical
overlay31846224 bytes remains separately recorded. Stage bytes are not added to
the complete active total again. No fresh provider storage limit is invented.

[The receipt](budget-receipt.json) records V3 run37387698992: Windows89 seconds,
failure, conservative4 units and zero artifacts replace the old80/238MiB once.
D does not deduct4 again or add released76 to alloc230. The existing D25/2MiB
row is reused, with no second reservation. The capacity projection is
230 = D25 + signing70 + producer-next80 + cushion55; it does not mutate the ledger.

**Actual job entry must be at or before 2026-10-05T23:35:37Z** to retain the full
25-minute ceiling within freshness ending 2026-10-06T00:00:37Z. The input review
time remains 2026-10-05T23:00:37Z. Submission time alone is insufficient. If
delivery is after23:30UTC or queue delay threatens entry, the parent should
refresh the owner snapshots and replace this packet before launch.

[Packet](packet.json) binds source and construction files and retained resource
gates. [Validation](validation.json) checks byte hashes, the eight inputs, ledger
arithmetic, and the existing pure input gate without invoking cloud work.
The parent alone owns any single launch under existing authorization. Native
exact-image/ten-service qualification and production recovery remain unverified.
No raw private pages, credentials, production data, new grants, keys, storage,
paid resources, production calls or Actions operations are included.
