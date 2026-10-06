# Reviewed 2065 candidate: one D25 budget packet

The [eight exact inputs](inputs.json) bind K2065/Sf350/Te186 to the original
owner's 2026-10-06 00:33:33 quota, 00:33:53 usage and 00:34:04 zero-budget/Stop
Usage reads, relayed by the parent. [Fresh evidence](fresh-budget-evidence.json)
is a sanitized receipt; its SHA-256 is
`0a7a7de348153c081ca3a9bb69e40eb5bee4edc5b020b8225758e3bd461e01fb`.
It is not a private browser-page hash. [Budget receipt](budget-receipt.json) and
[exact packet](packet.json) preserve the source, review and ledger provenance.

Official included units are used1367/2000, remaining633, billable zero, consumed
and discounted USD8.20. The usage view shows Windows663, Linux262 and storage
5.99GB-hours with zero billed SKUs and no alarm. Actions budget and spent are
zero; Stop Usage is enabled. These observations came from the original owner's
authenticated browser; D did not read private billing pages.

Use **alloc200**, a parent-authorized conservative pre-new-D allowance, and
**2097152 artifact bytes** as inputs. The official remaining633 is separate.
One new D25 leaves175; producer80 and sign70 remain protected inside that175,
leaving25 unassigned. Do not first subtract80+70 from the200 input and then
subtract them again. The document mirrors this single-reservation projection;
D does not create or mutate unified-ledger rows.

Prior D run37389646787/job112031423360 lasted296 seconds. Parent confirmed
actual5 units and artifact11381050661 of3161 bytes, replacing its old25/2MiB
reservation. The20 units/2093991 bytes difference releases a reservation; it
is not provider credit. Neither old25 nor actual5 is subtracted again from the
new alloc200. Earlier reconciled actuals and other pending rows remain under
the parent's unified ledger, without a second deduction here.

Rolling active artifacts are56937676 bytes and the stage subset47822151 bytes:
the owner's 2026-10-05 23:02:44 complete95-item inventory plus the known3161-byte
artifact. The parent confirms no other new artifact. This is not a fresh complete
enumeration, and5.99GB-hours is not present artifact occupancy. No provider free
storage capacity is invented.

The final C review is parent-attested:27 tests passed, zero skips,51 checks,
review SHA-256
`b389a9914dbcbfb3ce7350f01802272306092ff537f048a75feafeacbf77ed68`.
D's sealed242 source,50 real-relay and60 construction evidence remains unchanged.
The [candidate evidence](../ten-service-relay-exec-metadata-20261006/README.md)
describes the completed logging and relay repairs and remaining qualification.

Dispatch only from `prep/cloud-ten-local-log-diagnostics-20261006` at:

- K: `2065a01dc7f2bb6218c7ec291333aade9c2addf3`
- K tree: `c9fc6f72e2c34b999cea8f4c5d17a44013ee97c9`
- S: `f350e35bc60ebcf440fa103e14789b09b71e0a0a`
- T: `e186e6663ac335da14c78097587bcac6621428fa`

The documentation branch `prep/cloud-ten-2065-budget-packet-20261006` is not the
dispatch target. The parent rechecks exact ref/head/tree, workflow and unified
ledger immediately before its single launch. **Actual job entry must be at or
before2026-10-06T01:08:33Z** to preserve the full25-minute window; submission is
insufficient. Evidence freshness ends **2026-10-06T01:33:33Z**. Replace the packet
if queued entry cannot preserve that window.

No code/workflow/permission change, repeated test, ledger mutation, Actions
operation or production access occurred. The static seal checks exact bytes,
bindings, review, allocation, rolling artifact arithmetic and clock cutoffs.
Native ten-service and production recovery qualification remain pending the
later exact run.
