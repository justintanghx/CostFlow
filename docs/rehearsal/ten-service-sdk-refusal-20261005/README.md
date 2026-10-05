# Actual ca202e SDK preflight refusal — 2026-10-05

Owner's [single manual run37341060200](https://github.com/justintanghx/CostFlow/actions/runs/37341060200)
has a completed failed `postgres-linux` job111867952107. Canonical Python3.13.7
and native dependency bootstrap succeeded. **Post-bootstrap capacity preparation
failed with `sdk_unknown_child_rejected`; PG acquisition and the ten-service
closed loop were skipped.** No retry, dispatch, production call, real SDK
operation or code change was made by this readback workstream.

The workflow target remains reviewed construction
`ca202e437dd73aea188e0489dad638715f5a0729`, tree
`61236613ecfad3e204c11324f79f287b3a8844c9`; source remains
`ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`. The actor is owner according to the
parent; the authorized connector's thin job/artifact wrappers do not expose the
actor or direct top-level run metadata, so this readback does not independently
certify those two fields. Artifact metadata independently binds its run/head.

## Actual evidence, separate from stdout

- [Original summary bytes](observed-run-summary.json): downloaded from the
  actual artifact,2,076B, SHA256
  `898e35f59dfadd0587d637bae18804013b41cbc2b76eea530e4fdca5588088b5`.
- [Actual job/artifact metadata](job-and-artifact-metadata.json): step7 failed,
  step8 skipped, always-step evidence and upload succeeded, terminal gate
  failed. The single-job workflow therefore has a failed completed job; no
  runtime qualification was promoted.
- Artifact11357818690 `ten-service-cloud-summary-37341060200`:1,067B ZIP,
  created16:28:48UTC, expires2026-10-06T16:28:47UTC. Downloaded archive SHA256
  equals GitHub's reported digest
  `b013efc3e3db3a2b656983a8f64f260e059a0cf2cb70967c559f08dad9856f70`.
  Its only member is `summary.json`; no dump or SDK leaf manifest is present.
- [Sanitized log readback](sanitized-log-readback.json): only typed eight-input
  environment values, runner identity and fixed diagnostics/errors. Raw logs,
  credentials, signed download URLs and private budget evidence are not
  committed. Stdout is diagnostic evidence, not a replacement for the original
  artifact's metadata. Logs report runner2.337.0, Ubuntu24 and image
  `20260927.320.1`, matching the artifact.

The exact eight inputs are independently visible in the decoded job log:
construction/source/tree above, included minutes388, budget review
`2026-10-05T16:22:09Z`, evidence reference
`3e7fa2766269979d3a5eb9acb73da680cc42602bdd79bb613387606f6153a738`, included
artifact allowance2,097,152B and zero-incremental-spend confirmationtrue. The
private evidence/balance itself was not fetched or authenticated by this
workstream. All observed CLI diagnostics occurred before17:22:09 freshness
expiry. This does not authorize another invocation or trial.

## Capacity and qualification result

| Actual summary field | Readback |
|---|---:|
| Bootstrap completed |true |
| Root free before SDK preflight |13,145,153,536B |
| Required post-bootstrap capacity |21,541,945,344B =20GiB+64MiB |
| Measured entry deficit |8,396,791,808B |
| Root free at finalizer |13,145,120,768B |
| Final minus entry free |−32,768B; no successful reclaim evidence |
| Removed / pending SDK children |0 /0 |
| Selected / candidate records |empty /empty |
| Controller address-space bound |268,435,456B =256MiB |
| Read-only Docker entry |return0, JSON verified, stderr0B, stdout9,763B |
| Docker entry inherited address-space soft/hard |unlimited /unlimited |
| Cheap host memory upper bound |7,279,808,512B |
| Full effective memory/CPU admission |deferred; not executed |
| Capacity window reported at entry |59s |
| Native ten-service / production recovery qualified |false /false |
| Reported production calls |0 |

The existing `/mnt` is on the root device and reports the same free space; it
was explicitly not credited as additional root capacity. The32,768B free-space
change has no identified cause and must not be labeled SDK reclaim, payload
growth or a qualified phase peak.

`cleanup.complete=true` explicitly covers **no image or container mutation
admitted**. It is not a successful ten-container teardown or SDK root-identity
certificate. There is no runtime object, PG20GiB admission result, post-PG13GiB
measurement,8GiB live reserve proof, ten-service common running window,
startup/protocol/SQL/worker/TLS/restore result or runtime cleanup proof in this
run. None can be inferred from the always-step's success.

## Exact failure location and missing observation

The immutable controller's `reclaim_sdk_contents` rejects at:

```python
names = sorted(os.listdir(sdk_fd))
require(names and set(names) <= SDK_CHILDREN, "sdk_unknown_child_rejected")
```

This condition rejects either **an empty direct-child list** or **at least one
direct child outside the closed allowlist**. The original receipt does not
persist `names`, rejected names, root ancestor identities or their actual
UID/GID/inodes before this check. Consequently the actual item cannot be named,
and the two predicate causes cannot be distinguished from available evidence.
Do not guess a package or widen the deletion allowlist.

Static control flow at the exact construction bytes places this rejection
after fixed-root/same-device/mount/protected-path/no-follow ancestor/root-owner/
sticky-bit/effective-write-search/Android-only-SDK checks, and **before**
top-child type/owner/package/allocated-tree inventories, capacity prediction,
capture mkdir, child rename and `rmtree`. Earlier guards therefore returned
normally in this actual invocation; that is a control-flow inference, not a
recorded numeric root identity. The receipt's removed0/pending0 and empty
selection agree with this pre-mutation refusal. No SDK capture/removal operation
is reached by this failing path. Exact root inode/UID/GID preservation has not
been observed/read back and must remain unqualified.

The SDK helper uses no sudo/ACL/chmod/chown. The unchanged workflow's existing
two `/srv` directory `sudo install` calls remain separate, as disclosed in the
[delivery packet](../ten-service-ca202e-dispatch-packet-20261005/README.md).
There is no actual successful SDK reclamation or root-owned native cleanup
qualification here despite the previous small-fixture approval.

## Remaining blocker and narrow next preparation

The immediate blocker is **insufficient root capacity plus an unverified SDK
child-set refusal**, not a PG, Docker address-space, bootstrap, database,
ten-service or production recovery failure. Capacity remains below the target;
this trial closed without entering those later paths.

The next preparation must combine bounded **read-only root/child diagnostics
before rejection** with alignment to the parent's whole-unused-SDK content
authority. Record the empty-list flag/count and exact safe JSON name/type/owner/
mode/root-identity metadata; do not read content or emit a leaf manifest. The
[vendor-backed scope review and complete convergence plan](SDK_SCOPE_REVIEW.md)
explain why a guessed package-family set is not a complete SDK-root boundary,
which core checks stay mandatory and all later live gates still unverified.
This does not guess the missing name or add individual names blindly. No code
change or future trial is activated by this report. The ended hosted VM cannot
be inspected by this workstream, and failure is not retry authority.

The raw artifact download and local temporary summary expire with ordinary
readback output policy; no broad cleanup ran. Synthetic, bounded metadata and
original receipt are published on a new ordinary preparation branch. Existing
ca202e implementation, packet branch, source/runtime/image/migration bytes,
saved e7a82530 checkout and Python3.13.7 remain unchanged. Focused evidence
validation is in [validation.json](validation.json); no full suite was rerun.
