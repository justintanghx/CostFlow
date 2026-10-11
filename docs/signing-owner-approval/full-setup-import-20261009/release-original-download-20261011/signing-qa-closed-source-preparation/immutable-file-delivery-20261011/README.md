# Closed immutable file delivery; exact-run advance-consent contradiction

The correction removes the d90 issue-comment channel and `issues: read` from the
six nested candidate paths. The independent issuer reads three externally
materialized files once, checks independently installed hashes, and publishes the
existing four-member artifact packet. It never polls for owner input, normalizes
approval JSON, fills authority fields, or stamps consent. Missing files or pins
fail immediately. This is a closed transport correction, **not an operationally
accepted unattended solution**.

## Authority fields and runtime binding fields

The following distinction is explicit before any materialization. “Can be
frozen” describes information a real scoped approval could cover; it does not
assert that such approval exists. No actual approved profile/body was available
in this task. All provided templates remain disabled.

| Fields | Classification and treatment |
| --- | --- |
| Product source/version, controller commit/tree/code pins, QA/issuer installation commits/refs/workflow hashes/job names, public CA identity, exact profile/root/package identities, public tool identities, runtime image pins, installer temporary root, limits, cleanup/retention scope | May be selected and frozen before challenge once authentic inputs and a real matching prior approval exist. Source/output pins are evidence, not permission. Never alter these approved bytes at runtime. |
| Profile `enabled`, `signing_allowed`, `key_handoff_approved`, `package_assembly_approved`, `temporary_root_approved`; delivery `delivery_approved`; QA trust `enabled`, `temporary_current_user_root_approved`; outer `enabled`, `installer_execution_allowed`, `machine_public_trust_mutation_allowed`, `owner_elevation_approved`, `owner_interaction_approved` | Actual owner decisions. These must come from real prior approvals covering the precise operations. No readiness record, dispatch selector or ordinary test can set them. The consolidated list is in [owner-decisions.json](owner-decisions.json). |
| Original QA challenge artifact ID/archive size/archive SHA/body SHA/creation time; QA and issuer run/attempt; actual Windows account SID; original job/batch start; original readiness artifact descriptors; authentic ref/source observed for this run | Mechanical observations. The issuer may put authentic values in its non-authorizing readiness and delivery receipt and compare them to approved material. Current consent schemas also place these values inside approval bodies; the issuer has no authority to rewrite those bodies. |
| Authorization `approved_utc`, `expires_utc`, `approval_hashes`, `qa_context`, `challenge`, `readiness` | **Not free runtime substitutions.** The v2 owner authorization covers these exact fields and exact body hashes. `approved_utc` is an actual consent time, not a clock to stamp during binding. |
| `unattended_allowed`, delivery `signing_allowed`/`production_allowed`, QA trust installation/machine-trust/publisher/signing flags, outer signing/production flags | Existing scope restrictions stay false. No new approval framework or unattended grant is introduced. Qualification booleans such as `windows_rehearsal_qualified` require matching evidence rather than an owner permission toggle. |

## Precise contradiction; no authority repair

The original pre-d90 bridge already requires
`start <= challenge.created_utc <= approved_utc <= now < expires_utc`. This is
unchanged in candidate `authorization()`. The unchanged QA trust consumer at
controller96 requires the complete `qa_context`, including exact QA run,
attempt1, workflow/ref, actors and live account SID, and authentic profile/root
identity. The authorization hashes bind the complete QA and outer body bytes.
The trust template's pending text explicitly requests separate approval for the
exact original package/source/profile, CA, account SID and QA workflow/ref/run.

Therefore a body genuinely approved before an unknown challenge cannot satisfy
the consent-time ordering. Mutating it after approval to inject challenge,
readiness, run/SID or hashes violates body immutability. Rewriting the timestamp
as “approved now” would manufacture consent. Neither `unattended_allowed:false`
nor the existing materializer grants a standing delegation to author new exact
consent. The prior timing review itself says future approval cannot be filled
early. This is an authority-contract contradiction, not a cloud-host limitation.

