# Homepage release maintenance

The homepage describes the published Windows desktop product. `main` may contain
older tooling or newer development; neither `costflow.__version__` at HEAD nor
GitHub's latest Release is sufficient proof of the version users can download.

## Sources and boundaries

- Official channel: the existing COS `costflow/velopack/releases.win.json`.
- Publication identity: highest stable CostFlow **Full** package in that feed,
  matching `refs/tags/v<version>` and `costflow/__init__.py` inside that tag.
- Download: the versioned official `CostFlow-Full-Setup-<version>.exe`, checked by
  an HTTP HEAD request. This confirms availability, not installer/signature quality;
  the existing release process remains responsible for signed-byte verification.
- Editorial source: `docs/releases/<version>.json`, reviewed against that release's
  source and acceptance evidence. Highlights describe available capabilities;
  they need not imply every capability was newly introduced in that patch.
- `docs/releases/published.json` is generated public release metadata. It contains
  the full package's feed identity, **not** the Full Setup's SHA-256.

For the initial refresh, feed 2.4.9 and tag v2.4.9 agree on published source
`557ee9015ce0cbf8e3ee30b2f1ea9340e9ac71cf`. GitHub's latest Release still reported
2.4.7 and main's application version was 2.4.6. No old tag, Release, feed, package,
or application source was changed to make those histories agree.

## Every release

1. Before freezing/building the candidate, create `docs/releases/<version>.json`
   from the previous review. Update `version`, bilingual `highlights`, and
   `source_paths`. Review **all** homepage capabilities, architecture, data
   boundaries, planned-versus-released wording, and both diagrams in each language.
   Use only synthetic, nonsensitive artwork; publish no customer screenshots,
   account names, real project amounts, or internal infrastructure details.
2. After that review, run `python scripts/sync_release_readme.py --review-digests`
   and place its result in the review's `review_sha256`. These hashes cover each
   complete README body outside the generated blocks, including its diagram
   references, plus all five repository SVGs. They detect unreviewed drift; they do not evaluate
   product truth. Update the review if a body or diagram changes.
3. `scripts/release.ps1 -ReleasePhase Build` now checks generated-file consistency
   and the candidate's feature/art review **before** entering existing build gates.
   Candidate notes do not advance the homepage to an unreleased version.
4. Follow the existing build, signature, deployment, feed-last, canary, and
   source/tag/Release readback procedure. Prepare a **separate clean linked
   worktree from current `main`** for the documentation publisher. The release
   source may be on a hotfix branch; the publisher imports **only** reviewed
   README, SVG and per-version review files from its accepted tag. It rejects
   overlapping, different edits made on `main` since the release branch split.
5. Pass this worktree as `--readme-checkout <path>` to the release finalizer's
   apply command. After product finalization, the Python publisher checks the
   live feed, tagged application version, remote tag, official installer and
   trusted full-package SHA-256/size evidence and a fresh public HEAD identity check. It then generates both README blocks,
   commits only allowed documentation paths with `[skip ci]`, and attempts a
   normal fast-forward push to `main`. Concurrent changes stop the push. If
   branch protection rejects it, the publisher pushes a documentation branch
   and opens a **draft PR**. A PR is pending review, so the homepage is not
   updated until it is merged. Read the publisher's final `published`,
   `already_published`, or `draft_pr:<url>` result and confirm the homepage.

The finalizer in this repository is version-locked to its original release. The
next release owner must carry the Build review and post-finalization Python
publisher invocation into that release's actual source branch/finalizer. Merely
having these scripts on `main` does not hook a different release branch. This
docs-only maintenance commit does not merge any unreleased product branch.
Bring current `main` documentation into that release branch before its tag; if
its reviewed README or diagrams diverge from newer `main` edits, reconcile and
review them before publication rather than overwriting the homepage.

If a release uses an authorized recovery/manual finalization path, the same
post-publication step is available independently in the documentation worktree:

