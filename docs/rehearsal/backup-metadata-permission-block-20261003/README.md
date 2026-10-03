# Owner metadata probe: permission block — 2026-10-03

[Owner-forwarded normalized receipt](owner-forwarded-receipt.json) records the
parent-reported 12:08:49 UTC approval and 12:13:36 UTC result. The exact approved
packet is commit `6237554cadef421de1b5d3cf4134439f21e55fec`, tree
`0392e5a109875c1c73154654cab02bee8cf47efc`. Parent saved the identical PY/TXT
bytes to Library; their real parent-reported IDs are recorded in the event.
The outer delivery reached its child; the child blocked with
`unsafe_ownership_or_mode`. Cleanup reports all three owned paths removed.
No independent host restat, successful metadata capture or production restore
acceptance is claimed. The event preserves forwarded fields, not raw-byte or
cloud-signed receipt identity.

## Source diagnosis

The source at `scripts/ops_backup_metadata.py:176` uses the same opaque error
for disallowed UID and permissions. Its early runtime reader is root-only;
the collector admits root plus the filesystem owner of `/home/ubuntu`.
Ordinary ubuntu UID 1000 with mode 0750/0755/0600 passes the appropriate rules.
Mode 0775 directories, private mode 0644 configs and service UID 998/999 leaves
can all produce the observed error. A root-owned home would leave a root-only
derived allowlist; the first diagnostic will expose that owner, without NSS.

The official Ubuntu cron package installs `/var/spool/cron/crontabs` as
root:crontab, mode 1730. The collector's `mode & 0022` ancestor rule rejects it,
even when the optional root/ubuntu cron leaf does not exist. This exact failure
was reproduced with a real synthetic directory and unchanged `_cron` code.
The installation layout was verified by reading the official source package,
not running its maintainer script:

- [Official source archive](https://archive.ubuntu.com/ubuntu/pool/main/c/cron/cron_3.0pl1-137ubuntu3.debian.tar.xz),
  110,732 bytes, SHA256
  `5a5cf45c44d0a07e762cacf5acb45717fd39bcb7c305e718f07aaceb4d95f468`.
- [Official source descriptor](https://archive.ubuntu.com/ubuntu/pool/main/c/cron/cron_3.0pl1-137ubuntu3.dsc),
  SHA256 `c9695040f98443808e3fe6ed23eff9e417fa4cd39b21fc51f737c7468c3f023f`.
  Its SHA256/size entry matches that archive. PGP signature verification and the
  host's exact installed cron package version are not claimed.
- `debian/cron.postinst` lines 24–25 explicitly set root:crontab and 1730.
  Earlier fixtures used 0700, missing this normal platform case.

This confirms a compatibility defect; it does not identify the actual first
failed host path. The original approved source/package and both console chunks
remain immutable. No permission repair or production rerun was performed.

## Proposed narrow next action

[One-paste command](../../ops_backup_permission_diagnostic.command.txt): 874
ASCII bytes, SHA256
`e14ace869bfcacd48399d748a0416ef576bf4ad7f5fe45f8f4298b5c9924a19c`.
It stats 34 hardcoded known paths and returns path/UID/GID/mode/type, with no
target file contents or mutations. Existing owner console, no new grant,
upload, temporary path, cleanup or permanent helper. Outer timeout ten seconds
plus two-second kill grace. Source/command preparation does not authorize or
perform that future server action; the prior approval's single probe is consumed.

Leaf symlink metadata is reported without its target. Intermediate directory
symlinks may be resolved by stat, so this is diagnosis only, never source-trust
or content-read acceptance. Nested/declaration-derived paths remain outside the
fixed diagnostic; missing optional leaves are ordinary stat exit-1 evidence.
See the canonical runbook's category/permission table before interpreting it.

[Focused JUnit](focused-tests.xml): **7 tests, 15 subtests**, no failures/errors
or skips. [Native CPython 3.10 output](native-python310-tests.log): **7 tests**,
all pass. These tests verify original artifact hashes, normal ubuntu ownership,
the real spool-parent rejection without leaf files, strict fixed command/format
and native stat on synthetic secret/symlink/missing fixtures with no file drift.
The native stat utility here is GNU coreutils 9.7; production stat execution is
not claimed. Ruff py310, formatting and Bash syntax pass. No full product or
restore rerun was needed for this source diagnosis and metadata-only proposal.

The [qualification](qualification.json) binds exact evidence and working files
to the original packet commit. Source downloads and ordinary test output under
`/workspace/costflow-owner-delivery-20261003/ownership-diagnosis` expire
2026-10-10; no host or existing files were cleaned. The existing task worktree
remains active until integration review.
