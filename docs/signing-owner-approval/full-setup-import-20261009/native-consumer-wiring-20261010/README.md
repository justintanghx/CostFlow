# Disabled fixed-public consumer wiring

This preparation succeeds scaffolding commit
`c0ca8b0137a19acb8c7163300bae14855f9f3bc2`, tree
`af5ebe0a4da9e03c340514da714af15bb5344dc2`, without changing that evidence.
The old preparation plan is historical scaffolding, not this successor's input
manifest. No Actions run is authorized or dispatched by this change.

The actual reader derives from consumer integration
`cf5017c9d0b76cfb2f8d550754a8b48b346c8e30`, tree
`b6c3fffe89732113db1eac5d7ad4cc7d7f8a2bd4`. Its byte hash changes here because
the reviewed extraction body is moved into `_extract_verified` and a narrow
diagnostic intake is added. The inputs manifest records the actual successor
reader bytes; the origin record is not an unchanged-file assertion.

## Fixed scope and production rejection

`extract_known` still compares its supplied lock to the original on-disk lock
and requires approved Windows readiness. The Windows lock remains byte-identical,
`ready=false`, `windows_qualified=false`, `binary=null`, with no approved versions.
Compiler and Linux locks also remain unchanged. The ordinary CLI remains unchanged.

`extract_diagnostic_known` is an explicit non-CLI intake for one public fixture.
It checks the fixed diagnostic profile, original pending operational-lock hash
and disabled state, exact hosted Windows owner/ref/attempt, source root, literal
owned paths, approved installer, complete 11-file tool distribution and original
95-member manifest before any extraction command. It rechecks those inputs at
the terminal. It never substitutes an operational lock, changes `ROOT`, sets a
temporary ready flag, executes the installer, or signs anything.

The approved public Inno Setup 6.4.0 installer is 6,225,328 bytes, SHA-256
`a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659`.
The fixed Windows extractor is 2,241,051 bytes, SHA-256
`666bbba852b5428e1d2dc502c48cc9df96cade556271dca349f3fcc6115985d3`.
Its exact source is `4f4aec62417c92d3ef4c4030d32f13b666b32e11`, tree
`068069d9b108af4f72c6c6431a7aa186f4adfd4f`, previously qualified only as a tool
in native run `38000991945`. That run does not qualify this changed consumer.

## Source and execution binding

The new inputs manifest binds 11 actual local imports, including the dynamically
used process-identity helpers, their complete local dependency set, the phase,
driver, retained helper, public wheel requirement, disabled profile, unchanged
locks and original compiler readback. Cached modules and namespace paths from
another checkout are rejected even if their file bytes match. The isolated
entry loads from `GITHUB_WORKSPACE/control`, never the working directory.
Python's standard library and the existing hash-locked psutil wheel are runtime
dependencies, not alternative application source roots.

The default-disabled workflow checks out its exact workflow commit and the exact
already qualified tool commit separately. It preserves the original diagnostic
owner/allowance review and Python 3.13.7/psutil 7.2.2 pins. The retained native
tool helper is copied byte-for-byte from 4f4aec62 and loaded only for the existing
public acquisition, allowance, inventory and literal cleanup functions; its old
qualification entry is never called. Existing `owned_command`, child-environment
filter and cleanup mechanisms are reused. This task does not implement or import
the separately reviewed CLI path fix or PowerShell/C# signing-wrapper preparation.

The first workflow step fixes a 390-second deadline. At consumer entry the
remaining window must be 90–390 seconds. The diagnostic window is at most 300
seconds, with 60 seconds reserved for process/file cleanup. Each existing owned
command consumes the same operation deadline and has at most 60 seconds. Final
source/tool checks consume that same window. Success requires complete process
cleanup, literal file cleanup and cleanup finishing within the reserved window.
A 32-KiB public summary alone is eligible for the existing one-day upload. The
job remains hard-limited to 10 minutes and starts with an unconditional `false`
job predicate; removing that predicate requires a new reviewed source binding.

## Evidence and remaining boundary

Offline tests use explicit validator/tool/signature doubles where indicated.
They exercise the shared extraction body, UTC argument, unmodified listing,
preapproved installer rejection, exact output coverage, alternate source/cache/
namespace refusal, final source recheck, pending production-lock rejection,
deadline reserve and cleanup-failure gate. Separate isolated subprocess cases
load from the actual control root despite an alternate working directory and
prove the actual Linux entry refuses before output creation. No offline receipt
is consumed by the native job.

The proposed unsigned outer with three known payload files is excluded. Existing
tool timing does not establish that compiling it, enforcing caps, reading it
through this consumer and cleaning its owned process/files fits the same reserved
window. This preparation does not prove a real Velopack payload, signature,
FullSetup, installation, upgrade or production chain.

Before spending another native job, selectively combine the accepted CLI/wrapper
sources, resolve the reader changes visibly, regenerate the actual import/file
pins, rerun source-root and rejection regressions, and review the combined commit.
Do not treat the present branch/ref-specific disabled workflow as a separately
frozen execution target. Native Windows execution of the changed consumer,
process ownership, CRC/content readback and cleanup remains pending.
