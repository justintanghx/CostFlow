# Constrained native listing separator fix

Preparation branch: `prep/inno-native-listing-separator-fix-20261009`, based on
`78efafbb0c9ed9b30ebdcae95219859bb998c06c` / tree
`01c822aafdcdbe2f39c65b0f4ef6111f39269fa6`.

The fixed upstream Windows CLI uses backslashes, while the immutable expected
manifest uses slashes. The preceding [source diagnosis](../native-listing-diagnosis-20261009/README.md)
establishes that contract defect. This patch fixes the diagnostic's listing
parser directly, without an Actions run to reconfirm the same source fact.

The parser first validates raw relative components, then changes separator
boundaries to `/`. It never strips, collapses, resolves or lowercases names.
Absolute, drive/UNC/device, empty/dot/parent, control, colon/stream, Windows
forbidden/reserved and trailing-dot/space paths fail. Duplicate normalized names,
mixed-separator aliases, case conflicts in files or directory prefixes, and
file/directory conflicts fail before exact comparison. Individually safe mixed
separators may describe one relative member; they cannot alias a second row.
Input length, file count and per-file/aggregate sizes remain bounded.

The final comparison remains exact names and sizes against the unchanged fixed
95-member inventory. Missing, extra, changed-size or changed-case members fail.
The separate CRC/extracted SHA256 inventory and all later input readbacks are
unchanged. Bounded coverage diagnostics compare canonical names, with at most
six public raw separator examples; the existing 8192-byte inventory and
12288-byte diagnostic caps remain in place. Unsafe input gets a fixed failure
code, without copying its raw path into the report.

The retained original Linux listing (SHA256
`cb1b971d04aa8df948f28c07a626a9b2d0e5137c40626a2948e8150825f7900b`)
and its deterministic Windows separator/CRLF model both produce the exact same
95 names and sizes, totalling 15554931 bytes. The model is not recovered native
stdout. All 180 retained focused offline tests pass, including malicious path,
collision and exact-coverage negatives, plus modeled full flow for both styles.
Ruff and source/input/static checks pass. No new framework or tool build is used.

Only the native diagnostic, its byte pin, matching workflow manifest SHA and
existing tests change, with this review evidence. Candidate/operational tool
locks, the expected inventory and historical evidence retain their exact bytes.
The original execution-ref guard remains bound to the earlier qualification
branch, so this preparation branch is not enabled for dispatch. Owner, attempt,
budget, time, cleanup, signing and promotion gates remain in force. Canonical
Start verified the existing fixed state successfully; no installation occurred.

Original run **37990898993**, attempt 1, remains **failed**. This offline fix does
not exclude other Windows differences or qualify CRC readbacks, the unsigned
micro compile, product installation/upgrade or the full signing chain. Independent
review is pending before considering one native validation; none is dispatched
here. The original raw listing/ZIP materialization gap remains recorded in the
preceding packet. Installer-wrapper signing is still unimplemented and has no
activation authority; this parser change grants no signing authority.
