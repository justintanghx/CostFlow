# Atomic handshake JSON repair (disabled)

Base: `d8d522effabb1c1659c435b3b4f2e1e680bb97f9`, tree
`dcb942f1f45671662ad78bf9dfdcee3a8a9e5113`. This follow-up changes only JSON
publication and its focused tests; earlier review evidence remains unchanged.

The former exclusive open exposed the final pathname before JSON serialization
finished. Both polling sides could therefore parse an empty or partial document.
`write_json` now serializes into an exclusively created same-directory pending
file, flushes/fsyncs and closes it, then publishes by atomic no-overwrite rename.
Windows uses `os.rename`, which refuses existing destinations; Linux uses
`renameat2(RENAME_NOREPLACE)`. Unsupported atomic publication fails closed; there
is no replace or link/unlink fallback. Only the owned pending pathname is removed.
Existing invocation, PID/birth, ownership, event-hash and deadline checks remain.
Readers still reject malformed or mismatched content instead of retrying it.

API references: [Python 3.13 rename](https://docs.python.org/3.13/library/os.html#os.rename)
and [Linux renameat2](https://man7.org/linux/man-pages/man2/rename.2.html).

Focused result: **17 passed, 46 deselected**, Ruff exit 0, two-file AST parse
exit 0. Thirteen new cases pause the writer after its first JSON byte, read at
the publication boundary, exercise both controller and callback polling, refuse
competing files/symlinks, enforce deadline expiry and reject attacker content.
Four retained cases cover successful synthetic imports, old-event rejection,
unowned callback rejection and a real inert owned-process handshake.
Native signature verification is mocked in synthetic PE cases; no signer runs.

No full suite or Actions was requested. All execution/import/signing/promotion
switches remain false; no authority, target, workflow or historical contract
changes. Actual Windows rename/job/vpk/native-signature qualification and Full
Setup signing remain pending and unactivated. No product/domain code changed,
so generated product documentation is unaffected.
