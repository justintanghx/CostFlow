# Signing v5 proposal bound to isolated retained CI

This offline proposal supersedes the earlier, uninstalled v5 proposal in
`docs/control-rebind-v5-20261005`. That packet and the older v4 proposal remain
unchanged as history. Actual owner-installed v4 and historical v1/v2/v3 tags must
remain unchanged. Recovery has created no tag, authority variable, dispatch,
Secret, access grant, default-branch change, or production mutation.

The reviewed product prep is `5713c498bd7121e0d91cc20ad2eb6eaceeb20547`, tree
`1a60bf006d5d4f3232cb1f382115fe13fa9b09ad`. Its CI workflow SHA-256 is
`417acbb1db3b2aac807a9ca9ce6646ee5bf87201fbdfbdb2f23de88d72f7498f`.
Both producer and receiver require all six successful job names:
`windows-a`, `windows-b`, `windows-c`, `postgres-server`,
`postgres-publication`, and `postgres-coverage`. The exact 11,423-node collection
assigns every retained node once; all 735 C nodes remain required. This local
collection and the offline models do not establish a passing native product CI.
The ledger terminal failure from run 37277861168 remains to be fixed and verified
before the next authorized formal gate.

The producer proposal is `costflow-unsigned-generic-v2`, commit
`7afa9e889a5f98ea88b02ef747406dddd045482e`, tree
`1ed43eb0fd074633eb015dd4247202eaffbbd66a`. Workflow SHA-256 is
`620cca3103386c8616e56185ef5f9a1be5d9ef901cde24989890cce6d494d747`;
policy canonical SHA-256 is
`b82e9f07bdb96d02d9321164b651a93c917d591c850d4e1dce219ecc1dacab2e`;
policy raw SHA-256 is
`dc3e628f593bd941c26d918e90be5dcff301d9d948ce5d31f9f1f75e9ba8e163`.
The manifest binds all fifteen actual control files and five frozen overlays.

The complete 37-file receiver proposal uses `costflow-signing-fixed-v5`.
Its workflow SHA-256 is
`d2739f884873f3a7b7a5e271f174b5c632dae7b0666dd3f65fe35bc2a8fb0db6`;
policy SHA-256 is
`82382db24045fce4b276fff99a4b59070a3a8322330749a4ff17bfffbf1db535`.
Core REF, metadata, Root, source map, producer identities and shared exact-ref
preflight agree. The current checkout's workflows and policies remain disabled;
the archive contains enabled installation proposals only. Its final Signing
commit/tree must be computed from fresh original owner registration/tree and all
37 controlled blobs, preserving unrelated entries and the default branch.
Recovery has only the parent's partial v4 owner readback, so those identities
and the real new build-artifact authority remain pending.

The manifest SHA-256 is
`fa66561c47d3a149e3084abfe7e659efe031703ff6091fbeb087712ceebdf76f`.
Independent review checked every ZIP member, Git mode/blob, producer pin and
overlay; it also verified the old v4 three-job policy remains in the reviewed
baseline allowlist and the new six-job policy cannot masquerade as that baseline.
The final 11-case focused suite passed with zero failures, errors or skips. It
executed actual PowerShell 7.5.4 workflow bodies and real CLI predicates. API, CI,
SDK, PFX, signing, TSA and Root observations remain explicitly offline models.
All six missing required-job observations and insufficient capacities 319, 320
and 419 were rejected. Six cleanup/handoff fault cases blocked result upload.
See the separate full-scale JUnit and `validation.json` for the additional
3,106-file, 421,692,477-byte positive transport case.

## Budget and existing owner entry

The parent authenticated owner browser reported 960.3/2,000 included minutes,
1,039.7 remaining, billable $0 and Stop usage at $0 enabled at 08:46–08:47 UTC.
The provider exposes no precise per-run accounting cutoff. Reserve 270 weighted
minutes for CI, 80 for the producer and 70 for Signing: 420 total, leaving 619.7.
An extra conservative 168-minute buffer for the just-finished run leaves 451.7
and may double count usage already included. CI reserves 55 MiB of reports for
one day; caches remain disabled. Refresh owner billing before execution and keep
the $0 hard stop. These are owner-reported observations, not a Recovery billing
API readback.

Use the existing installer and owner tools in a clean owner preparation checkout.
Verify this manifest and object-pack hashes before importing producer objects;
create only absent v2/v5 tags without force and reuse existing registrations.
Use reserved approved batch
`d7a3afb348bc13a969d52fc81bb55073db87538d0c84e4a49a7d58d09d558053`.
The consumed historical batch and expired artifact 11285802911 cannot be reused.
No Secret values belong in baseline inputs.

`RebindPlan` takes this packet, its exact manifest hash, fresh registration JSON
and baseline hash, the ordinary original 37-file baseline ZIP, current billing
hash, approved batch and at least 420 available weighted minutes. It produces
reviewable Git-object/tag and authority data without an API write. After the real
producer artifact exists, `RebindAuthority` takes that saved plan and its hash
plus the actual artifact ID; it preserves the already-frozen Signing identity
and approved custody fields. Keep the original helper's strict byte, import,
ownership, cleanup and authority guards. Never use the earlier v5 packet's pins
with this six-job CI topology.
