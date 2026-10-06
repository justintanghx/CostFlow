# Shipping observation QA handoff

本目录是唯一可迁移的 QA 准备入口，随 CostFlow 普通开发源分支发布，位于 `.github/workflows` 之外。当前为 **prepared / uninstalled / untriggered / unqualified**；本材料不授予 Signing 安装、tag 创建或 Actions 执行权限。

| 材料 | 仓库相对路径 |
| --- | --- |
| 当前静态 Signing 单 job 模板 | `scripts/qa/shipping-observation/signing-shipping-dispatch-only.yml` |
| 当前准入 policy、冻结输入与 dispatch 合同 | `scripts/qa/shipping-observation/dispatch-plan.json` |
| 当前共享客户端/runner 准入引擎 | `scripts/cloud_shipping_admission.py` |
| 历史内嵌预算模板（不再安装或执行） | `scripts/qa/shipping-observation/signing-shipping-observed-unqualified.yml` |
| 历史安装方案与 owner 回读证据 | `scripts/qa/shipping-observation/install-plan.json` |
| 原始 owner binding，单一副本 | `scripts/cloud_windows_payload_qa_binding.json` |
| 原始 Velopack 工具锁 | `scripts/cloud_velopack_tool_lock.json` |
| 诊断、安全回执校验 CLI | `scripts/cloud_windows_acceptance.py` |
| 精确既有资产读取 CLI | `scripts/cloud_release_assets.py` |

模板执行控制代码 commit `ec31d0f8ba53d4a10e161c2f653523d079625637` / tree `6abeafa4b2bd95af61d44fdbf2f4d73a42c2915a`。此前 `5c1c39829b0bcccc5cdd1aa2964880e4d7626350` 的诊断控制器、输入、下载凭证隔离和安全回执控制保持不变；此次运行时代码仅将 intake 的事件校验从 push 改为精确注册路径上的手动 dispatch，并增加 owner 与有效且相等的 workflow/target SHA 校验。该窄改动已独立审核，183 项资产读取合同测试通过，均为 synthetic Linux 证据。材料 commit 可继续前进而不自动重锁控制代码；任意 checkout 路径均可使用，本目录无需任务工作区路径。

## 已完成的 owner 回读和入口选择

父线程转交的 owner 既有 gh 只读结果来自 message `msg_0710d5a26410fc3e016ac4f4fbd49887d0a490709a98e19a57` / turn `01a11158-a1e7-7193-96e2-679d164011c1`，账号 `justintanghx` / id `278867284`。Signing `main` 前后均为 `181cc0703fece4a6dbe187c068a3945497b437bc`；目录只有 `.gitattributes` 和以下两个 workflow。既有排队/运行/等待状态计数均为 0，未改 main、refs、App exclusions 或配置。

| main 中的既有入口 | ID / 状态 | owner 回报的触发行为 |
| --- | --- | --- |
| `.github/workflows/cloud-signing-fixed.yml` | 374600393 / active | 仅 workflow_dispatch；owner/attempt1/fixed-v4/workflow-SHA guard；签名 job 为旧的 30 分钟入口 |
| `.github/workflows/cloud-signing-prepared.yml` | 373900761 / active | 仅 workflow_dispatch；现有 job guard 以 false 开头 |

C 指定复用 **ID 373900761 / `.github/workflows/cloud-signing-prepared.yml`** 的既有 main 注册，在隔离的新 QA tag `qa-shipping-observed-unqualified-20261006-v1` 内将同一路径定义为独立的 QA job。**main 和所有旧 ref 的文件及签名 authority 不变**。模板仅声明 `workflow_dispatch`，没有 push/create/workflow_run/workflow_call 入口；创建 tag 与手动执行是两个独立动作。

GitHub 要求手动入口的文件存在于默认分支；dispatch API 接受 workflow ID 和目标 branch/tag ref。这里使用 owner/C 已确认的既有注册路径，不能把仅存在于 tag 的新文件名当成已注册入口，也不能 dispatch fixed ID、main 或旧签名 tag。[GitHub 事件规则](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch)、[dispatch API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)。该注册路径尚未在本任务实际 dispatch，注册可用性与目标内容需由 C 在执行前回读。

