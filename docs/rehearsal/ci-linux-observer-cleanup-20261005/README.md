# Real Linux observer capture-fault fixture repair

The owner read the formal failure in [CI37277861168, Linux job step11](https://github.com/justintanghx/CostFlow/actions/runs/37277861168/job/111658824844#step:11:171):
the fixture killed its child before capture, then `collect_startup`'s stop called
the unchanged ownership check. Reading the transitional/exited process's
`/proc/4797/environ` raised `EACCES/psutil.AccessDenied`; the final cleanup
assertion reported `complete=False`. This lifecycle error is distinct from the
test's injected `os.read` capture `OSError`. FakeOwned signal isolation was not
the failing boundary, and no Docker resource/tool operation occurs in this test.

The independent branch starts at exact source
`496184e3c614a442a3ec4809786f1a1796b07a9d`, tree
`56ca922373ab5cd1bfb504f86f1d367ca4e03a17`. Only the native test fixture changes.
The child writes a readiness byte and remains alive; the test confirms real
environment, creation-time and command identity before rejecting a foreign
creation-time. A scoped read fault affects only its capture pipe, then the
original identity-checked stop must kill/wait the real child. Assertions retain
`complete=True` and now also require empty errors, SIGKILL return code, closed
pipes and the exact absent owned-process record. Future cleanup failures print
their sanitized reasons/resources instead of only false. Runtime ownership and
production cleanup implementation remain unchanged.

Local unmodified single-test and83-test module runs passed, and20 bounded native
attempts did not reproduce the CI failure. A separately controlled actual-child
exit window reproduced `AccessDenied` between live poll and identity read;
later owned cleanup succeeded. This is explicit scheduling evidence, not a claim
that the unmodified local full lane failed. [exit-window.json](exit-window.json)
retains it, while the formal CI trace above establishes the actual failing path.

The repaired module passed **83 tests, zero failures/errors/skips**, exit0, with
Python3.13.7, psutil7.2.2 and the CI's two-worker `loadfile` scheduling. Ruff and
diff checks passed. [module-fixed.xml](module-fixed.xml) is original JUnit;
[validation.json](validation.json) binds its hash and exact tested file bytes,
the source base, baseline/diagnostic hashes and qualification limits.

No full Linux lane, PostgreSQL/provider workflow, production operation or CI run
was invoked. No Docker resources or paid resources were created. Saved
e7/Python3.13.7 and the separate Admin preparation remain intact. This tests-only
repair has no product/public behavior or generated-documentation change.
Integration and future retained full-lane validation belong to the integration
owner. Private ordinary evidence expires2026-10-12.
