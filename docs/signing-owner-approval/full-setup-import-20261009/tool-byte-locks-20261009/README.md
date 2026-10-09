# Inno compiler byte lock and Windows extractor audit — disabled

Base `4e59709705e4c125b6d9dabb2cdd5ddb106c1240`, tree
`449ccc98a6262e614d3f55eab184c89d64e433c3`; separate branch
`prep/inno-tool-byte-locks-20261009`. Canonical Start exited 0 in
`verified_existing` mode, with helper `status: passed` and doctor success. This
does not establish platform Install/Start behavior or native acceptance. The
independent Windows preflight source `048f00a4c1235cc625620f41767d5d135aa4b34d`
and its branch were not changed.

## Actual compiler bytes

The [official fixed 6.4.0 release](https://github.com/jrsoftware/issrc/releases/tag/is-6_4_0)
has only `innosetup-6.4.0.exe`, not a portable compiler ZIP. Its annotated tag
resolves to commit `eb3d2680dec55206f62f3c414669e2b76905d8d7`, tree
`bd9f5bb2f6d0597360069b26347db5dd82d2edc8`. Actual bytes and official API
digest agree: 6,225,328 bytes, SHA256
`a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659`.
[Source evidence](official-release-source-evidence.json) records exact official
URLs, tag resolution and asset metadata.

No Windows installation was needed to inventory the compiler distribution. The
exact EXE was listed completely and CRC-tested/extracted twice into separate
fresh Linux directories, refusing unknown formats and collisions. All 95 payload
paths/sizes agreed with the listing; both complete SHA256 inventories agreed and
inputs remained unchanged. The entire compiler root is the 93 files under
`app/`, totaling 15,548,807 bytes. Only `tmp/isdonate.bmp` and `tmp/ismail.bmp`
are excluded installer images. Examples, languages, compression helpers, setup
stubs, DLLs, licenses and help are retained. The
[readback](official-compiler-byte-readback.json) contains the complete payload
and compiler mapping. No extracted EXE/script was executed.

[`cloud_inno_compiler_lock.json`](../../../../scripts/cloud_inno_compiler_lock.json)
now contains the actual 93 descriptors. SHA256 of the compact, sorted-key JSON
`members` array is
`b33b80a18702a3984efbc4946c5f270e4015f411b0943507268b8043b8d7e6e3`.

| Mandatory member | Bytes | SHA256 |
| --- | ---: | --- |
| ISCC.exe | 893872 | e2f864add2524bd71cdd92f310927ac273544aa4c398cdff8e4aa661e121aa02 |
| ISCmplr.dll | 1517488 | fef54350cd17c793df71e7b1df3576386d27a6c769fcc4f479460a93f853ed5b |
| ISPP.dll | 976816 | b8f7b43c21e6689ea9b09c1d2b0252fc62c08d417f54e92ee3539ba1142cf42a |
| Default.isl | 20968 | 7ee2c288450b40821d84ebd75deebe755a976cc99ddc6979b9369cdb4872d46e |

`windows-x86_64` describes the intended host. Read-only PE inspection identifies
these compiler EXE/DLLs as x86 machine `0x014c`; this does not qualify native
execution or version resources. `ready`, installer execution and signing remain
false. Native unsigned Windows compilation with this exact directory is pending.
The Library bundle supplies all 93 files and the unchanged original public EXE,
so future collection needs no Inno installation or registry/uninstaller files.

## Research reader and preserved operational lock

The fixed extractor source was independently rechecked: commit
`6e9e34ed0876014fdb46e684103ef8c3605e382e`, tree
`ee08c5426b737a31eb7fe9e4511a0650fee6fbfa`. Its exact
[official source archive](https://codeload.github.com/dscharrer/innoextract/tar.gz/6e9e34ed0876014fdb46e684103ef8c3605e382e)
is 215,658 bytes, SHA256
`4d885b27e452dcb137a9d97736b19478447f172bcfed1aa98d80138e9a4c08ae`.
It was safely unpacked and compiled unchanged in a separate Linux directory.
The research ELF is 16,067,264 bytes, SHA256
`bc66b8b61d636eb4cedbf61034747e505df5c9bd1fdbc5998b07795a08ba7a3f`.
It reports `1.10-dev`, with a stale 6.3.3 maximum in its banner; the pinned
parser contains the 6.4.0.1 entry and actually completed this 6.4 readback.

[Build evidence](linux-reader-build-record.json), [compile flags](linux-reader-compile-flags.txt),
[link command](linux-reader-link-command.txt) and [package inputs](linux-build-package-inputs.json)
record actual source/compiler/ELF/runtime hashes and dependencies. Trailing text
whitespace is normalized in these two Git evidence copies; original generated
files remain in the Library bundle. Official Ubuntu
package bytes were checked against the downloaded official index and only
extracted into a task-local prefix. No package hooks/system installation,
dependency repair or frozen Python/environment modification occurred. This is
HTTPS/index-hash verification, not signed package metadata verification. First
configuration failed for missing Boost date_time; that log and successful second
configuration/build logs are retained in the Library bundle.

This ELF differs from the existing Linux operational binary, so
`scripts/cloud_inno_extract_lock.json` and its format list remain byte-for-byte
unchanged. This audit does not approve a replacement or relabel Linux as Windows.

## Actual Windows release candidate, rejected

The [official release list](https://github.com/dscharrer/innoextract/releases)
returned 12 releases at collection time, newest 1.9, with no identified published
asset from fixed source 6e9e34ed. Actual
[1.9 Windows portable ZIP](https://github.com/dscharrer/innoextract/releases/tag/1.9)
bytes were downloaded and CRC-checked without execution: 520,705 bytes, SHA256
`6989342c9b026a00a72a38f23b62a8e6a22cc5de69805cf47d68ac2fec993065`.
The [complete 10-file inventory](official-innoextract-1.9-windows-inventory.json)
includes its real EXE (1,218,560 bytes, SHA256
`946bd06d8b3722a791fea4d84f496139eef6faef61640924cb72f5f1998a68e1`),
documentation and licenses. The older release API supplies no digest; this hash
is calculated from the actual official-source download.

The 1.9 annotated tag resolves to `81fd9b95b76ee5115ce116bfdbc3bc6b887b809d`,
not required 6e9e34ed. Its own VERSION.txt advertises support through Inno 6.0.5;
read-only PE inspection identifies x86 machine `0x014c`. It cannot satisfy the
fixed source/6.4 contract. Accepted Windows `binary` remains null, `ready` and
`windows_qualified` false, and `qualified_setup_data_versions` empty. The rejected
real candidate is evidence, not installed into the accepted lock.

## Smallest remaining native collection

These are future collection steps, not execution authorization. Compiler byte
inventory no longer requires a Windows installer. No key/PFX, credential, trust
installation, signing service, product install, Actions or production access is
part of this collection.

1. Use a separately approved isolated Windows task/ordinary preparation checkout.
   Recheck all 93 compiler files with existing
   `read_inno_payload.known_inventory/extracted_inventory` primitives and keep
   outputs outside the compiler directory. The exact original EXE/source archive
   download identities are given above and in the source evidence.
2. Obtain a reviewed Windows build from **exact 6e9e34ed source**. The inspected
   release set has no matching official portable artifact. A provisioned approved
   toolchain can compile that source; record actual compiler/CMake/Boost/liblzma,
   linked zlib/bzip2 inputs, flags, architectures, licenses, binary/DLL sizes and
   SHA256 before proposing a lock. Those Windows build-input byte identities
   remain unknown here. No guessed hashes, substitute source or version-string
   proof is supplied; the 1.9 ZIP is unsuitable.
3. On that candidate, read the exact public 6.4 EXE using `--data-version`, then
   `--silent --list --list-sizes --no-extract-unknown --collisions error -- <exe>`.
   Require `6.4.0.1 (unicode)` and all 95 listed payload sizes. Extract twice to
   fresh owned directories with `--silent --extract --test --no-extract-unknown
   --collisions error --timestamps none --output-dir <fresh-dir> -- <exe>`;
   require all 95 hashes, unchanged inputs, complete process cleanup and no
   links/reparse points/hardlinks/extras. Never execute extracted files.
4. Inventory the Windows extractor's entire adjacent directory with retained
   primitives, rejecting unknown dependencies/unsafe paths. Propose actual
   `binary`/`members` for review while execution authorization stays disabled.
   Native ISCC unsigned compile/output readback can use the retained builder and
   a separately approved public-input probe. Such a probe qualifies only that
   probe; current signed-inner/Full Setup/RC/native version/signature/Job
   acceptance still needs its own real inputs and evidence.

Installer wrapper signature production remains unimplemented/unactivated.
Installed Signing V7, EXE-only authority, historical source/policy, five disabled
Full Setup switches and all release/signing permissions are unchanged. Compiler
byte locking does not complete the signing chain.

## Checks and delivery

Retained Full Setup and extraction contracts cover the new complete manifest and
keep pending/default-disabled, drift/extra-file, unknown-format, source/input and
replay refusal. Actual byte readback above uses public release bytes; existing
native/process/compiler doubles remain synthetic. `validation.json`,
`focused-gate.xml`, `sourcehash.json` and `tool-locks.patch` record final checks
and patch. The minimal patch uses zero context and full blob IDs; apply against
the exact base with `git apply --unidiff-zero`. No new framework/runtime entry or
`costflow/` edit was introduced;
generated-document regeneration is inapplicable.

Task-local package/build output follows the seven-day build-output lifetime;
the immutable nonsecret review bundle is saved to Library. No wildcard cleanup
or operational tool installation occurred.
