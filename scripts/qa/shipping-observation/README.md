# Shipping observation QA handoff

本目录是唯一可迁移的 QA 准备入口。它随 CostFlow 普通开发源分支发布，位于 `.github/workflows` 之外，不会成为 CostFlow Actions 入口。当前状态是 **prepared / uninstalled / untriggered / unqualified**。此说明不授予安装、tag 创建或 Actions 执行权限。

| 材料 | 仓库相对路径 |
| --- | --- |
| Signing 单 job 模板 | `scripts/qa/shipping-observation/signing-shipping-observed-unqualified.yml` |
| 冻结输入、限制、安装顺序和 owner 回读字段 | `scripts/qa/shipping-observation/install-plan.json` |
| 原始 owner binding，保持单一副本 | `scripts/cloud_windows_payload_qa_binding.json` |
| 原始 Velopack 工具锁 | `scripts/cloud_velopack_tool_lock.json` |
| 诊断与安全回执校验 CLI | `scripts/cloud_windows_acceptance.py` |
| 精确既有资产读取 CLI | `scripts/cloud_release_assets.py` |

模板继续执行已独立审核的控制代码 commit `5c1c39829b0bcccc5cdd1aa2964880e4d7626350` / tree `8956f45f03378b947676b116bc26452f89c4d7c7`。本材料所在的后续 commit 仅发布可迁移材料，不自动重锁控制代码。任意 checkout 路径均可读取本目录；执行只使用 GitHub 的冻结仓库 ref 和 hosted runner 自有 `RUNNER_TEMP`。

## C 安装前需要的单次 owner 回读

本任务对 Signing 的必要 `.github/workflows` 读取曾返回 404，实际文件名与 SourceRead secret 名称未知。不要猜测文件名，或把 404 当成无旧触发器。请使用 owner **已经可用的 gh 身份**收集下面一个包；403/404 只回状态，不换 token、不扩 scope。

1. `justintanghx/CostFlow-Signing` 当前默认分支的 commit/tree，以及 C 拟安装 QA 的既有基线 commit/tree；若相同只读一次。C 同时明确拟安装的 ref/branch 名称及是否新建；如果只创建无 ref 更新的 commit 对象，也明确声明该模式。这个名称/模式使用同一批 YAML 审核，不需要 secret 值或新权限。默认分支需要单独冻结，因为 `workflow_run` 下游入口在默认分支。[事件规则](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run)。
2. 两个冻结 commit 内全部 `.github/workflows/*.yml` 和 `*.yaml`：清单、Git blob SHA、原始 UTF-8 SHA256，以及供 C 检查的内容。保留 `name`、全部 `on`、job `if`/`uses`、permissions、environment 和 secret **引用名称**；disabled 或带 false guard 的文件也纳入清单。再取一次 Actions workflow 清单的 `id/path/state`，分页完整。
3. 仅当某入口可能匹配新 tag `qa-shipping-observed-unqualified-20261006-v1` 或新 workflow 名称 `CostFlow shipping observed unqualified` 时，补齐它直接可达的本地 reusable workflow、composite 的 `action.yml`/`action.yaml`、分派脚本；远端 reusable 只有无法排除匹配时才按其冻结引用读取。不读取 PFX、Root、凭证、数据库、生产配置或历史 job 日志。
4. 确认已经存在的 CostFlow SourceRead secret **准确名称**，以及它能否以现有 repository/共享 organization 范围供本 QA job 使用，且不选择任何 job environment。无需 secret 值、token、encrypted_value、PFX password、Root 材料；无需新 secret 或新权限。若只在签名/生产 environment 可用，回报阻断，不给 QA 绑定该 environment。

在任何 Signing 安装写入前，C 先用该批 YAML 排除**安装 ref 的 branch push、路径过滤、新建 branch 的 create 事件及其递归 workflow_run**触发旧签名、发布、生产或资源 workflow；不能等安装提交已写入后才查。随后 C 同时核查新 tag 的 `push` 与 `create` 事件，包括 `ref_type`/job guard；新建 tag 不能只检查 `push.tags`。从 QA workflow 名称以及所有可能匹配 tag create/push 的入口，递归追踪全部可达 `workflow_run` 名称与通配匹配，覆盖 `requested`、`in_progress`、`completed` 类型和 branch/job 条件；不允许触发旧签名、发布或生产入口。`workflow_call` 和分派步骤沿所有可达链检查；动态条件、远端引用或递归去向无法解析则保留阻断，不按安全推定。当前缺失的具体 Signing 文件名由这一次目录清单确定，无需逐个文件再人工交接。

以下是 owner 一批回读的 GET/名称查询模板。将 `C_EXISTING_BASE_SHA` 填为 C 拟安装的已有基线 SHA；若尚未选择，可先用默认分支快照完成读取，但应在返回包中明确基线尚未选定，不能据此安装。内容只在 owner/C 授权边界内审阅；若 YAML 内出现明文凭证，交回前去除该值、保留字段名/调用关系和原始文件 hash。

