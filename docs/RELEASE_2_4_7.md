# CostFlow 2.4.7 six-issue integration candidate

Status: product-source candidate; not yet a signed or published 2.4.7 release.
The published 2.4.6 assets remain immutable and form the intended upgrade baseline.

## Product scope

The candidate preserves the original login window's layout, colors, fonts,
shadow and green/black animated panel from product baseline
`1753f3df2819bf08a151971b518b8a1e7aecae9a`. The Lark entry already present in
that baseline is retained alongside password sign-in and the update entry.
The later visual experiments are excluded. This integrated candidate also carries
the source-refresh generation protocol, amount receipt/navigation correction,
manual amount protection, a short-lived permission-refresh lease fix, and a
shared edit-dispatch rejection fix for amount, subject pending cost, and
contract assignment edits.

International Lark authorization opens in the system browser. The server verifies
company identity and permissions, and the desktop verifies the issued session
before admitting it. Existing account-binding, revocation and authorization
contracts remain unchanged; no role is granted from a client-supplied department
or email domain. Server credentials remain on the server.

The desktop Lark entry is visible by default for this release. The device-private
setting `cloud.lark_login_enabled=0` explicitly hides it; `1` also shows it.
An unrecognized setting value leaves the entry hidden.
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

The release owner binds signing, installation and the 2.4.6-to-2.4.7 upgrade to
this exact integrated source. Source-refresh generation and manual amount behavior
require the matching Business API and worker code plus migration 088. Keep
`BUSINESS_API_LARK_REFRESH_GENERATIONS_ENABLED=0` and
`BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED=0` until the reviewed rollout sequence
in [LARK_REFRESH_GENERATIONS.md](LARK_REFRESH_GENERATIONS.md) is complete. The
certificate policy, production feed and minimum-client-version policy are not
changed by this source candidate.

## Evidence and remaining qualification

Existing evidence for the unchanged 1753 login implementation includes targeted
Lark/configuration checks, isolated Qt/client interaction checks, real server
OAuth/session/logout verification and the user's successful desktop-login report.
Those results are not a new-client real sign-in, signed build or installation
test. The generation candidate has isolated real-PostgreSQL and two-HTTP-client
tests, but no installed two-computer reproduction; the permission and shared
edit-dispatch fixes have isolated Qt/controller regression evidence. The shared
fix restores the verified old value and permits a retry when an edit was rejected
before any request entered the mutation queue. It does not prove that every
reported production edit failed for that reason. None of these results proves
live service activation or production migration.

The urgent six-issue scope uses fresh, truthfully bounded targeted evidence in
place of a new full product Gate. Before publication, bind the final integrated
commit/tree, corresponding locked build, approved signer, signed asset hashes,
isolated installation and startup, and the 2.4.6-to-2.4.7 upgrade. Verify the
matching API/worker, migration readiness and rollout order before enabling either
new server flag. Preserve rollback and feed-last readback requirements.
