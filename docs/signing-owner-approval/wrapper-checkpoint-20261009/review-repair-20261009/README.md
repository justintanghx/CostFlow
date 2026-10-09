# Wrapper checkpoint review repair (disabled)

Base commit `23fc2680c0c561812117364f7cf83f78be159b33`, tree
`286373ea738c14824cef45f44dc17d664940f530` on
`prep/wrapper-signing-checkpoint-20261009`. This follow-up repairs only the two
independent review findings. The enclosing directory's earlier source hashes,
logs, validation and Library delivery remain historical evidence and unchanged.
This directory records the replacement code and the new focused evidence.

## Fresh invocation acceptance

Previously, copying both event JSON files and their matching packages into a
fresh output directory could satisfy `finish`, without running either callback.
The old sealed pack readback could then satisfy `full_setup_inputs` as well.

Every preparation now creates a distinct invocation whose acceptance state stays
in the packing controller's memory. Public context and event files contain its
identifier but cannot reconstruct the state. A child must complete ready/ack and
done/ack barriers while alive. The controller verifies its kernel birth identity,
membership in the current owned process tree, Python executable and exact pinned
callback command before acknowledging either barrier. It remembers the actual
event hash. Setup requires the accepted stub event; finish requires both accepted
hashes, the bound output directory, successful command exit and proven process
cleanup. Readback includes the invocation ID, so an old sealed readback fails
even after successful callbacks and identical package bytes in a later invocation.

The synthetic PE tests explicitly replace native verification and stand in for
the controller's exit/cleanup state. They do not grant signing authority.
Separate inert subprocess tests exercise the real controller handshake and
owned-process cleanup on Linux, without executing native or signing tools.

## Shared deadline and owned descendants

The wrapper-enabled pack command now uses an owned process controller. On Windows
it first starts a fixed Python launcher blocked on stdin, assigns the retained
process handle to a new unnamed Job Object, and only then allows the launcher to
start vpk. Assignment failure never releases that barrier. The job enables only
`KILL_ON_JOB_CLOSE`, with no breakaway flags. cmd, callbacks, PowerShell and native
verifier descendants inherit membership. Normal completion, timeout and failure
all terminate the owned job and query active members until zero before closing
its handle. An API error, remaining member or failed handle close rejects cleanup;
no success receipt is retained. The controller records cleanup false before work
and changes it to true only after positive confirmation.

This uses the existing process identity and Linux process-group cleanup primitives
from `phase7s_pytest_lanes`; Windows job containment is the narrow addition needed
because killing or reaping a parent alone does not establish descendant exit.
The intended Windows API behavior follows the official
[Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
and [TerminateJobObject](https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-terminatejobobject)
contracts; its native rehearsal remains pending.

The pack's existing remaining-time cap (at most 240 seconds) sets one monotonic
deadline. Both callback barriers, imports and event writes check that deadline.
PowerShell receives it; Signtool wait and native chain retrieval timeouts use its
remaining budget. The existing Python verifier cap of 90 seconds is also retained.
After cancellation, accepted state is unusable. The owned job is cleaned even if
the direct tool has already exited with background descendants. The normal path
that omits a wrapper plan retains its existing command behavior.

## Evidence and unchanged boundaries

`repair.patch` is the exact code/test diff against the base above. `sourcehash.json`
binds those source bytes and the new evidence. The final focused gate has **133
passes**, including 50 wrapper and 83 retained packer cases, Ruff exit 0 and AST
parse exit 0. No old producer/rebinding suite was rerun for this repair.

New negative cases reject copied old events/packages, rewritten public invocation
IDs, disk-only context, old sealed readback after a new successful invocation,
finish before command completion, a verifier exceeding the deadline, an unowned
process forging a fresh ready message, and cleanup whose success cannot be proved.
The real Linux timeout test confirms the owned child is reaped and a delayed write
does not occur after timeout. Windows API test doubles verify assignment precedes
launcher acknowledgement and each terminate/query/member-zero/close failure is
rejected. These tests do not claim native Windows job or signature qualification.

The committed checkpoint remains disabled: enabled/import/signing/promotion are
all false, unresolved pins remain pending, and no workflow, fixed tag, credentials,
permissions, trust, production, installation or release operation is activated.
Original Signing V7, producer/CI history and EXE-only allowlists are unchanged.
Actual native Windows job inheritance/zero-member cleanup, locked vpk callbacks,
PowerShell parsing, real PE/SIP/leaf/root/RFC3161/revocation and timeout rehearsal
remain pending. Full Setup signing/build qualification remains unimplemented and
unactivated; this EXE import checkpoint is not a complete installer signing chain.
No product/domain code changed, so generated product docs and PostgreSQL/GUI/full
product gates are outside this focused repair.
