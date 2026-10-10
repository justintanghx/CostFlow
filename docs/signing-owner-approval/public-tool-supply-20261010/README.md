# Public tool supply, prepared and disabled

The concrete output is `public-tools.zip`: **104 files, 17,983,993 bytes**, SHA-256
`5c8e195119d0a98004d392ecd2e88bce22a71528b057ea2fba1f4354c24ed662`.
It contains the complete existing compiler distribution (93 files / 15,548,807
bytes) under `compiler/` and extractor distribution (11 files / 2,420,918 bytes)
under `extractor/`. `public-tools.manifest.json` contains every member's exact
name, size and SHA-256. No extra target or runnable installer is added.

`build_public_tool_bundle.py` is an executable standard-library CLI. It consumes
the existing unpacked public material and the two exact controller-71a3d52c locks,
checks source bytes while copying them once into the new ZIP, and reads back the
new output. It does not download, unpack, execute or requalify an existing tool.
It fixes ZIP order, timestamps, file attributes and ZIP_STORED compression so the
output can be rebuilt byte-for-byte without depending on zlib versions. It
rejects missing/extra/case-colliding files, changed sizes/hashes, path traversal,
Windows reserved names, symlinks/reparse points, lock drift and existing output.
Write failure removes only this invocation's new output/receipt files after
checking their file identity. It never deletes source material or recurses.

The output directory is exclusively for `public-tools.zip`; keep the manifest
outside it. This matches the current owner helper's exact delivery directory and
ZIP inventory checks. In the consumer, operational lock qualification remains a
separate gate, so this valid public material is still rejected before custody.

For the already available workspace material, create an empty delivery directory
and a separate receipt parent, then run:

```bash
/workspace/CostFlow-Recovery-venv-95fda64d/bin/python -I -B \
  docs/signing-owner-approval/public-tool-supply-20261010/build_public_tool_bundle.py \
  --compiler-root /workspace/costflow-signing-v8-input/inno-tool-byte-locks-20261009/compiler-extract-a/app \
  --extractor-root /workspace/costflow-signing-v8-input/inno-windows-cross-candidate-20261009/candidate-distribution \
  --output /workspace/costflow-signing-v8-input/public-tool-supply-20261010/delivery/public-tools.zip \
  --receipt /workspace/costflow-signing-v8-input/public-tool-supply-20261010/public-tools.manifest.json
```

That invocation has already succeeded; it deliberately rejects repeating it over
the existing files. The other accepted compiler extraction can be used as the
source for an independently selected empty output directory. No application
dependency, operational tool lock, controller pin, custody/report code or workflow
was changed. There is no vpk installation; the existing packer continues to
download/check its own locked vpk 1.2.0 when independently authorized.

## Fixed layout and evidence reuse

`public-tools.layout.disabled.json` defines the proposed shared absolute root
`C:\CostFlowPublicTools\inno-6.4.0-666bbba8`, with `compiler`, `extractor` and
`ca\costflow_ca.cer` below it. This is an explicit layout for review, not a claim
that it exists on either hosted runner. Neither the original profile nor a
workflow's frozen root is rewritten to make it fit. The public CA remains the
existing 1,382-byte certificate with SHA-256
`5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`;
the owner supplies it from its separately checked-out Signing source, not from
this two-distribution ZIP.

Compiler/extractor byte inventory and accepted diagnostic run `38000991945` are
reused from the unchanged locks. The existing source-reuse record explicitly
attributes the original report to the coordinator; it is not a newly materialized
or independently inspected report. Its accepted public micro-probe does not
qualify the current owner/QA consumers. All operational `ready`, `enabled`,
`windows_qualified`, signing and installer-execution flags remain false.

The historical Windows SDK Signtool path/hash are available in the verified
nonsecret Signing reference. That old identity is recorded without claiming its
size, presence or current-host qualification. The different Signtool bundled
inside vpk is not substituted. Windows Python and PowerShell paths/sizes/hashes
are still unknown; Linux runtime identities cannot fill them. .NET 8 is an
existing hosted prerequisite, not a newly installed tool or a qualified runtime.

## Current owner/QA source boundary

The current owner publication receipt in Library
`libfile_f8d068bd910081918ddd77046bc3c80a` attests commit
`9f38929145fdcb9d34c912cb65be464428908ea3`. Its workflow, public helper and original
profile hashes match the three local accepted payloads exactly. Only these
relevant files were compared; the historical 44-file archive was not revalidated
or fetched through the Signing connector.

The QA publication receipt `libfile_c451dc226eb88191b91edbf2271f8e3e` identifies
commit `acb47697e228c584bf10aed25e4f4f127e578ed6` and source archive
`libfile_4ad0185a4a548191a85f03baa7696b7f`, 228,515 bytes, SHA-256
`f7fb1bfce70c3956f4291a8945e89b29f375cd09aab518fb67942b4125d1f725`.
Supported Library prepare_materialize returned an authorized transfer, but the
SHA-verified helper returned `download failed` twice, including one consumer-local
path retry. No readable source archive resulted. Current QA input_delivery.py,
workflow and profile bytes therefore remain unverified here; no QA repair or
compatibility acceptance is asserted. A readable nonsecret reference is needed
to close that part of the audit. No Signing connector access, guessed URL,
credential change or further download retry was attempted.

Both consumers must receive the same original profile bytes and SHA-256 and use
the same absolute Python/pwsh/Signtool and assembly paths. The expected original
profile SHA-256 is `7e142c419e6539b5526dbfb4edcb50dbed26655678e8deac3ec42c1b383c7d23`.
Paths must not be generated from each runner's temporary directory or rewritten
by QA to conceal a mismatch. The proposed fixed layout and prepared bundle do
not approve a replacement profile or freeze an invented artifact run/name.

## Minimum future Windows inspection entry

After separate resource/public-inspection approval, use the single real entry
`Inspect-PublicVerificationTools.ps1` in an already reviewed closed Windows
preparation workflow. No new workflow or Actions run is created by this task.
Pass the two external original profile paths and their shared SHA-256, the
setup-python action's actual 3.13.7 path, this layout's SHA-256, both checkout
roots, and a new output outside the checkouts. Its explicit inspection switch is
off by default; Linux and an unapproved invocation reject before reading inputs.

The entry uses Windows file metadata and hashes to observe Python, the current
PowerShell process and the historically pinned SDK binary. It uses one sanitized,
bounded `dotnet.exe --list-runtimes` child to check .NET 8 and requires its cleanup.
It compares both raw profile files and all tool descriptor/path fields without
rewriting either profile. Missing or mismatched profile paths are recorded and
exit 2. All report qualification/authority fields stay false. It never executes
Python, Signtool, compiler or extractor, changes trust, signs, reads PFX/passwords
or invokes vpk. This closes public identity measurement only; real current
consumer/native verification, exact absolute-path compatibility and operational
qualification remain separate work under their existing gates. Repeating the
already accepted compiler/extractor extraction and micro-probe is unnecessary.

Final evidence is in `verification.json` and JUnit. Focused tests exercise actual
ZIP creation, deterministic rebuilds, source/output failures, native-entry
refusal and public child isolation. They do not establish Windows or full signing
chain acceptance. Installer wrapper signing remains unactivated. New source is
saved as a local review commit only, with no push, tags, PR or production access.
