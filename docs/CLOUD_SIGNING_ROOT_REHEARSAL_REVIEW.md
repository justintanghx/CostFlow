# Public CurrentUser Root diagnostic proposal — disabled

Run 37144219003 used implementation `503584270e822fd54aa05a593501240dae44da21`,
tree `ed25c24aaa16785df0cd8306b4c3420c7bd3bd0f`, activation
`42d9aacf28d7b577e9f6aba4e233dc94c07c0991`. Its Root step began at
18:27:14 UTC and was cancelled at 18:37:07 UTC. No native stage trace was emitted.
The downloaded artifact has one zero-byte `costflow-root-rehearsal.json`.

Exact source ordering proves creation of that file follows approval, hosted
owner/run/source checks, bounded run-history API read, and public DER/constraints/
validity checks. It precedes adapter compilation, native store opening/acquisition
and cleanup. With no intermediate trace, the precise blocking call is unknown.
An unfinished cleanup call could also explain the empty receipt. Rehearse does
not invoke the signer, X509Chain.Build or timestamp verification. The run cannot
prove a system confirmation dialog, a chain network block, addition or cleanup.
Do not label any of those possibilities as the observed cause.

The disabled next proposal uses a fresh `cloud/signing-root-rehearsal-activation-v2`
ref, one standard windows-2025 job, ten-minute job cap and one public result,
at most 128 KiB, retained one day. No automatic retry or execution is authorized.
The source approval remains disabled with blank implementation/billing pins.

`Invoke-BoundedPublicRootRehearsal.ps1` starts only the existing Rehearse adapter
in an owned noninteractive process. Fixed public markers bound preflight,
compilation, native open, each snapshot, exact-DER addition, captured-context
deletion and close. Each stage is limited to 60 seconds; total child time is
limited to 180 seconds. A finite marker count prevents repeated markers from
extending the overall cap. On timeout the supervisor stops only its owned
process, emits the last fixed stage, and writes a negative receipt. It never
claims native cleanup after termination. The child persists a negative receipt
before its first native store call; empty result files are rejected before upload.

No key, publisher/TSA signing operation, trust warning click, SendKeys, unprotected
store flag, policy/registry change, LocalMachine/TrustedPublisher target, owner
machine or product execution is included. The native store remains exactly
CurrentUser/Root on the disposable runner. The DER is the existing public CA:
SHA-256 `5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`.
Its public subject/issuer is CN=CostFlow Internal CA, O=CostFlow, C=CN.

A trace that ends at `add exact public root begin` narrows the blocking operation
but does not itself prove a dialog. Any later proposal to accept a Windows
confirmation must independently show that the visible confirmation is the
approved exact public CA import at this store and owned process. It must not
accept other warnings or widen the trust target. This preparation performs no
confirmation automation.
