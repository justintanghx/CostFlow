# Shipping observation QA handoff

本目录是唯一可迁移的 QA 准备入口，随 CostFlow 普通开发源分支发布，位于 `.github/workflows` 之外。当前为 **prepared / uninstalled / untriggered / unqualified**；本材料不授予 Signing 安装、tag 创建或 Actions 执行权限。

| 材料 | 仓库相对路径 |
| --- | --- |
| Signing 单 job 模板 | `scripts/qa/shipping-observation/signing-shipping-observed-unqualified.yml` |
| 冻结输入、限制、安装顺序和 owner 回读 | `scripts/qa/shipping-observation/install-plan.json` |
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

## C 的安装和单次手动执行边界

1. 在任何 Signing 写入前，C 确认实际安装 base commit/tree 和 ref/branch；若仅创建无 ref 更新的 commit 对象，明确该模式。使用已返回的全部 YAML（包括 disabled/false guard）、blob/hash 与 inventory，先排除安装 branch push、路径过滤、新 branch create 和递归 workflow_run，再排除新 tag 的 push/create 及 QA dispatch 后的调用链。递归涵盖名称通配和 requested/in_progress/completed，沿可达 workflow_call/composite/dispatcher 检查；动态条件无法排除则阻断。owner 已回报两个 main 文件均仅手动触发，但该事实不能替代实际安装 ref 的写入前审核或 main 漂移检查。
2. 经独立审核和安装授权后，仅把本模板的内容准备在隔离提交的 **`.github/workflows/cloud-signing-prepared.yml`**。保留 main `181cc0703fece4a6dbe187c068a3945497b437bc`、旧 refs 和其 workflow blob 不变；记录实际安装 commit、完整 workflow hash、单 job/20 分钟与全部 immutable action/source pin。未授权时只准备材料。
3. 仍有两个占位：`__C_FRESH_RESOURCE_ADMISSION_JSON__` 和 `__C_FROZEN_RESOURCE_ADMISSION_SHA256__`。由 owner/C 使用真实有类型数值与 UTC 冻结总体免费 Actions 余额至少 40 单位、费用 hard stop 0、零增量预算和累计 artifact 容量；按计划 schema 填充，按 job 收到的**完整原始 UTF-8 JSON 字节**计算 SHA256，YAML 转义不可改变这些字节。安装后、紧接手动 dispatch 前重新核查；首个 job 步骤证据年龄必须在 0–300 秒内。过期或队列延迟会阻断，不能按旧快照替代。
4. 仅在父线程另行批准安装/tag/单次执行、C 审核及资源证明齐备后，才可创建唯一新 tag 指向已审隔离提交。tag 创建不运行 QA；不得重建 ref 或改旧 ref。回读 main、旧 blob、ID 373900761 的 active/path 注册及新 tag 的精确 commit/workflow hash，任何漂移都先阻断。
5. 手动执行前查询精确 QA tag 的历史 run，要求 **0**；记录这一证据后，仅由 owner 发起一次 ID **373900761**、目标 ref **`qa-shipping-observed-unqualified-20261006-v1`**、空 inputs 的 workflow_dispatch。记录唯一 run ID，再核对 workflow_ref、workflow_sha/head_sha、attempt 1、单 job 和 20 分钟。`run_attempt==1` 本身无法防止第二次新 dispatch；因此禁止重复 dispatch、retry、rerun，或在网络结果不明时再次发送，必须先回读。此步骤的说明不构成执行授权。

本任务没有安装 Signing entry、创建 tag、dispatch、取得真实二进制、执行 Windows 或改 trust store。精确 registration/manual route 已准备，实际执行仍待上述输入与批准。

## 资源、输入和资格

父线程转交的 owner 官方资源快照为 `2026-10-06T13:09:50Z`：免费余额 541.7、billable $0、budget $0、StopUsage Yes。本观察 40 单位只预留一次；未入账保守预留 252.7 不释放，保守余量 `541.7 -40 -252.7 =249.0`。artifact `470095595 +2097152 =472192747 B <486539264 B`，余量 14346517 B。当前 worker 未重读 provider 原响应；这不是最终账单或本观察实际扣账，不填充实时 admission 占位。保持旧预留，避免重复扣账；安装后及 dispatch 前复核。

QA job 使用 Windows 2025，最多 20 分钟/40 免费单位；首步骤计时覆盖 checkout/setup/download。原签名账本 **13 已用 +22 保留 =35 分钟**保持原义，旧 main 的 30 分钟/fixed-v4 事实不是本 QA 限制。累计 artifact 上限 464 MiB；仅上传固定投影校验后的安全 summary，原文最多 64 KiB，上传预留不超过 2 MiB，留存 1 天；无二进制上传和 cache。

原始 binding/安装计划冻结 Signing run `37449626136` / attempt 1 / artifact `11406935685`、外层/内层 transport、payload、13 份 receipt、2.4.6 Setup/full 和工具锁身份，均不重建或重签。artifact 到期 `2026-10-07T10:28:57Z`；过期或原字节获取失败则阻断，不延长留存或替代输入。

