# Retained CI platform ownership handoff

This preparation keeps the frozen product separate from the unsigned/signing
controllers. It does not dispatch CI or change main, Secrets, grants or releases.

The reviewed parent-node collection contains 11,390 tests: Windows A8921/B977/C57
and Linux A756/B1/C678. C's union is exactly 735, with no overlap. Linux owns
the real host/process/filesystem/CA contracts and pure server PostgreSQL paths;
Windows retains Qt, DPAPI, desktop/client and both independent Qt/SSE processes.
The three real-user-data oracles and supplied VPK consumer keep their original
explicit opt-in status on Windows A. Their skips are recorded as unexecuted and
unqualified; no other skip is accepted.

## D's real Nginx qualification

Use a clean checkout of this preparation commit and the existing Python 3.13.7
development environment with the committed application/test dependencies. The
Docker daemon must be the already-owned local test daemon. No provider account,
production data, cloud credentials, new access or production server is used.

Choose a new evidence directory; do not overwrite existing evidence. From the
checkout root, run:

```bash
mkdir /tmp/costflow-d-nginx-platform-20261005
docker pull nginx:1.27.5-alpine
export COSTFLOW_TEST_NGINX_IMAGE="$(docker image inspect --format '{{index .RepoDigests 0}}' nginx:1.27.5-alpine)"
python -I -B -m pytest -q tests/test_source_ingress.py --strict-markers \
  --junitxml=/tmp/costflow-d-nginx-platform-20261005/nginx-nine.xml
```

Return the source commit/tree and clean status, immutable image digest, exit code,
and original JUnit showing all nine parent nodes passed with zero skips/errors.
The fixture creates an isolated HTTP receiver and disposable proxy container and
cleans up its owned process/container; it changes no production route.

## Complete Linux A/B qualification

Linux A requires the three exact optional Tencent SDK pins in an isolated runtime:
common/lighthouse 3.1.177 and TAT 3.1.106. Keep application environments unchanged.
Also retain real Bash, rclone, the checked Nginx digest above and the already
qualified age v1.3.2 binary SHA
`eb7dd1b518f0a307c99cd97782623c5321da049154b04acd2d98d21aa7bc9b2c`.
Set `COSTFLOW_TEST_AGE_BINARY` to that independently checked ordinary binary path;
do not substitute a fake executable. The workflow contains bounded official
archive/binary verification for runners without that existing tool.

With those prerequisites, use a new evidence root and the isolated SDK Python:

```bash
python -I -B scripts/ci_postgres_partition.py --platform linux --lane a \
  --collect-only --output /tmp/costflow-d-nginx-platform-20261005/collection-a
python -I -B -m pytest -q \
  @/tmp/costflow-d-nginx-platform-20261005/collection-a/selected-nodeids.txt \
  --strict-markers -m 'gate_a and not performance_experiment' \
  -n 2 --dist loadfile --max-worker-restart=0 \
  --junitxml=/tmp/costflow-d-nginx-platform-20261005/linux-a.xml
python -I -B -m pytest -q tests/test_backup_native_encryption.py \
  --strict-markers --junitxml=/tmp/costflow-d-nginx-platform-20261005/linux-b.xml
```

These standalone A/B checks need no database binding and must execute all A756/B1
parents with zero skips. Successful unittest subtests remain in the original
JUnit suite total and are separately counted from parent nodes; all original
parent names must match the collected manifest exactly. Hosted CI additionally
checks clean source/Python/locks and disposable PG17.11/15.8 before executing.

## Next full CI and controlled pin maintenance

The unchanged three job names have 60/45/5 minute caps: 110 raw job-minutes and
at most 170 conservative units. Reports retain the same total 20 MiB reservation
(15 Windows/5 Linux), one-day retention, 256-file bound, no cache and no truncation.
The previous run 37267107469 failed A/B, while its exact C735 union passed.

Do not update PR #3 or dispatch again until focused reviews and D's Linux
prerequisites close. Publish the final product head once, inspect its exact remote
commit/tree/workflow bytes, then run the retained full CI once. A changed CI hash
requires a fresh immutable producer version and matching Signing intake pins;
preserve the current v1/v2 refs and every historical receipt. Apply those controls
through the parent cloud browser after serial producer-to-Signing validation.
