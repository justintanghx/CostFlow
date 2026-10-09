# Native listing failure diagnosis: run 37990898993

Original run [37990898993](https://github.com/justintanghx/CostFlow/actions/runs/37990898993),
job 114024477572, attempt 1, source
`5c32b22311bf6b797cecec229a6677e124415990` / tree
`d0abb12518a33f398af4c59c84aebc0c8e9d144b` remains **failed**.
The delegated report records native elapsed 4.251 seconds, listing exit 0 then
`ExtractionError/NATIVE_INNO_LIST_COVERAGE` in `two-official-readbacks`.
The read-only job API/logs confirm the failed native step and failure code.
Cleanup succeeded and removed eight files; neither CRC/hash readback nor the
micro compile completed. Successful cleanup does not qualify the failed phase.

The original report contains no raw listing or missing-member names. No specific
native missing or changed member is invented. Artifact 11645351462 is 1488 bytes,
ZIP SHA256 `7b1a5cfac1b50b05d2d6b89e4054deae5beb6a64f0b07834442acc376a2ce202`,
expires 2026-10-10T21:03:15Z. Its supported materialization failed to download in
this consumer workspace. No alternate URL/transport or retry was used. This
packet preserves precise artifact identity, delegated facts and sanitized job-log
confirmation, not a fabricated copy of `summary.json` or the original ZIP.

## Deterministic contract defect

All local 151 upstream source files equal the exact fixed source archive:
commit `6e9e34ed0876014fdb46e684103ef8c3605e382e`, tree
`ee08c5426b737a31eb7fe9e4511a0650fee6fbfa`, archive SHA256
`4d885b27e452dcb137a9d97736b19478447f172bcfed1aa98d80138e9a4c08ae`.
The unchanged Windows candidate was built for MinGW Windows from that source.

The source has an explicit platform separator:

- [filename.hpp, lines 34–39](https://github.com/dscharrer/innoextract/blob/6e9e34ed0876014fdb46e684103ef8c3605e382e/src/setup/filename.hpp#L34):
  `_WIN32` selects backslash; other platforms select slash.
- [filename.cpp, lines 118–180](https://github.com/dscharrer/innoextract/blob/6e9e34ed0876014fdb46e684103ef8c3605e382e/src/setup/filename.cpp#L118):
  conversion expands destination variables and rebuilds segments with that
  separator. Lowercasing is conditional on its explicit option.
- [main.cpp, lines 255–290](https://github.com/dscharrer/innoextract/blob/6e9e34ed0876014fdb46e684103ef8c3605e382e/src/cli/main.cpp#L255):
  these CLI flags select listing/sizes; the command contains no `--lowercase`
  or `--dump`. Silence disables color and verbose wrappers. `--exclude-temp`
  and language filtering are not selected; temporary files remain included.
- [extract.cpp, lines 1240–1254](https://github.com/dscharrer/innoextract/blob/6e9e34ed0876014fdb46e684103ef8c3605e382e/src/cli/extract.cpp#L1240):
  silent listing prints decimal size, one space and the converted member path
  directly, without quoting or escaping it as a POSIX path. Filtering earlier
  checks explicit language/temp/include/collision rules, not host architecture.

Our original `listing()` compares those raw names with the existing expected
95-file manifest's POSIX names. It does not convert separators. Thus a complete
Windows listing of the same 95 entries is still rejected. Examples, derived
from the fixed source and Linux inventory, not recovered native stdout:

| Bytes | Expected / Linux name | Source-derived Windows name |
|---:|---|---|
| 893872 | `app/ISCC.exe` | `app\ISCC.exe` |
| 1517488 | `app/ISCmplr.dll` | `app\ISCmplr.dll` |
| 3062 | `tmp/isdonate.bmp` | `tmp\isdonate.bmp` |

This establishes a real platform-contract defect sufficient to explain the
failure. It does not establish that the native run emitted exactly 95 rows,
or that separators were its only difference. The original stdout was not kept.

## Reused Linux comparison

The existing Linux tool remains 16067264 bytes / SHA256
`bc66b8b61d636eb4cedbf61034747e505df5c9bd1fdbc5998b07795a08ba7a3f`.
Its binary, fixed archive and 12 recorded runtime dependencies were reread and
matched their existing hashes. The installer remains 6225328 bytes / SHA256
`a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659`.
The already retained `official-compiler-payload-list.txt` was reused unchanged:
95 unique rows, no missing/extra names, no size differences against the reviewed
95-file manifest. Its SHA256 is
`cb1b971d04aa8df948f28c07a626a9b2d0e5137c40626a2948e8150825f7900b`.
No tool was rebuilt, no extraction or signing was run, and no duplicate listing
execution was needed. The adjacent `.model.txt` deliberately labels a source
prediction: replacing platform separators yields 95 strict missing and 95 strict
unexpected names, with 95 corresponding names/sizes and preserved case.

## Minimal additive failure evidence

This independent branch adds only bounded listing-difference reporting to the
existing diagnostic, its input pin and focused contracts. Exact name/size equality,
duplicate/format checks and `NATIVE_INNO_LIST_COVERAGE` rejection remain unchanged.
No separator/case normalization is accepted; no loose set or ignored mismatch
is introduced. Classification transforms only explain differences.

On coverage failure the report retains expected/actual counts, missing/extra/
size counts, separator and case correspondence counts, and at most six examples
per category. Only relative public `app`/`tmp` member names and integer sizes are
eligible. Absolute/parent/control/private-suffix names and out-of-range sizes
are withheld. A complete public actual-member inventory is included only below
8192 bytes; the whole diagnostic is bounded to 12288 bytes within the existing
32KiB report. No raw log, host path, command arguments, registry values, key,
tool/installer bytes or token is copied to these new fields.

Offline tests demonstrate the 95-row Windows model remains rejected while the
complete public difference survives, and size/case/extra targets are still
rejected. Host/private/oversized data is withheld. All 117 retained focused tests,
Ruff and byte/static checks pass. They are offline contracts, not native success.

The original failure branch stays at 5c32b223. The new offline preparation branch
is `prep/inno-native-listing-diagnosis-20261009`; **the old execution ref guard is
retained**, so this branch is not dispatch-enabled. Budget/permissions/ready/
signing/promotion gates are unchanged; no main, tag, PR, release or retry occurs.
Canonical Start passed as verification of existing pinned state, exit 0.

## One remaining minimal native observation

After separate source/budget/entry approval, observe only the fixed candidate's
exact existing command on the same fixed public installer:

`--silent --list --list-sizes --no-extract-unknown --collisions error -- <fixed installer>`.

Retain exit status and the bounded public member-name/size difference above.
The aggregate must show whether all 95 separator-equivalent paths have identical
sizes, whether case/extra/missing differences remain, and whether the complete
public inventory was retained. No CRC extraction, micro compile or Setup execution
is needed to answer that question. This task does not authorize that observation
or prepare a relaxed acceptance rule. Any eventual parser correction and renewed
native qualification need a separately reviewed source and fresh owner budget;
the original failed run remains failed.