owner 已确认 repository secret **`COSTFLOW_FIXED_SOURCE_READ_TOKEN`** 存在，模板两处都使用此准确名称。QA 不引用另外两个 PFX secret，不选 job environment，不建立 token/secret，不扩 scope，不读取或输出 secret 值。Signing 自身 `${{ github.token }}` 仅用于读取步骤的 `actions:read`。本 worker 之前 connector 的目录 GET 404 是历史记录；它不再表示文件名或 SourceRead 名称未知。本 worker 未独立读取 owner 的原始 YAML、blob hash 或默认 tree，C 使用已返回的 owner 包，不需重复名称查询。

## 历史：C 的内嵌预算安装方案（已停用）

以下仅保留旧审核证据。占位填充及空 inputs dispatch 均已被下方“当前入口：owner 静态安装，Control 单次 dispatch”取代，不得按这些历史步骤安装或执行。

1. 在任何 Signing 写入前，C 确认实际安装 base commit/tree 和 ref/branch；若仅创建无 ref 更新的 commit 对象，明确该模式。使用已返回的全部 YAML（包括 disabled/false guard）、blob/hash 与 inventory，先排除安装 branch push、路径过滤、新 branch create 和递归 workflow_run，再排除新 tag 的 push/create 及 QA dispatch 后的调用链。递归涵盖名称通配和 requested/in_progress/completed，沿可达 workflow_call/composite/dispatcher 检查；动态条件无法排除则阻断。owner 已回报两个 main 文件均仅手动触发，但该事实不能替代实际安装 ref 的写入前审核或 main 漂移检查。
2. 经独立审核和安装授权后，仅把本模板的内容准备在隔离提交的 **`.github/workflows/cloud-signing-prepared.yml`**。保留 main `181cc0703fece4a6dbe187c068a3945497b437bc`、旧 refs 和其 workflow blob 不变；记录实际安装 commit、完整 workflow hash、单 job/20 分钟与全部 immutable action/source pin。未授权时只准备材料。
3. 仍有两个占位：`__C_FRESH_RESOURCE_ADMISSION_JSON__` 和 `__C_FROZEN_RESOURCE_ADMISSION_SHA256__`。由 owner/C 使用真实有类型数值与 UTC 冻结总体免费 Actions 余额至少 40 单位、费用 hard stop 0、零增量预算和累计 artifact 容量；按计划 schema 填充，按 job 收到的**完整原始 UTF-8 JSON 字节**计算 SHA256，YAML 转义不可改变这些字节。安装后、紧接手动 dispatch 前重新核查；首个 job 步骤证据年龄必须在 0–300 秒内。过期或队列延迟会阻断，不能按旧快照替代。
4. 仅在父线程另行批准安装/tag/单次执行、C 审核及资源证明齐备后，才可创建唯一新 tag 指向已审隔离提交。tag 创建不运行 QA；不得重建 ref 或改旧 ref。回读 main、旧 blob、ID 373900761 的 active/path 注册及新 tag 的精确 commit/workflow hash，任何漂移都先阻断。
5. 手动执行前查询精确 QA tag 的历史 run，要求 **0**；记录这一证据后，仅由 owner 发起一次 ID **373900761**、目标 ref **`qa-shipping-observed-unqualified-20261006-v1`**、空 inputs 的 workflow_dispatch。记录唯一 run ID，再核对 workflow_ref、workflow_sha/head_sha、attempt 1、单 job 和 20 分钟。`run_attempt==1` 本身无法防止第二次新 dispatch；因此禁止重复 dispatch、retry、rerun，或在网络结果不明时再次发送，必须先回读。此步骤的说明不构成执行授权。

本任务没有安装 Signing entry、创建 tag、dispatch、取得真实二进制、执行 Windows 或改 trust store。精确 registration/manual route 已准备，实际执行仍待上述输入与批准。

## 资源、输入和资格（历史快照；当前准入使用新鲜账本）

父线程转交的 owner 官方资源快照为 `2026-10-06T13:09:50Z`：免费余额 541.7、billable $0、budget $0、StopUsage Yes。本观察 40 单位只预留一次；未入账保守预留 252.7 不释放，保守余量 `541.7 -40 -252.7 =249.0`。artifact `470095595 +2097152 =472192747 B <486539264 B`，余量 14346517 B。当前 worker 未重读 provider 原响应；这不是最终账单或本观察实际扣账，不填充实时 admission 占位。保持旧预留，避免重复扣账；安装后及 dispatch 前复核。

