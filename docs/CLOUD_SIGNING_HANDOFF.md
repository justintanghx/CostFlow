# CostFlow cloud signing preparation — zero added spend

<a id="current-closed-signing-entry-20261012"></a>

## 当前可迁移入口与关闭态收尾 — 2026-10-12

此节供新AI／新服务器接手，优先于下方October3/4及其他历史“Current”章节。
复用原方案和已有脚本，不新增架构或批准框架。完整准备源码已冻结为
`c15a14476731ff0a1276441679c800511e337e37` / tree
`851823065ffb02032d057c1f64ba8c9388f3911f`，审查分支
`prep/full-setup-retained-inputs-20261011`。本次后继只补本文及准备README/文档hash，
不改变任何已测可执行字节或权限，不重新运行测试、数据库复现、Actions或native。
其他任务被平台拦截的数据库复现保持停止；不能在此换路径或通过CI间接重跑。

### 分开读取工作source、controller、产品与producer

| 角色 | 固定commit / tree | 接手边界 |
| --- | --- | --- |
| 关闭准备包／审查入口 | `c15a14476731ff0a1276441679c800511e337e37` / `851823065ffb02032d057c1f64ba8c9388f3911f` | [完整packet及入口](signing-owner-approval/full-setup-import-20261009/release-original-download-20261011/signing-qa-closed-source-preparation/scoped-consent-20261011/README.md)、source-binding、manifest、实际diff和测试证据；不是Signing已安装source。 |
| 原生controller | `b47a51d7d55ab2076c6fd3fd6ac43d36baf29c49` / `0d0fe87f3578c994647279b5f5654d7b5395bdd7` | QA/issuer candidate的固定checkout；25个profile code pins与本树对应字节一致，但`check_source`仍要求实际HEAD/tree为b47，不能用c15 HEAD冒充；96为历史源。 |
| 应用产品 | `e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d` / `8ecb5d37db7643e8ae795536a4a84cde1944d805` | 推荐2.4.7-rc.1；原2.4.6 Setup/full仅作安装／恢复基线，不借别的source的CI通过。 |
| generic producer控制参考 | `7e628f5a8d036beeee997f8f3596d487ddab11ec` / `fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9` | [固定producer源码](https://github.com/justintanghx/CostFlow/blob/7e628f5a8d036beeee997f8f3596d487ddab11ec/scripts/generic_producer/producer.py)、policy、fixed_signing_runtime及15个控制pins必须从此固定来源读取；该参考当时注册V6，不是V7实际安装身份。 |

**c15不是自含producer运行树。** 本树旧 `.github/workflows/cloud-unsigned-generic.yml`
为v1，引用了本树不存在的`scripts/generic_producer/producer.py`；其policy及
`scripts/fixed_signing_runtime/release_signing_preflight.py`也在上述7e628控制源中。
不要在c15直接执行这个旧入口或替换为moving HEAD。
当前选择的[关闭V7 registration](signing-owner-approval/full-setup-import-20261009/release-original-download-20261011/signing-qa-closed-source-preparation/runtime-input-plan-20261011/registration-v7.closed.yml)
为7351B / SHA`e53066c044c9c817c921098c24c2a53c12df32a32efa777cfae6e9c2bf8d7a39`，
与profile pin一致；installed commit/tree/ref仍空。仅source参考和byte一致不能当注册或激活。

### 干净Linux云环境使用既有固定启动协议

依照[已有云端启动交接](CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009)，
由协调AI取得并核对完整canonical Start，带入新任务；链接本身不证明协议注入。
[Start完整原件](https://github.com/justintanghx/CostFlow/blob/6cdc60dd7c90bd8f7f88c8952d311102d6dd5f5a/docs/cloud-environment/task-start-95fda64d-20261005/Start.md)
固定在`6cdc60dd7c90bd8f7f88c8952d311102d6dd5f5a`，SHA
`f413b15c6c55f0fef7d8a074255917b8f857814234b0009d6d59490b9fb64b61`。
它与Install不在c15工作树；本次只读核实固定Git原对象，不执行协议。

- bootstrap application固定`95fda64de9e06ddd31be23edcf09319dee42740a` / tree
  `b95947a2c40e6131159b4c882e0fb7982ac72009`，Python3.13.7，固定venv路径
  `/workspace/CostFlow-Recovery-venv-95fda64d/bin/python`。
- [Install原件](https://github.com/justintanghx/CostFlow/blob/74ba3e166dfc19c18bacaf181fc160ddd8bbb912/docs/cloud-environment/validated-95fda64d-20261005/Install.sh)
  固定`74ba3e166dfc19c18bacaf181fc160ddd8bbb912`，SHA
  `14b74e11dc39b66305f2563fef3159d27b3d92fc67bbf5e2a4b4943aa1ac42e6`。
- [外置helper原件](https://github.com/justintanghx/CostFlow/blob/ce15e7364e4fd615b47489dc493a2904af02d3f9/scripts/cloud_environment_bootstrap.py)
  固定`ce15e7364e4fd615b47489dc493a2904af02d3f9`，SHA
  `b824b9f5a67e688dff2fce663e396f250dddeb7c3c1ea67916583f10bc5b5b1d`，
  使用位置`/workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py`；c15同名历史脚本
  hash不同，禁止替代。checkout专用位置为`/workspace/CostFlow-Recovery-task-95fda64d`。

只有新任务有启动授权且三条专用位置均缺失时，原协议才做一次Install；完整存在只verify，
partial/symlink/dirty/source/hash错误停止。原helper strict verify、doctor、exit0/status passed
均满足后，在bootstrap之外选择明确c15 commit/tree的干净工作树；原生controller另取b47。
不得重试／原地修补／改凭据权限掩盖失败。自动Start/Install注入与文件继承仍未验证；
此交接不提供本轮启动授权或新的服务器迁移通过结论。现有`scripts/cloud_dev.py`
setup/doctor/build-unsigned/prepare-signing-policy路径存在，但本文不是执行批准。

### Secret名称与当前接线（未读值，未核实当前存在性）

| 名称／映射 | 源码可见用途 | 边界 |
| --- | --- | --- |
| `COSTFLOW_FIXED_SOURCE_READ_TOKEN` | 当前QA/issuer读取CostFlow固定b47；QA下载固定public-tools artifact，并在acquire/run映射为env`COSTFLOW_SOURCE_READ_TOKEN`。 | Contents:read/Actions:read用途；不创建、读取、rename或调整Secret。 |
| `COSTFLOW_BUILD_READ_TOKEN` | 旧prepared签名模板用于固定实现checkout、source run/artifact元数据与下载。 | 旧名称，不推定与当前FIXED_SOURCE等价；真正Signing root/owner完整接线仍需原件读回。 |
| `COSTFLOW_SIGNING_LEAF_PFX_B64`、`COSTFLOW_SIGNING_LEAF_PFX_PASSWORD` | 既有owner PS和旧签名step在custody/批准guards后消费leaf材料。 | 仅owner管理的Signing安全边界；不迁入Git、文档或AI，不导出CA key。 |
| `github.token`→`GITHUB_TOKEN` | 平台本repo token用于Signing Actions元数据／原artifact；upload走固定action。 | 不是另建Secret，不替代跨repo source-read credential；QA/issuer global权限空、job仅actions:read。 |

`GH_TOKEN`、`COSTFLOW_SOURCE_READ_TOKEN`是env映射；
`COSTFLOW_GENERIC_PRODUCER_AUTHORITY_JSON`是producer Repository Variable。
原grant/pin/profile/current/resource JSON是受控dispatch数据，body加自供hash本身不产生批准。
公开代码恢复不能重建私密材料或真实scope；真实Secret存在性和权限不能从名称推断。

### 既有Windows阶段入口与仍需的前提

| 阶段 | 现有入口与顺序 | 必备条件及未验项 |
| --- | --- | --- |
| unsigned构建／pack | 固定7e628的producer：inspect→setup→build→package→readback→handoff-readback；既有cloud_dev build和一次vpk pack。 | 同e175完整六jobCI、真实V7安装source／scope／资源admission、Python3.13.7／锁和hosted windows-2025；输出canonical unsigned-product及signing-inputs。当前缺正式CI／producer原件，诊断ZIP不可替代。 |
| root EXE及三角色签名／Full Setup | `Invoke-PreparedSigning.ps1`、`Invoke-DerivedPackageOwner.ps1`、`cloud_derived_package_owner.py`、`cloud_full_setup.py`、`build_full_setup.py`、`read_inno_payload.py`。 | 实际Signing root/owner完整workflow与commit/tree/ref/modes/full SHA、外部hash-selected批准profile、真实canonical root artifact、原receipt/member身份、leaf custody、signtool/TSA/CA工具byte pins、临时Root及取消／进程／证书cleanup资格。owner在同一pwsh签名；公共children不得继承PFX。原profile stub/setup/full_setup三角色、一次pack及原caps不变。 |
| 独立issuer | packet中完整`cloud-qa-exact-run-approval-owner.disabled.yml`：materialize→issuer-ready→ready artifact→issuer-wait→四成员packet。 | ubuntu-24.04、17steps、**timeout3分钟**；job false、首步exit1。独立原body/hash/pin及真实一use slot；只机械绑定，不签名或改approved_utc。旧1分钟／85单位说明不适用本候选，预算须重新准入。 |
| QA／安装升级 | packet中完整`cloud-signing-prepared.yml`：input prepare→intent→ready-barrier→challenge-clock→challenge/upload→receiver→verify→acquire→run→公共cleanup/report；薄入口`cloud_completed_qa_entry.py`。 | windows-2025、36steps、20min；全部关闭。真实tag/run/attempt/SID、完整signed root/derived package、原2.4.6基线、独立QA Root/outer安装／machine Root/TrustedPublisher／elevation/interaction范围、host工具与runtime pins、DPAPI/test-account资格及owned cleanup。不得在普通新Windows服务器伪造hosted身份。 |

QA沿用candidate_first_install、ordinary_setup_upgrade、shipping_update_now、login_update_preflight、
automatic_restart、second_cold_gui、profile_preserved、old_version_reinstall及原绑定／cleanup矩阵。
原60秒challenge/materialize readiness、1170work/1190process cleanup/1195trust cleanup/1200job
界限保持；不是把issuer整个3分钟job塞进challenge60秒。独立issuer先完成readiness，QA认证后才
首次发布challenge，后续不重置时钟，也不要求owner发评论。两工作流消费controlled inputs和artifact，
未包含自动dispatch另一个workflow的步骤；实际调用时序由父线程既有已授权路线负责，不能声称一命令
自启动完整链。owner临时Root不授予QA Root；机械grant不授予signing/installation/production。

### 已有证据、可复用产物与下一最小核验

[最新既有104项结果](signing-owner-approval/full-setup-import-20261009/release-original-download-20261011/signing-qa-closed-source-preparation/scoped-consent-20261011/final-affected-preflight-20261012-latest.json)
及对应JUnit记录104passed/0failed/0error/0skip；定向7passed单独记录、不加进总数。
这次只读75路径、7固定Git引用、25controller pins与4份chunk literal payload，未运行新测试。
104项仅offline inert；真实GitHub parser/runner/REST异步发布、Windows签名／trust／安装／UI及完整云链
仍未验收。父线程已确认三个关键函数逻辑通过，完整冻结源码独审结论仍须分别取得。

可复用：c15完整七路径packet／diff／测试源码摘要；关闭V7的e53066字节与既有15controls对齐记录；
本树公开CA1382B/SHA5d4e6ba6…；public-tools.zip17983993B/SHA5c8e1951…的原公开工具证据；
release409722520的e175诊断ZIP和回执固定资产记录；unsigned Windows run38150392508的原范围日志。
最后一项独立native summary正文下载被拒绝且停止，不能补称独立读回通过；本轮不下载或换路径绕过。
repo没有上述大型二进制，不保证新机器已有cache或artifact仍在保留期；工具artifact run/name/membership/digest
交付绑定、operational promotion和真实canonical producer仍缺。

当前还缺：完整实际owner workflow/full hash，Signing root/owner/QA/issuer安装身份；外部真实
profile/current/grant/QA/outer body、独立hash、有限expiry及准确slot；QA19项env和两个admission policy
仍空；真实原件／native资格与新鲜零预算资源admission。既有owner decision清单由父线程匹配先前批准，
不补造身份或许可，也不把资格false当普通owner开关翻转。历史88.3免费余量不是当前admission；
旧1分钟issuer/85总单位或270 CI上界都不是本候选的实际账单／预留，不增加预算或缩减coverage。

**下一条最小验证：** 独立只读核对c15完整关闭workflow的chunk写入、selector／input／artifact接线、
source-binding/manifest与controller pins；再明确owner完整原件／安装readback的缺口。
未变的104项无需重跑。实际注册／安装／dispatch／Windows实跑须父线程另行安排与当前授权；
不能通过CI或其他入口重启被平台拦截的数据库复现。此次只把核实摘要纳入既有交接，不发布或激活。

下文按原日期保留历史材料；其中“Current”“最新”、Secret状态、预算和命令不作2026-10-12现状或执行授权。


## Current public Root normal-path qualification — October 4

[Run37167446084 attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37167446084)
passed one 39-second Windows job on exact source
`308e01f9fc38ce9d7d9c5716a96ab825b6eee562`, tree
`736d54b0a0808aa691d7b6f844d1b830ec6ec6ff`. The
[closed public outcome](signing-owner-approval/run-37167446084.public.json) and
[original 605-byte receipt](signing-owner-approval/run-37167446084.receipt.json)
confirm Add and owned-context Delete with error 0, introduced certificate absence,
the preserved complete baseline SHA-256 multiset, store closure and positive
normal cleanup. Both operations passed 18 fresh conditions and each reserved and
completed one targeted confirmation. Recovery independently downloaded the
44,204-byte artifact, verified its digest, outer/inner CRC, exact five-member
allowlist/caps/hashes and receipt identity, and viewed both public CA images.
This reopens emitted evidence; it does not query the disposed runner again.

The selected Root runtime and disabled workflow/public CA bytes are identical
to that qualified source. The integration tree also retains later B/C/D repairs
and is not itself natively qualified. Offline tests use the same public deletion
control text in a hash-bound projection that excludes raw PID/TID/SID/HWND facts;
unrelated owner intake and internal real-signing changes are excluded. The
[Root review](CLOUD_SIGNING_ROOT_REHEARSAL_REVIEW.md) records the exact boundary.
Workflow pins remain blank, the job remains literal-disabled, and approval,
confirmation and zero-spend switches remain false. Historical v4 failure facts
remain unchanged. v5/v6/v7 allocations are consumed and cannot be replayed.

Qualification covers only this public CA's normal temporary CurrentUser/Root
path on that disposable runner. Real private-key custody, Sign-mode integration,
product signing/timestamps, publisher chain/revocation, installation/upgrade,
outside-runner trust, SmartScreen, abrupt-termination cleanup and release remain
unqualified. This integration performs no native operation or CI activation.

## Current owner handoff — workstream C, 2026-10-03

The next private unsigned experiment is prepared at **2.4.7-rc.1**, on top of
integrated source `231f4489c3e7b4fdb261436910e2296e21cbad9a`, tree
`3e129ac8c7e8e558104731494e4d115e9c611a62`. Its actual source pins are measured in
the disabled approval packet after committing. [Real-app preparation and Inno
readback](CLOUD_UNSIGNED_PRODUCT_HANDOFF.md) supersede the older unchanged-source
2.4.6 preparation statements below. No new CI run, acceptance qualification,
release freeze, signing, trust import or publication is authorized by this proposal.

**Preparation is complete on an isolated task branch; real signing is blocked.**
This section supersedes the older primary-repository secret submission proposal
and pre-native-qualification status below. Do not run those older owner snippets.
The latest [synthetic Velopack fixture preparation](CLOUD_VELOPACK_FIXTURE_HANDOFF.md)
is disabled. Separately approved [run 37128292232](https://github.com/justintanghx/CostFlow/actions/runs/37128292232)
passed two unsigned packs, all-member full/portable/embedded-Setup readback and
the official native delta patch, with final hash rereads. **Synthetic mechanics**
are qualified only at source `76a89550be4761b9cb5c75f0d3582420544f3b30`, tree
`52ef89d4d15444a0c0997b7f9a182b9fa12740a8`; this adds no real-key, trust or
product-release authority. No retry or additional native run is authorized.
The task started at `7f5708ba9e7c5372083f36593ae9f047f0272492` and incorporated
the integration owner's `d0ccad1afcb6fc6b5b0ef6c72a499d7f2fc4fe32`, tree
`4ad3622179e61d775ba9bac4aa0cf6491643fe0e`, only into its own branch.
The continuation additionally merged only into this branch the reviewed
`1acafab66b2bd0fc1d438899222ed3b780574a9f`, tree
`ece8aa0e6bc0378a1779de3eb3bed82870efd13a`, preserving its encrypted-copy and
resolved-output-alias fixes. Saved `e7a82530`, Python 3.13.7, input/lock bytes,
main and Windows guard files are preserved. No repository skills were present; the repository contract and
cloud/release instructions were inspected. The integration owner alone merges.

The inherited native ownership source is
[`0c155cba62b6c969de62f313dcca9dd62fbe34ae`](https://github.com/justintanghx/CostFlow/commit/0c155cba62b6c969de62f313dcca9dd62fbe34ae), tree
`f65e41c3e2acc4897a1dbed8ae49612c50ba3819`, with accepted outcome
[`84e2fa227350dc613d213e96af105ca282171c32`](https://github.com/justintanghx/CostFlow/commit/84e2fa227350dc613d213e96af105ca282171c32).
[Native run 37108990950](https://github.com/justintanghx/CostFlow/actions/runs/37108990950),
attempt 1, passed eight synthetic cases with positive exact-handle cleanup.
The original public receipt SHA-256 is
`1cd6031f8739dfb5e48739adfc389ecc13ca432a0c90dfd4f5075896d24d5548`.
This task did not rerun it. The qualified native helper and ownership probe stay
byte-identical to the integrated baseline. Real-key custody, internal-CA trust,
timestamps, signed artifacts, abrupt-loss cleanup and release remain unqualified.
The checker has additional intake/package paths, so future implementation/source
hashes must be measured again; never reuse the old four-file approval unchanged.

### The owner's minimal decisions and actions

For the shorter owner proposal, use [CLOUD_SIGNING_OWNER_SETUP.md](CLOUD_SIGNING_OWNER_SETUP.md).
It separates ordinary repository/disabled-workflow setup from private-key handoff.

The team prepares all hashes, files and commands. The owner is not asked to
design a workflow or send a password/key in chat. Read-only checks and ordinary
preparation coding/push need no extra approval. There are two future action
packets in this signing workstream; promotion remains a later release decision.

1. **Bootstrap complete; source-read credential still needs approval.** The
   owner-browser setup completed 2026-10-03 12:43 UTC at Signing commit
   `6896550fc696b6c18fe79f9dafa8c51c4a973396`: private, owner-only, five exact
   disabled bootstrap files, zero Actions runs, no secrets/tokens/collaborators.
   Codex App was rechecked as selected-repositories **CostFlow only**, excluding
   Signing; the earlier Codex All-repositories report is superseded. The parent's
   13:38 UTC owner-browser audit found Supabase installation **135227551** with
   **All repositories**, read code/metadata and read/write Actions/checks/PRs/
   workflows. At that time, Signing remained reachable by another workflow writer.
   Explicit owner approval at 13:54:15 UTC was followed by parent owner-browser
   verification at **13:56 UTC**: Supabase now persists **Only select repositories**,
   exactly **CostFlow**, excluding Signing. Both visible installed apps therefore
   exclude Signing. This workstream made no app-setting change or destination
   access. The parent's 14:01 UTC audit additionally found zero Signing
   collaborators/deploy keys/repository-installed Apps; zero fine-grained PATs;
   one expired, never-used classic repo PAT; and four ordinary OAuth clients
   (GitHub CLI, Git Credential Manager, GitHub iOS, VS Code) with full private-repo/
   workflow write grants. Their grants were inventoried; actual credential/device
   custody remains unverified. No token values were read or normal clients revoked.
   Approval v3 distinguishes reviewed access from absent writers and requires an
   owner-selected public attestation for either explicitly retained trusted clients
   or evidenced exclusive owner credentials. No attestation/authority is filled
   here; normal clients need no blanket revocation. The derived local tree is not authoritative.
   The team did not access the excluded destination through Codex or its App.
   Account owners, GitHub and trusted workflow code retain access; this is not
   an HSM or proof of private-key non-exportability.
   [GitHub App access rules](https://docs.github.com/en/apps/using-github-apps/reviewing-and-modifying-installed-github-apps).
   A future, separate approval would cover an expiring fine-grained source-read token restricted
   to **CostFlow only**, `Contents: read` and `Actions: read`, entered by the owner
   into the signing repository as `COSTFLOW_BUILD_READ_TOKEN`. Metadata access is
   implicit; no write, workflow-management or administration permissions.
   Propose at most seven days, revoked after the approved batch if sooner. It is
   needed only once the exact source artifact and complete reviewed workflow are
   ready; the inert bootstrap needs no token. The signing repository's default
   token cannot read the private source repository.
   [GITHUB_TOKEN repository scope](https://docs.github.com/en/actions/concepts/security/github_token).
   Source implementation remains hash-pinned in CostFlow. The installed bootstrap
   has no signing commands or secret references, empty token permissions, a
   literal-false manual job and an unconditional refusal step. No automatic
   cross-repo writer, PR, fork or reusable caller is introduced.

   **Private handoff remains later and separately approved.** Keep the real key local until isolation, tool/image/trust readiness and $0
   capacity are verified. Only then does the owner perform the already-described
   one fresh leaf-only AES256-SHA256 UI export to
   `C:\CostFlowSigningCerts\code-signing-cloud-handoff-91BBE2E6.pfx`, refusing an
   existing destination. Original `code-signing.pfx` and store key remain intact.
   An owner-only local check measures the exported file and exact leaf DER;
   encryption choice and actual possession remain separate checks. Reuse the
   existing leaf `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`; never export the CA
   key, regenerate certificates or purchase a certificate. After the team fills
   the exact file hash/length and paired recovery record, the owner submits
   `COSTFLOW_SIGNING_LEAF_PFX_B64` and `COSTFLOW_SIGNING_LEAF_PFX_PASSWORD` only
   to **CostFlow-Signing**, using private local stdin/masked entry. Name-only
   absence/readback and serialized submission are required; GitHub secret upsert
   cannot guarantee atomic no-overwrite. Paired removal is limited to newly
   created names in that approved window; uncertainty stops execution.

2. **One artifact-bound execution packet.** After the final candidate is frozen,
   approve its exact unsigned build and signing implementation/workflow, owner
   operator, first attempt, native trust target, current quota/hard-stop evidence,
   exact SDK tool hash, public RFC3161 endpoints and at most three attempts per
   target. The team bundles build → intake → signing → cleanup → local packaging
   and readback in this one reviewable packet, while retaining separate phases
   and keeping keys unavailable during candidate execution. Owner-only manual
   signing in the isolated repository occurs only after parent cost/scope review;
   no signing CI activation is authorized now. GitHub Free/private supplies no
   paid environment reviewers. Inert registration already exists; a complete
   actual execution workflow requires separate review/upload before owner dispatch.
   Unused free quota/storage is not assumed, and an approved trust
   target requiring paid capacity stops the $0 route.

**Trust decision cannot be omitted.** The existing publisher is issued by
`CostFlow Internal CA`; historical stock native trust was false `0x800b010a`.
The team must identify an already operated Windows target that trusts the exact
public root DER SHA-256
`5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`,
or prepare a separately approved trust change naming the exact runner/image,
CurrentUser/LocalMachine store, public certificate, collision handling, lifetime
and positive cleanup/readback. No target has been selected or changed here.
The current signer still refuses an untrusted chain and performs **Online**
revocation checks with `NoFlag`; root import alone may not make an internal CA
pass revocation. Missing CA revocation support is a blocker, not permission to
switch to `NoCheck`/`AllowUnknownCertificateAuthority`. `Test-SigningCa.ps1`'s
public chain-binding check is not the native trust gate. Full Setup's existing
Root/TrustedPublisher installation is a separate, later installation approval.
Internal managed trust cannot promise public SmartScreen reputation or warning
suppression. [Microsoft SmartScreen reputation behavior](https://learn.microsoft.com/en-us/windows/security/operating-system-security/virus-and-threat-protection/microsoft-defender-smartscreen/).

### Completed implementations and use by the team

- `cloud_dev.py prepare-signing-policy` measures the exact clean Git commit/tree,
  Python, version, lock-manifest and unsigned recipe hashes into the existing
  **disabled** policy, printed to stdout. It checks the source before/after and
  validates all seven lock inputs. It writes no source, activates no workflow and
  changes no version. The team places its public output in the later immutable
  signing implementation after the candidate freeze, avoiding a self-hash cycle.
- `release_signing_preflight.py intake` validates the existing builder's exact
  `unsigned.json/source.zip/payload/evidence` transport, bounded ordinary files,
  archived recipe/version/lock bytes and exact owner-dispatched successful run/
  artifact ID/name/attempt. Receipts-only, expired, foreign, extra or tampered
  artifacts are rejected. The retained approval verifier uses the same provenance
  predicate. JSON/API readback consistency does not authenticate a fabricated
  receipt; independently acquired owner-selected hashes remain mandatory.
- Approval schema v3 and the literally disabled prepared workflow now require
  **CostFlow-Signing** custody and explicit owner/app/token access attestations.
  It separates review from writer absence and requires explicit owner credential-
  custody attestation; primary CostFlow custody and old v1/v2 records are rejected. Attestations are
  consistency checks, not a programmatic audit of GitHub access. The source-read
  token is used only for pinned implementation checkout and source API/artifact
  reads; the two real-key secret references remain confined to one signing step.
  No secret has been read/set and no repository/security settings have changed.
- `make_update_package.py --prepared-handoff` reuses the existing code-update
  packager after retained v3 signing/cleanup verification. A team-prepared public
  `costflow.prepared_package_handoff.v1` file contains `policy`, `unsigned`,
  `readback`, `result`, and `source_archive`, each as an absolute public `path`
  plus owner-selected SHA-256, and the approved `approval_sha256`. Its own hash is
  selected independently. All inputs/source archive, baked version and complete
  signed tree are checked before a new exclusive output directory is created.
  Output containment compares normalized source/output paths; parent-directory
  aliases cannot place new package files inside the signed input tree.
  Rebuilds, signing, candidate execution, fallback version selection, overwrite,
  silent omission, private material and remote writes are absent. A successful
  local result has exactly the update ZIP, ordinary `manifest.json`, and
  `package-readback.json`, with immutable input/output hashes and all qualification
  flags false. Failure may retain partial files for review; no success receipt is
  written and no upload follows. The input tree is rechecked after packaging.
- `release_signing_preflight.py package` reuses the retained shared ZIP-content
  validator and compares **every member**, including dependencies, against the
  signed-tree receipt in update, `current/` portable or `lib/app/` full-nupkg
  layouts. Only independently inventoried generated metadata may be added; extra
  executable/private material, aliases and collisions fail. Portable additionally
  requires an empty sibling `.portable` marker. This makes existing Velopack
  output inspectable without introducing another packager, extractor or uploader.
- Full Setup compilation now fails if its expected output is missing; signature
  readback uses `/pa /all /tw` and rejects timestamp warnings. The stale retained
  lane contract now asserts the existing A/B plus Windows/Linux C coverage path
  and the already-documented exclusion of separately authorized performance
  experiments. The actual lane implementation and CI behavior are unchanged.

Team commands are preparation examples, never execution authority:

```text
python scripts/cloud_dev.py prepare-signing-policy --expected-commit <FROZEN_SOURCE_SHA> --expected-tree <FROZEN_SOURCE_TREE> --attempt 1
python scripts/release_signing_preflight.py intake --policy <FROZEN_POLICY> --policy-sha256 <POLICY_SHA256> --manifest <BUNDLE>/unsigned.json --manifest-sha256 <UNSIGNED_SHA256> --artifact-root <BUNDLE> --build-selection <SELECTED_BUILD_JSON> --run <INDEPENDENT_RUN_READBACK_JSON> --artifact <INDEPENDENT_ARTIFACT_READBACK_JSON>
python scripts/make_update_package.py <VERSION> <SIGNED_PAYLOAD_DIRECTORY> <NEW_EXTERNAL_OUTPUT_DIRECTORY> --prepared-handoff <PUBLIC_TEAM_HANDOFF_JSON> --prepared-handoff-sha256 <OWNER_HANDOFF_SHA256>
python scripts/release_signing_preflight.py package --policy <FROZEN_POLICY> --policy-sha256 <POLICY_SHA256> --manifest <NATIVE_READBACK_JSON> --manifest-sha256 <READBACK_SHA256> --artifact-root <SIGNED_PAYLOAD_DIRECTORY> --unsigned-manifest <UNSIGNED_JSON> --unsigned-manifest-sha256 <UNSIGNED_SHA256> --package <EXISTING_PACKAGE> --layout <update|portable|full_nupkg>
```

The selected-build JSON has the existing approval `build` fields: `run_id`,
`artifact_id`, `workflow_commit`, `workflow_path`. Optional generated metadata
uses `--additions <PUBLIC_JSON> --additions-sha256 <OWNER_SHA256>`, with `files`
holding the existing `{path, bytes, sha256}` descriptors. The team prepares these
fields; the owner reviews a readable packet instead of writing JSON.

**Full assembly continuation:** the existing feed controller now accepts explicit
local preparation versions, requires target > baseline and keeps historical
promotion defaults at 2.4.5 → 2.4.6. Feed preparation preserves the exact prior
rows, including hash letter case and unknown fields. The existing signed-build
validator accepts explicit versions only for its local validator call; promotion,
confirmation strings, historical canary and floor/finalize controllers stay frozen.
No candidate/source version was changed: the actual source still says 2.4.6 and
therefore cannot pass the new greater-than-2.4.6 assembly check unchanged.

The existing `release_signing_preflight.py` now provides `assembly` and
`assembly-plan`. Both reuse the prepared public handoff/positive-cleanup verifier
and the existing seven-asset signed-build manifest. They check strict ordinary
file/hash/size bindings, exact archive/commit/tree and asserted signer/Gate,
content-addressed full/delta names, versioned Setup/portable/FullSetup names,
unchanged feed history, full `ContentDigest`, every application member in both
full nupkg and portable, explicit generated NuGet metadata, Nuspec identity/version
and baked version. Executable or extra application additions are refused.
They read a **separate actual reconstructed ZIP** against the target's shared
all-member content digest, binding baseline, delta, selected Update.exe and output
hashes. Recompression and member ordering may change ZIP SHA-256 without changing
content. A copied target ZIP also matches: this proves readback consistency,
**not patch execution**. Input/source/wrapper hashes are rechecked before success.
The separate reconstruction hash is checked again after the final input rereads.
No tools or candidate executables run, no network/store calls occur, and no files
are written by these modes. The code-update packager reuses the same handoff
checker and retains the integration owner's resolved-path alias rejection.

Team-only readback command, after a separately approved assembler/native patch:

```text
python scripts/release_signing_preflight.py assembly --artifact-root <SIGNED_APPLICATION_TREE> --context <PREPARED_PUBLIC_HANDOFF_JSON> --context-sha256 <HANDOFF_SHA256> --manifest <EXISTING_SEVEN_ASSET_SIGNED_BUILD_JSON> --manifest-sha256 <BUILD_SHA256> --additions <GENERATED_NUGET_METADATA_JSON> --additions-sha256 <METADATA_SHA256> --package <SEPARATE_RECONSTRUCTED_FULL_NUPKG> --updater <SELECTED_Update.exe> --updater-sha256 <UPDATER_SHA256>
```

Generated metadata JSON has `files: [{path, bytes, sha256}, ...]`, measured from
reviewed public packager inputs. Only top-level Nuspec, `[Content_Types].xml`,
`_rels/.rels` and NuGet `.psmdcp` metadata outside `lib/app/` are allowed as additions.
Do not inventory arbitrary newly discovered payload files as metadata to pass.
Use `assembly-plan` with the same arguments for the disabled native fixture plan.
It additionally requires the baseline full's real immutable 2.4.6 hash/size from
`cloud_release_assets.py`. It selects actual retained Setup asset **598034903**
(size 184105920, SHA-256
`dce2316f36870ea002a5e7bd7c7b375ca763c6c2d08f88c91df766a58f58a001`)
and full asset **598034912** (size 179636019, SHA-256
`1666f93cd34c6aa7de09b2015dfc7625070e8f20791faa0d96bbfe4c65f9b814`),
release **399073136**, source `095e488d85ac9c5540d8383992054922af42d2c0`.
It cannot substitute for the unavailable original 2.4.5 Setup. The plan has seven
required native cases: exact signer/trust/timestamps, fresh Setup, fresh FullSetup,
shipping-GUI delta upgrade, verified full fallback, tampered rejection/no drift,
and rollback of original code **and synthetic user state**. Restoring only a feed
is insufficient. No staging, installer/trust execution or production state access
is authorized by the plan. Production database downgrade compatibility stays open.

**Remaining release boundaries:** this implements deterministic **assembly
validation and fixture preparation**, not a running full-installer builder or
native qualification. Existing `release.ps1 Build` still rebuilds and signs/packages
together, and `DryRun` still signs. It cannot bypass prepared custody. Before a
native full-assembly run, the team must freeze exact vpk/ISCC/SignTool bytes/help
and archive-bound installer recipes, arrange wrapper signing through the reviewed
custody path, and prove FullSetup actually embeds the selected signed Setup/public
CA. Do not re-sign the application after its readback or allow generated executable
members outside its approved inventory. Velopack's current CLI documents candidate
checks and signing/exclusion options; it is not proof of the pinned historical
tool behavior. Repository CLI notes actually record 1.2.0; the earlier 0.0.1298
fields were synthetic receipt fixtures. The separate
[key-free native fixture packet](CLOUD_VELOPACK_FIXTURE_HANDOFF.md) now locks the
official 1.2.0 archive/source and prepares two unsigned packs/one patch, still
literal-disabled. The separately approved v3 run passed at frozen source
`76a89550be4761b9cb5c75f0d3582420544f3b30`: explicit win-x64 metadata, two packs,
every full/portable/Setup member and one actual delta patch with final rereads.
Its pre-run diagnostics gate passed 1065 scoped offline tests, with 32 native skips.
The consumed v3 ref is immutable evidence; no retry/additional CI run is authorized.
Review exact source/receipt pins before transferring this limited qualification.
Its shared Setup bundle reader is implemented;
Inno FullSetup extraction and product signing/installation remain open.
[Official vpk Windows CLI](https://docs.velopack.io/reference/cli/content/vpk-windows).
The retained native patch contract is `Update.exe patch --old <BASELINE_FULL>
--delta <TARGET_DELTA> --output <NEW_EXTERNAL_FULL>`; never replace it with a
home-grown patch codec. Both native execution and wrapper signatures, opaque
installer payload, tool provenance and installed upgrade/rollback qualification
remain explicitly false in the readback. BUSINESS/quality/signed-GUI/install/
upgrade/rollback/release-tail gates remain mandatory. A new greater version and
frozen final integration remain owner decisions. Added cloud spend is zero; no
free-cloud execution has been assumed.

Final assembly-continuation verification in the selected Linux environment passed **938 tests**,
with **32 explicit Windows/PowerShell skips**, no failures or deselections.
The run includes retained intake/signing/cleanup predicates, current-source
unsigned and packaging contracts, all-member ZIP and reconstructed-delta
counterexamples, exact NuGet identity, disabled native fixture planning, release
feed/tail/finalize/canary contracts and merged encrypted-copy/recovery coverage. JUnit is
`/tmp/costflow-signing-c-assembly-final.xml`. The earlier initial handoff had
725 passes/32 skips; the continuation includes explicit version/NuGet/delta
readback and the integration owner's recovery regressions. Ruff for touched Python/tests, Python syntax,
generated-doc consistency, all seven input/lock hashes and Git whitespace checks
passed. No `costflow/` code changed, so generated symbols need no regeneration.
PowerShell is unavailable in this selected environment; new workflow changes
were YAML/guard/secret-scope checked, while embedded native scripts were unchanged.
The run is offline contract evidence, not the full product Gate, a real build,
native signing/trust, Windows installation/upgrade/rollback or production rehearsal.
Local evidence expires under the existing seven-day lifecycle; the task worktree
must be archived/retired after the integration owner accepts this handoff.

## Historical preparation and immutable evidence

The older notes below preserve decisions and receipts. Their primary-repository
custody snippets and pre-native blocked status are superseded above. They are
not current action instructions, and the v2 isolated-custody checker rejects
their old approval/destination.

Status: **disabled preparation; no current-source signed artifact or release qualification**.
The inspected source is development integration
`d9098f39bfea8bb916124c33cff1c2b5cf06080a`, tree
`6568c90afd373315abcfa48ede656534a3696234`, version `2.4.6`.
Work is isolated on `prep/cloud-signing-zero-spend`; the saved e7a82530 checkout,
Python `3.13.7`, and seven dependency input/lock hashes remain unchanged.
Repository `.agents/skills` is absent and mounted `/workspace/.agents` was empty;
`AGENTS.md` and the existing cloud/release contracts were inspected instead.

Integration subsequently advanced to `1f566bdc519cc83c8baaf4dc5a617d3b9395ea47`,
tree `c0ed7c05cb0852ad83c633a94ccddc0c31d02e39`. This signing branch retains
its requested d9098f39 base; it does not rebase or move integration. Its policy
must be repinned to the final reviewed source before any future qualification.

**Next owner handoff:** the owner has identified the local store key and an
existing PFX path. The preferred later local action is a fresh leaf-only encrypted
Windows UI export to the exact new path below; original file and store key stay
intact. Do not submit secrets yet. The team prepares the workflow guards and exact
custody approval; the owner approves the exposure and enters the two values locally.
No technical field design, key/password in chat, or CA private key is required.

## Existing identity and the remaining blockers

Reuse the existing leaf key only after the owner arranges a secure handoff.
The supplied historical 2.4.6 ordinary Setup/full-package signature evidence
identifies CN `CostFlow Code Signing`, issuer `CostFlow Internal CA`, thumbprint
`91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`, leaf DER SHA-256
`7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e`,
validity 2026–2036, and public root SHA-256
`5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`.
These facts are inherited verified evidence, not checks rerun in this task.
The owner's later read-only local Codex result reports this exact thumbprint in
`Cert:\CurrentUser\My`, absent from LocalMachine, `HasPrivateKey=True`, provider
policy `AllowExport`, and existing `C:\CostFlowSigningCerts\code-signing.pfx`.
This is **owner-supplied metadata**, not our execution or cryptographic proof.
AllowExport is permission, not a successful export test. File encryption, contained
certificate/private-key identity and cloud custody are still unverified. A public
certificate cannot recover its private key. The CA private key is unnecessary;
do not export it or invoke `gen_signing_cert.ps1`.

Native Windows SignedCms/DPAPI tests previously passed, but native trust was
false (`0x800b010a`). CMS verification does not qualify PE image integrity,
system trust, revocation, or timestamps. Full Setup statically imports the root
into LocalMachine Root and TrustedPublisher: never execute it in this environment.
An approved managed-trust target is a separate prerequisite to native acceptance;
the existing diagnostic/installation workers own that work. No trust fallback is
authorized. Public-root distribution, trust-store changes, and installation need
their own exact target approval.

The [historical release record](RELEASE_2_4_6.md) names source
`095e488d85ac9c5540d8383992054922af42d2c0`, not this integration. Raw baseline
2.4.5 Setup is unavailable; 2.4.4/2.4.6 assets
exist. A staged 2.4.4→2.4.5 reconstruction is diagnostic evidence, not recovery of
the original 2.4.5 Setup or a direct 2.4.5 installation qualification. Never invent
that asset. Published v2.4.6 assets cannot be overwritten, relabelled, or used as a
same-version update of changed source. A future promotion needs a separately
approved greater version and a newly frozen commit/tree; the present policy pins
2.4.6 for preparation only.

## What is prepared

[`scripts/cloud_signing_policy.json`](../scripts/cloud_signing_policy.json) is
outside `.github/workflows`. It has no trigger or secret references and pins the
source/version, Python, lock manifest, unsigned recipe, publisher/root and RFC3161
SHA-256 policy. All execution/custody/promotion flags are false. The verifier
rejects an enabled policy; flipping a flag cannot activate signing.

[`scripts/release_signing_preflight.py`](../scripts/release_signing_preflight.py)
reads only explicitly supplied preparation files. It does not read environment
variables or credentials, use a network or certificate store, execute an artifact,
or write output files. It checks independently selected manifest SHA-256 values, complete
bounded artifact inventories, exact source/recipe/build metadata, source-archive
bytes and exact PE signing targets. Extra/missing/tampered files, link aliases,
case collisions, private-key filename extensions and mutable/PR build identities
are rejected. Filename checks cannot discover a renamed key: producer review and
an explicit upload allowlist remain necessary.

Readback reloads the approved unsigned manifest, requires identical path coverage
and unchanged non-target files, and binds native signature/timestamp receipts to
exactly the approved signing targets and resulting file hashes. It compares the
full pinned signer identity and requires Valid native trust, code-signing EKU,
SignTool exit 0, and a verified RFC3161 SHA-256 timestamp with a UTC date-time.
This is **byte and receipt consistency**, not authenticated build provenance or a
native verification implementation. Every success still reports
`signing_allowed=false`, `promotion_allowed=false`, `release_qualified=false`,
and `native_verification_performed=false`. Fabricated receipts cannot authorize
anything. It deliberately covers the frozen application tree; final installer,
package, portable, feed and installed-image gates remain the existing controllers.

The input contract `costflow.cloud_signing_input.v1` contains `source` and
`recipe_sha256` exactly as pinned in policy; `build` has repository, owner actor,
manual event, immutable workflow commit, numeric run ID, attempt 1, Windows
platform, and measured Python/PyInstaller versions; packaging versions are
required only when those tools were used. `source_archive`
has bytes/SHA-256. `files` lists every regular file as `{path, bytes, sha256}`;
`sign_targets` lists only approved owned `.exe`/`.dll` paths, including
`CostFlow.exe`. Manifests stay outside the artifact directory. The existing
`cloud_dev.py` unsigned manifest binds only one executable and is insufficient
as this complete input inventory; a future approved build must produce the
expanded manifest. No production manifest or artifact is fabricated here.

The companion `costflow.cloud_signing_readback.v1` contains the same `source`,
`unsigned_manifest_sha256`, complete signed-tree `files`, and `signatures`.
Each signature record has path/SHA-256, the complete policy `signer`,
`code_signing_eku`, `authenticode`, `native_trust`, `signtool_exit_code`, and
`timestamp` (`protocol`, `digest`, `verified`, `authority_certificate_sha256`,
UTC `utc`). Trusted Windows tooling must produce these records after separate
approval. The CLI refuses missing inputs and returns 2 with sanitized diagnostics.

Review-only invocation, after real inputs exist; placeholders are not artifacts:

```text
python scripts/release_signing_preflight.py input --policy scripts/cloud_signing_policy.json --policy-sha256 <OWNER_POLICY_SHA256> --manifest <PRIVATE_UNSIGNED_MANIFEST> --manifest-sha256 <OWNER_UNSIGNED_MANIFEST_SHA256> --artifact-root <PRIVATE_UNSIGNED_DIRECTORY> --source-archive <FROZEN_SOURCE_ARCHIVE>
python scripts/release_signing_preflight.py readback --policy scripts/cloud_signing_policy.json --policy-sha256 <OWNER_POLICY_SHA256> --manifest <PRIVATE_NATIVE_READBACK> --manifest-sha256 <OWNER_READBACK_SHA256> --artifact-root <PRIVATE_SIGNED_DIRECTORY> --unsigned-manifest <PRIVATE_UNSIGNED_MANIFEST> --unsigned-manifest-sha256 <OWNER_UNSIGNED_MANIFEST_SHA256>
```

## Bounded future path and owner approvals

### Minimal owner-driven secure handoff (prepared, not executed)

The concrete proposed destination is **GitHub Actions repository secrets in
`justintanghx/CostFlow`**, not a new repository/vault. Persistent custody is not
approved by this document. The owner must accept the writer/app exposure below;
if isolation from those principals is required, stop this path and obtain a
separate reviewed access/setup plan. Never request a password/key in chat, search
secret stores, or touch unrelated CodexRecovery Tencent secrets.

1. **Local preparation approval, then one owner UI export.** Because the old PFX
   has unknown contents/encryption/password status, the simplest unambiguous route
   is `certmgr.msc` → Personal → Certificates → exact thumbprint
   `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896` → All Tasks → Export. The owner
   checks Details/Thumbprint (SHA-1; DER SHA-256 is checked in step 2), selects **Yes,
   export the private key**, PKCS#12/PFX, **Password**, and **AES256-SHA256**.
   Leave “include all certificates in the certification path”, “export all
   extended properties” and “delete the private key if export is successful”
   unchecked. Choose the new exact path
   `C:\CostFlowSigningCerts\code-signing-cloud-handoff-91BBE2E6.pfx`; if it exists,
   stop rather than overwrite. Keep the password only in the owner's existing
   approved local password manager. If export or AES selection is unavailable,
   stop; do not silently choose another identity/algorithm or create a CA key.
   The equivalent reviewed export policy is `EndEntityCertOnly`,
   `AES256_SHA256`, `NoProperties`, `NoClobber`; no export command is run here.
   [Microsoft PFX export options](https://learn.microsoft.com/en-us/powershell/module/pki/export-pfxcertificate?view=windowsserver2025-ps).
2. **Owner-only local check, no transfer.** Confirm wizard completion and locally
   reopen certificate metadata using `Get-PfxData` with a password entered through
   `Read-Host -AsSecureString`, never a literal argument/history/environment value.
   Require exactly the intended end-entity leaf, the exact thumbprint and DER
   SHA-256 above. The following prepared check runs only on the owner's local
   Windows host after that local approval; no remote agent, screen-share, transcript, object dump, or certificate-store
   import is involved. Return only match/pass flags and PFX-file hash/size.
   `Get-PfxData` confirms password opening/certificate content, not shrouded-key
   encryption or private-key usability by itself. The fresh wizard encryption
   selection/export result is separate evidence; private-key possession/actual
   export qualification remains a later native check. Original-backup inspection
   is optional and separate: matching its leaf cannot establish its unknown
   encryption/private-key contents. Default to the new leaf-only export for
   transfer. [Microsoft Get-PfxData](https://learn.microsoft.com/en-us/powershell/module/pki/get-pfxdata?view=windowsserver2025-ps).
   Keep this owner file quiescent during the check; before/after hash and size
   comparison detects ordinary drift but is not an atomic file-lock guarantee.

   ```powershell
   # OWNER ONLY; local metadata check, NOT RUN HERE. No store import or export.
   $handoffPath = 'C:\CostFlowSigningCerts\code-signing-cloud-handoff-91BBE2E6.pfx'
   $handoffPassword = Read-Host 'PFX password (local only)' -AsSecureString
   $handoffInfo = $null
   $handoffLeaves = @()
   $handoffOthers = @()
   try {
       $handoffBeforeHash = (Get-FileHash -LiteralPath $handoffPath -Algorithm SHA256 -ErrorAction Stop).Hash
       $handoffBeforeBytes = (Get-Item -LiteralPath $handoffPath -ErrorAction Stop).Length
       $handoffInfo = Get-PfxData -FilePath $handoffPath -Password $handoffPassword -ErrorAction Stop
       $handoffLeaves = @($handoffInfo.EndEntityCertificates)
       $handoffOthers = @($handoffInfo.OtherCertificates | Where-Object { $null -ne $_ })
       if ($handoffLeaves.Count -ne 1 -or $handoffOthers.Count -ne 0 -or $handoffLeaves[0].Thumbprint -ne '91BBE2E6D18AB05DBF80BC02DDE18C358D58E896') { throw 'Unexpected certificate set' }
       $handoffHasher = [Security.Cryptography.SHA256]::Create()
       try { $handoffLeafHash = [BitConverter]::ToString($handoffHasher.ComputeHash($handoffLeaves[0].RawData)).Replace('-', '').ToLowerInvariant() }
       finally { $handoffHasher.Dispose() }
       if ($handoffLeafHash -ne '7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e') { throw 'Unexpected leaf DER' }
       $handoffAfterHash = (Get-FileHash -LiteralPath $handoffPath -Algorithm SHA256 -ErrorAction Stop).Hash
       $handoffAfterBytes = (Get-Item -LiteralPath $handoffPath -ErrorAction Stop).Length
       if ($handoffBeforeHash -ne $handoffAfterHash -or $handoffBeforeBytes -ne $handoffAfterBytes) { throw 'PFX changed during metadata check' }
       [pscustomobject]@{ LeafIdentityMatch = $true; PrivateKeyUseProved = $false; EncryptionIndependentlyProved = $false; PfxFileSha256 = $handoffAfterHash; FileBytes = $handoffAfterBytes }
   } catch { Write-Output 'LOCAL_PFX_CHECK_FAILED; do not transfer' }
   finally {
       foreach ($handoffCertificate in @($handoffLeaves) + @($handoffOthers)) { if ($null -ne $handoffCertificate) { $handoffCertificate.Dispose() } }
       if ($null -ne $handoffPassword) { $handoffPassword.Dispose() }
       $handoffInfo = $null; $handoffLeaves = @(); $handoffOthers = @(); $handoffPassword = $null
   }
   # Close this owner terminal afterwards; no claim of cryptographic memory erasure.
   ```
3. **Team readiness, then exact persistent-custody approval.** Before owner secret
   entry, the team supplies an immutable reviewed signing implementation with the
   guards/cleanup below and confirms both intended secret names are absent using
   name-only metadata through an authorized path. No values are read; unexpected
   existing names stop the proposed submission. GitHub secret set is an upsert,
   so these checks cannot promise atomic no-overwrite. Require a serialized owner
   submission window and accept the remaining race with other authorized writers.
   The repository now has a **literally disabled prepared-byte signing workflow**,
   disabled approval record and disabled unsigned payload upload extension.
   Preparation alone does not make this step ready: native rehearsal, final source
   pins, zero-spend evidence and exact action-time approvals are still missing.
   Present one concrete approval record:
   owner-only upload of the newly verified leaf PFX as
   `COSTFLOW_SIGNING_LEAF_PFX_B64` and its password as
   `COSTFLOW_SIGNING_LEAF_PFX_PASSWORD`, **Actions app / repository scope**, exact
   repository above, approved file hash/size, accepted writer/Codex exposure,
   immutable consumer code, retention, paired removal/recovery and no overwrite.
   This approval covers storing two persistent secrets only; no workflow run,
   trust import, signing, release or production mutation is included.
4. **Owner enters and submits locally, after that approval.** Use the owner's
   existing authenticated GitHub CLI in a private local terminal, outside Codex
   automation and without recording. The first value goes directly to stdin;
   the second is entered only at the CLI's masked interactive secret prompt
   (stop if the installed CLI does not provide a hidden prompt).
   No clipboard, base64 file, `--body`, password in script/arguments, or chat is
   needed. Team fills the exact approved SHA-256/length in the code at action time;
   owner does not invent those fields. Load once, check the approved hash/length,
   and submit that same buffer; changed bytes stop transfer. Recheck name absence
   immediately before each submission. Confirm the local base64 payload fits GitHub's 48 KB secret limit;
   oversized payload stops this path. The final submissions are exactly:

   ```powershell
   # OWNER ONLY, after exact paired persistent-custody approval; NOT RUN HERE.
   $handoffApprovedSha256 = 'TEAM_FILLS_FROM_APPROVED_RECORD'
   $handoffApprovedBytes = 0 # Team replaces with approved integer; sample stops.
   if ($handoffApprovedSha256 -cnotmatch '^[0-9a-f]{64}$' -or $handoffApprovedBytes -le 0 -or $handoffApprovedBytes -gt 36864) { throw 'Approved PFX hash/length unavailable' }
   $handoffPayload = $null
   $handoffBase64 = $null
   try {
       $handoffPayload = [IO.File]::ReadAllBytes('C:\CostFlowSigningCerts\code-signing-cloud-handoff-91BBE2E6.pfx')
       $handoffHasher = [Security.Cryptography.SHA256]::Create()
       try { $handoffActualSha256 = [BitConverter]::ToString($handoffHasher.ComputeHash($handoffPayload)).Replace('-', '').ToLowerInvariant() }
       finally { $handoffHasher.Dispose() }
       if ($handoffPayload.Length -ne $handoffApprovedBytes -or $handoffActualSha256 -cne $handoffApprovedSha256) { throw 'Approved PFX bytes changed; stop' }
       $handoffBase64 = [Convert]::ToBase64String($handoffPayload)
       $handoffNames = @(gh secret list --repo justintanghx/CostFlow --app actions --json name --jq '.[].name')
       if ($LASTEXITCODE -ne 0 -or $handoffNames -contains 'COSTFLOW_SIGNING_LEAF_PFX_B64' -or $handoffNames -contains 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD') { throw 'Secret absence unavailable; stop' }
       $handoffBase64 | gh secret set COSTFLOW_SIGNING_LEAF_PFX_B64 --repo justintanghx/CostFlow --app actions
       if ($LASTEXITCODE -ne 0) { throw 'PFX secret submission failed; paired readback/recovery required' }
       $handoffNames = @(gh secret list --repo justintanghx/CostFlow --app actions --json name --jq '.[].name')
       if ($LASTEXITCODE -ne 0 -or $handoffNames -contains 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD' -or $handoffNames -notcontains 'COSTFLOW_SIGNING_LEAF_PFX_B64') { throw 'Paired secret metadata changed; owner cleanup required' }
       gh secret set COSTFLOW_SIGNING_LEAF_PFX_PASSWORD --repo justintanghx/CostFlow --app actions
       if ($LASTEXITCODE -ne 0) { throw 'Password secret submission failed; paired readback/recovery required' }
   } finally { $handoffBase64 = $null; $handoffPayload = $null; $handoffNames = @() }
   # Close this owner terminal; clearing references does not prove memory erasure.
   ```

   The CLI encrypts values locally before transmission. Do not install/connect a
   new CLI account inside this preparation. If the already authenticated local CLI
   is unavailable, pause for a separately prepared owner-browser entry route.
   The owner reports only completion/name metadata, not terminal output containing
   values. On any uncertain submission response, stop and read back names first;
   no run is allowed. Approved recovery removes only the pair newly created in
   this serialized owner window, after metadata readback, before retry; no
   unrelated/pre-existing secret is deleted. PFX contents and
   password become extractable together through authorized workflow use; neither
   stdin nor GitHub encryption removes that custody risk.
   [GitHub CLI secret submission](https://cli.github.com/manual/gh_secret_set).

No operation above has occurred here. Exact local verification/export approval
and later paired persistent-custody approval are distinct. If the existing leaf
cannot be exported into approved existing capacity, signing stays blocked; no
paid service, replacement certificate or MSIX distribution change is introduced.
The owner PowerShell snippets received static review during the earlier document
update, when `pwsh` was unavailable. This continuation downloaded a hash-verified
portable parser only for the new runner/release AST and embedded-C# checks. No
owner snippet or native operation was executed. Saved Python/locks and the
e7a82530 checkout remain unchanged.

### Later build, signing and promotion approvals

1. **Custody approval:** name the exact leaf/root identity, source/destination,
   operator, transfer method, retention, access scope, and recovery/deletion path.
   Owner-controlled proof of private-key possession belongs to that later approved
   action. No trust certificate import is implied by a key handoff.
2. **Unsigned build approval:** pin the final source commit/tree/archive and new
   version, recipe/tool/action hashes, complete lock identity and a clean Windows
   builder. No signing secret is supplied to the build job. Run self-test and all
   required qualification before key availability. Record the exact complete tree,
   targets, workflow commit/run/attempt, logs reviewed for omissions, and manifest
   SHA-256. Owner approves this exact artifact set, never a moving branch/latest run.
3. **Signing execution approval:** bind that manifest SHA-256, immutable signing
   workflow/script commit, operator, key destination, transient cleanup targets,
   timestamp endpoint allowlist, trust target and maximum attempts. Verify the
   transferred bytes again immediately before key exposure. Validate the public
   leaf DER/root SHA-256, code-signing EKU and validity before import; after the
   approved transient leaf availability, check the exact CurrentUser identity and
   private-key possession before signing any artifact. Do not rebuild source,
   install dependencies, self-test/run candidate code, or read PR-controlled input
   while the key is available. Packaging tools are trusted code executing with key
   access and must also be pinned/reviewed. The new `release.ps1 -ReleasePhase
   SignPrepared` signs only a verified application tree and exits before Build.
   Existing Build still builds/packages/signs together and its `-DryRun` still
   signs. Do not invoke Build with cloud keys or claim SignPrepared is a complete
   Setup/full-package/delta production release.
4. **Signature/readback approval:** recheck the signer/chain on actual signed
   bytes. Use `/fd sha256 /tr <approved RFC3161 endpoint> /td sha256`.
   Existing endpoint fallback is capped at three attempts and recorded; never
   accept an untimestamped fallback. Require native `signtool verify /pa /all /tw`
   exit 0, actual timestamp validation and publisher/chain readback on every owned
   signed PE. `/tw` warns on missing timestamps and exit 2 must fail. Existing Full
   Setup verification lacks `/tw`; repair/rehearse that check before activation.
   No timestamp or signing retry may be claimed to reproduce identical bytes.
5. **Cleanup then output:** use a fresh bounded Windows task directory and only
   the leaf key, never a CA key. No password on a command line. If a store-backed
   signing process is approved, remove only its newly imported leaf certificate
   and underlying private-key container, with an explicit literal owned-target
   list and finally/always readback; certificate removal alone does not prove key
   deletion. Remove the specific task PFX and clear process secrets. On failure or
   cancellation, block artifact publication until cleanup is verified. Runner
   destruction is an additional control, not proof of cryptographic erasure. No
   cache, debug shell, arbitrary log/directory upload, or persistent runner reuse.
6. **Final assets:** retain the existing `costflow.product_recovery_signed_build.v1`
   manifest and existing package/portable executable equality checks. Bind them to
   the unsigned approval and native receipts; read back Setup, Full Setup, full
   package, delta/baseline, portable and feed hashes. Require the same signed main
   executable in the package/portable/installed image, approved dependencies and
   installer payloads, exact source archive, full Gate and real Windows installation,
   upgrade and rollback evidence. The new tree verifier does not replace these.
7. **Promotion approval:** a distinct action binds signed manifest/asset hashes,
   destination/channel, current feed snapshot/hash and rollback readiness. Retain
   the master order: build → sign → hash/readback → backup/rollback readiness →
   deploy smoke → payload upload → feed last → update canary → version floor →
   main/tag/release readback. Reuse `release_226_tail.py`/COS exclusive-lock and
   existing no-cache readbacks after a separately reviewed version adaptation;
   these controllers currently target historical 2.4.6. Do not create another
   uploader or rebuild/resign assets during promotion.

Rollback metadata must name the verified previous installer/full package and
signer/hash, previous feed exact bytes/hash and storage location, client/server
source/image identities, schema/migration compatibility, accepted backup and
isolated restore evidence, target/channel/lock, tested recovery steps, canary
failure stop condition and operator approval. A feed revert alone does not undo
a client update, database migration, or older-writer incompatibility. Missing
2.4.5 Setup and unproved mixed-version safety remain explicit blockers, not empty
fields that may be marked ready. Missing 2.4.5 Setup blocks the specific direct
2.4.5-baseline profile; a future greater-version release can separately approve
its actual baseline (for example, verified historical 2.4.6), with its own full
installation/upgrade/rollback evidence and controller adaptation.

## GitHub Free/private repository and spend controls

Repository Actions Secrets are a possible existing facility, with significant
key leakage risk. Their present contents/custody were **not inspected**.
The exact proposed secret names and owner submission are fixed above. The new
disabled workflow references them only in its bounded signing step; no values
were inspected or configured. The password-encrypted PFX and base64 are not an HSM: workflow
code and repository writers can extract the key/password. Job `if` checks and
owner dispatch are process controls that writers can edit, not access isolation.
GitHub also warns that transformed secrets may evade log redaction. The team
prepares the repository write-access assessment and concrete custody plan;
the owner accepts the stated exposure risk at setup time.
[GitHub secure use](https://docs.github.com/en/actions/reference/security/secure-use).

No environment-secrets/reviewer gate is assumed: GitHub Free/private does not
provide it. No plan upgrade or paid protection feature is required by this
preparation. [GitHub environment availability](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments).
An owner-only private signing repository could reduce ordinary collaborator
exposure, but **does not establish isolation from Codex under the owner-reported
“All repositories” installation**. Repository selection and granted app permissions
both matter. All-repository scope covers that additional repo; permitted
workflow/code changes or run capabilities can create an extraction path. This
does not mean GitHub's secret API returns plaintext values. No installation
permission audit or change occurred here, so no app-isolation claim is justified.
For actual separation, a separately approved owner-created repository would need
explicit verified exclusion from applicable Codex installation/authorization and
other writer/app/token access, plus fresh-runner separation. “Only selected
repositories” requires explicit readback; repositories created by an app can be
automatically accessible to that app. Owner creates any such repo through GitHub
UI, never through Codex, only after exact setup approval. No repo, installation
scope, GitHub setting, or token change is authorized by this handoff.
[GitHub App access and permissions](https://docs.github.com/en/apps/using-github-apps/reviewing-and-modifying-installed-github-apps).

For a future custody decision, prefer the **proposal** `justintanghx/CostFlow-signing`,
owner-created private and owner-only, with the Codex installation changed to
**Only selected repositories**, retaining its currently intended repositories
and explicitly excluding this signing repo. Verify exclusion and other writer,
app and token access before any secret submission. This is a recommendation,
not authorization to create the repo or change app/settings access; exact setup
actions need owner approval. A new private repo shares the same account quota.
It is not an HSM. If it must fetch private CostFlow artifacts, separately approve
one expiring fine-grained token scoped only to `justintanghx/CostFlow`,
**Actions: read**, through the owner's secure UI (never chat); the signing repo's
`GITHUB_TOKEN` cannot read another private repo. That token/setup is not prepared
or created here. [Artifact download permissions](https://docs.github.com/en/rest/actions/artifacts#download-an-artifact).

Current inspected guards remain disabled:
`cloud_signing_policy.json` has `enabled=false`, `workflow_enabled=false`,
`key_handoff_approved=false` and `persistent_secrets_approved=false`;
`cloud-windows-acceptance.yml` starts its job condition with literal `false`, has
same-repository/ref/new-branch/before/attempt-1 checks, blank frozen identities,
`contents: read`/`actions: read`, concurrency, a 45-minute cap, immutable action
pins and checkout `persist-credentials: false`. Historical diagnostics also have
literal `false`. Neither consumes these signing secrets, and the acceptance job
does not provide a signing-owner actor gate. No secret custody/cleanup is supplied
by these guards. Do not repurpose their push activation as signing authorization.

The new `cloud-signing-prepared.yml` is manual-only, starts with literal `false`,
has blank frozen pins, and requires an approved immutable workflow SHA/ref, same
repository, `github.actor` and `github.triggering_actor` both
`justintanghx`, attempt 1, serialized, with fresh runner and
`contents: read`, `actions: read` only. No `environment`, OIDC/write token, PR,
`pull_request_target`, `workflow_run`, push, tag, scheduled or reusable caller
trigger may expose the key. Owner identity/ref checks occur before secret use;
candidate bytes are parsed but never executed. Keep unsigned build, signing, and
promotion as separate authorities. Pass expressions through validated environment
inputs rather than interpolating shell code; no candidate checkout can supply a
signing script. All actions must use verified full commit SHAs. Existing inspected
pins are checkout `d23441a48e516b6c34aea4fa41551a30e30af803`, setup-python
`ece7cb06caefa5fff74198d8649806c4678c61a1`, upload-artifact
`b7c566a772e6b6bfb58ed0dc250532a479d7789f`; existing download-artifact pin is
`018cc2cf5baa6db3ef3c5f8a56943fffe632ef53`. Any repin/added action needs review.
Before secret exposure require the exact signing workflow SHA/ref, approved
unsigned manifest SHA and source/tree; inject the two secrets only into the
bounded signing step after all other setup/verification. Mutable guard edits by
writers remain a bypass risk, even with owner actor checks. Upload only reviewed public manifests/receipts and exact
signed application files after cleanup. No workflow was dispatched; secret
references are preparation only and grant no custody or execution authority.

### Concrete disabled execution path and pre-activation record

[`cloud_signing_approval.json`](../scripts/cloud_signing_approval.json) is the
team-filled, owner-reviewed execution record. It is checked in with
`enabled=false`, custody/signing approvals false, empty hashes and no artifacts.
No field is evidence of an approval merely because it is filled. Keep
`cloud_signing_policy.json` as the disabled source/identity preparation contract;
its flags cannot activate a run. Only a separately approved activation change,
exact record hash and owner dispatch can authorize the new phase.

1. **Freeze current source and original qualification.** Repin policy to the
   final current candidate commit/tree/version/recipe/lock identity; preserve
   original retained BUSINESS and current-candidate reports plus full Gate,
   raw zero-skip PostgreSQL lane-C summary and touched-source Ruff evidence.
   Original report hashes and current-source/archive bindings must pass. The
   verifier reuses the retained BUSINESS GREEN predicate and checks those
   retained report formats; it authenticates neither a producer nor a report.
   Full retained release validators and post-sign BUSINESS/signed-GUI,
   installation, upgrade, rollback and release-tail gates remain authoritative.
2. **Build without signing secrets.** Existing `cloud_dev.py build-unsigned`
   performs the clean frozen build/self-test. Its ordinary smoke upload still
   contains only tiny receipts. The new literal-false extension in the existing
   `cloud-foundation.yml` adds the missing full payload upload only after a
   separate owner build/quota approval. It selects a pinned manifest helper and
   exact existing qualification run/artifact, archives the approved commit, and
   expands the original builder receipt using `release_signing_preflight.py
   prepare`. The resulting artifact layout is `unsigned.json`, `source.zip`,
   `payload/` and `evidence/{BUSINESS,candidate,full_gate,pytest_summary,
   touched_source_ruff}.json`. PyInstaller/Python versions are measured; unused
   vpk/Inno versions are omitted for this application-only build. The narrow
   public `_internal/certifi/cacert.pem` exception decodes certificates in a new
   process-local SSL context; other private suffixes/key envelopes remain refused.
   No such current Actions artifact was produced here. Never reuse the old
   receipts-only or historical diagnostic artifact as a signing input.
3. **Owner approves one unsigned artifact.** Team fills the approval's exact
   manifest/policy hashes, source, build workflow SHA/run ID/artifact ID,
   implementation SHA/tree and five original evidence descriptors. GitHub API
   readback must confirm owner manual dispatch, successful attempt 1, same
   repository/head repository, workflow path/SHA and exact non-expired artifact.
   The manifest hashes then bind every file and owned PE target. Only the current
   candidate's `CostFlow.exe` is selected by this initial builder extension;
   future owned DLL targets need an explicit reviewed manifest change. Historical
   signatures cannot satisfy this current-source record.
4. **Separate custody and native execution approvals.** Custody destination is
   exactly `justintanghx/CostFlow`, Actions app, repository scope, the two names
   above, approved encrypted PFX hash/length (at most 36,864 bytes), existing leaf
   only. Execution approval names an immutable implementation, reviewed native
   rehearsal hash, zero-spend record hash, exact SDK SignTool path/hash,
   RFC3161 endpoint/three-attempt limit, operator `justintanghx` and activation
   ref `refs/heads/cloud/signing-owner-activation`. Record acceptance of repository
   writer and all-repositories app exposure; changing guards does not isolate
   those actors. No paid reviewers, environment secrets, new repository or
   credential/certificate identity are assumed.
5. **Bound the transient key action explicitly.** Future authorized native code
   first removes secret environment values before launching subprocesses, checks
   exact PFX bytes, one leaf, DER/thumbprint/EKU/validity, native trusted chain and
   RSA possession using an ephemeral PFX import. It temporarily encodes the same
   key as PKCS8 **in RAM** and imports it into an absent GUID-named user CNG
   container with no-overwrite semantics and export policy None. This RAM
   encoding/provider storage is a sensitive private-key action requiring exact
   approval; it creates no replacement identity or script-written blob file.
   Destinations are that newly named Microsoft Software KSP container and
   `Cert:\CurrentUser\My\91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`, refusing an
   existing store leaf. No CA key or Root/TrustedPublisher import occurs.
   `Invoke-PreparedSigning.ps1` copies only approved files into the new literal
   `RUNNER_TEMP/costflow-prepared-signing/payload` directory; each retry rechecks
   the original target length/hash immediately before SignTool, resets to the
   unsigned bytes, and never appends another signature.
6. **Readback, cleanup, then limited output.** SignTool `/pa /all /tw` must exit
   zero, native Authenticode and pinned publisher/root must pass, and .NET
   RFC3161 token verification binds SHA256 timestamp to the exact signer
   signature, TSA certificate/chain and UTC time. The existing PE CMS parser is
   reused. Full-tree readback preserves non-target bytes. An owner allocated
   before mutation records ownership only after a successful native return with
   a nonzero creation handle. Key import has no overwrite flag; certificate add
   uses `CERT_STORE_ADD_NEW`, so an intervening same-identity collision fails.
   Finally deletes only the retained CNG handle and returned added store context;
   it never reopens by key name or removes by thumbprint. Managed borrowed key
   views are disposed before deletion. Name/thumbprint absence checks can block
   publication but never authorize another deletion. It clears owned buffers
   and releases secret references. A failed or unknown
   cleanup blocks upload. Provider-backed key storage is private material even
   though no PFX/PKCS8 file is written by the script. Memory clearing is not proof
   of erasure; abrupt cancellation/runner destruction cannot guarantee finally.
   Only the exact signed application payload, `readback.json` and sanitized
   `result.json` may be uploaded (one-day retention), after repeated hash/readback
   and cleanup consistency checks. Failures leave a fixed stage/cleanup record
   for review; missing receipt means unverified. No native stderr/key names/raw
   logs or broad directory are uploaded. Output-directory creation must return
   native success for a new directory; JSON writes use atomic `CreateNew` and
   never overwrite an existing file. Cleanup deletes no output files/directories,
   including incomplete output. The version-2 result additionally requires
   positive key/store creation, verified leaf/provider/container association,
   successful exact-handle deletions and known mutation outcomes before upload.
   Version-1 results are rejected. Unknown partial native failure deliberately
   leaves uncertain state for owner investigation rather than guessing ownership;
   no success, retry deletion or publication follows from it.

Implementation checkout is pinned separately from the activation workflow.
The first checkout retrieves only the approval file at `github.workflow_sha`;
the second retrieves trusted signing implementation at its fixed earlier SHA.
Dispatch supplies the externally approved activation SHA, avoiding a self-hash
cycle. No current-candidate/PR checkout, build, dependency installation or
candidate execution occurs in the signing job. The approval's signing tool is
fixed at `C:/Program Files (x86)/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe`;
its real hash must be measured/reviewed on the intended Windows image before
activation, never invented from this Linux preparation.
GitHub manual dispatch also requires the workflow file on the default branch.
This preparation publishes neither that registration nor an activation branch.
Normal reviewed integration of the still-disabled workflow, then exact owner
activation approval, is required; a preparation-branch push alone cannot make
it runnable. [GitHub manual workflow requirements](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow).

**Native pre-activation blockers:** Windows provider import/no-overwrite/export
policy and exact-handle cleanup/managed borrowing; partial import/store errors, timestamp
fallback, injected cleanup errors and actual cancellation; PE byte binding,
timestamp-imprint/TSA trust and log exposure; actual frozen artifact/qualification
acquisition and $0 quota/storage proof. Stock native trust was false
`0x800b010a`; the selected hosted Windows image is not proven to trust this
internal CA. This runner refuses that state and never imports trust. A separately
approved and verified native-trust target/path is required before enabling it;
key handoff alone cannot resolve that gate. No native result or artifact exists
yet. Final Setup/Full Setup/package/delta/portable assembly and promotion remain
the existing release controllers' separately qualified authority, not outputs
of this application-tree signing phase.

The added-spend ceiling is **$0**, not the earlier cloud testing $2 envelope.
Do not start hosted CI on the assumption it is free. Before any future build or
signing run, the team must obtain current included-usage/remaining-quota and
overage hard-stop evidence through an authorized read-only path, covering Windows minutes, storage/retention and
transfer; select only already-included capacity with no incremental charge.
Missing evidence or a possible overage blocks execution. Do not change billing
or GitHub settings here. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions).

## Distinct acceptance outcomes

| Outcome | Required evidence | Current state |
| --- | --- | --- |
| Functional installation/update | Actual signed installer, GUI/DPAPI/data preservation, upgrade and rollback on the approved Windows target | Current-source signed bytes missing; direct 2.4.5-baseline profile also lacks original Setup |
| Internal CA managed trust | Separately approved root distribution and native Authenticode/chain/timestamp/revocation on those managed devices | Stock native trust false; no import authorized |
| Public SmartScreen reputation | Independent public download/certificate/file reputation observation | Not established or promised by this internal CA |

SmartScreen considers file/certificate reputation separately from a successful
signature or installer run; managed root installation does not establish public
reputation. [Microsoft SmartScreen](https://learn.microsoft.com/en-us/windows/security/operating-system-security/virus-and-threat-protection/microsoft-defender-smartscreen/).
Timestamp and warning handling follows [Microsoft SignTool](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool).

## Local validation and handoff

### 合成原生测试：一次新分支 push 的行动时审批

本节取代旧手动 dispatch/默认分支注册提案。使用仓库现有 Windows 测试的
新分支 push 模式；不修改 main/default，不需要 owner 手动 dispatch。
[GitHub push 工作流无需合入默认分支](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#push)。

旧行动冻结测试源码：`9366e732fd4c822135fc6ffa47088924951b0e8b`，tree
`bb6e0fafd67774e20a9172d73ec3e06e94c7539a`。普通准备分支
`prep/signing-native-rehearsal` 的实际配置保留字面量 `false`；完整启用候选
另存于普通 `prep/signing-native-activation-packet`，不满足允许执行的 ref。

| 固定文件 | 字节 SHA-256 |
| --- | --- |
| [旧 push 工作流](https://github.com/justintanghx/CostFlow/blob/7aeaa1221d682c63b941dd3fe41f9d5af76ac3b6/docs/signing-native-approval/workflow.proposed.yml.txt) | `ea00cee8d6a538fec2b04dbd352a2d7c33d8a8c3affcfcb47f424675694b674c` |
| [旧审批 JSON v2](https://github.com/justintanghx/CostFlow/blob/7aeaa1221d682c63b941dd3fe41f9d5af76ac3b6/docs/signing-native-approval/approval.proposed.json) | `0bdc34d2cb8c232dcaeecbac621c10273a1448c2dd9b485f264fac99170f6749` |
| [父任务核验的账单观察](https://github.com/justintanghx/CostFlow/blob/7aeaa1221d682c63b941dd3fe41f9d5af76ac3b6/docs/signing-native-approval/billing-evidence.json) | `053ec15d234d205c313c5f941ac1142bca540ddecae8b0a1d1304ce1b200276e` |

旧行动绑定候选：
[`7aeaa1221d682c63b941dd3fe41f9d5af76ac3b6`](https://github.com/justintanghx/CostFlow/commit/7aeaa1221d682c63b941dd3fe41f9d5af76ac3b6)，
tree `e3fc32aa1ece34ca4185b97cb04084d169027d56`。该提交的实际工作流和审批
文件与表内字节一致；HEAD 提交无 CI-skip 指令，实际 workflow 文件相对父提交
有变化。这两项静态事实不足以证明 GitHub 实际新分支 push 的提交列表和文件
差异满足触发条件。旧候选 `9af8c1a0` 已被本候选取代。

**旧行动时审批范围（仅供审计，未产生运行）：**准许现有授权云端连接以 `justintanghx` 身份将下述
完整候选提交一次 push 到全新 `refs/heads/cloud/signing-native-ownership-activation`，
由这次 push 自动触发一个 `native_ownership_rehearsal` 作业；无需其他注册、
dispatch、凭据或访问设置操作。若 ref 已存在先停止，不更新、不覆盖。
触发仅限精确 branch/path、`created=true`、`deleted=false`、`forced=false`、
`before=0000000000000000000000000000000000000000`、owner actor/triggering actor、
attempt 1、事件 after=workflow SHA=触发 SHA。这个事件 SHA 只是执行一致性，
不能自行证明审批；真正的批准在 push 之前绑定完整候选提交及本节精确范围。
候选完整 SHA/tree 已固定如上，批准后不得另改字节或换提交。

运行上限为一次标准临时 GitHub-hosted `windows-2025` 作业、**15 分钟**；
先运行现有 33 项模拟测试，再分开验证进程内句柄和持久化测试对象。
只生成一个无名称的临时 RSA 2048 密钥、自签两个一小时合成叶证书；仅
Microsoft Software Key Storage Provider、已有 CurrentUser/My，同时最多两个
命名键和两个 My 叶证书：

| 临时命名密钥 | 临时叶证书主题 |
| --- | --- |
| `CostFlowPrepared-Native-Owned-7f5708ba` | `CN=CostFlow Native Owned TEST ONLY` |
| `CostFlowPrepared-Native-Collision-7f5708ba` | `CN=CostFlow Native Collision TEST ONLY` |

已有名称、主题或计划证书则停止，绝不删除原有对象。只用成功创建时保留的
句柄清理，核验删除返回值、对象消失及原有 My 公开证书集合未改变；导出的
PKCS#8 blob 只在内存，正常退出清零。命名键由 Windows KSP 临时持久化，
属于上述精确审批对象；不另写 PFX/原始私钥文件。创建、删除、回读或停止
不确定即不通过。仅证明可确认终止的 PowerShell Stop 路径；强杀、超时或
runner 消失不能证明清理。
停止未确认时不并发释放共享输入或删键，结果明确标记清理未验证。后续更新、
force push 和 rerun 被门条件拒绝；删除再创建 ref 可能再次产生创建事件，
所以本审批严格禁止删除/重建该 ref，不能把这些门条件称为不可绕过的一次性
保险丝。保留已用 ref；额外运行需要新的独立审批。

**零新增费用：**上限 **$0**。父任务 `2026-10-03T04:14:02Z` 登录 UI 核验
分钟 `270.7/2000`、显示存储 `0/0.5 GB`、billable `$0`、账户 Actions
预算/spent `$0`、`stop_usage=true`；原始 JSON 含末尾换行，哈希原样保留。
这是可滞后的观察，不是费用保证；行动时核对它仍适用且 $0 停付有效。
不新增 artifact/cache、收费服务或更大 runner，额度/停付条件不满足就停止。
离线工具只验证绑定，不认证 GitHub UI。真实私钥托管、机器键、Root/
TrustedPublisher、私钥文件、产品签名、安装、CA 信任、SmartScreen 和发布
晋级都不在本范围，合成测试通过也不证明这些资格。

离线验证 **524 passed，4 Windows-only skipped，1 已知基线断言 deselected**，
JUnit `/tmp/costflow-signing-native-push-final.xml`；包含 114 项新分支授权、
既有所有权/清理检查。Ruff、Python、PowerShell AST/C# 编译与文档一致性通过。
原生 C#、七项锁清单输入和保存的 e7a82530 未改变。以上为准备阶段离线证据，
不证明原生资格；普通准备分支的实际运行配置仍禁用，行动结果见下。

**2026-10-03 行动回读：**原始请求为 `04:52:33Z`，owner 于 `04:59:09Z`
批准上述唯一方案后，云端于
`05:02:32Z` 执行且仅执行一次普通、非 force push；远端返回 `[new branch]`，
`cloud/signing-native-ownership-activation` 固定指向 `7aeaa1221d682c63b941dd3fe41f9d5af76ac3b6`。
行动前核对 ref 不存在、SHA/tree/三项文件哈希一致；$0 判断使用父任务核验的
`04:14:02Z` UI 记录和当前仓库此后两项已结束任务，连本次上限保守预留
70 个额度分钟，余量 1659.3。此 worker 未重新认证账单 UI；没有改预算或设置。
截至 `05:07:28Z`，GitHub 通用 Actions API 按完整 SHA 查询仍为
`total_count=0`；先前按精确分支的独立查询也为零，该 SHA 的 check-runs
也无记录。未取得 run/job ID 或
原生 receipt，创建/冲突保护/清理全部仍未验证，不能记为原生测试通过。
触发缺失原因未被证明。[任一 push 提交中的 skip 标记可抑制运行](https://github.blog/changelog/2021-02-08-github-actions-skip-pull-request-and-push-workflows-with-skip-ci/)，
且 [新分支路径差异取决于实际最深推送祖先](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#git-diff-comparisons)；
旧祖先含 skip 标记、既有提交到新 ref 的实际事件差异是否为空，均是未被证实
的可能原因，不能当作确定诊断。本次批准不允许补 push、dispatch、retry、更新或
删除/重建 ref。保持激活提交及 ref 原样，后续修复执行需要新的精确方案与批准。
本地行动回读：`/tmp/costflow-native-activation-20261003/activation.json`。

**只读触发对照（2026-10-03）：**已读取两项真实 Windows push 运行，并检查
三个不可变 workflow 的 YAML/表达式；actionlint `1.7.7` 均通过（未调用
shellcheck/pyflakes，也未执行 workflow）。官方 Linux 包 SHA-256
`023070a287cd8cccd71515fedc843f1985bf96c436b7effaecce67290e7e0757`。

| 提交 / 实际运行 | 提交形状 | push 筛选 | 全历史 skip 祖先 | actor / triggering actor |
| --- | --- | --- | --- | --- |
| `16d8cca7fd346215218813cbe36b90e1a85eeeaa` / [37096231690](https://github.com/justintanghx/CostFlow/actions/runs/37096231690) success | 单父提交，仅该 workflow 改动 | 精确 branch，无 paths | 2 | `justintanghx` / `justintanghx`，attempt 1 |
| `5eb507d379c992c8ce7203fa6906b3e1ddcd8464` / [37097740388](https://github.com/justintanghx/CostFlow/actions/runs/37097740388) failure | 单父提交，仅该 workflow 改动 | 精确 branch，无 paths | 2 | `justintanghx` / `justintanghx`，attempt 1 |
| `7aeaa1221d682c63b941dd3fe41f9d5af76ac3b6` / 无运行 | 双父 merge | 精确 branch 加 workflow paths | 12 | 实际 push actor 未取得；MCP 登录不能代替 Git pusher 证据 |

两条已运行方案共同含旧 skip 祖先 `ad9d11d8d3a44c725fe507d7f70c075fdd7a776a`
及 `3f56904783c5b31a03c83d1b5dfb7c52e0afe73c`；所以仅见 skip 祖先不是因果证据。
原生 `HEAD^1..HEAD` 有四项、含 `78757b05 [skip ci]`；`HEAD^2..HEAD` 有两项、
含 `9af8c1a0 [skip ci]`；`d9098f39..HEAD` 有 24 项、含 10 个 skip 标记。
这些是 Git 范围枚举，不冒充实际 push 提交列表；完整枚举在本地
`/tmp/costflow-native-activation-20261003/commit-ranges.json`。
两个已运行 Actions check-suite 的 before 均为全零，after 为各自完整 tip。
原生 SHA 只有 `04:51:05Z` 准备分支的 Supabase suite（before `9af8c1a0`），
没有激活分支的 Actions suite。服务端比较原生准备 SHA 与激活 ref 得到
identical / zero files，但这也不是 GitHub 实际新分支事件的 path diff。

已证明的缺陷仅是此前 HEAD/first-parent 静态预检覆盖不足；实际抑制原因尚未
证明。connector 不允许读取原 push/activity，CLI 的仓库 GET 也被拒绝，故
实际 pushed commits、事件 path diff、Git pusher/token 类别仍缺证据。
actor 条件位于 job if；依[官方条件语义](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-jobs-with-conditions)，
不满足通常得到 skipped job，不能单凭零运行认定 actor 不匹配。
[GITHUB_TOKEN 的事件抑制](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow#triggering-a-workflow-from-a-workflow)
也只能列为尚未证明的 token 路径；未读 credential helper、环境凭据或 secret stores。
观察和修复准备不需要再次向 owner 要批准；本轮不改批准字节、不生成基于
猜测的执行候选、不触发测试。取得事件证据后由父任务决定精确修复执行方案。

**Branch-only 替代方案（已执行一次，批准预检失败）：**旧 `7aeaa122` 从未产生原生 run/job/receipt；
其历史原因仍未知。本提案采用已运行 Windows 方案的单父、精确 branch-only
拓扑，消除 path-diff 依赖，不把缓解方案当成历史根因证明。
新 ref 为 `refs/heads/cloud/signing-native-ownership-activation-v2`；旧批准 ref
保持 `7aeaa122` 原样，绝不更新、删除或重建。

冻结替代源码 `dabaa8ff87d1d456e8231cc9eda2c32b1123e698`，tree
`72771dcfda0a0450f9509b6f2e4293159d4ce74f`。仅固定 ref 路由和 disabled
工作流筛选改变；两个 PowerShell 原生/所有权脚本与 33-case 模拟脚本均与
`9366e732` 字节相同，合成对象、清理、RSA 2048/一小时/My/Software KSP 范围未变。
Python checker 只将两处精确 ref 换为 v2，不放宽任何其他门条件。

| 替代提案文件 | SHA-256 |
| --- | --- |
| [Branch-only 工作流](signing-native-approval/workflow.proposed.yml.txt) | `e58b6945ba7d2626d309449b5f74aa133cad7cd158f31ceef9bf1002f9c44821` |
| [绑定审批 JSON](signing-native-approval/approval.proposed.json) | `6d6ca34eb09c7dbaa9cf28104fe439383bdcbd4afe015b547c2bd5b50d4cb95d` |
| [同一账单观察](signing-native-approval/billing-evidence.json) | `053ec15d234d205c313c5f941ac1142bca540ddecae8b0a1d1304ce1b200276e` |

唯一替代候选：
[`bab9aaa98798739f12e3ec4f689032d766a9421f`](https://github.com/justintanghx/CostFlow/commit/bab9aaa98798739f12e3ec4f689032d766a9421f)，
tree `b81690467ec666eb6c08f299d069816a8cbddf75`，普通分支
`prep/signing-native-activation-v2`。该触发提交只有父提交
`8f6b23309c9bf183c0612ebf8f45ccf967934593`，HEAD 无 skip 指令；实际 workflow/
approval 与表内字节一致。其祖先仍包含历史 skip 提交，不能宣称整个实际
push 列表已验证无 skip，也不保证此次拓扑缓解一定触发；历史原因未知。

父任务明确批准的唯一替代执行范围：将上述完整替代候选 SHA 一次普通 push 到上述
全新 ref，触发同一标准 `windows-2025` 作业、15 分钟/$0 上限；仍要求
created=true、deleted/forced=false、before 全零、owner actor/triggering actor、
attempt 1、workflow SHA=事件 SHA=after、精确源码/tree/四文件/审批哈希。
触发提交必须单父且不含 skip 指令；普通准备 refs 不匹配任何 push workflow。
独立复核确认原生范围无实质变化后，按父任务的精确授权执行一次；这是同一
已授权原生动作的替代触发，并非额外原生运行。行动时核对 ref 不存在及
$0 额度/停付条件。没有 main/default 注册、dispatch、
新增凭据、设置或对象范围。无 retry、ref 删除重建或额外原生运行；一次性 scope
仍由外部约束，强杀/超时的清理限制和所有真实签名资格限制继续适用。

行动前离线替代检查：**526 passed、4 Windows-only skipped、1 已知基线断言 deselected**；
JUnit `/tmp/costflow-signing-native-v2-final.xml`。Ruff、actionlint、PowerShell
AST/C# 编译与 finally doubles 通过；这些不是原生密码学或清理资格证明。
普通源码分支仍 literal-false/disabled，替代执行字节只放在不匹配的准备 ref。
所有十项 push 工作流均不匹配三个 signing 准备 refs；新 v2 activation ref
只匹配 native rehearsal，其他九项均不匹配。旧批准 ref 仍为 `7aeaa122`，
新 v2 activation ref 行动前不存在。pure checker 接受一致的 v2 合成上下文，
拒绝旧 activation/准备 refs，且全部 execution/signing/promotion/native 资格
标志保持 false；这些离线检查未触发 CI、原生密码学或 key/certificate 操作。
最终独立复核通过，独立五套 focused 检查 **350 passed**；单父拓扑、提案
字节、精确 source/hash 门条件、三个准备 refs 排除及旧 ref 保留均已核对。

**替代行动实际回读：**`05:38:28Z` 开始、`05:38:29Z` 完成一次普通非 force
push，v2 ref 固定指向上述 `bab9aaa9`；旧 ref 仍为 `7aeaa122`。GitHub 确认
仅一个 [Actions run 37100472214](https://github.com/justintanghx/CostFlow/actions/runs/37100472214)，
push / owner actor 及 triggering actor / attempt 1。作业 `111138837099` 使用
`windows-2025`，`05:38:33Z` 至 `05:39:52Z`，结论 **failure**；Python 3.13.7
安装及两个固定 checkout 成功。步骤 6 `Validate exact approval without native calls`
在 `Invoke-SigningNativeRehearsal.ps1:55` 抛出 `Exact owner approval validation rejected`。
Python 标准输出被 `$validation` 捕获，日志没有留下底层拒绝条件。

步骤 7 的 33-case 模拟和步骤 8 的 process-local/persisted 原生阶段均 **skipped**。
冻结脚本该失败点位于 `-ValidateOnly` 返回边界、`Add-Type` 及任何原生
构造/API 之前；本次未进入密钥生成、自签、导入、证书 store 修改或清理阶段，
没有创建计划中的持久化测试对象。步骤 9 实际输出
`No native rehearsal receipt; qualification remains unverified`，未生成
`result.json`；没有最终对象不存在的原生读回，也不能宣称清理通过。
其他预存对象未检查，不能将此次未创建对象误作全部 store/provider 状态证明。
未重试、更新、删除/重建任一激活 ref；本次运行开始后不再执行任何追加运行。
本地行动回读及脱敏步骤证据保存在
`/tmp/costflow-native-activation-v2-20261003/activation.json` 和 `result.json`。

只读诊断发现冻结 `.gitattributes` 仅固定七项依赖输入 LF，审批及四项源码
没有 text/eol 属性。按 [Git 官方行尾规则](https://git-scm.com/docs/gitattributes#_text)，
公开文件副本在 `core.autocrlf=true` checkout 下均变为 CRLF；原版 checker
对转换后审批返回 `Manifest SHA-256 mismatch`。本地复现
`/tmp/costflow-native-v2-checkout-diagnosis/result.json` 证明此跨平台字节绑定缺陷；
未取得实际 runner 的该设置/文件字节，故不把它称为本次确定根因。
本轮只记录结果，不放宽哈希、修改已批准候选或创建下一执行方案。

父任务另于 `05:40:05Z` 认证账单 UI：`280.7/2000` 分钟、余量 `1719.3`，
显示存储 `0/0.5 GB`、消耗 `$1.68` 全额折扣、billable `$0`，账户 Actions
预算 `$0` 且 Stop usage 为 Yes。此为父任务来源的观察，本 worker 未认证 UI，
未修改设置；不用离线哈希校验冒充费用账单认证。原生所有权/清理资格、真实
私钥托管和签名/晋级仍未取得。下一步须先由父任务处理此失败并明确授权精确
修复或追加运行；不得由这份回读自动推导 retry 权限。

**仅预检修复与提案（已执行一次，只获预检资格）：**父任务随后授权离线修复及准备一个至多
5 分钟的 Windows 预检候选。为五项校验绑定的公开文件增加精确 `text eol=lf`
属性，不归一化校验输入、不接受其他哈希；两个本地 Git checkout 模式
`core.autocrlf=false/true` 均保持五项原始字节一致。这修复已复现的换行缺陷，
仍不认定失败 run 的实际根因。

原生批准/context/activation/push/implementation/phase/source/zero-spend 字段
逐项或按明确结构检查；错误包含固定 `reason_code` 和 `validation_stage`，
例如 `JSON_SHA256_MISMATCH`、`NATIVE_CONTEXT_ACTOR`、`NATIVE_SOURCE_SHA256`。
JSON 重复字段、非有限数、非法编码/语法、极深嵌套，以及类型、链接、硬链接、
缺失、非普通和超限文件均拒绝。上下文先检查普通文件/私密后缀/大小再自哈希。
仅输出固定五个公开文件名、期望/实际 SHA-256、大小及 LF/CRLF/CR/mixed/none
类别，不输出文件内容、上下文值、路径或异常 payload。失败审批的 file-map
不能提供“已批准”期望值；可用冻结工作流中四项诊断哈希，明确标为外部认证，
这些参数从不影响是否通过校验。原生 PowerShell 包装器验证回复并保留公开
诊断和拒绝码，不再捕获原因后只抛通用错误。

[预检工作流提案](signing-native-approval/preflight.workflow.proposed.yml.txt)
只运行 `python -I -B -X utf8 ... native-preflight`（隔离且不写 bytecode），使用独立
`costflow.native_signing_preflight_approval.v1`、`native_approval_preflight` job
及 `refs/heads/cloud/signing-native-preflight-activation`，记录真实 job/ref。
该 schema 要求 5 分钟且 control-flow/process-local/persisted 三项均为 false；
对象名称只作为待检查文档数据，不授予任何对象操作。两种批准 schema 互换
均拒绝。工作流没有 helper/probe/模拟脚本调用、`Add-Type` 或 key/certificate
步骤；即使所有校验通过，native/signing/promotion 标志仍 false。
仍使用固定 checkout/setup-python、标准 Windows2025、contents:read、初次
非 force owner push/attempt 1、精确 source/tree/hash；无 secrets、上传、cache、
environment 功能或设置修改。只新增一个公开临时 context JSON，无原生回执。
实际源码工作流仍 literal-false、审批 disabled/blank；提案只是普通文档文件。

定向 **191 passed**；完整相关回归 **573 passed、4 Windows-only skipped、1
同一已知基线断言 deselected**，JUnit `/tmp/costflow-native-preflight-final.xml`。
独立五套定向回归 **397 passed**；Ruff、actionlint、PowerShell parser/C#
compiler-only、生成文档一致性、Git 原始字节及锁文件检查通过。生产 helper、
33-case 文件及原生 C# 内容未变；准备阶段未调用原生方法或触发 CI。源码、提案和候选
冻结 pins 由后续表格记录；普通分支发布不授予激活。实际 Windows 预检必须
父任务批准精确候选后、重新核对新 ref 不存在及 $0 额度/停付条件，再仅执行
一次；准备轮次不激活、不重试或改动两个既有 activation refs。实际执行结果见下。

冻结预检源码 `c8d82c6c6be2326a3dbb10b42b69ed0c63583fd3`，tree
`487cb5408fec9216defbe238e9cfd86b9444e8a9`；补充 `-B` 后同一原生/预检
定向套件 **130 passed**，填入 pins 后再核对 **130 passed**。

| 仅预检提案文件 | SHA-256 |
| --- | --- |
| [工作流](signing-native-approval/preflight.workflow.proposed.yml.txt) | `70d7bb992314669cbf627444011402a84156fe97377808918a6a9c64b05b86c2` |
| [预检审批](signing-native-approval/preflight.approval.proposed.json) | `71322fbbb4b16b95c5fb1a554ffd5a0ad7250732aa726ea6bb41a5e6f79a9777` |
| [父任务账单观察](signing-native-approval/preflight.billing-evidence.json) | `e93c0310e6f3c70e448da3316bee041a0b2ee6928bb9ac1dc1ddc47d600a8417` |

父任务精确批准并执行的唯一预检候选
`539e686a8955bdafbd37881fb5fd5caf7337396e`，tree
`b590806343416ffa9ad13170ae834e2974a14956`，普通分支
`prep/signing-native-preflight-packet`。单父
`48887c5ff9b16fe30ce8c927ba96d6cdfe0ee295`；仅替换实际 native workflow 为
上述 Python-only 工作流，并放置独立 preflight schema 的审批 JSON，两项字节
与提案相同。四项源码哈希绑定上述冻结 Git blobs，工作流诊断哈希与审批一致。
已有两个 activation refs 保留原 SHA，新 preflight activation ref 行动前检查为不存在。
十项 push 工作流均不匹配四个 signing 准备 refs，只有该 workflow 匹配新的
preflight activation ref。source 分支中的实际 native 配置仍禁用。

审批 JSON 的 enabled/zero-spend true 只是待批准执行字节，不能代替外部批准。
账单观察显式 execution_approved=false、action_time_recheck_required=true；
5 分钟 Windows 作业保守预留 10 个 included 分钟，不将旧观察当作当前费用
证明。父任务必须先批准这个完整候选 SHA，再于行动时核对新 ref 不存在、
当前额度及账户 `$0` Stop usage，才能普通非 force push **一次**至精确的新 ref。
不授权 native rehearsal、rerun、dispatch、ref 重建或更新已有 ref。历史 skip
祖先仍存在，HEAD 单父且无 skip；不保证事件一定触发，若无运行或预检失败
先报告实际证据。预检成功也不授予随后原生执行、真实密钥托管或发布资格。

**预检行动回读（2026-10-03）：**父任务明确授权精确 `539e686a` 一次纯
Python 预检，不含 native/mock/object 操作且不得重试。行动前核对新 ref
不存在、不可变 tree/两项运行文件哈希及仅预检范围。父任务 `05:40:05Z`
$0 billable/$0 Stop usage 观察后，仅查到两项已结束的 83 秒 Windows
诊断作业；保守预留其 8 个额度分钟、此预检上限 10 分钟及此前原生预检
观察滞后的额外 30 分钟，已知余量 1671.3；未遇已知额度/停付漂移。
本 worker 未认证账单 UI，也未核验执行后的账户实收账单。

`06:27:42Z` 至 `06:27:43Z` 完成一次普通非 force push，新 ref 指向精确
`539e686a8955bdafbd37881fb5fd5caf7337396e`。仅一个
[run 37103132331](https://github.com/justintanghx/CostFlow/actions/runs/37103132331)，
owner actor/triggering actor、push、attempt 1；唯一作业 `111146425195`
**success**，`06:27:49Z` 至 `06:29:54Z`，**125 秒 < 5 分钟**。
两个固定 checkout、CPython 3.13.7、公开元数据及纯 Python 预检均成功。
实际 predicate `reason_code=OK`、`validation_stage=complete`、
`native_preflight_approval_consistent=true`。五项公开文件期望/实际 SHA-256
全部相同且均 LF；两个 checkout 记录实际 `core.autocrlf=true`、`eol=unset-or-other`。
这证明本次 Windows checkout 的严格字节绑定通过，不证明旧失败 run 的设置
或字节；此前 CRLF 根因仍未确认。

`native_rehearsal_approval_consistent`、native verification、execution、signing、
promotion、release qualification 及诊断/费用的内部认证标志均 **false**。
实际工作流与 steps 不含 native/helper/mock/`Add-Type`/key/certificate/signing
操作；没有构造测试密钥/证书对象或生成原生清理回执，也没有上传 artifact。只获纯
预检资格；真实私钥托管、原生所有权/清理、CA 信任、时间戳、签名、安装、
SmartScreen 和发布仍未获资格，不自动授权下一原生运行。
独立终态复核通过；未 retry、dispatch、更新或重建 ref，两个旧 activation refs
仍分别为 `7aeaa122` 与 `bab9aaa9`。本地行动及脱敏 predicate 证据：
`/tmp/costflow-native-preflight-activation-20261003/activation.json`、`result.json`。

### 同一原批准范围的首次原生阶段候选（2026-10-03）

父任务随后授权：采用已通过 Windows 严格 LF 预检的启动修复，独立核对
原生操作范围后，范围完全一致即可继续 owner `04:59:09Z` 批准的同一项
首次合成原生试验；无需为启动修复制造重复批准。旧 `bab9aaa9` 的失败发生
在原生阶段前；尚未执行任何原生创建阶段。新 ref 仅为
`refs/heads/cloud/signing-native-ownership-activation-v3`，旧三个 activation
refs 保持原 SHA。原生阶段开始后不得 retry、rerun、重建或更新 ref。

逐字节核对原批准源码 `dabaa8ff87d1d456e8231cc9eda2c32b1123e698`：
确认边界之后完整 PowerShell/C# 段共 **21886 字节**，SHA-256
`5984aeb29f6bea822e4793b8d762a73ebb9ce750c050137c1621c7832b0c61b7`，
完全相同；生产 helper 与 33 项 mock 的完整文件也完全相同。批准 JSON 的
objects/provider/CurrentUser My/names/cleanup/cap 均不改变。仅新 ref 路由、
已验证 LF/公开启动诊断、authorization sparse checkout 的 `.gitattributes`
及固定公开字段的完整清理收据回读有变化。原生脚本本身不新增调用或改变
清理路径。实际源码 workflow 仍 literal `false`、空 pins，approval 仍 disabled。

全收据只输出固定公开字段和逐 case 的创建、成功删除、缺席读回、借用视图
释放及调用次数；无私钥字节、store 清单、异常文本、artifact/cache 上传。
首次原生结果只可能证明这两个合成身份的所有权/正常清理/有界 graceful
Stop；不证明 abrupt kill、真实私钥托管、产品签名、CA 信任、时间戳、安装、
SmartScreen 或发布资格。后续真实签名、持久凭据、任何安全配置改变仍需
精确行动时批准。若独立比较发现范围实质变化，应停止交由父任务审查。

冻结 v3 启动源码为 `74befff977517d478a7050a38e8502ec64fb788a`，tree
`ddbf5fa2cfcd0459680d20f2bfe57ad1947c7704`。执行候选只替换两项 runtime
文件为以下已冻结提案；四个 executable source pins 指向这份 disabled 源码，
其中 checker 唯一后续变化是精确 ref `v2` → `v3`，不改验收条件。

| v3 公开提案 | SHA-256 |
| --- | --- |
| [workflow](signing-native-approval/native-v3.workflow.proposed.yml.txt) | `b808bd2bbe1968d9d0d1bc42e628de50fb8d89f50c7a4af3be8d552dd96530af` |
| [approval](signing-native-approval/native-v3.approval.proposed.json) | `d021fb1199941e2db4e6fda659591def6f10b609f2dfbc29dba9346503d8abcc` |
| [父任务费用观察及保守预留](signing-native-approval/native-v3.billing-evidence.json) | `195fd979defe9f1c0b13958a57a9fbb7c1cf3351e49cd37e0c11114e48cf114c` |

额度记录沿用父任务 `05:40:05Z` 认证观察：1719.3 剩余额度分钟、billable
$0、Actions budget $0、Stop usage Yes。已知随后两项 83 秒诊断和 125 秒
纯预检共保守计入 14 分钟；为此项 15 分钟 Windows 作业预留 30 分钟，
再为观察滞后额外留 30 分钟，已知余量 1645.3。记录不代替行动前查询；
本 worker 未认证账单 UI，不能声称自行核验当前/事后账户账单。没有付费
服务、存储 artifact/cache、环境 reviewer/secrets、设置或真实凭据改变。

**v3 首次原生行动回读（2026-10-03）：失败；不重试。** 独立审查确认
原生范围未改变，最终相关四套离线测试 **346 passed**，PowerShell parser/
C# 仅编译/finally doubles、Ruff、actionlint 和 docs consistency 均通过。
普通准备分支发布后 Actions 为 0。冻结候选
`4ce3828dfcf0c2d9056f45be2cb1c16e74217755`，tree
`51035168a84b4958546dbac4fdc82bfb303a6784`，唯一父提交
`5dc70feb82b99ad8718e99ef6a65c2855a409425`；只更改两项 runtime config，
字节等于上表提案。原 owner `04:59:09Z` 批准及父任务的未变范围续行条件
适用于这项第一次原生阶段；没有为启动修复制重复批准。

行动前核对新 ref 不存在、旧三个 ref 未改变、source/tree/proposal pins
及当前 repository run history。费用条件沿用父任务认证观察，后续已知
三项作业全部结束，保守预留后余量 1645.3 分钟；worker 未认证账单 UI，
未核验运行后账户实收账单。`06:52:00Z` 至 `06:52:01Z` 一次普通非 force
push 创建新 ref，指向精确候选。唯一
[run 37104447066](https://github.com/justintanghx/CostFlow/actions/runs/37104447066)，
push、owner actor/triggering actor、attempt 1；唯一作业 `111150131790`
**failure**，`06:52:06Z` 至 `06:53:37Z`，**91 秒 < 15 分钟**。
run 的 created `06:52:03Z` 至 updated `06:53:38Z` 为 **95 秒**，与父任务
收到的失败通知一致；通知本身不证明原因，以下结论来自完整日志/回执。
两次严格审批均 `reason_code=OK` / `validation_stage=complete`，五项公开
文件实际/期望 SHA-256 全部一致且 LF；33 项 mock 通过。原生 step 确实于
`06:53:28Z` 至 `06:53:30Z` 执行，生成完整公开收据：
`succeeded=false`，终态 **`failed_fixture_cleanup`**。

| 实际 case | 回读结果 |
| --- | --- |
| process-local | `process_local_passed=true`；只证明已执行的内存阶段 |
| `success` | passed；key/leaf 各成功删除 1 次、各缺席读回 true；身份及借用视图释放 true |
| `key_collision` | **failed**；`Rejected=false`、wrapper `KeyCreated=true`、identity true；该句柄 key 删除 1 次成功、名字缺席 true；未加 leaf、leaf 删除 0 次 |
| `collision_fixture_cleanup` | **failed**；fixture key 删除调用 1 次但 `KeyDeleteSucceeded=false`、`KeyAbsent=null`；leaf 删除 1 次成功并缺席 true |

共 **3 条 persisted receipt，而非要求的 8 条**。后续 policy/finalize/store
collision/graceful Stop cases 未执行，不能以 mock 或第一个成功 case 代替。
收据中的公共读回 `preflight_absence_confirmed=true`、
`final_absence_confirmed=true`（两组指定 KSP key 名称不存在）、
`preexisting_public_store_preserved=true`（CurrentUser/My 原公共证书 DER
SHA-256 排序集合一致且两个 TEST subjects 不存在）。这些结果证明本次
已读回范围内的最终缺席/公共集合一致，**不补足 fixture 的逐句柄删除失败**，
不证明全 OS key/store、证书属性/私钥关联或 abrupt termination 的状态。
`live_session_cleanup_unverified=false`；abrupt termination 未证明。
真实身份、trust store 改动、artifact signing、private blob file、promotion 和
release qualification 均 false；artifact 列表 0，没有追加清理/lookup deletion。

碰撞未拒绝是实际所有权不变量失败。`KeyCreated=true` 只是 wrapper 对
成功 native 返回的标志；本收据不能区分返回同一 key、覆盖或新建的内部
provider 行为，也没有输出 native 错误码或 free-handle 结果。
`MutationKnown=true` 不是 cleanup 成功证明。不能把未指定 overwrite flag
当作本次碰撞保护成功。[Microsoft NCryptImportKey 文档](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptimportkey)
描述无 overwrite 时的同名拒绝及 deferred finalize；该文档预期不能替代
这个失败的 Windows 证据。根因尚未证明；本轮不修改原生 helper/作用域。

原批准的一次原生尝试已消耗。没有 retry/rerun/dispatch、ref 更新或重建；
旧 `7aeaa122`、`bab9aaa9`、`539e686a` 及新 `4ce3828d` ref 均保留。
后续可先做无密钥的静态/离线调查，核对 import/finalize 的 native 定义与
同名保护及所有权判定；必须保留碰撞拒绝、fixture 保留和 cleanup 断言。
离线修正实现由父任务复核；再原生运行及任何新/持久安全动作需精确
行动时 owner 批准，不能沿用本次一次性批准再跑。真实私钥 handoff、签名和发布
仍阻塞；本次不新增信任、安装、时间戳或 SmartScreen 资格。
保存的 `e7a82530`/Python 3.13.7
和七项 lock inputs（另含 lock manifest/version）均未改变。
完整脱敏回执与行动记录在本 workspace：
`/tmp/costflow-native-activation-v3-20261003/result.json`、`activation.json`。

**v4 修复、冻结提案及一次批准运行（2026-10-03）。** 精确修复版本的合成
ownership 原生测试已通过；source 仍 disabled，真实 custody/signing/trust/
release/promotion 未获资格。以下先记录冻结时的待批准提案，再记录段末
已批准运行回读；下方 33-case/早期测试数量描述历史冻结版本。上面的 v3 失败
证据及全部旧 activation refs/proposal 文件保持原样。本次只修已有 helper、
probe、checker、相关测试、禁用配置和本 handoff，不改产品/诊断/server 文件。

已证明的缺陷是：旧 owner 把 named PKCS8 import 成功当成独占新建证明，
但真实 `key_collision` 未拒绝；随后 fixture 逐句柄删除失败。现有日志
没有 native 状态码/指针，无法确定 import 是否忽略名称、复用或覆盖
fixture、finalize 延迟冲突或 provider 生命周期是否导致失败。
最终指定名称缺席与某个 fixture 句柄删除失败并不矛盾；前者是事后按名
查询，后者是该删除调用失败，不能互相代替或推断已成功清理。

核对 [Microsoft SDK ncrypt.h](https://github.com/microsoft/win32metadata/blob/main/generation/WinSDK/RecompiledIdlHeaders/um/ncrypt.h)
发现旧 `NCRYPTBUFFER_PKCS_KEY_NAME=45`、PKCS8 类型、SILENT `0x40`、
DO_NOT_FINALIZE `0x400`、OVERWRITE `0x80` 和 DWORD/DWORD/pointer 布局
正确；旧 flags `0x440` 无 overwrite，不能把这点宣称为保护已成立。
[NCryptImportKey](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptimportkey)
描述同名拒绝；没有找到 deferred finalize 可以免除碰撞拒绝的文档依据。
[.NET 9 SafeNCryptKeyHandle 实现](https://github.com/dotnet/runtime/blob/v9.0.9/src/libraries/System.Security.Cryptography/src/Microsoft/Win32/SafeHandles/NCryptSafeHandles.cs)
确认借用 parent/duplicate 保持引用；没有证明这里发生 double free。
立即释放旧 provider 与 .NET import 持有 provider 的行为不同，但不是
已证明的 Windows 根因，也不声称 Windows 强制 key-before-provider 顺序。

修复采用 [Microsoft documented persisted-private-key sequence](https://learn.microsoft.com/en-us/windows/win32/seccng/key-import-and-export)：
`NCryptCreatePersistedKey("RSA", name, legacySpec=0, flags=0)` →
`NCryptSetProperty("RSAPRIVATEBLOB", flags=0)` → export policy None →
`NCryptFinalizeKey(SILENT)`。不使用 overwrite、PERSIST/PERSIST_ONLY，
不回退到 key generation/import。provider 打开 0、实际 create 0 和非零
句柄均确认后才捕获所有权、加载已有 RSA 的私密 bytes；只有实际 create
`NTE_EXISTS`、provider 打开 0、输出零才认定碰撞未修改。
[CreatePersistedKey 文档](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptcreatepersistedkey)
明确无 overwrite 的同名拒绝；Windows Software KSP 是否接受此加载路径
仍须经批准原生验证。unfinalized context 不能假定从未持久化，仍需捕获
句柄清理和缺席读回。Borrow/Add 在 finalize 成功之前被拒绝。

RAM blob 按 [BCRYPT_RSAKEY_BLOB](https://learn.microsoft.com/en-us/windows/win32/api/bcrypt/ns-bcrypt-bcrypt_rsakey_blob)
编码六个 little-endian DWORD 和 big-endian E/N/P/Q；不生成或替换 RSA。
新增 `ExportParameters(true)` 的全部八个数组在 finally 清零，结果 blob
在确认终止的成功、加载失败、graceful Stop 和最终清理路径清零；不明
live session 保留共享 fixture、不并发清零，abrupt termination 未证明。
不写私密文件。真实 leaf
导入/凭据仍禁用。此 API/私密 RAM 表示变化属于新审批内容。

provider 保留至已捕获 key 清理完成。[DeleteKey](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptdeletekey)
成功消费句柄；普通失败允许一次 [FreeObject](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptfreeobject)，
但 free 成功不证明 key 删除。异常/不明消费不 retry/free，不删除未知
输出，不释放可能仍被未知 key 使用的 provider；资格失败。
fixture 碰撞出现任何非预期结果，在私密加载/所有权捕获/删除之前停止；
每个已终止 session 都读回原 fixture UniqueName、SPKI、provider、
export policy、leaf bytes/关联，保留原拒绝和逐句柄删除断言。

公开回执新增固定 hex 状态码：provider open、实际 create、adapter
return、blob load、policy、finalize、key delete/free、provider free；cert
add/delete 是 nullable bool，错误码为 hex；未调用为 null，异常只记固定 operation 枚举。
另有调用计数、返回句柄是否非零、fixture 保留、readback 不可用及
`primary_failure_stage/case` 保留主 try/catch 中的首个失败，后续 finally
失败不会抹掉它；首次发生在外层 finally 的失败由 final stage/fixture row
报告，primary 字段可能为空。
不输出 pointer、私密 blob、exception 文本或 store inventory。
实际签名结果升至 `costflow.prepared_signing_result.v3`：publication 必须
finalized/provider released 且全部预期实际码成功；v2、缺码、异常、delete
失败即便最终名称缺席也拒绝。真实 signer/readback/hash/source/timestamp/
promotion 条件继续保留，当前所有执行/晋升资格 false。

独立复核指出并修复 provider-open 错误冒充 create `NTE_EXISTS` 的判定
缺口；保留五个 missing/inconsistent native-create/provider-error 反例。
独立相关四套检查 **385 passed**；本 worker 扩展相关 unsigned/build/
release/provenance suites **615 passed, 4 Windows-only skipped, 1 deselected**。
后者仍是已有 quality-lane 断言不匹配，未修改 gate 或断言。53 个 owner/
fixture-guard/编码/实际 finally doubles 均只使用 fake API、人工数组；
PowerShell 7.5.4 parser/C# compilation、Ruff、actionlint、generated-doc
consistency 和 diff 检查通过。JUnit `/tmp/costflow-native-v4-focused.xml`、
`/tmp/costflow-native-v4-final.xml`；此阶段没有 native call 或 Actions run。

实际 source workflow 仍 `false &&`、pins 空，approval disabled/phases false。
精确新 ref 是 `refs/heads/cloud/signing-native-ownership-activation-v4`；
旧四个 activation refs 不更新/删除/重建/重跑。提案先冻结 disabled
source commit/tree 和四项 executable SHA-256，再冻结 candidate，其仅
将两项 runtime config 替换为公开提案；普通 prep 分支不触发 CI。
父任务/owner 必须批准精确 candidate/source/tree/approval/file hashes、
**新 Create→RSAPRIVATEBLOB→policy→finalize 机制**及以下一次行动：
新 ref 的首次非 force push、owner actor/triggering actor、attempt 1，
标准 ephemeral `windows-2025`、contents read、15 分钟上限、无 retry。
仍只生成一个 unnamed ephemeral RSA 2048、两个一小时 TEST leaves，
在 Software KSP/CurrentUser/My 的上述两名 key/两名 leaf 内运行完整
process-local 和七个 persisted cases + fixture cleanup；不增加对象范围。
preexisting 名称/subjects 阻止运行且不移除；清理只基于成功新建句柄。
遇到不支持、碰撞不保留、清理/读回不明立即失败，不临时加探索性原生
命令或改变断言。成功最多证明合成 ownership rehearsal；不能解锁真实
custody、trust、签名/时间戳、安装、SmartScreen、release 或 promotion。
行动前另需当前 $0 billable/quota/Stop usage readback，无在途同范围 run，
核对 source/candidate/旧 refs 精确不变，并确认新 ref 不存在。旧批准已消耗；提案 JSON
的 enabled/zero_spend 布尔是预拟配置，不是 owner 批准或账单认证。
冻结 executable source 为 `0c155cba62b6c969de62f313dcca9dd62fbe34ae`，tree
`f65e41c3e2acc4897a1dbed8ae49612c50ba3819`；该源码本身仍 disabled。
以下为新提案文件，旧提案保持原字节。candidate 普通分支
`prep/signing-native-activation-v4` 已本地冻结为
`ee068f9a14601762d2c7114ec2cb5658783980b3`，tree
`b5d2eee5bdb0d0b04b9e610a1cbe65029ace9cfb`，唯一父提交
`d6b8b60293aa8c55abb03617a42e60db85e15e5b`。它只替换 workflow/approval
两项 runtime 文件，字节等于下表提案。普通分支 push routing 不匹配任何
workflow；精确 v4 cloud ref 只匹配 native rehearsal，仍不创建。
以假设首次 push context 运行纯 CLI checker：`reason_code=OK` /
`validation_stage=complete`，五项公开文件 LF/hash 完全匹配；execution、
native verification、spend authentication、signing/release/promotion 仍 false。

| v4 公开提案 | SHA-256 |
| --- | --- |
| [workflow](signing-native-approval/native-v4.workflow.proposed.yml.txt) | `1825b3796067727123b2400b1576f02253b42957ac590b5a5267852bc88a733f` |
| [approval](signing-native-approval/native-v4.approval.proposed.json) | `c281428165c4e246559eebf799ab061719715f99302cff23959cb1a6ce1c9ac2` |
| [历史费用观察及保守预留](signing-native-approval/native-v4.billing-evidence.json) | `4edc216905ed4066d63befdc0706379775d95d18b5f9005c4ae9b697147f3e46` |

费用记录沿用父任务 `05:40:05Z` 认证观察：1719.3 分钟剩余、billable
$0、budget $0、Stop usage Yes。之后本 repo 五项已结束的 Windows job
83/83/125/91/137 秒保守计入 24 included 分钟；再预留此 job 最长 30
included 分钟及观察滞后 30 分钟，历史已知余量 1635.3。此 worker 只有
repo run readback，未认证当前账户账单/存储或其他 repo 用量；未来行动前
仍须重新核验，记录 `execution_approved=false`，v3 原批准不能授权 v4。

真实密钥 secure handoff、任何 secrets/settings/security 改动仍需另行精确
批准，不在本次提案中。无需私密材料上传/聊天输入或 CA private key。

**v4 行动及正面清理回读：通过；一次批准已消耗。** 父任务 `08:00:29Z`
展示上述精确候选及变更机制，owner `08:09:41Z` 批准；父任务随后明确
授权一次 native attempt、无 retry。行动前再次核对 candidate/tree/source/
proposal hashes、无 dirty set、新 ref 不存在、旧四 refs 精确保留。最新 repo
history 316 runs、无在途作业；父任务认证 billing `07:28:29Z` 为 299/2000
included minutes used、storage 0/0.5GB、billable $0、account-wide Actions
budget $0、Stop usage Yes，并报告无预算改变。其后仅一个 137 秒 census、
artifact 733458 bytes；计入 6 included 分钟，native cap 30 和滞后 30，
保守已知余量 1635.0 分钟。worker 未认证账户当前/事后账单 UI。

`08:13:38.976865Z–08:13:40.098023Z` **一次普通非 force push** 创建 v4
ref，指向 `ee068f9a14601762d2c7114ec2cb5658783980b3` / tree
`b5d2eee5bdb0d0b04b9e610a1cbe65029ace9cfb`。唯一
[run 37108990950](https://github.com/justintanghx/CostFlow/actions/runs/37108990950)，
push、owner actor/triggering actor `justintanghx`、attempt 1；唯一 job
`111163052886` **success**，`08:13:44Z–08:15:21Z`，**97 秒 < 15 分钟**。
run created `08:13:41Z` 至 updated `08:15:22Z` 为 101 秒；native step
`08:15:12Z–08:15:14Z` 成功。两次严格审批均 `OK/complete`，每次五项
公开文件 actual/expected SHA-256 完全相同且 LF；单独 mock step 的 53 项通过。
完整脱敏 receipt `succeeded=true/stage=cleanup_readback`，按序 **8/8**：

| 实际 case | 拒绝及正面清理结果 |
| --- | --- |
| `success` | create/load/policy/finalize 0；key/cert delete 成功各 1 次、缺席 true |
| `key_collision` | **实际** Create/NativeCreate `0x8009000F` (NTE_EXISTS)，输出句柄 false；load/delete/free 均 0 次，fixture preserved true；provider free 返回 0、调用 1 次 |
| `policy_failure` | 正面 create/load 后故意注入 policy 7，未 finalize；owned key delete 返回 0、调用 1 次、缺席 true |
| `finalize_failure` | 正面 create/load/policy 后故意注入 finalize 7；owned key delete 返回 0、调用 1 次、缺席 true |
| `store_collision` | **实际** cert add FALSE / `0x80092005` (CRYPT_E_EXISTS)，无新 leaf/leaf delete；owned key delete 返回 0、调用 1 次、缺席 true，fixture preserved true |
| `stop_after_import` | graceful Stop；已 finalize key delete 返回 0、调用 1 次、缺席 true，无 leaf |
| `stop_after_add` | graceful Stop；key/cert delete 成功各 1 次、缺席 true |
| `collision_fixture_cleanup` | 原 owned fixture key/cert delete 成功各 1 次、缺席 true；此行 FixturePreserved=null 为已删除 fixture 的 N/A |

所有 7 个正面新建 key context 的 `KeyDelete=0x00000000`、调用各一次、
key absent true；所有 3 个成功添加 cert context 的 consuming delete TRUE /
error 0、调用各一次、leaf absent true。所有 8 个 provider release 各一次 /
0，借用视图 disposed true、MutationKnown true、无不可用 readback 或
unverified live session。七个迭代中的原 fixture UniqueName/SPKI/provider/
export policy/leaf bytes/关联保留均 true。process-local、初始指定名缺席、
最终两组指定 KSP key/TEST leaf 缺席、原 CurrentUser/My 公共 DER hash
集合保持一致均 true。无需以 final absence 代替逐句柄删除：本次两者均
有正面证据。全部 KeyFreeCalls 0，**未执行 native fallback FreeKey 路径**；
policy/finalize 的 7 是注入值，不能当作 Windows 实际错误码。

独立 worker 分别获取 terminal metadata/full public receipt/artifacts 并逐项
断言上述结果，接受 **精确 source `0c155cba`/tree `f65e41c3` 的合成
ownership rehearsal**。这证明新 Create/blob-loading/confirmed-handle cleanup
路径在该 hosted Windows 测试中的行为；不证明旧 v3 import/provider 内部
根因。真实身份、trust store 修改、artifact signing、private blob file、release
qualification、promotion、abrupt termination 均 false，artifact 列表 0；
native fallback-free 失败/异常 delete consumption/abrupt loss 仍未获资格。
无 retry/rerun/dispatch、追加原生探索/清理、ref 更新/重建或 settings 改动。
v4 与旧四个 activation refs 全部保留；实际 source workflow/approval 仍
false/disabled，不因通过测试而自动启用真实签名或秘密 handoff。
完整公开 receipt 和批准行动记录：
`/tmp/costflow-native-activation-v4-20261003/result.json`（SHA-256
`1cd6031f8739dfb5e48739adfc389ecc13ca432a0c90dfd4f5075896d24d5548`）、
`activation.json`。localevidence 按现有七天生命周期保留；相关 worktrees
在父任务接受归档后按既有规则退役。保存 e7a82530/Python3.13.7/locks 未改变。

Native probe preparation started from integration `7f5708ba9e7c5372083f36593ae9f047f0272492`,
tree `ce813c4d76e6f1023913b7bbc4cb1d90c396601c`. The unchanged production
ownership C# is extracted by `Invoke-SigningNativeRehearsal.ps1`; the existing
33-case fake suite remains separate. `cloud-signing-native-rehearsal.yml` adds
one **disabled** initial-push job, `native_ownership_rehearsal`, on standard ephemeral
GitHub-hosted `windows-2025`, capped at **15 minutes**. Approval JSON is disabled,
all pins blank, no secrets, uploads or local-PC route. Each execution candidate
binds the frozen probe commit/tree, four executable source SHA-256s, approval
file SHA-256 and externally approved activation commit before the initial push. Execution also requires
current $0 quota/hard-stop evidence; its hash reference is not authenticated by
the offline checker. Preparation/merge alone authorizes no run.

Exact future object scope is already chosen: Microsoft Software Key Storage
Provider, CurrentUser/My, RSA 2048, containers
`CostFlowPrepared-Native-Owned-7f5708ba` and
`CostFlowPrepared-Native-Collision-7f5708ba`, leaves
`CN=CostFlow Native Owned TEST ONLY` and
`CN=CostFlow Native Collision TEST ONLY`, one-hour validity, at most two named
keys/two My leaves at once. Approval explicitly includes generating one unnamed
process-local ephemeral key and self-signing those two synthetic leaves, then
the memory-store phase and bounded persisted import/collision/policy/finalize/
graceful PowerShell Stop cases. No real key, machine key, Root/TrustedPublisher,
private-blob file, artifact signing, installation or public release is included.
Preexisting names or subjects block the probe without removal; planned public
thumbprints are checked before persisted mutation. Cleanup uses successful
creation handles only, never lookup deletion; readback confirms exact provider,
key/leaf association, successful consuming deletes, absence and preservation of
preexisting public My entries. Unknown creation, stop, deletion or readback
fails acceptance. Abrupt runner loss/timeout cleanup remains unproved. A native
pass would qualify only this synthetic ownership rehearsal, not real custody,
native CA trust, signing/timestamps, installation, SmartScreen or promotion.
CurrentUser/My must already be available; an absent store fails without extending
the approved object scope. If pipeline termination is unconfirmed, shared
native inputs/store are left untouched and cleanup is explicitly unverified.
Offline validation passed **503 tests**, with four native Windows skips and the
same known pre-existing quality-lane assertion deselection described below;
JUnit is `/tmp/costflow-signing-native-final.xml`. This includes the retained
33 fake ownership cases, six executions of the actual cleanup blocks against
PowerShell doubles, strict approval/source-hash/context tests and parser/C#
compiler-only checks. Python 3.13.7, Ruff, generated-doc consistency, all seven
lock hashes and both primary/saved-checkout cleanliness were verified. No
native constructor/method, key/certificate creation, signing or CI ran here.

Tests use clearly labelled synthetic bytes, not release artifacts or native
signatures. Saved Python 3.13.7 ran the preflight, existing unsigned-packaging and
cloud-dev contract suites: **132 passed, 1 skipped** (real Windows DPAPI on Linux).
The independent reviewer reran the **61 initial preflight tests**, all passed, and
reviewed the handoff. This continuation adds synthetic approval/provenance,
current-source/pass/raw-Gate, timestamp-attempt and cleanup/publication tests;
the independent focused rerun passed **227 tests**. Broader focused validation
passed **340 tests**, with four native Windows-only skips and one deselection:
`test_quality_lane_contract_is_shared_by_local_and_ci` has a pre-existing
assertion mismatch with `gate_* and not performance_experiment`; the lane
implementation is byte-identical to d9098f39 and this work did not alter that
behavior or assertion. Final JUnit is `/tmp/costflow-prepared-signing-final.xml`.
PowerShell 7.5.4 parser-only checks covered the two scripts and fourteen public
workflow blocks; independent embedded-C# compilation also passed on Linux;
no helper/native method was invoked. The public portable parser archive matched
Microsoft's release SHA256 `1fd7983fe56ca9e6233f126925edb24bf6b6b33e356b69996d925c4db94e2fef`.
Neither parsing nor compilation proves Windows provider/timestamp behavior.
Ruff, compilation, generated documentation consistency,
and seven input/lock byte hashes passed; saved e7a82530 remains clean. Local JUnit
and portable parser output are ordinary evidence with seven-day retention under
the existing lifecycle rules. The completion response records
the immutable preparation commit/tree and remote readback. No full product/native Windows Gate was
run here; zero-spend CI, real key cleanup, native signing/timestamps/trust, final
packaging and promotion rehearsals remain blocked until the exact approvals above.

Only the ordinary preparation branch may be published, after checking current
push filters. Do not create a PR (it triggers CI), move main/integration, create a
tag/release or dispatch a workflow. Preserve worktree evidence; archive/retire the
task worktree after the handoff is accepted under the existing lifecycle contract.

The cleanup-ownership repair starts from integration commit
`8c296aa699e68384e45be5f5a99565cf4d70fe4e`, tree
`b1a4141c4af525e80518a174f305d9cee585b6ec`, following its status finding at
`docs/CLOUD_FULL_PLAN_STATUS.md:1196`. Offline tests compile and execute the
production C# owner against injected fake APIs. They cover collision/error
outputs, uncertain partial mutation, export-policy/finalize failure, store-add
failure, identity/readback failure, deletion errors, repeated cleanup, abrupt
termination without cleanup, actual PowerShell pipeline Stop after import/add,
and existing-file preservation. No native API, private material, certificate or
signing tool is invoked by these tests. Independent focused validation passed
**267 tests**, including **33 ownership/file cases**. Broader offline validation
passed **443 tests**, with the same four Windows-only skips and the known
pre-existing quality-lane assertion deselection above; JUnit is
`/tmp/costflow-signing-cleanup-final.xml` (ordinary seven-day evidence).
Ruff, Python syntax, PowerShell AST/C# compilation, generated-doc consistency,
all seven locked input hashes and saved-checkout cleanliness passed. The native pre-activation blocker remains
until the owner separately authorizes and accepts Windows rehearsal on the exact
repaired implementation; Linux fake-API checks cannot qualify real CNG/store
behavior, secure custody or trust. Both workflow gates and all approval/policy
activation flags remain disabled. Integration/status owners must use the final
repair commit/tree and validation readback, not the earlier implementation SHA.
The API contracts are documented by Microsoft:
[no-overwrite key import](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptimportkey),
[key-handle deletion](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptdeletekey),
[new-only certificate add](https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certaddcertificatecontexttostore),
and [consuming certificate-context deletion](https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certdeletecertificatefromstore).
