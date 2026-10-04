# Fresh component activation preflight correction

2026-10-04. No new run or attempt has been consumed. The parent approved source
`3d10dbc400c259a4d6fdfea5037ab5a2dc4facf2`, tree
`ce542d3c3e73fd8e9740755a23c504e5e2dde7e1`, for a fresh single components native
and delivery check under15standard Linux minutes,128KiB/one-day artifacts and$0.
That frozen source still sets `ACTIVATION_REF` to the already-consumed template0
ref. Actual local `reviewed_ci` invocation with the new delivery ref produces
`ci_exact_component_activation_required` before any native work.

The connected Actions read returned zero runs for
`cloud/same-host-components-delivery-20261004`, zero in-progress and zero queued
runs; Git readback showed its remote ref absent. The consumed template0 ref
remains at`b2dd1bb0cb32b606761f8f715eaca757c7306ccb`. These are preflight observations,
not a future guarantee; absence/run/queue checks must be repeated immediately
before any creation-only push. No existing ref was modified and no old run was
replayed.

The [minimal correction](../../../tests/native_same_host_components_recovery.py)
changes only the literal expected activation ref. The
[disabled workflow](../../../.github/workflows/same-host-components-synthetic.yml)
changes its two matching trigger/job ref literals. Native work, SQL, image pins,
restore/cleanup, strict validation and bounded original receipt delivery remain
byte-identical within their existing functions. The template stays `false &&`,
with all six authorization fields blank and all15min/128KiB/one-day/$0 bounds.
There is no alternate runtime adapter or substituted event identity.

[84 focused checks](validation.json) pass under preserved Python3.13.7, including
three new rejection cases for all consumed component refs. The static contract
now compares trigger and job ref to the actual native guard, so this mismatch
cannot silently return. Ruff, compile and whitespace checks pass. Independent
review is recorded in the validation report. The accepted117-test/36-independent
[delivery evidence](../components-delivery-repair-20261004/README.md) stays
immutable; no SQL, Docker, native CI or broad product gate was rerun.

This necessary guard correction changes the approved frozen commit/tree.
The corrected published source needs exact parent authorization rebinding before
activation. The already-authorized fresh attempt is unconsumed; it cannot safely
run the old source under a fresh real `GITHUB_REF`. Once rebound, prepare and
independently review only the ordinary activation delta, repeat fresh ref/run/
concurrency checks, then perform one creation-only push. Keep attempt1 only,
retain/read the bounded raw receipt and delivery artifact, and verify the actual
three cases/catalog/TOC/cleanup. Any unexpected result stops further execution;
there is no automatic retry or production expansion.

Private preflight/reproduction/JUnit evidence is under
`/workspace/costflow-components-delivery-native-preflight-20261004`, root0700,
evidence files0600, with a seven-day deadline recorded in validation. Saved
e7a82530/Python3.13.7 and production helper/runtime/base remain unchanged. No
server, production data/credential, key, grant, storage or paid resource was used.
