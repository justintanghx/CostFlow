# Disabled production consumers: fixed-reader UTC flush preparation

The shared production reader now selects `--timestamps utc` on Windows. Linux
keeps `none`. All original expected filenames, sizes and SHA-256 values remain
unchanged, including compiler 93, official payload 95, candidate 11 and the
public probe. Native tool locks, Full Setup checkpoint and signing authority
remain disabled. This branch is based on `4f4aec62417c92d3ef4c4030d32f13b666b32e11`,
tree `068069d9b108af4f72c6c6431a7aa186f4adfd4f`.

| Affected consumer | Shared call path | Preparation behavior |
| --- | --- | --- |
| `read_inno_payload.py` CLI | `main -> extract_known` | Windows UTC selection; missing bounded Windows runner still rejects before output |
| `cloud_full_setup.py` | unsigned, signed import and final copy -> `extract_known` | All three readbacks inherit UTC; existing source, byte, invocation, signature and cleanup gates remain |
| `cloud_velopack_fixture.py` | optional Full Setup controller -> `cloud_full_setup` | Inherits the same repair; disabled plan/tool locks still reject |

Tracked-code search found one production extraction command emitter and the
existing native diagnostic emitter. The latter already uses UTC at the base
commit. [Affected consumers](affected-consumers.disabled.json) include exact
hashes of the changed shared reader and unchanged delegating sources. The
diagnostic input manifest and workflow input hash were refreshed to bind the
new shared-reader bytes. Historical policies/sourcehashes were preserved; a
future reviewed Full Setup policy must pin the changed reader, while an old
code binding continues to reject drift.

The exact upstream flush path is now source-backed:

1. Inno's Windows `path_fstream::open` calls `base::close()` before reopening.
2. Boost's close clears its entire flags word, including `f_auto_close=4`.
   Reopen sets `f_open=1` and buffered output `=2`, leaving flags 3 and
   automatic close disabled. Its destructor therefore skips final close.
3. `none` disables timestamp preservation and skips Inno's explicit close.
   CRC was updated from incoming decompressed bytes, so it can pass while
   the final output buffer remains unwritten.
4. UTC preserves timestamps and calls `file_output::close -> stream_.close ->
   output close_impl -> sync -> sync_impl -> file_descriptor::write ->
   WriteFile`, then closes the handle and sets file times.

The seekable descriptor shares a 4,096-byte buffer plus four putback bytes,
explaining the observed 4,100-byte truncation boundaries. The six relevant
Boost 1.83 files were compared byte-for-byte against the fixed Ubuntu source
archive, SHA-256 `404df4b4072fc7f2d4483d4fc2d61ff6f554dd80c9a812652684d5952e881c91`.
[Flush-path evidence](flush-path.static.json) retains all source hashes. See
the fixed [Inno Windows wrapper](https://github.com/dscharrer/innoextract/blob/6e9e34ed0876014fdb46e684103ef8c3605e382e/src/util/fstream.hpp),
[Boost reopen/close implementation](https://raw.githubusercontent.com/boostorg/iostreams/boost-1.83.0/include/boost/iostreams/detail/streambuf/indirect_streambuf.hpp)
and [flag clearing](https://raw.githubusercontent.com/boostorg/iostreams/boost-1.83.0/include/boost/iostreams/detail/functional.hpp).

UTC also changes extraction metadata: Windows `SetFileTime` sets creation,
last-access and last-write times from the archive timestamp, at FILETIME
100-nanosecond precision. UTC avoids local timezone/DST conversion; when an
archive encodes local calendar values, those values are interpreted as UTC.
This affects fresh readback files, not payload bytes. Content inventories do
not assert these metadata times. Authenticode/RFC3161 and CI/receipt time rules
are untouched. Timestamp-setting failures remain upstream warnings; complete
disk byte readback remains mandatory.

[Static micro-compile prerequisites](micro-compile-prerequisites.static.json)
were checked against the unchanged real 93-file compiler distribution. ISCC,
ISCmplr, ISPP, islzma, iszlib and isbzip are PE32/i386; the core required adjacent
DLLs are ISCmplr, ISPP and islzma, with their required exports present. Their
system imports are advapi32, kernel32, oleaut32, shell32, user32 and version.
Native Windows x64 must load their 32-bit implementations. This is static byte,
import and export evidence, not loader qualification.

The pinned [compiler interface](https://raw.githubusercontent.com/jrsoftware/issrc/eb3d2680dec55206f62f3c414669e2b76905d8d7/Projects/Src/Shared.CompilerInt.pas)
imports ISCmplr; compiler source loads ISPP and islzma. Default.isl,
ISPPBuiltins.iss and the E32 templates remain pinned data. The unchanged probe
uses in-process LZMA2: its empty worker filename selects a thread in the pinned
[compression source](https://raw.githubusercontent.com/jrsoftware/issrc/eb3d2680dec55206f62f3c414669e2b76905d8d7/Projects/Src/Compression.LZMACompressor.pas).
islzma32/64 remain in the complete distribution but this probe does not select
a separate compression process. No Setup/template/generated installer was run.
ISCC also imports IDE SignTools settings; the existing fresh-native-root absence
check remains necessary before any future compile.

[Native run 38000991945](https://github.com/justintanghx/CostFlow/actions/runs/38000991945)
at the exact base commit succeeded. GitHub job/artifact metadata was independently
read; the coordinating task supplied its verified original report: two exact
95/93 readbacks and CRCs, ISCC unsigned probe 1,819,026 bytes, SHA-256
`31e1155f53984fa84197d0a351e37302def5482e2de51602f6db2ac36cc16e58`,
one-file probe CRC/readback and cleanup of 209 files. Original Library receipt
identity is pending in [the evidence record](native-tool-prior-run.evidence.json).
That success qualifies only the fixed tools in that diagnostic. Prior Wine
WoW64 failures are not native Windows failures. This task installed no Wine
components and ran neither Wine nor native tools.

[Offline validation](offline-validation.json): 310 tests, zero
failures/errors/skips; Windows UTC/Linux none, all three Full Setup readbacks,
pending qualification/runner refusal, and retained drift/replay/signature/extra
target/cleanup checks passed. Ruff, AST, YAML and all 29 diagnostic source pins
passed. Product code and generated product docs were unchanged; the full product
integration gate was outside this focused disabled-reader preparation.

Remaining consumer work includes the separate known Windows listing gap:
the operational parser still expects forward slashes, while this fixed reader
emits backslashes. This timestamp-only patch does not adopt the diagnostic
separator normalization. Reviewed separator repair is needed before activation.
Native-only consumer checks remain actual bounded reader execution, exact
unsigned/signed/final payload readback, timestamp warning handling, signature
and current-invocation binding, and process/file cleanup. Full Setup, wrapper
signing, install/upgrade and publication acceptance remain pending and disabled.