QA job 使用 Windows 2025，最多 20 分钟/40 免费单位；首步骤计时覆盖 checkout/setup/download。原签名账本 **13 已用 +22 保留 =35 分钟**保持原义，旧 main 的 30 分钟/fixed-v4 事实不是本 QA 限制。累计 artifact 上限 464 MiB；仅上传固定投影校验后的安全 summary，原文最多 64 KiB，上传预留不超过 2 MiB，留存 1 天；无二进制上传和 cache。

原始 binding/安装计划冻结 Signing run `37449626136` / attempt 1 / artifact `11406935685`、外层/内层 transport、payload、13 份 receipt、2.4.6 Setup/full 和工具锁身份，均不重建或重签。artifact 到期 `2026-10-07T10:28:57Z`；过期或原字节获取失败则阻断，不延长留存或替代输入。

诊断 CLI 的功能结果仍为 `passed=false`/exit 1。只有专用 observed checker 可在精确窗口绑定、其余守卫及清理无实际债务时完成观察目标；自然非零退出、安全/基础设施失败或不完整清理仍阻断。安全回执可保留失败事实，不把失败改为成功。本模板不授予窗口内容契约、无安全警告、公信任、安装器签名或正式 release 资格；Linux 合同测试不算 native Windows 验收。

## 当前入口：owner 静态安装，Control 单次 dispatch

旧 `install-plan.json`、原预算内嵌模板及已发布 41792446/62812d 材料保留为历史证据。旧一体安装 `--apply` 已在 credential/API 构造前拒绝；当前规范材料为 [dispatch-plan.json](dispatch-plan.json)、[静态模板](signing-shipping-dispatch-only.yml)、共享 [准入引擎](../../cloud_shipping_admission.py)。修改引擎或已审 policy 必须同步模板中相同字节与全部 hash，再独立审核；不能跳过冻结检查。

