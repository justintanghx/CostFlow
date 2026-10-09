# Fixed-source Windows extractor candidate — disabled, never executed

Base `2e696a678791b9079d48c7d4e5aa55a98fc58826`, tree
`6d5132bcfbeb98016d455d11282b963727bfffbd`; separate branch
`prep/inno-windows-cross-candidate-20261009`. The reviewed compiler packet and
its 93-file lock remain unchanged. No runtime/application/test source, operational
tool lock, workflow, Windows preflight source or Signing contract is changed.
Canonical Start passed again in `verified_existing` mode without installation;
[source/runtime report](start-verification.json) records the observed bindings.

## Actual candidate

The Linux cross-build produced this unsigned AMD64 Windows PE:

- `innoextract.exe`: **2,241,051 bytes**.
- SHA256: `666bbba852b5428e1d2dc502c48cc9df96cade556271dca349f3fcc6115985d3`.
- PE machine `0x8664`, optional magic `0x020b`; security-directory offset/size 0.
- Direct DLL imports: `KERNEL32.dll`, `msvcrt.dll`, `SHELL32.dll`.
- No supplied third-party runtime DLL; complete distribution: the EXE, README
  and nine license/copyright files, **11 ordinary files**.
- LZMA enabled, Win32 charset conversion enabled, iconv disabled; static
  third-party/GCC runtimes. Cross target `x86_64-w64-mingw32`, no emulator,
  `BUILD_TESTS=OFF`, `RUN_TESTS=OFF`, empty `RUN_TARGET`.

[Candidate proposal](candidate.windows.disabled.json) pins all 11 descriptors.
Its `ready`, `enabled`, signing, Windows qualification and operational installation
are false; its qualified format list is empty. It is a candidate document, not a
replacement for `scripts/cloud_inno_extract_windows_lock.json`. The installed
repository Windows lock still has null binary and false readiness/qualification.
[PE readback](candidate-pe-readback.json) records headers, imports, postprocessing
and all **27 unique linker-loaded archive inputs** with actual byte identities.

The source remains exactly `dscharrer/innoextract`
`6e9e34ed0876014fdb46e684103ef8c3605e382e`, tree
`ee08c5426b737a31eb7fe9e4511a0650fee6fbfa`. Its already verified official
archive is 215,658 bytes, SHA256
`4d885b27e452dcb137a9d97736b19478447f172bcfed1aa98d80138e9a4c08ae`.
All 151 archive files were compared against the source after the build; none was
changed. The final map binds the compiled version parser object to that source.
The contiguous ASCII 6.4 literal is absent in the final PE; this packet makes no
format-support claim from static string inspection. Native execution of these
exact bytes remains necessary.

The original unstripped PE is retained: 28,034,522 bytes, SHA256
`fccfd5fc5d03d15c2fd17faefd2e96d6ea02e49b60aa2fd25427d942cb1ddb80`.
The verified MinGW strip tool used only `--strip-unneeded`. Its output rewrote
the linker-zero COFF time field to the actual recorded value `1791575367`.
A controlled `-D` probe confirmed that archive determinism does not preserve
this PE field. This packet pins one immutable final candidate and does not claim
repeatable build hashes. No manual PE patching or signing occurred.

## Verified build inputs and bounded remedies

[Complete build inputs](windows-build-inputs.json) contain official repository
download URLs, archive/package versions, sizes and SHA256; nine host tool
identities, 49 resolved host runtime libraries, and nine built target archives.
Inputs were checked using HTTPS and official Ubuntu package/source index hashes;
no signed-metadata verification is claimed. Packages were extracted into a fresh
task prefix with `dpkg-deb --extract`, never installed or run through package
hooks. Existing task-local CMake 3.28.3 was reused. Frozen Python/environment,
credentials, global trust and system alternatives were not changed.

| Input | Actual selected version/source |
| --- | --- |
| MinGW GCC packages | Ubuntu noble `13.2.0-6ubuntu1+26.1`; actual compiler banner `13-posix` |
| MinGW headers/CRT | Ubuntu noble `11.0.1-3build1` |
| Binutils | Ubuntu noble `2.41.90.20240122-1ubuntu1+11.4` |
| Boost + Linux B2 engine | Ubuntu `1.83.0-2.1ubuntu3`, original Boost 1.83.0 source |
| liblzma | Actual original xz 5.4.5; Ubuntu package named `5.6.1+really5.4.5-1` |
| zlib | Ubuntu original zlib 1.3 source |
| bzip2 | Ubuntu original bzip2 1.0.8 source |

