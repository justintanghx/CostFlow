# Native inventory failure: run 37996000216

Base `655a326ed50bbd77ee58c32ebfd86752157b0ee8`, tree
`74a21d6947f34149fcef9abd6dc132c81fe78a2d`. Original attempt 1 remains failed
with `NATIVE_INNO_INVENTORY`; Python preparation passed. The delegated original
report records successful first listing/CRC commands, failure before extraction
B or compilation, and successful cleanup of 104 files. Read-only job/log APIs
independently confirm the failure code and cleanup success. No native mismatch
member names, sizes or hashes were retained.

The original ZIP remains Library `libfile_8a10ac050ce08191a6f44fd016022f7b`:
1486 bytes, SHA256 `cfcaaa9a90e0a89d07b5c2eb99b27a61c4c36b83ed1c1697db516d98ae01277a`.
Supported materialization failed to download; no alternate transport or guessed
URL was used. This packet preserves artifact identity and attributed facts,
not a reconstructed original receipt or fabricated mismatch inventory.

## Diagnosis supported by current evidence

The retained Linux extraction A and B each still exactly match all 95 expected
members and 15554931 bytes, including their SHA256 values and directories. Their
93-member compiler subtrees also pass. Expected/tool bytes did not drift.

There are eight command logs and one installer before the first CRC returns.
Given the reported stage and strict literal cleanup whitelist, 104 cleaned files
imply 95 extracted files at the expected relative names. If the reported failure
is at the first extracted compiler inventory guard, its 93-member comparison
therefore differs in size or SHA256. This is an inference from source and
aggregates, not an observed per-member native difference. Neither a particular
file nor a Windows buffering/conversion defect can be established from those
aggregates. The data acceptance rule is unchanged.

The old error also lacks scope: after CRC, `run()` calls candidate `pins()`, then
the compiler subtree check, before `readback()` checks the full payload. These
different checks share `NATIVE_INNO_INVENTORY`. That diagnostic ambiguity is a
concrete source defect. The patch records the exact scope and counts for missing,
extra, size, SHA256, case and directory mismatches, with at most six public
relative-name examples per category and a 12288-byte cap. Link/hardlink/private
material failures retain only scope and sanitized code, before any unsafe read.
The 32KiB report cap and original failure codes remain strict.

## Remaining extraction and micro-compilation audit

See `remaining-check-audit.json` for each check and its evidence/limits. Fixed
innoextract source confirms `--extract` and `--test` can coexist; binary output
and checksum testing are selected, all languages/temp members remain included,
and `--timestamps none` changes timestamp preservation only. Exact directory
checks pass on both existing Linux fixtures. No source-supported reason to
change those flags or expected bytes was found.

Fixed Inno 6.4 [ISCC source](https://github.com/jrsoftware/issrc/blob/eb3d2680dec55206f62f3c414669e2b76905d8d7/Projects/ISCC.dpr)
supports `/O`, the script-directory source base, UTF8 redirected output and the
retained compiler-version line. The same release's `Shared.Struct.pas` fixes
setup data version 6.4.0.1. Its SignTools/config sources confirm the existing
registry absence gate addresses automatic IDE SignTools loading. The fixed
probe requests one public payload, no uninstaller and no SignTool. Both retained
32-bit PE templates have headers accepted by the unsigned-PE guard and no
certificate table. Actual output size, generated membership, compilation and
native cleanup still require observation; template/source checks do not prove
those native results. Bounds and signing refusal are retained.

Offline tests cover first, second and probe inventory drift after modeled exit-0
commands, compiler/probe version rejection, signed/extra outputs, strict directory
checks and unsafe filesystem entries. Models never execute the candidate or
compiler. No remaining deterministic incompatibility was established by this
audit; unknown runtime behavior remains unknown. No further run is proposed or
dispatched while the native byte discrepancy remains unresolved. Ready, signing,
promotion and product/full-chain qualification remain false. Installer-wrapper
signing remains unimplemented and unactivated.
