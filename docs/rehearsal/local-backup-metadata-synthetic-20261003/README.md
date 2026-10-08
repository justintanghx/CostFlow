# Local backup metadata probe — synthetic qualification

This archive qualifies the prepared local scanner/parser and its synthetic
boundaries. It contains no real account/server discovery or backup contents.

[qualification.json](qualification.json) binds baseline
`aebf43ed1570f2e992813e921efc0e44397c93d8` and the exact newly tested working
source, test, command and scope files by bytes/SHA256. The run preceded their
commit, so this is not a whole-tree frozen-source qualification. [INDEX.json](INDEX.json)
binds the original record files; [focused-tests.xml](focused-tests.xml) is the
unmodified final xunit1 receipt: **138 passed**, zero failures/errors/skips,
0.650 seconds (50 probe cases plus 88 retained host-report cases).

The tests exercise real descriptor-relative reads on synthetic filesystem
fixtures, the two retained script declarations, whitelist output, bounded
traversal, malicious expressions/paths/types, symlinks/hardlinks, permissions,
replacement races, invalid owner records/checksum assertions and error/output
budgets. Files named like dumps are statted but never opened. Invalid saved
checksums stay invalid; valid saved checksums stay unverified assertions.

A separate native Linux Python 3.13.7 child ran the collector on synthetic files
with real kernel limits: 128 MiB address space, five CPU seconds, 32 descriptors,
zero core size and 8 KiB file/output size. It explicitly did not pass or qualify
the Ubuntu runtime preflight. A real repository-entry invocation refused before
discovery. Early bootstrap, source-hash binding and preflight resource-failure
behavior were also independently exercised with isolated synthetic runtime
objects, without modifying host identity, permissions or parent process limits.

Python 3.10 grammar and compatible standard-library APIs were source-checked,
and Ruff's `py310` target passed. No native Ubuntu/Python 3.10 binary is available
in this executor; native execution is not claimed. Existing Python 3.13.7 and
saved `e7a82530` remain unchanged.

The temporary command/scope are prepared but disabled. No server staging,
server call, rclone invocation, authenticated remote operation, account/key/grant
creation, paid resource, backup deletion or CI activation occurred. Existing
host-reporter bytes and saved `cmd-im4yg8hw` are unchanged. Live OneDrive route,
quota/privacy/custody and production recovery are still unverified.

The integration owner should route the source, bound command/scope and canonical
ops handoff to the report-connection operator for later owner approval and exact
temporary staging/execution. This archive grants no execution authority. Raw
synthetic test output follows the existing seven-day lifecycle; retirement of
any future server helper requires its exact reviewed paths and separate approval.