The [official Boost 1.83 archive metadata](https://archives.boost.io/release/1.83.0/source/boost_1_83_0.tar.bz2.json)
was readable through browsing, but the task shell's first delivery attempt
returned `Tunnel connection failed: 403 Forbidden`. It was not retried or bypassed.
The explicitly allowed official Ubuntu source repository supplied the same
version: 77,376,520-byte original archive, SHA256
`404df4b4072fc7f2d4483d4fc2d61ff6f554dd80c9a812652684d5952e881c91`.

The first Boost bootstrap failed because that source package omits generated
`jamgram.cpp/hpp`. The official same-version 1,401,878-byte Linux B2 package
resolved it; source parser files were not edited. The first LZMA resource build
failed because windres expected `x86_64-w64-mingw32-gcc`; two fresh task-local
aliases to the verified posix drivers resolved it without global alternatives.
Original failures and successful logs are retained in the Library bundle. No
blind compiler retry, source-version substitution or old Windows 1.9 acceptance
occurred.

Five requested Boost components were built with static zlib/bzip2/liblzma support.
Boost also produced its transitive atomic archive; the fixed inno CMake did not
load that archive in the final link, so it is separately listed as built rather
than falsely reported as linked. The LZMA/charset compile definitions, exact
[toolchain](mingw-toolchain.cmake), [Boost configuration](mingw-user-config.jam),
[compile flags](compile-flags.txt) and [link command](link-command.txt) are recorded.
Only trailing whitespace is normalized in Git text copies; original generated
files, cache, map and build logs remain in the Library bundle. No generic build
platform, project helper, Actions entry or installer was added.

## Exact next native check, no key or product installation

Use a separately authorized isolated Windows task for this exact candidate.
Library delivery includes the complete 11-file candidate directory, original
official `innosetup-6.4.0.exe`, known 95-file payload manifest and unchanged 93-file
compiler directory. Original public EXE: 6,225,328 bytes, SHA256
`a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659`.
Its compiler directory aggregate and all descriptors remain those reviewed at 2e696a67.

1. Recheck all candidate/compiler files with existing inventory primitives before
   execution; require the exact PE SHA above. Resolve and record the actual
   Windows host/system DLL identities. An imports table alone does not qualify
   Windows compatibility or process containment.
2. Run the candidate only as a read-only extractor on that exact public EXE:
   `--data-version` must return **`6.4.0.1 (unicode)`**. Complete
   `--silent --list --list-sizes --no-extract-unknown --collisions error -- <exe>`
   must equal all 95 known payload names/sizes; refuse unknown formats.
3. Use two independent fresh owned destinations and
   `--silent --extract --test --no-extract-unknown --collisions error --timestamps
   none --output-dir <fresh-dir> -- <exe>`. Require all 95 SHA256 values, unchanged
   inputs, no links/reparse points/hardlinks/extras, bounded process execution and
   complete tree cleanup. Never execute an extracted installer, script or EXE.
4. Independently check unsigned ISCC compilation using the exact existing 93-file
   compiler root and a separately approved public-input probe through retained
   builder functions. Keep outputs outside tool directories; provide no SignTool,
   PFX/thumbprint or key. Read back compile/version/payload results without running
   output Setup or InstallCert. A probe does not qualify real current Full Setup.

If any step fails, retain the exact candidate/failed report and keep every ready
or qualification flag false. Source review and successful native evidence are
separate from activation. No Windows/Wine execution, trust installation, signing,
Actions, main/tag/PR/release or production action occurred in this task. Actual
wrapper signature production and the full signing/cloud chain remain pending.

## Offline validation and review delivery

`validation.json` records real distribution inventory, source/archive/PE bindings,
unchanged operational code/locks, default-disabled refusal and exact patch checks.
The 74 passing Full Setup/extraction contracts at 2e696a67 are reused only for
their unchanged offline implementation; they are not native candidate tests and
were not rerun. No application edits require a full product/PG/Qt gate or generated
documentation regeneration. Sourcehash and a minimal full-ID zero-context patch
identify the review inputs; apply against the exact base with `--unidiff-zero`.
Temporary source/package/build output follows the seven-day build-output limit;
the immutable nonsecret candidate and evidence are saved to Library.