```powershell
# In a clean, separate worktree from main, after release publication/readbacks:
python scripts/publish_release_readme.py --expected-version <published-version>
python scripts/publish_release_readme.py --apply --expected-version <published-version> --verification-receipt <trusted-promotion-or-object-receipt.json>
```

For the explicitly coordinated 2.4.16 release, the signed source remains
`cc807a5581891547afd709455a06a7b79814067d`. Its homepage review was reconciled
after signing in the normal merge of prior `main` and that signed source; it is
not claimed to have been part of the frozen signed source. The coordinator must
review the exact merge and all 17 documentation/tooling paths in a separate
`costflow.reviewed_main_resolution.v1` descriptor. Use the existing publisher
with `--review-commit <full-merge-sha> --review-resolution <reviewed-json>` after
the product terminal independently confirms `main` at that merge and the tag,
feed and signed package at the accepted source. This option verifies both merge
parents and every reviewed blob; all other shipping content must equal the
signed source. It reads editorial content already present in that exact merge
instead of requiring those later-reviewed files in the immutable signed tag.
The existing feed, tag, installer and full-package checks still apply.

This mode creates a normal single-parent documentation successor containing
only both README files and `docs/releases/published.json`; it cannot replace the
product terminal receipt or advance the homepage before remote publication.
The previous 2.4.9 review and published metadata remain historical evidence in
the merge. The new 2.4.16 review binds candidate copy and diagrams; it does not
claim that a package has already been published. A default offline check of the
old release's body hashes may therefore report drift during this deliberate
candidate state. Use `sync_release_readme.py --check --review-version 2.4.16`
to validate the candidate body alongside the retained old generated blocks.

The first command is a remote read-only dry run (apart from a local Git fetch);
the second performs the bounded documentation publication. `release.ps1`
`Documentation` delegates to the same apply path where script execution is
permitted. Neither path signs, uploads release assets, rewrites tags or changes
credentials. Before committing, the publisher inspects workflow event triggers
and refuses events that `[skip ci]` would not suppress. No Actions are dispatched.
Missing reviews/tags, version disagreement, unavailable installer, body/diagram
drift, stale generated blocks, duplicate latest packages, full-package hash
mismatch, concurrent `main` edits, and version downgrades stop with a nonzero
exit. Running an already published accepted version makes no remote write.

If post-finalization publication fails, product finalization has already completed.
Keep its evidence, inspect the current main/PR state, fix only the documentation
issue, and rerun the Python publisher.
Do not re-upload packages or rewrite release history to repair the homepage.

## Focused verification

```powershell
python -m unittest discover -s tests -p test_release_readme.py -v
python scripts/sync_release_readme.py --check
python scripts/publish_release_readme.py --expected-version 2.4.9
```

These checks need only Python's standard library and Git; they do not run product
tests or require service credentials. Real publication still uses the full existing
product gates. This change adds no scheduled job or paid CI service.

For this documentation-only publication the sole automatic workflow is `CI`
(`push` to main/master and `pull_request`). Other checked workflows are manual.
Use GitHub's supported `[skip ci]` commit instruction for a focused, locally
validated documentation commit when branch policy permits it. Recheck workflow
triggers before each publication; do not assume billing settings or bypass a
required protected-branch check. No budgets or Actions settings are changed here.

## Low-transfer object verification

The documentation publisher no longer downloads the full update package. New
publication requires an explicitly selected trusted COS promotion/object receipt
via `--verification-receipt`. It checks the feed SHA256 and size against that
receipt and rechecks the same object's identity with a no-cache public HEAD.
The release finalizer forwards its existing feed-readback receipt to this step.
The reviewed operator runs its own publisher module with `--checkout` pointing
to the separate documentation worktree; it must not execute an older publisher
from that worktree. See the prepared next-release entry in the verification
document below before selecting an operator directory.
The receipt records the evidence method; metadata verification is never reported
as a new full-body SHA256 download. Historical receipts without bound ETag,
CRC64, length and object identity are not silently upgraded. See
[RELEASE_OBJECT_VERIFICATION.md](RELEASE_OBJECT_VERIFICATION.md).