诊断 CLI 的功能结果仍为 `passed=false`/exit 1。只有专用 observed checker 可在精确窗口绑定、其余守卫及清理无实际债务时完成观察目标；自然非零退出、安全/基础设施失败或不完整清理仍阻断。安全回执可保留失败事实，不把失败改为成功。本模板不授予窗口内容契约、无安全警告、公信任、安装器签名或正式 release 资格；Linux 合同测试不算 native Windows 验收。

## 可迁移的连续一次协调入口

`scripts/cloud_shipping_observation.py` 将上述已审顺序放在一次调用中；沿用原始材料 commit `41792446b23cf23bd4696b4ec96ab0a2f719d332`、模板 SHA256 `62812d141decf472030fc88c87a3e45491263cc0a9fc8346f84758c0c3135bff`，不更改原模板或安装计划字节。Signing base commit/tree 固定为 `181cc0703fece4a6dbe187c068a3945497b437bc` / `7e41ee01d2d6cf33d8513e2038b8bdfe5fd8d9ae`。该入口是源代码准备，当前没有真实 Signing 调用、tag 或 dispatch，现有云 API GET 404 阻断仍待解决。

先完成 checkout、现有锁定 Python 3.13.7 环境和独立审核，用交付中**已发布的协调代码 commit/tree**填入 `TASK_SOURCE_SHA/TASK_SOURCE_TREE`。先执行本地准备，不读 credential、不建 API client、不做网络请求：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE"
```

得到 `ready_for_fresh_budget=true` 后，再由 owner 取得真实无秘密预算 JSON。沿用 `install-plan.json.resource_admission_required_schema` 的全部字段；`checked_utc/fresh_free_units_remaining/artifact_existing_bytes` 必须来自此次真实回读。另需以下五个字段：`official_billable_usd=0`、`official_budget_usd=0`、`official_stop_usage="Yes"`、`unledgered_conservative_reserve_units_kept=252.7`、`this_observation_units_reserved_once=40`。金额允许数值 `0`/`0.0`，计数/分钟/bytes 仍须整数，布尔字段须 true；不允许附加字段、重复 key、非有限数值或秘密。不得释放 252.7 旧保守预留或重复扣 40；实际余额须覆盖两者。入口验证真实当前 UTC 的 0–300 秒年龄，不改时间，也不补造预算。JSON 仅紧凑编码以防 YAML 折叠换行，原始文件 hash 和实际注入字节 hash 分别记录。

取得单次安装/tag/dispatch 授权后，使用**现有** `GITHUB_TOKEN` Network Secret。值作为不透明 Bearer 原样交给正常 API/既有代理；不检查 token 前缀或格式、不清空 proxy、不读取 credential 文件、不建新 secret 或扩权限。指定 `TASK_BUDGET_PATH` 为真实预算文件，`TASK_RECEIPT_PATH` 为 checkout 外的**绝对、无 `..`/UNC/link、尚不存在**的文件路径，然后连续调用一次：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE" --budget "$TASK_BUDGET_PATH" --receipt "$TASK_RECEIPT_PATH" --confirm 'INSTALL ONE ISOLATED QA TAG AND DISPATCH ONCE' --apply
```

入口连续完成 owner/仓库/源身份、全部旧 refs、工作流及队列、原 artifact 的只读前置；每次 POST 前复核 source、预算年龄和旧 refs。只创建 prepared 路径 blob、基于冻结 tree 的单路径 tree、无 ref 更新的隔离 commit、唯一新 tag，再回读确认；仅向 ID 373900761 dispatch 一次，并始终观察唯一匹配的同一 run ID。当前 API 的 200 响应直接绑定 run ID；204、超时或响应不明只允许 GET 发现，零匹配等待、有多个匹配阻断，不再 POST。明确的 400/401/403/404/409/422 拒绝保持阻断并保留 HTTP 状态，即使出现匹配 run 也不能转为成功。每个 POST 的 intent 在发送前 fsync 到同一个 journal；不重试，不更新 main/旧 refs/Secrets，不重签或重新执行既有签名，不调用取消/rerun API。

fsync 完成后、实际 POST 前再次检查总截止时间和预算新鲜度。日志中的 `posts_attempted`/`uncertain_post` 记录发送意图，不证明请求已发出；若落盘期间耗尽窗口，保留该意图且不发送 POST，仍不允许恢复写链。

任一中断或不明写入结果后，**不得重新调用 apply、改 receipt 路径规避或删除 journal**。同一路径重复 apply 会在网络前拒绝。若 journal 已记录 dispatch intent，恢复仅允许下面的远端 GET 观察；它可更新本地 journal，不能发送任何 POST：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE" --receipt "$TASK_RECEIPT_PATH" --observe-only
```

在 blob/tree/commit/tag 阶段中断则停止交由 owner 回读，不自动恢复写链。跨机器继续观察须携带同一 journal；这不是分布式锁，不支持并发启动或创建第二个执行 journal。退出 0 只表示协调观察目标完成；回执的 `functional_passed/formal_trust_acceptance_qualified/release_qualified` 始终 false。真实失败、身份/refs 漂移、多个 run 或缺失 goal/safe-summary 步骤都不能成为 observed 成功。测试仅用 synthetic API/Git 对象/时钟且禁止真实 socket 连接；没有真实预算、Signed bytes、注册 dispatch 或 Windows 资格证据。
