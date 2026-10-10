# Disabled derived package owner and completed-package intake

Base `1aebadb2791d02b3808f4019a5d35a89d3e99564`, tree
`59188ce4d93263c1b3fc1b51b51fa72e3c7b589c`. This is preparation code for a
separate fixed Signing stage between authenticated EXE signing and secret-free
installation QA. The installed Signing V7 reference, legacy EXE/signing policies,
native C#/key/certificate lifecycle and outer QA module remain unchanged.

Every new activation, signing, custody, assembly, temporary Root and Windows
qualification flag is **false**; fixed tags, installation/code identity, exact
product source, public tools and operational qualification remain pending.
The workflow has a literal false job condition and no credential provisioning.
No Actions, real signing, installation, tag, PR, release or production operation
was performed. Windows acceptance and a complete operational signing chain are
not claimed. Installer wrapper signing still has no activated or qualified path.

## Closed execution path

The PS supervisor first checks the immutable profile, code/tool bytes, actual
Signing hosted context, clean CostFlow implementation commit/tree and existing
compiler/extractor qualification gates. Its owned public worker then fetches
fixed GitHub API records and original completed EXE and unsigned producer ZIPs.
An independent read-only API barrier rechecks the original identities and latest
same-source CI before the supervisor reads existing custody or acquires temporary
CurrentUser Root. No supplied JSON is treated as authenticated GitHub evidence.

The native owner remains in this same pwsh process. Public Python, vpk, compiler,
Git, signtool and verifier children use closed public environments; only explicit
read-only acquisition phases receive existing read tokens. The worker clears
its acquisition tokens before native verification/pack. The three exact roles
are stub, Setup and Full Setup, in that order, tied to one actual live Invocation,
its original deadline, predecessor event and sealed package. There is one vpk
pack and one Full Setup compile. Per-role original requests, manifests, fresh
metadata, approvals, native outputs and cleanup are retained as public evidence.
Paused callbacks are never presented as completed producer runs.

Before each native role and final publication the fixed APIs are queried again.
The roots require actual fixed tag/workflow bytes, source commit/tree and Python/
lock identity, current CI bytes, latest successful same-source CI attempt 1,
all six jobs, owner/producer subject, artifact membership, original ZIP digest,
one-day expiry and complete bounded history. Previous failed/cancelled runs also
consume the root; changing the profile fingerprint cannot evade root replay.
No token follows an artifact storage redirect. No extra target is admitted.

The worker must terminate successfully after the private-reference release ACK.
The supervisor must observe its PID/birth, stopped process, empty/closed public
Windows Job and exact-context Root cleanup. Unknown timeout, cancellation,
process/key/certificate/Root cleanup withholds final package publication. Native
OS calls and abrupt termination retain their existing lifecycle; their physical
Windows cancellation/cleanup guarantees remain an explicit activation blocker.

## QA interface and owned output

```python
from scripts.cloud_signed_package_intake import consume_signed_package

completed = consume_signed_package(
    policy_path, policy_sha256, owner_run_id,
    artifact_id, artifact_sha256, destination, deadline=deadline,
)
# Reuse the outer QA host guard and then clear_functional_download_credentials().
# Install completed["setup_path"] / completed["full_setup_path"] directly.
# Do not call pack_verified_payload or reconstruct a wrapper Invocation.
```

`deadline` is one `time.monotonic()` deadline, with at most 1200 seconds remaining.
`destination` must be a fresh absolute ordinary directory. The arguments contain
only fixed identifiers and SHA-256 values, never API snapshots, callback selectors
or asserted success/qualification. The function acquires the original completed
stage artifact itself, verifies its complete inventory and original EXE/producer
archives, checks all three native signatures and cleanup/readback edges, reads
every nested package byte and independently extracts the final Inno payload.
It rechecks current API evidence and unchanged bytes before returning paths.
No live Invocation is created, restored or accepted by the consumer.

Both extraction layers and bounded embedded-root member reads use the same
deadline. ZIP names, duplicates, total expansion and every receipt's declared
JSON size are checked before any receipt decompression. The final barrier also
re-authenticates the original producer and artifact identity after the second
full verification; a newer same-source producer withholds the intake readback.

The tracked profile is a disabled template only. A future independently reviewed
activation profile must live at the literal ordinary path
`RUNNER_TEMP/costflow-derived-approval/profile.json`, outside the implementation
checkout, and be supplied with its explicit SHA-256. Its implementation commit,
tree and exact code hashes refer to the unchanged clean checkout; the profile is
not part of that tree and never pins itself. Public/native routes bind and reread
those original profile bytes. Wrong locations, links, modified profiles/code or
dirty implementation state are rejected. No activation profile was installed.
The PowerShell entry keeps the supplied `PolicyPath` parameter separate from
its resolved path. Derived checker and vpk/callback children receive only the
public `RUNNER_TEMP` recovered from this validated external profile location;
their closed environments still omit custody and acquisition credentials.
Legacy checker and pack environments retain their existing whitelist.

Return keys: `source` (the original five source fields), `version`, `payload_dir`,
`packages_dir`, `setup_path`, `full_setup_path`, `package_manifest`, `intake_readback`.
All path values are `Path` objects. Exact owned layout:

```text
destination/
  github-artifact.zip
  outer/costflow-derived-package.zip
  verified/
    package-manifest.json
    profile.json
    source.zip
    input/root-artifact.zip
    input/producer-artifact.zip
    payload/CostFlow.exe + complete original _internal adjacency
    packages/CostFlow-<version>-full.nupkg
    packages/CostFlow-win-Portable.zip
    packages/CostFlow-win-Setup.exe
    packages/releases.win.json
    packages/CostFlow-Full-Setup-<version>.exe
    evidence/ (original acquisition, plans, three native roles, events, cleanup)
  intake-readback.json
  qa-trust-readback.json
```

