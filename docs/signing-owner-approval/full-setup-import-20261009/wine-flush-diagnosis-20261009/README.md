# Fixed Windows reader output flush diagnosis — disabled

The fixed public Windows candidate reproduced the inventory failure under
disposable Debian Wine 10.0. `--timestamps none` leaves all 95 output files as
truncated prefixes despite exit-zero listing and CRC checks. Two independent
`utc` extractions restore every original name, size, SHA-256 and directory,
including the exact 93-file compiler subtree. The expected byte manifests and
candidate binary remain unchanged.

| Observed under Wine | `none`, two outputs | `utc`, two outputs |
| --- | ---: | ---: |
| Listing and CRC exit codes | 0 | 0 |
| Names / directory sets | exact | exact |
| Size and SHA mismatches | 95 / 95 | 0 / 0 |
| Total output bytes | 15,399,600 | 15,554,931 |
| Empty files | 33 | 0 |
| Exact compiler 93-file bytes | failed | passed twice |

Every truncated file is an exact prefix of its expected bytes; all output
lengths are multiples of 4,100 bytes. Total missing tails are 155,331 bytes.
[Full comparisons](truncation-analysis.json) and all three
[none](none-repeat.inventory.json), [UTC A](utc-a.inventory.json),
[UTC B](utc-b.inventory.json) inventories retain each public relative filename.

The fixed [extraction source](https://github.com/dscharrer/innoextract/blob/6e9e34ed0876014fdb46e684103ef8c3605e382e/src/cli/extract.cpp#L1372)
explicitly closes `file_output` only when preserving timestamps. CRC consumes
incoming decompressed bytes, which explains why CRC can pass before complete
disk readback. Its [Windows stream wrapper](https://github.com/dscharrer/innoextract/blob/6e9e34ed0876014fdb46e684103ef8c3605e382e/src/util/fstream.hpp)
uses Boost file descriptors; Linux uses filesystem streams. The controlled
experiment supports an output-buffer tail loss when the explicit close path is
skipped. Exact Boost destructor/compiler/Wine internals were not isolated.

The minimal preparation change selects `utc` in the existing native diagnostic
reader command, refreshes its input and workflow hashes, and checks all three
extraction calls in the retained complete-flow test. It does not rebuild the
candidate or relax any inventory, version, signature, output or cleanup check.
It is based on commit `b3530f00ec93d4b56ec7a86e538de51bd31d03e6`, tree
`d11dee928c3ad424f7404b27685a85e87fb40fb9`.

The public candidate is 2,241,051 bytes, SHA-256
`666bbba852b5428e1d2dc502c48cc9df96cade556271dca349f3fcc6115985d3`;
the official Inno 6.4.0 input is 6,225,328 bytes, SHA-256
`a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659`.
Only the reader and verified public compiler were execution targets. The
official installer was input data throughout.

Wine was absent. Official signed Debian packages were downloaded and extracted
without package hooks or system installation. Rootless relocation failures were
preserved before the working prefix; task-local unchanged NLS/INF/zlib data
resolved the package paths. Commands were capped at 60 seconds, each runner at
480 seconds, and runtime data at 4 GiB. Peak measured runtime data was
3,382,541,358 bytes. Owned Wine processes exited and literal temporary-data
cleanup is recorded in `runtime-cleanup.json`. Full logs, command scripts and
package hashes are in the non-secret Library evidence bundle.

The optional micro compile did **not** pass. Initially Wine lacked 32-bit
`ntdll.dll` (`c0000135`). Supplying the unchanged official i386 PE runtime let
Wine map ISCC and that DLL, but experimental WoW64 still returned exit 1 through
`ShellExecuteEx` / `FormatMessage failed`. No installer output was created.
The exact later startup cause remains unresolved. The compiler 93-file bytes
matched before and after each attempt; the new prefix had no Inno SignTools
registry root. No Setup or generated installer was executed.

[Offline validation](offline-validation.json): 197 retained contract tests,
zero failures/errors/skips; Ruff, AST, YAML and all 29 input byte pins passed.
These are Linux/offline checks. Wine is diagnostic evidence and does not qualify
native Windows, ISCC, unsigned output/payload readback or the full cloud chain.
No product code changed, so generated product documentation and the full product
integration gate were outside this focused diagnostic task.

The prior native run `37996000216`, attempt 1 at `655a326e`, remains failed. Its
receipt lacks per-file mismatch details; this Wine reproduction is consistent
with that failure but does not rewrite its outcome or establish its exact
native per-file cause. A fresh, explicitly authorized native run remains pending.

Operational reader locks, candidate acceptance and all signing permissions
remain false. The future operational Windows consumer `read_inno_payload.py`
still needs a reviewed timestamp/Windows listing repair before activation; this
packet changes only its diagnostic preparation. Installer wrapper signing
remains unimplemented and unactivated. This is not a complete signing chain.
