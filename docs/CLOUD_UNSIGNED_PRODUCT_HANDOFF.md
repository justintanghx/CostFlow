# Real CostFlow unsigned preparation — 2.4.7-rc.1

## Latest actual result and next disabled repair — October 3

The parent-approved [run 37148059528](https://github.com/justintanghx/CostFlow/actions/runs/37148059528)
used source `14c9c5e42577649fbfe78df7e772ae02d2d9f414`, tree
`e349c84fb901dc76b6bb8ee08abfb8ffc7450bd0`. Source/allocation, locked
environment, real CostFlow build/self-test, inventory and the single actual
vpk pack passed. Full member coverage, NuSpec identity and locked updater
readback passed before `FIXTURE_CONTENT_TYPES_COVERAGE_REJECTED`.
The [immutable outcome](unsigned-product-approval/run-37148059528.json)
records the 611-byte failure artifact. Its frozen diagnostic did not retain
the XML or actual extension difference; complete readback remains unqualified.

The pinned [Velopack writer](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Packaging/PackageBuilder.cs)
uses .NET `Path.GetExtension`, then trims dots, lowercases and deduplicates
nonempty extensions **before** writing root XML/rels. Python `Path.suffix`
missed leading-dot resource names. The repaired shared predicate follows that
producer rule; it omits extensionless resources, includes payload XML, and
continues requiring the exact locked MIME values and descriptor shapes.
Duplicate `rels` descriptors stay rejected, including the pinned writer's
ambiguous output if an application itself contains a `.rels` resource.
The [independent .NET comparison](unsigned-product-approval/content-types-corpus-audit-20261003.json)
covers 5,144 broader PyInstaller resource names, 85 extension classes and 673
extensionless files: zero repaired-rule mismatches versus two old-rule mismatches.
These Linux resource examples do not establish the prior Windows first failure.

The disabled v4 proposal retains the actual generated `[Content_Types].xml`
after safe full-ZIP/CRC readback, including when later identity checks fail.
Failure uploads contain one `failure.zip`, capped at the existing 128 KiB,
with receipt, measured XML and at most 16 missing/extra/duplicate samples.
Missing-member examples preserve relative path, actual bytes and reason.
Successful transport also includes that XML. Arbitrary command output,
exception text, host files and secret values are excluded. Inventory size
errors now retain the actual integer size. Traversal, collisions, CRC, hashes,
member identities, native-binary and signing-target checks remain enforced.
The one Windows job, 40-minute limit, 240 MiB aggregate upload allocation,
one-day retention and zero-dollar Stop budget scope are unchanged. The fresh
activation-v4 proposal remains disabled until the parent freezes/approves it;
no owner reauthorization, additional runner or automatic retry is requested.

This private development proposal incorporates integration
`231f4489c3e7b4fdb261436910e2296e21cbad9a`, tree
`3e129ac8c7e8e558104731494e4d115e9c611a62`, including the previous disabled
signing preparation. The public shipping baseline remains 2.4.6. The user
authorized choosing a nonproduction prerelease; `2.4.7-rc.1` is the next patch
candidate. No tag or release was created. The experiment source is immutable for
review, but is not the final release freeze. Product changes or acceptance fixes
require a newly measured source and build.

## Smallest real product experiment

[`cloud-unsigned-product.yml`](../.github/workflows/cloud-unsigned-product.yml)
has one Windows 2025 job and a literal false condition. Its source/approval pins
are blank; [`cloud_unsigned_product_approval.json`](../scripts/cloud_unsigned_product_approval.json)
is disabled. A normal preparation push cannot allocate this runner.

After the parent approves the exact source, scope and the accepted zero-dollar Stop budget evidence,
the reviewed activation proposal would create one new private activation ref,
`cloud/unsigned-product-activation-v4`, for one attempt. Ref recreation, updates,
reruns and automatic retries are outside that approval. Main remains unchanged.
The runner checks owner/event/ref/source/tree/clean state, lock files and measured
public helper bytes before installing dependencies.
The existing bounded API reader also requires that this ref has exactly one
run, matching the current run/workflow/owner/head/attempt; a recreated or consumed
ref fails before dependency installation. Only the ephemeral same-repository
`github.token` is used, with Contents read and Actions read. It is not forwarded
to the packer, stored in the transport, or returned in diagnostics.

1. Use the existing `cloud_dev.py setup` and `build-unsigned`, with Python 3.13.7
   and the existing hash-locked build/test environment, including PyInstaller
   6.21.0. Build the actual `CostFlow.spec` once and run its existing frozen
   offscreen self-test once. No business credentials or database are supplied.
2. Reuse the already reviewed vpk 1.2.0 archive downloader, member extraction,
   command runner and complete package validators. Require preinstalled .NET 8;
   do not install another runtime. Run one unsigned pack with explicit
   `win-x64`, CostFlow identity and `--skipVeloAppCheck --noDefaultExclude`.
   The skip flag prevents vpk from launching the candidate. The ordinary Setup,
   full nupkg and portable ZIP are real application packages, not the earlier
   C# fixture. No baseline download, delta or Update.exe patch occurs here.
3. Verify every application/generated member, inner/outer NuSpec equality,
   baked version, exact Setup-embedded full nupkg, and the single generated
   full-feed row's name/size/SHA-1/SHA-256. Recheck input payload, packages,
   source, tool archive and transport after packaging.
4. Upload one compressed transport containing the exact Git source archive,
   complete unsigned application inventory and bytes, disabled measured policy,
   existing self-test/build receipts and packaging readback. Reopen every ZIP
   member before upload. Keep the three package binaries ephemeral to stay
   within free artifact storage. Upload a small public failure receipt instead
   if packaging fails; never upload a partial transport as success.

`cloud_unsigned_product.py --packet` prints the disabled packet from a clean
committed checkout. Source/tree and exact helper/recipe/lock hashes are pinned;
the parent supplies separately reviewed billing evidence and activation approval.
The tracked preparation cannot enable itself.

| Resource | Hard limit / required parent readback |
| --- | --- |
| Jobs / attempts | One Windows job, one run, attempt 1 |
| Job timeout | 40 standard Windows runner minutes; the parent accepted the 15:33 UTC account readback of 1,657.7 included minutes used and Actions budget $0 / Stop usage Yes |
| Tool command | One pack, 600-second timeout; no signing/installer/trust commands |
| Application payload | 1 GiB uncompressed; 10,000 shared inventory cap |
| Ephemeral package total | 768 MiB; runner-local only |
| Source archive | 128 MiB |
| Uploaded transport | 238 MiB transport plus 2 MiB reserved for the outer artifact ZIP; all uploaded artifacts together at most 240 MiB |
| Artifact retention | One day, one artifact; failure receipt at most 128 KiB |
| Spend | $0 added spend; accepted Actions product budget $0 with Stop usage Yes; no budget increase, retry, matrix, larger runner, new Packages or paid service |

The historical 2.4.6 full package is 179,636,019 bytes and its ordinary Setup is
184,105,920 bytes; the documented application directory is about 573 MB.
These sizes support the proposed caps but do not establish the new build size.
Exceeding a cap fails the experiment; do not silently increase limits or buy
quota. This job neither runs nor replaces retained BUSINESS/current-candidate/
full-gate, real PostgreSQL, interactive Windows, upgrade or rollback acceptance.
The current [GitHub billing documentation](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
confirms that private-repository free allowances and account-wide shared artifact/
Packages storage apply; accrued storage is distinct from current storage. The
0.5 GB allowance is accrued storage in GB-hours, not instantaneous remaining
capacity. The parent expressly removed the earlier 242 MiB headroom gate and
accepted the actual $0 Actions budget with Stop usage Yes as this run's spending
guard. At the maximum 240 MiB for 24 hours, incremental storage is bounded by
5.625 GiB-hours (about 0.00756 GiB-month). This does not prove all historical
usage was free. Record actual artifact size and one-day expiry; read billing
back later. Do not delete permanent evidence, request inaccessible inventories,
raise a budget or start another run automatically.

The experiment format is `costflow.unsigned_product_result.v1` with
`signing_intake_eligible=false`. It records the real push event. It is deliberately
rejected by the existing stricter signing intake, which requires owner-dispatched
build provenance plus the five exact current-source qualification reports.
Do not invent `workflow_dispatch`, borrow old reports, or sign this experiment.
Once the final source and acceptance reports are ready, reuse the existing
complete builder handoff in `cloud-foundation.yml` and signing preflight intake.

## Inno extraction and exact embedded bytes

The locally built innoextract source is fixed at
`6e9e34ed0876014fdb46e684103ef8c3605e382e`; its source archive SHA-256 is
`4d885b27e452dcb137a9d97736b19478447f172bcfed1aa98d80138e9a4c08ae`.
The executable is 12,388,192 bytes, SHA-256
`2772aacd13f8abc79003fbe0d117d8b9c5ac8a74fcf4b7ea918120f20fe11708`.
[`cloud_inno_extract_lock.json`](../scripts/cloud_inno_extract_lock.json) pins
these public identities and qualifies only Linux x86-64 extraction of setup
data **6.4.0.1 (unicode)**. No system package was installed; build tools/headers
were placed in owned scratch. The source's CTest unit target passed.

The actual extractor read the [official immutable Inno Setup 6.4.0 release](https://github.com/jrsoftware/issrc/releases/tag/is-6_4_0),
6,225,328 bytes, SHA-256
`a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659`.
All **95 files / 15,554,931 unpacked bytes** were listed with exact sizes,
extracted with native checksum testing, reopened and matched against the retained
independently measured inventory. No extracted EXE/script or installer ran.
The official 6.4.3 sample, 6,454,616 bytes, SHA-256
`f3c42116542c4cc57263c5ba6c4feabfc49fe771f2f98a79d2f7628b8762723b`,
was refused with `INNO_VERSION_REJECTED` before any output directory was created.
This known incompatibility is retained, not treated as a successful current
FullSetup qualification. [Upstream compatibility limits](https://constexpr.org/innoextract/)
and [source format support](https://github.com/dscharrer/innoextract/blob/6e9e34ed0876014fdb46e684103ef8c3605e382e/src/setup/version.cpp)
explain why arbitrary newer ISCC output must not be accepted.

[`read_inno_payload.py`](../scripts/read_inno_payload.py) binds the pinned tool,
owner-selected public installer SHA/size and exact approved file inventory. It
refuses unknown formats, unsafe/colliding/private paths, unexpected files,
symlinks and changed inputs. It runs only the extractor, with no GOG/external
helper option; listing/size coverage is checked before extraction. A new ordinary
output directory is required. The read-only `inno-payload` mode in
`release_signing_preflight.py` then verifies exactly:

- `tmp/CostFlow-Setup.exe`, matching the separately bound Velopack Setup, which
  in turn embeds the exact full nupkg;
- `tmp/costflow_ca.cer`, matching the approved public root DER SHA-256;
- `tmp/InstallCert.ps1`, matching the frozen source script byte for byte.

An additional or missing member, substitution or nested-package drift fails.
This gives the real packaging chain a callable verification path, but actual
CostFlow FullSetup bytes, compiler identity and extraction are still unqualified.
A later approved build must pin exact ISCC/vendor bytes and recipe. The supported
6.4.0 compiler is a proposed target, not an observed CostFlow build version.
Never execute the FullSetup, its CA-import script, or its embedded ordinary Setup
to obtain files. The official 6.4.0 license explicitly allows commercial use;
preserve notices when redistributing tool binaries.

The FullSetup recipe now keeps `2.4.7-rc.1` as its application/text version while
using numeric `2.4.7` for the PE resource, as required by
[Inno VersionInfoVersion](https://jrsoftware.org/ishelp/topic_setup_versioninfoversion.htm).
The existing helper supplies both parameters. Its signed-Setup/public-CA chain
check remains intact. This unsigned experiment does not invoke that helper.

## 下一步只需要 owner 确认的保管事实

父线程 14:01 UTC 的浏览器核对发现，GitHub CLI、Git Credential Manager、GitHub iOS
和 VS Code 仍有写入私有仓库及工作流的授权；VS Code 显示从未使用。Codex 和 Supabase
App 已排除 CostFlow-Signing。现有授权仍在，不能据此宣称只有一个凭据能写入签名仓库。

给 owner 的下一问：**这四个 GitHub 连接是否都在你本人控制的设备上，凭据没有交给别人
或无人值守服务？** 可回复“都由我本人控制，保留现有连接”，或“有不确定项，先暂停私钥交接”。
只需回复选择；不要在聊天中发送 token、PFX、密码或私钥。未使用的 VS Code 连接可以随后
单独决定是否撤销，不要求先删除日常客户端。

前一种回答可记录为 v3 的 `owner-trusted-clients` 保管声明，
`other_writers_absent` 仍为 false，并绑定 owner 声明的 SHA-256。
当前没有这份声明，审批仍停用。声明不是私钥交接或运行签名的批准。
真实签名还需要最终产品验收、精确签名执行包、已验证的加密 PFX，以及另行批准的内部 CA
信任目标。现有 `existing-native-trusted-chain-no-import` 模式不允许导入根证书；
建议的临时 CurrentUser/Root 目标也尚未批准。FullSetup 的 LocalMachine/Root 与
TrustedPublisher 导入是另一项安装权限。内部 CA 不代表公共 SmartScreen 信誉，且不能
放宽 Online/NoFlag 的严格证书链和吊销检查来制造成功。

## October 3 refreeze

The paused `edff83364208487821f7c90e9efb9a6137283b27` source is not
activated. This refreeze incorporates the independently reproduced final
readback fixes from integration `f0afa4fca199718f978f493fcf23b1454c1158b9`:
freeze the transport hash before nested byte reads, then reread the complete
extracted Inno output and original Setup/CA/script after the last nested checks.
The owner-intake/root preparation is on a separate branch and is not part of
this key-free experiment. The parent allocation is [recorded here](unsigned-product-approval/allocation-20261003.json).

## Next bounded packaging candidate — v2, disabled

The first real job [37141101369](https://github.com/justintanghx/CostFlow/actions/runs/37141101369)
built the frozen application and passed its self-test, then failed the inventory
check before vpk download/pack. The expired disposable runner directory cannot
be recovered from the only retained artifact: a 595-byte failure receipt which
omitted the offending name. Do not claim its exact first failing path is known.

The shared validator incorrectly equated Windows filename legality with an
ASCII whitelist. Locked Qt data supplies concrete valid counterexamples such
as @2x icons and +Fusion selectors; they fail the old predicate locally. The
actual Windows log only confirms QtCore/QtGui/QtWidgets hooks, so the local QML
counterexample is not claimed as its exact failing member. The repair follows
[Windows naming rules](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file):
keep complete, exact names and bytes; reject absolute/drive/ADS/backslash paths,
traversal, trailing dots/spaces, reserved characters/control bytes, devices
including superscript-digit devices, case collisions, links and private files.
The existing 240-character, file-count and byte caps are preserved. Package
readback still catches file/directory overlaps and verifies every member.

Future failures carry a fixed reason and a bounded relative public resource name
when safe; host/drive/traversal/control-bearing names are withheld. No full host
path, tool exception or private material enters the failure receipt. No required
resource is removed or renamed to make packaging pass.

The source workflow/approval remains disabled. The next reviewed activation ref
would be `refs/heads/cloud/unsigned-product-activation-v2`, one fresh standard
Windows job, 40 minutes, no retry, all artifacts combined ≤240 MiB and one-day
retention. The earlier allocation and v1 run are consumed historical evidence;
this v2 freeze requires the parent's exact single-run review before activation.