The QA caller clears download credentials before functional installation and
retains its own original host/source/baseline/UI/profile/cleanup gates. This task
does not edit `cloud_windows_acceptance.py`; the coordinating QA changes are
integrated separately. After integration, the exact combined implementation tree
and all code pins need an independent review before any installation/activation.

## Independent QA verification trust envelope

Native Authenticode and normal X509Chain checks require trusted Root; a public
hash alone does not supply trust after the owner removes its temporary Root.
The completed-package intake therefore authenticates the original fixed-stage,
root and producer API records/ZIP bytes and all original root receipts before
examining any QA mutation approval. It then uses the isolated
`cloud_qa_verification_trust.py` helper for both native verification passes.
The source borrows held-context/AUTO_RESYNC/independent persisted readback from
`MachinePublicStores` at CostFlow `a9d0cf3b10c86f466676bbe721cb0afcd4f15289`;
that commit and its in-progress outer QA file were read only, never merged or edited.

QA requires its own separately reviewed manifest at the fixed ordinary external
path `RUNNER_TEMP/costflow-derived-qa-approval/approval.json`, explicitly selected
by the public `COSTFLOW_QA_TRUST_APPROVAL_SHA256` input. No value falls back to
owner-stage trust authority. Without that input the checked-in disabled QA
template rejects before native APIs. The approval binds exact source and clean
implementation/code pins, owner profile SHA, original root/stage/producer IDs,
public CA DER/hash, current account SID and fixed QA workflow/ref/run/attempt1.
Its enabled/temporary-Root/Windows qualification flags remain false in Git;
signing, installers, TrustedPublisher and machine trust are prohibited.

Only CurrentUser Root is opened. An existing identical public CA is held and
preserved; an absent CA is added with ADD_NEW and its original context is held.
All four key/provider properties are rejected. A replacement context is never
adopted or deleted. Within the unchanged original total deadline, the QA limits
reserve the final 30 seconds for cleanup. Both native verification passes,
locked extraction and the terminal API refresh use `deadline - 30`; an expired
work deadline fails the intake while cleanup uses only the remaining original
budget. Insufficient reserve rejects before opening a native store; an expired
total deadline cannot produce a confirmed cleanup. Actual owned-process cleanup
diagnostics remain required. After all
owned processes finish, only the introduced held context is removed, an
independent readonly/resynced view must match the persisted baseline, and every
store/held reference must close before intake returns. Unknown cleanup withholds
the successful intake readback. This scope completes before the outer installer
takes its own certificate baseline; the returned interface is unchanged.

The eventual combined activation checklist must separately approve these exact
QA manifest bytes/SHA, public CA/account/run bindings and physical Windows
absent/preexisting/replaced context, timeout/process and persisted-cleanup tests.
Linux native API doubles do not qualify that envelope. No QA certificate store
was opened or mutated by this preparation.

## Source and actual outstanding items

Producer preparation `7e628f5a8d036beeee997f8f3596d487ddab11ec`, tree
`fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9`, independently read from CostFlow Git
objects; workflow SHA-256 `d3e98d7592a27397dc5303389e64e64a2fed9ad5924055cf66356dc6b232ecf7`.
Current CI source bytes retain
`b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`.
These source identities do not prove an installed producer V7 tag or real CI.

Only the existing nonsecret materialized Signing reference text was consumed:
Library `libfile_7bf9c8a9be4c8191981833c45e44cd25`, version 0, JSON SHA-256
`68b42a2c7aaf5257b0b830bce76b01fc1381a59c19f72d698ef607ddcfe9c780`;
39 transferable texts from the 41-file manifest at Signing source commit
`4c39068ff2e5691da20cebba5f959406b87b088d`, reconstructed tree
`d0fefbe9fdc7e544ed0f506cb06a5b475e2f1f72`.
The original ZIP/tar and two DER files remain unavailable in this consumer
workspace; no guessed URL or forbidden Signing connector access was used.

Pending: reviewed next EXE fixed version; producer V7 fixed tag; exact product/
latest real CI/successful original artifacts; separate Signing-stage fixed tag,
workflow, installation identity and CostFlow code pins; reviewed three-role
custody duration and temporary Root/assembly scope; existing public CA/tool paths;
Windows compiler/extractor qualification; native process/key/certificate/Root
cancellation and cleanup rehearsal; completed package and installation QA.
The distinct QA verification trust approval and persisted baseline restoration
qualification remain additional blockers, independently of owner-stage approval.
Existing credentials, operational permissions and old source/policy are not
changed by this preparation. Ordinary local build/test outputs expire after 7 days.

## Offline verification

The directed fixture uses actual API acquisition, original two-ZIP/13-receipt
checks, source/CI hashes, live wrapper controllers, three closed native owner
imports, one pack, one Full Setup compile and independent completed-package
consumption. Native signing, Windows processes and compiler/extractor execution
are explicit inert doubles; their success fixtures are never operational proof.
The review packet contains source hashes, exact patch, tests and unchanged-byte
evidence. Its passing Linux contracts do not qualify Windows, signing, installation,
production or the reusable environment. Canonical Start passed as
`verified_existing` with Python 3.13.7 and 113 active locked requirements; it
does not prove platform Start injection or automatic environment inheritance.
The launch regressions also execute PS7 parameter binding and its real public
checker subprocess, plus an inert vpk subprocess that launches the real callback
context/policy reader in a second subprocess. They exercise environment handoff
without signing or recreating a controller. Deadline fixtures expire the actual
work cutoff with processes closed, confirm absent/preexisting Root restoration
inside the original budget, and preserve failure without a successful intake.