先完成已发布 commit/tree 的干净 checkout、现有 Python 3.13.7 锁定环境和审核，再离线检查：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE" --dispatch-only
```

该命令不读 credential、不建 API client、不请求网络，返回 `offline_prepared=true`、`ready_for_fresh_budget=false`。离线准备不是安装、实时 Git 可读、输入注册成功或 Windows 验收证据。

owner 后续获准安装时，在既有云浏览器权限下，从 Signing base `181cc0703fece4a6dbe187c068a3945497b437bc` / tree `7e41ee01d2d6cf33d8513e2038b8bdfe5fd8d9ae` 创建隔离提交，仅把静态模板的精确字节放到 `.github/workflows/cloud-signing-prepared.yml`；除祖先 tree 外，其余路径/hash/mode 不变，父提交必须仅为该 base。创建唯一 lightweight tag `qa-shipping-observed-unqualified-20261006-v1`（ref object type 必须为 commit）指向该提交，保留 main、旧 refs、Secrets、PFX、Root 和原已接受签名。不得用发布 Release 替代 tag 创建。浏览器常规提交若需要新安装分支，该新 ref 必须列入 owner 安装范围；tag 创建前记录包括该分支的全 refs，后续也必须保持它不变。协调器不创建/删除任何 Git 对象或 ref，不接收 Git 写凭据。

owner 填写无秘密 installation binding：`schema=costflow.shipping_observation_installation.v1`、`repository=justintanghx/CostFlow-Signing`、`workflow_id=373900761`、精确 `tag/base_commit/base_tree/source_commit/source_tree/template_sha256`、`owner_reviewed=true`、实际 `installed_commit/installed_tree/installed_blob`，以及 tag 创建前全 refs 的 `old_refs_sha256`：映射必须为 `{full_ref: [object_type, object_sha]}`，type 在 SHA 前，使用 `sha256(json.dumps(refs_without_new_qa_tag, sort_keys=True).encode("utf-8")).hexdigest()`，保留 Python 默认 `ensure_ascii=True` 和带空格 separators，仅排除该新 QA tag。`input_registration_one_attempt_approved=true` 仅表示 owner 明确批准一次验证尚未证明的 tag 输入注册行为，不表示 API 已接受输入。main 的既有同路径注册保留；若 API 返回 422，停止并保留拒绝，不自动改 main 或重 POST。

Control 只需要 Signing Actions read/write 与 Metadata read；**实时 Git preflight 还需要 Signing Contents read**。`ReadOnlyPreflightApi` 是必需前置，GET 每次真实回读 tag/commit/tree/blob 和全 refs。CLI 沿用现有 `GITHUB_TOKEN`，不增加 secret、scope、仓库或 token；当前 Actions-only token 会在第一次 Git GET 拒绝时 fail closed，零 POST，owner 的旧 receipt 不能替代该请求。parent 在用户确认具体权限后解决此阻塞。代码也允许显式注入既有获准只读 adapter，但没有自动发现、换凭据或备用网络路线。正常 Bearer 值与既有 proxy 原样保留。

安装、权限与源准备完成后，owner 才取得真实新预算。v2 admission 精确包含 policy 的 15 个固定字段和 `checked_utc/fresh_free_units_remaining/artifact_existing_bytes/reservation_ledger` 四个变量；计数/bytes/分钟必须为整数，布尔必须为 JSON boolean，USD 允许有限数值 0/0.0，其余数值必须有限。拒绝重复键、额外字段、非 UTF-8、超 8KiB、来源不符和假 UTC。使用此次实际官方余量、billable $0、budget $0、StopUsage Yes；不抄历史余额、不改真实时间。

reservation ledger 的来源为 `owner-reviewed-actual-ledger`，owner 为 justintanghx，`checked_utc` 与预算相同，`basis=official-remaining-before-reservations`。每项仅含唯一 `reservation_id`、正有限 `free_units` 和 `purpose`；本 tag 必须且只能有一项 `this-observation=40`，其他项只能为 `approved-existing-work`。本次 policy 的已有保留最低 252.7 是 **2026-10-06 campaign 的已审约束**，不是未来余额常量；真实其他保留可增加，必须全部保留，官方剩余需覆盖实际账本总和，不再额外扣第二个 40。降低本次最低约束或换 campaign 需新的已审 policy，不能通过预算 JSON 放宽。artifact 实际 bytes 加 2MiB 不得超过 464MiB，原 artifact 到期时间不延长。

在明确单次执行授权下，使用 checkout 外全新、绝对、无 `..`/UNC/link 的 receipt：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE" --dispatch-only --installation "$TASK_INSTALLATION_PATH" --budget "$TASK_BUDGET_PATH" --receipt "$TASK_RECEIPT_PATH" --confirm 'DISPATCH ONE INSTALLED QA TAG ONCE' --apply
```

唯一 POST 固定为 ID 373900761 / 精确 tag，inputs 只有 `resource_admission_json/resource_admission_sha256`，JSON 精确 UTF-8 字节及 hash 只经 step env 进入首步，不做 PowerShell 脚本插值。客户端和首步使用同一份引擎/已审 policy；首次校验前不 checkout、不 setup、不下载。首步使用 runner 已有 Python >=3.11，仅执行纯标准库准入引擎，缺失则失败；产品 setup 仍固定 Python 3.13.7。客户端、实时预检之后、intent fsync 后和 runner 首步均检查真实 UTC 0–300 秒；队列等待超过窗口则失败，不能替换时间或自动重试。300 秒不包含提前完成的安装，但包含取得预算到 runner 首步的等待。

journal 的 `posts_attempted/uncertain_post` 表示持久化发送意图，不证明 POST 已发出。fsync 耗尽窗口时不发送，仍保留意图。中断或未知结果后不得再次 apply、换路径规避或删除 journal；恢复只允许同 receipt 的 GET 观察：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE" --dispatch-only --receipt "$TASK_RECEIPT_PATH" --observe-only
```

观察仍要求实时 Git adapter，不能用旧 refs 状态伪称实时成功。200 绑定唯一 run ID；204/未知只 GET 发现，多个匹配、身份/refs 漂移、明确 HTTP 拒绝均阻断，零匹配等待到界限。固定 controls source、artifact、工具锁、目标/安全 summary 和唯一 attempt/run 判据保持；`functional_passed/formal_trust_acceptance_qualified/release_qualified` 始终 false。新测试只证明离线 adapter、输入及准入合同；没有真实安装、输入注册 dispatch、Windows/PowerShell 入口或正式资格证据。
