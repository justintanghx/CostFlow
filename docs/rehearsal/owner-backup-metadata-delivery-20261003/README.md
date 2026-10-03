# Fixed owner-console packet — 2026-10-03

Prepared and tested; **no server or authenticated remote operation performed**.
One proposed owner approval covers the fresh upload, private ephemeral staging,
one local metadata probe and cleanup of only the three new owned literal paths.
The runtime hash, channel, command, resources, paths and freshness policy are
fully bound in [the scope](../../ops_backup_metadata_owner.scope.json). Approval
has not been granted. Production restore/destination acceptance remains false.

- [Upload program](costflow-backup-metadata-owner-20261003.py), 49,035 bytes,
  SHA256 `1cf0f689d2c6be28f5474883f8c05f16181c33b664cc9fa6c13de002abda5339`.
- [Chinese instructions](../../CostFlow-本机备份检查-一次性操作说明-20261003.txt),
  3,021 bytes, SHA256
  `7135dc8ed68cf34d1c83d90367af07f11078e5dbbe6a8fc2bff2ec378180c82d`.
- [Fixed launcher](../../ops_backup_metadata_owner.command.txt), 1,372 bytes,
  SHA256 `63777288b771376aaeecd3e53857250addd5ea23996684c6585eff533c472595`;
  two exact chunks are 747/625 bytes, below the previously qualified console
  limit of 900 bytes. Bash syntax and Python 3.10 parsing pass.
- Original probe remains 30,254 bytes, SHA256
  `c3b1b483334fbad2d8e0c07050240f1b444c3483d5b8ca34f254d66b6f9e61d9`.
  Host report helper remains SHA256
  `13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`.

The first-party Library batch did not reach a file-create operation: connection
discovery failed through the proxy and DNS failed without it. **Neither Library
file is saved; no Library/file/version ID exists for this packet.** Each retry
was the same required helper route and failed before preparation. No alternate
direct upload or invented identity was used. The unchanged local files and
normal preparation branch retain the exact deliverables; complete Library
delivery before requesting the owner's action approval.

## Actual native verification

Python.org source download returned HTTP 403. The official PSF
[python/cpython](https://github.com/python/cpython/tree/v3.10.12) repository was
cloned over HTTPS at tag `v3.10.12`: tag object
`89a2cf5de89582c733098f6793e92a252a6b1205`, peeled commit
`b4e48a444ea02921ce4b701fe165e6cfd4cf5845`. Tag-signature verification is not
claimed. An isolated `--without-ensurepip` build succeeded with two compiler jobs,
no package installation, system Python replacement or production change.
The resulting local `./python -I -S -B` reports 3.10.12, binary SHA256
`12a87ef762982bcde66de17ce818d4cf99d899f1320f8275cb28abeb8c65500d`.
That test-build binary identity is distinct from the verified Ubuntu host pin;
the build is for compatibility testing only.

[Native stdout/stderr](native-python310-tests.log): **29 tests, zero failures,
errors or skips**, including actual Linux memfd seals and the complete generated
snapshot handoff to an exec observer; original probe collection on synthetic
files under real kernel limits; bounded subprocess output and rejection;
O_EXCL collision, source replacement, cleanup identity and stale-snapshot guards.
The synthetic driver main substitutes only the fixture root/preflight/child;
it does not claim a successful production entry. No credentials or dump bytes
are read in those fixtures.

[Focused JUnit](focused-tests.xml): **79 passed, zero failures/errors/skips**,
29 delivery tests plus 50 retained probe tests, on saved Python 3.13.7.
That interpreter omits memfd/fcntl seal wrappers; tests use the same Linux uapi
through libc only for the test observer there. Actual 3.10 uses the Python
wrappers, checks the uapi constants and passes directly. Ruff py310, formatting,
documentation consistency and the inert rebuild check are recorded separately.
No full product, production database, restore, deployment or offhost rerun was
needed for this narrow console-delivery change.

[Qualification](qualification.json) binds the working files and evidence to the
preparation base, not an unfounded whole-candidate acceptance claim.

## Workspace lifecycle

Task output lives only in `/workspace/costflow-owner-delivery-20261003`; ordinary
build/test/helper output expires seven days after this preparation (2026-10-10).
No cleanup was performed outside newly created unittest fixtures. Retire the
isolated build/output through a later literal reviewed manifest; preserve the
committed nonsecret packet and qualification. The preparation worktree remains
active until integration review, then retire within 24 hours of task archival.