The parent must match actual prior approvals and determine whether they contain
an explicit delegation compatible with the unchanged consumers. No such
delegation is asserted here. If the exact-run rule must change to allow standing
scoped authority plus mechanical binding, that is a separately reviewed authority
change; this correction does not implement or approve it. The user's requested
pure-cloud operation cannot be honestly marked complete under current semantics.

## Concrete source change and file interface

[bridge-review.diff](bridge-review.diff) is the short human-readable bridge
delta. [immutable-file-delivery.closed.patch](immutable-file-delivery.closed.patch)
contains the exact six-path zero-context incremental change (apply with
`--unidiff-zero`) against the d90 candidate bytes
in [source-binding.json](source-binding.json). The larger patch size comes from
the existing duplicated inline base64 workflow copies; the Python change removes
the comment implementation and replaces it with one bounded file reader.

The independent materializer must supply these original ordinary files
outside the controller checkout:

| Relative to issuer `RUNNER_TEMP` | Independently installed hash |
| --- | --- |
| `costflow-qa-exact-run-owner/material/owner-authorization.json` | `OWNER_AUTHORIZATION_SHA256` |
| `costflow-qa-exact-run-owner/material/qa-approval.json` | `QA_APPROVAL_SHA256` |
| `costflow-qa-exact-run-owner/material/outer-approval.json` | `OUTER_APPROVAL_SHA256` |

The pin values remain blank in the disabled issuer. This task provides no
automated consent source or new materializer authority. A real post-challenge
authorization is still necessary; inventing an automatic source would conceal
the contradiction. The issuer does not derive the independent expected hashes
from files. It holds and copies their exact bytes; the receiver authenticates
the completed issuer and packet before passing the exact QA/outer bytes to the
original consumers. Configuration v3, readiness v2 and receipt v3 distinguish
the removed transport fields. Owner consent stays v2 with unchanged rules.

Original readiness/challenge 60-second windows, original QA batch 1170 seconds,
single-attempt identities, single issuer selection, non-overwriting artifacts,
exclusive replay claims, live-run cancellation checks and identity controls
remain. Issuer outer timeout stays the d90 three-minute unreserved cap; this
adds no budget or reservation. Both candidate job gates are literally false,
and the issuer first step still exits1. No active workflow, controller code,
production, credentials, security setting, tag or V7 registration is modified.

The changed bridge belongs to the new CostFlow preparation commit/tree, never
96c23eed. Controller96 remains unchanged. Product recommendation stays e175 /
tree8ecb5d37 / 2.4.7-rc.1; 2.4.6 stays the baseline. The d90 packet is historical
and preserved byte for byte, including its rejected comment design.

## Evidence and remaining blockers

[Focused results](focused-results.json) and [JUnit](focused-results.junit.xml)
record 32 passing inert tests, including exact noncanonical body-byte roundtrip,
immediate missing-consent rejection without a human wait, strict permission and
identity rejection, immutable independent hashes, replay, stale readiness,
original challenge/batch expiry and cancellation. Test code denies socket and
process creation and supplies only fake GitHub metadata/archives. The positive
transport fixture models synthetic consent **after** a challenge and proves no
advance authorization. It is not a real approved body or native qualification.
Static checks retain the original authority/identity/time-limit functions and
verify inline bytes, hashes, disabled gates and exact patch application.

No prior seven-path review, supplier review, unsigned Windows run38150392508,
Actions, signing or native test was rerun. No full product gate was run: this is
isolated closed preparation source with focused inert checks authorized by the
task. No `costflow/` code changed, so application docs generation is unnecessary.

Besides the consent contradiction, outstanding work remains actual Signing
installation commit/tree/modes/ref, independent materializer grants and genuine
body hashes, same-e175 six-job CI/canonical producer originals, runtime/package
outputs, matching custody/trust/cleanup evidence and fresh resource admission.
No different-source CI pass is accepted. V7 registration remains separate.
The parent reconciles [owner decisions](owner-decisions.json) with prior grants;
this task asks the owner no new question and grants none of these permissions.
