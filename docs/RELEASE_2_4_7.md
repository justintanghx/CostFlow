# CostFlow 2.4.7 original login appearance and international Lark sign-in

Status: product-source candidate; not yet a signed or published 2.4.7 release.
The published 2.4.6 assets remain immutable and form the intended upgrade baseline.

## Product scope

The candidate preserves the original login window's layout, colors, fonts,
shadow and green/black animated panel from product baseline
`1753f3df2819bf08a151971b518b8a1e7aecae9a`. The Lark entry already present in
that baseline is retained alongside password sign-in and the update entry.
The later visual experiments and editing-performance work are excluded.

International Lark authorization opens in the system browser. The server verifies
company identity and permissions, and the desktop verifies the issued session
before admitting it. Existing account-binding, revocation and authorization
contracts remain unchanged; no role is granted from a client-supplied department
or email domain. Server credentials remain on the server.

The desktop Lark entry is visible by default for this release. The device-private
setting `cloud.lark_login_enabled=0` explicitly hides it; `1` also shows it.
Server-side enablement and identity/permission checks still govern whether login
can complete. Verify the deployed server configuration and a real sign-in in the
isolated signed-client canary. Password login remains available.

## Version binding

`costflow/__init__.py` is the product version authority. `CostFlow.spec` derives
`_baked_version.txt`, the PE numeric version tuple and the FileVersion/ProductVersion
strings from it. About/version displays and client-version request headers use
the existing version providers. Installer and Velopack version arguments must
match the new baked version; a previous 2.4.6 binary cannot be relabelled 2.4.7.
Historical release documents, fixtures and immutable assets are not rewritten.

The separate release thread owns the 2.4.7/previous-2.4.6 controller and signing,
installation and upgrade chain. This product-source change does not modify those
controllers, certificate policy, qualification requirements, production feed,
server image, migration state or minimum-client-version policy.

## Evidence and remaining qualification

Existing evidence for the unchanged 1753 login implementation includes targeted
Lark/configuration checks, isolated Qt/client interaction checks, real server
OAuth/session/logout verification and the user's successful desktop-login report.
Those results are not a passing 2.4.7 full Gate, signed build or installation test.
Earlier pristine-baseline Gate failures remain documented and are not waived here.

Before publication, bind the final integrated source commit/tree, required Gate
result, one corresponding locked build, approved signer, signed asset hashes,
isolated installation and 2.4.6-to-2.4.7 upgrade acceptance. Preserve rollback and
feed-last readback requirements. The already deployed Lark server does not need
redeployment merely because the desktop retains its original appearance.
