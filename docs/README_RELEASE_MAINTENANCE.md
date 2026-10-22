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
   source/tag/Release readback procedure. Prepare a **separate linked worktree**
   based on the exact final candidate for the documentation commit. Pass it as
   `--readme-checkout <path>` to `scripts/release_226_finalize.py --apply ...`.
   The finalizer validates its review before external effects and automatically
   generates the homepage files only after product finalization succeeds.
5. Review and commit the generated English/Chinese blocks and `published.json`
   from that documentation worktree, then publish through the normal repository
   flow. The generator does not commit/push or bypass branch protection. Confirm
   the default-branch homepage displays the version before calling maintenance
   complete. This final documentation commit is separate from the immutable tag.

If a release uses an authorized recovery/manual finalization path, the same
post-publication step is available independently in the documentation worktree:

```powershell
# Example only: replace <published-version> with the actual accepted release.
git fetch origin main --tags
powershell -File scripts/release.ps1 -ReleasePhase Documentation -Version <published-version>
python scripts/sync_release_readme.py --check --expected-version <published-version>
```

The Documentation phase makes only read-only HTTP requests and local file writes.
It never signs, uploads, rewrites tags, changes credentials, or starts Actions.
Missing reviews/tags, version disagreement, unavailable installer, body/diagram
drift, stale generated blocks, duplicate latest packages, and version downgrades
stop with a nonzero exit. The full output is validated before any file is written.
Running the same accepted release again makes no content changes.

If post-finalization generation fails, product finalization has already completed.
Keep its evidence, fix only the documentation issue, and rerun Documentation.
Do not re-upload packages or rewrite release history to repair the homepage.

## Focused verification

```powershell
python -m unittest discover -s tests -p test_release_readme.py -v
python scripts/sync_release_readme.py --check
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