```powershell
$ErrorActionPreference = 'Stop'
$qaRepo = 'justintanghx/CostFlow-Signing'
$defaultBranch = gh api "repos/$qaRepo" --jq '.default_branch'
if ($LASTEXITCODE -ne 0) { throw 'Existing owner repository read failed' }
$defaultSha = gh api "repos/$qaRepo/git/ref/heads/$defaultBranch" --jq '.object.sha'
if ($LASTEXITCODE -ne 0) { throw 'Existing default ref read failed' }
$qaBaseSha = 'C_EXISTING_BASE_SHA'
if ($qaBaseSha -notmatch '^[0-9a-f]{40}$') { throw 'C must provide the existing installation base SHA before this batch' }
$readRefs = @($defaultSha, $qaBaseSha) | Select-Object -Unique
foreach ($sha in $readRefs) {
  gh api "repos/$qaRepo/git/commits/$sha" --jq '{sha,tree:{sha:.tree.sha}}'
  if ($LASTEXITCODE -ne 0) { throw 'Frozen Signing commit read failed' }
  $files = gh api "repos/$qaRepo/contents/.github/workflows?ref=$sha" | ConvertFrom-Json
  if ($LASTEXITCODE -ne 0) { throw 'Frozen workflow directory read failed' }
  foreach ($f in ($files | Where-Object { $_.type -eq 'file' -and $_.name -match '\.ya?ml$' })) {
    gh api "repos/$qaRepo/contents/$($f.path)?ref=$sha" --jq '{path,sha,encoding,content}'
    if ($LASTEXITCODE -ne 0) { throw 'Frozen workflow file read failed' }
  }
}
gh api --paginate "repos/$qaRepo/actions/workflows?per_page=100" --jq '.workflows | map({id,path,state})'
if ($LASTEXITCODE -ne 0) { throw 'Existing workflow inventory read failed' }
# 仅在当前 owner gh 已能读名称且 owner 尚未确认准确名称时查询：
gh secret list --repo $qaRepo --json name
if ($LASTEXITCODE -ne 0) { throw 'Existing secret-name read unavailable; return blocker without permission expansion' }
```

返回一个包即可：`read_utc/default_branch/default_commit/default_tree/intended_base_commit/intended_base_tree/intended_install_ref或无ref更新模式/installation_ref_exists/workflow_inventory/workflow_files/reachable_local_dependencies/confirmed_existing_source_read_secret_name/existing_scope/available_without_environment/read_errors`。Secret 名称列表用于 owner 选择既有 SourceRead，交回只需所确认的一个名称与范围。`gh secret list --json name` 是名称字段查询；GitHub repository secrets 列表不返回加密值。[CLI 文档](https://cli.github.com/manual/gh_secret_list)、[Secrets API](https://docs.github.com/en/rest/actions/secrets#list-repository-secrets)、[workflow 清单 API](https://docs.github.com/en/rest/actions/workflows#list-repository-workflows)。

## 冻结后安装顺序

1. C 校验模板 SHA256 和 `install-plan.json` 的输入 pin，先冻结实际安装 ref/branch（或明确无 ref 更新的 commit 对象模式），完成上面的**写入前安装事件**和后续新 tag/调用链独立审核；未排除安装 push/create/path 触发前不写 Signing。模板复制目标仅为 Signing 的 `.github/workflows/qa-shipping-observed-unqualified.yml`，不 checkout Signing 执行签名代码。
2. 用确认的**现有** SourceRead 名称替换模板中两处 `__C_VERIFIED_EXISTING_SOURCE_READ_SECRET__`。只改变引用名称，不建立 secret、token、scope、environment，不绑定 PFX/Root。Signing 自身 `${{ github.token }}` 只给读取步骤的 `actions:read`。
3. 父线程转交的 owner 官方资源快照为 `2026-10-06T13:09:50Z`：免费余额 541.7、billable $0、budget $0、StopUsage Yes。本观察 40 单位只预留一次；未入账保守预留 252.7 不释放，保守余量为 `541.7 -40 -252.7 =249.0`。artifact `470095595 +2097152 =472192747 B <486539264 B`，余量 14346517 B。这是父线程转交来源，当前 worker 未重读 provider 原响应；它不代表最终账单或实际本观察扣账。保留旧签名/其他预留，避免重复扣账。本记录不填充实时 admission 占位。

   **安装后再次复核时效，紧接计划 tag 前**由 owner/C 冻结新鲜总体免费 Actions 余额至少 40 单位、费用 hard stop 0、零增量预算和累计 artifact 容量。按计划内 resource admission 字段使用实际有类型数值与 UTC，替换两个 admission 占位；按 job 将收到的**完整原始 UTF-8 JSON 字节**计算 SHA256，YAML 引号转义不得改变这些字节。该证据在第一个 job 步骤不得老于 300 秒。未完成的占位必须保持阻断，模板不是执行就绪状态。
4. C 在 Signing 提交**仅专用 QA entry**，回读安装 commit、工作流 hash、旧 workflow blob 未变，重新核查该精确 target 和默认分支；如果基线漂移则先阻断。材料发布本身不安装此 entry。
5. 仅在 C 审核、资源证明和父线程单次执行批准都齐备后，才可在已审安装 commit 创建这个唯一新 tag；不重建 ref、不重跑、不 dispatch。当前本任务未做这些动作。

job 使用 Windows 2025，最多 20 分钟/40 免费单位；从首步骤开始计时，包含 checkout/setup/download。原签名账本 **13 已用 +22 保留 =35 分钟**保持原义，不占作本观察额度。累计 artifact 上限 464 MiB；只上传固定投影校验后的安全 summary，原文最多 64 KiB，上传预留不超过 2 MiB、保留 1 天，不上传二进制或 cache。

诊断 CLI 的功能结果仍为 `passed=false`/exit 1。仅专用 observed checker 可以在精确窗口绑定、其余守卫和清理无实际债务时完成观察目标；自然非零退出、安全/基础设施失败或不完整清理仍阻断。安全回执校验可以保留真实失败事实，不把失败改为成功。模板不提供窗口内容契约、无安全警告、公信任、安装器签名或正式 release 资格。

既有 signed artifact `11406935685` 的到期时间是 `2026-10-07T10:28:57Z`。超过到期时间或取得原字节失败则回报阻断；本包不重建、重签、延长留存或替代真实软件字节。全部 transport/payload/receipt/baseline/tool hash 均在安装计划和仓库原始 binding 中，保持原始 2.4.6 Setup/full 与签名目录 payload 的固定身份。
