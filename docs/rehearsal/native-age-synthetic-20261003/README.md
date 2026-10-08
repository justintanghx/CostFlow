# Native age synthetic qualification — 2026-10-03

The owner authorized official checksum-verified age, ephemeral test-only
passphrase input and local synthetic destinations. This archive preserves the
original sanitized qualification records. It does not authorize or attest
production backup, existing OneDrive access, secret custody or provider atomic
create. No raw fixture, ciphertext, executable, passphrase or private config is
included. [INDEX.json](INDEX.json) binds every retained file's bytes/SHA256.

The tested code baseline was integration
`1acafab66b2bd0fc1d438899222ed3b780574a9f`, including `--error-on-no-transfer` and
the signed-input parent-directory alias guard. The new working test's exact
SHA256 is recorded separately: this run does not claim a clean frozen whole
source tree. The existing Python 3.13.7 environment was unchanged.

The official [age v1.3.2](https://github.com/FiloSottile/age/releases/tag/v1.3.2)
Linux/amd64 archive was downloaded over HTTPS into a private task directory and
matched its published SHA256 before extraction/execution. Only the regular
`age/age` member was extracted. The resulting binary's own SHA256/version and
archive identity are in [tool.json](records/tool.json). Maintainer-signature
verification, keygen, plugins and system installation were not performed.

[qualified-result.json](records/qualified-result.json) records native age
encryption, decryption and source hash equality for a 240,000-byte synthetic
nonbusiness payload. A random passphrase was supplied only through a local
controlling PTY with echo disabled, never argv/env/files/logs. Wrong/unavailable
passphrase, missing identity file and last-chunk corruption failed. Corruption
left 196,608 bytes of partial plaintext, which was explicitly rejected.

The retained wrapper's local transfer used a labelled adapter carrying the
already native-encrypted ciphertext of identical source bytes. The existing
rclone 1.60.1-DEV local backend copied/read back those bytes; age decrypted the
transferred bytes to the expected source hash. Existing destination, unavailable
local remote, actual permission-denied copy and tampered ciphertext readback
all failed without a success receipt. The native recipient path was not used.

The matching/different destination races simulate only the missing-stat/write
interleaving; native local rclone returned 9 on the actual skipped copies and
preserved the competing bytes. These positive rejection checks cannot prove
conditional creation or exclusive write at a remote provider. The result keeps
provider atomic create, OneDrive route, production recipient custody and real
recovery false.

[qualified-tests.xml](records/qualified-tests.xml) is the original xunit1 report:
22 passed, 0 failed/errors/skips, 5.76 seconds pytest time. It covers the native case,
the retained encrypted-copy suite and both parent-alias packaging regressions.
No full gate, CI, production process or paid resource was invoked. The earlier
draft-stage native receipts remain separate in the task's private workspace;
they are not rebound to the final working test hash.

The private tool/fixture workspace is ordinary test output under
`/workspace/costflow-native-age-20261003` and follows the existing seven-day
lifecycle. No test passphrase is recoverable from its files. Retire those literal
owned paths through the normal reviewed lifecycle; no retention/deletion policy
or provider storage was changed.

The minimum next owner decision is one already-operated private destination/
prefix, exclusive writer, existing separately recoverable recipient/decryption
custody, and measured quota/traffic/retention. Actual OneDrive authentication and
provider behavior still require a separately approved private check. If writer
exclusivity is unavailable, an existing destination with independently verified
conditional-create semantics is required; local tests do not supply that proof.
