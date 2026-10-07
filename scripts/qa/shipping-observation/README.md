# Shipping observation QA handoff

本目录保存随 CostFlow 普通开发源分支发布的固定 QA 材料，位于 `.github/workflows` 之外。当前独立 campaign 为 v10，仅准备既有背景 policy 已求值组件的安全诊断；真实 Windows 根因及源功能结果仍 unknown。v1–v9 均已消费，旧意图和不可变材料保持。本材料不授予 Signing 安装、branch 创建或 Actions 执行权限。

| 材料 | 仓库相对路径 |
| --- | --- |
| 当前静态 Signing 单 job 模板 | `scripts/qa/shipping-observation/signing-shipping-dispatch-only.yml` |
| 当前准入 policy、冻结输入与 dispatch 合同 | `scripts/qa/shipping-observation/dispatch-plan.json` |
| 当前共享客户端/runner 准入引擎 | `scripts/cloud_shipping_admission.py` |
| 同操作者本地合并校验与意图持久化入口 | `scripts/qa/shipping-observation/prepare_inputs.py` |
| 真实官方读数待填表 | `scripts/qa/shipping-observation/official-readback.pending.json` |
| 真实UI核对待填表 | `scripts/qa/shipping-observation/ui-pre-click.pending.json` |
| 历史内嵌预算模板（不再安装或执行） | `scripts/qa/shipping-observation/signing-shipping-observed-unqualified.yml` |
| 历史安装方案与 owner 回读证据 | `scripts/qa/shipping-observation/install-plan.json` |
| 原始 owner binding，单一副本 | `scripts/cloud_windows_payload_qa_binding.json` |
| 原始 Velopack 工具锁 | `scripts/cloud_velopack_tool_lock.json` |
| 诊断、安全回执校验 CLI | `scripts/cloud_windows_acceptance.py` |
| 精确既有资产读取 CLI | `scripts/cloud_release_assets.py` |

模板执行控制代码 commit `a07083f9275605bcd8255b79ded4334518ca0092` / tree `d94435214182b07e9651479b5c1716b29eff750f`。该 controls 纳入 `4c09c0d0` 的 LF checkout 修复与 `44546040` 的 Actions artifact JSON Accept 合同修复，并将资产 intake 身份固定为新的 `qa-shipping-observed-unqualified-20261007-v10`；旧 v1/v2/v3/v4/v5/v6/v7/v8/v9 branch 均在网络和输出前拒绝。controls 完整包含 `68acd28b14f438219d27017eb4775cf1c0d3cdbd` 的固定 payload_readback checkpoint/failure_code、严格 safe-summary/validator 与 stdout 投影；未知异常只有 operation-failed，不猜测真实失败原因。原始 owner binding、输入、凭证隔离、签名/功能校验、Python 3.13.7 和准入引擎字节保持。

源发布先提交 controls 身份，再提交引用其 SHA 的 branch v10 材料，避免静态模板自引用其所在提交 SHA。前向整合须保留 LF 修复、controls 身份与材料的完整 delta，不能只 cherry-pick 材料而遗漏 `.gitattributes` 或 intake 改动。材料 commit 可继续前进而不自动重锁已审 controls；目录仍是唯一 handoff，不产生第二份 runbook。


旧 v1 branch/head `52b9c6004bee521943589d52290593f2c6f4ad69` 已由唯一 UI run `37560214001` / job `112595547190` 消费：父线程实际日志确认多值 Application Source 导致 Python 启动前失败，未 checkout、未诊断、无 artifact。不得更新旧 QA branch、重试或 rerun。旧 v2 branch/head `29d7ac480976fd938a0f46882cc2f653c00a9ad7` 已由 run `37562285388` / job `112602039986` 消费：准入、checkout 和锁定 Python 已通过，但在 HTTP 前因 binding checkout 换行导致 `manifest-file/hash` 失败。旧 v3 branch/head `6e384c73003eddc0e130f7b00aaa64e54107c28d` 已由 run `37564573983` / job `112609264402` 消费：manifest/hash/source-clean 已通过，但首个 Actions artifact ZIP locator 返回 `binary-api-get/415`（3m19s），未进入 release binary 下载或 shipping observation。实际 provider 响应正文未记录，不能断言其 message；已确认旧请求的 octet-stream Accept 不符合文档示例的 Actions JSON 合同，合同差异与 415 一致。旧 v4 branch/head `4d37101d011d19b9225fe171b6732685e112ecfd` 已由 run `37567103511` 消费：Exact immutable read 成功，owner_binding pass、payload_readback blocked，pack/install/GUI 未执行，原始原因未知；仅新增940 B安全ZIP。旧 v5 branch/head `359487c56435b9bb4f6aaf6fdb11de1d5ac7a799` 已由 run `37573988089` / job `112638671153` 消费：用户回报仅首步 admission-age 失败（总13秒/job8秒），source checkout、下载及产品均未开始，0artifact。预算读数经跨浏览器/协调后才点击消耗近300秒；不再沿用该最后阶段的跨操作者流程。v1/v2/v3/v4/v5 branch、永久单次意图及证据均保留，禁止修改、重试或 rerun。本准备使用全新 v10 branch；安装、单次意图、实际保留账本与 fresh 预算必须重新核对，不释放旧预留或沿用旧 JSON/SHA。

v10 helper按用户确认保留不同 reservation ID：原已有349.7 +v9已消费保守14 =363.7；新增尚未建campaign的第二轮保守40，已有floor403.7；当前v10 this-observation40只计一次，总443.7。用户后续最多2次、各20分钟、共80免费单位/$0，executed=0；第二轮campaign/intent仍null，须另行冻结且不自动执行。原v9新40由其已消费14替换，不再次累计40。v5/v6/v7/v8及Linux已有保留不释放；这些均不是官方核实扣账。累计artifact floor470103957B，加2MiB为472201109B，小于486539264B；未推断v9产物具体bytes。旧意图及消费事实保留，实际Signing HEAD/fresh仍为空，未生成实际预算输入或意图。

v6（`qa-shipping-observed-unqualified-20261007-v6`）已由用户回报run `37579063865` / job `112654381288` 消费：准入与Exact immutable read通过；checkpoint receipt-binding / code receipt-binding-rejected，owner_binding/cleanup pass；pack/install/GUI未执行。safe summary1794 B / SHA256 `e679578e0548f5ec3caab7b98eb163596f7d6001a2d72e9a1282cd7861af30cc`；artifact `11463568950` 981 B / SHA256 `a4d66cf28634cd1e4b94ff4006465b317b9f1b4393a60ae8de14f9ac26dffb9c`。本任务没有重新取得这些blob或13receipt原字节；离线重构不是真实request/blob。v6不可更新、重试或rerun。

HTTP 合同已由 `44546040` 的207项聚焦测试覆盖，其中19项为真实 loopback HTTP；v7/v8复用该证据并补检身份/材料，不再全量重复。Actions ZIP locator 使用 JSON Accept，release binary 使用 octet-stream，redirect 仅转发 octet-stream。独审拒绝泛化输出 provider `message`：键名白名单、长度限制和删除 URL 查询不足以排除凭据回显，继续保留固定 stage/kind/status/attempt/close/cleanup 安全诊断。

历史v7纳入37个receipt拒绝谓词的固定角色诊断；历史v8只修复已确定的RB05-03 source形状不兼容。用户云浏览器只读不可变Signing commit `babb3fda020b33530317882a6459a8e2d353383e`：`scripts/cloud_fixed_signing_runtime.py` L344–350/L484–489生产normalized的`commit/tree`两字段source，`scripts/cloud_fixed_signing.py` L246–250要求exact两键、40位小写hex及request.commit匹配；`scripts/fixed_signing_runtime/source_contract.py` L539–545生成完整五字段，runtime L526–529/L846–847及`Invoke-PreparedSigning.ps1` L653–659/L706–722保留其他四角色完整profile。旧消费者把normalized与五字段整对象比较，必然RB05-03拒绝。当前仅normalized要求exact dict、exact两字段键集、exact字符串/40位小写hex和owner binding对应投影相等；readback、unsigned_manifest、request_policy、result仍完整五字段比较。其余36谓词与顺序、hash/inventory/trust/expiry/资格及安全投影保持。此证据来自用户不可变源码回读，不等于本任务取得49716 B controller并核hash，也不等于收到真实receipt。

v7（`qa-shipping-observed-unqualified-20261007-v7`）已由用户回报run `37582703968` / job `112665791927`消费：Failure Windows2m43s/总2m49s；checkpoint receipt-binding，code `receipt-binding-rb05-03-normalized_input-rejected`，owner_binding pass，后续产品未执行。summary1819 B / SHA256 `7ac349f0ab993314fd0c385b0df944c801014a71b6a55861bb3eb1ec3a576ad7`；唯一artifact `11465271679` 996 B，ZIP hash未提供，不由summary推造。旧v7不可更新、重试或rerun。

固定failure_code为 `receipt-binding-rbNN-NN-role-rejected`，13角色和receipt_set共97个允许代码；JSON仍仅checkpoint/failure_code两字段，未知只operation-failed，不输出receipt原值。v8离线按原生产者表达式构造合成对象：同一对象旧guard精确RB05-03拒绝，新guard通过receipt/inventory/假baseline preparation。210项source合同检查含各角色正例及缺键/额外键/类型/值漂移负例，104项受影响入口/谓词与33项intake通过，独审确认仅RB05-03改变。合成hash重绑定不是真实13receipt/request/blob，也未执行native/CMS/pack/安装/GUI。后续未知阶段不声称已修复或验收通过。
实际qa.main合成反例逐97组合验证safe-summary/validator/stdout及阻断，无网络/native/产品执行；未知/属性篡改/敏感原值另有负例。复用384、HTTP207及完整CRLF/原始LinuxPS证据；追加受影响checkout/准入policy/PS上传闸。历史TAG测试仍核对历史install-plan自身固定tag，当前branch独立拒绝旧tag，不隐藏阻塞测试。

首步骤按 PATH 顺序选择 hosted tool cache/Python 下一个普通 executable，明确排除 WindowsApps，随后仍由原字节准入引擎检查 Python>=3.11 和全部预算约束。source 缺失时 always 步骤仅将固定首因码与 false 资格写入 job summary，不执行产品 checker、不上传未校验产品摘要。真实 PowerShell 的合成 PATH 验证仅证明调用语义；此处Linux合成检查不构成Windows产品验收；已消费v6的真实失败事实按用户回报单独保留。

v8 真实观察（用户回报）：run `37587065078` / job `112679552442`，Windows333s/总337s Failure；payload/pack readback 已通过，baseline_for_shipping blocked、cleanup passed，后续产品阶段未执行。正常日志首个失败为 `guard.new_owner/failed`。该谓词是背景角色未许可后的 `pid in tracked`；payload 对剩余背景 roots 传空 tracked，不能据此认定权限或窗口根因。summary4200B / SHA256 `74975f347351b644ba737ac39cc079a236c758896fddbe14da13471de043a980`，唯一 artifact `11466614318` 为1505B；ZIP hash未提供。本任务未取得实际窗口/receipt/summary原blob。

v9 严格 `stage_diagnostics` 包含十二项，每行精确 checkpoint/failure_code/role/setup_exit_code/observer_failure/secondary_observer_failures 六字段。原81guard和六PE角色保持；observer_failure仅投影已有固定基础设施/观察器/child/PE/CMS/pack原因及受限数值、布尔和既有安全事实结构。父和child分开，含 guard.new_owner 的已有精确 observer_primitive；565观察器枚举、116可达preparation固定码，未知枚举固定unknown、未知数值null；未知外层异常仍operation-failed。不读取标题、路径、命令行、SID、异常正文或API body，inventory相对路径也不投影。正常失败日志、stdout、摘要及两验证器共用严格投影。工作线程先投影再传回；首因不可覆盖，清理次因最多64个去重固定投影，原cleanup计数与动作保持。pass/not-executed及预期updater观察不得藏观察器失败，失败cleanup仅原owned-forced-stop且无观察器错误才能完成观察目标；所有资格仍false。

四个既有fixture验证合格背景通过，以及 trust布尔不足、helper前台状态、baseline元数据缺失的三个固定子码在正常日志/stdout/摘要中一致分辨。12stage六类异常、敏感负例、未知/类型别名/可变receipt、工作线程及独立worker启动均定向验证并独审。它们是离线合成证据，不证明真实Windows根因、权限故障或功能通过；复用既有384、724+34、HTTP207及CRLF/PowerShell证据，未全量重跑。v8不可变controls/template/intent不改；其原summary仍按原controls解析。

v9 用户报告唯一 run `37599327693` / job `112719568160` 已消费，总402秒/job397秒；`observer_primitive=passive.role.operation`、`exception_kind=RuntimeError`、`owner_tracked=false`。这些字段不能定位真实 Windows 根因；未推断具体 artifact bytes，仅保留累计 floor470103957B。旧branch/intent不变，禁止重复执行。

v10 新增 `background_candidate`、`failed_component`、`background_property_errors`、`background_error` 四项安全投影；89个固定组件中，76个通过原验证的合成快照调用实际 policy 覆盖，13个明确为上游阻断或短路不可达。2个合成PID不一致例不是native producer资格。证据不承诺每个 helper 内层 disjunct 均独立覆盖；只记录已求值组件，不新增原生读取、不重求值跳过的条件、不放宽守卫。153实际policy/new-entry、138安全投影、35intake和4旧entry定向合同已由工作线程执行；均非真实Windows根因或源功能通过证据。

## 已完成的 owner 回读和入口选择

父线程转交的 owner 既有 gh 只读结果来自 message `msg_0710d5a26410fc3e016ac4f4fbd49887d0a490709a98e19a57` / turn `01a11158-a1e7-7193-96e2-679d164011c1`，账号 `justintanghx` / id `278867284`。Signing `main` 前后均为 `181cc0703fece4a6dbe187c068a3945497b437bc`；目录只有 `.gitattributes` 和以下两个 workflow。既有排队/运行/等待状态计数均为 0，未改 main、refs、App exclusions 或配置。

| main 中的既有入口 | ID / 状态 | owner 回报的触发行为 |
| --- | --- | --- |
| `.github/workflows/cloud-signing-fixed.yml` | 374600393 / active | 仅 workflow_dispatch；owner/attempt1/fixed-v4/workflow-SHA guard；签名 job 为旧的 30 分钟入口 |
| `.github/workflows/cloud-signing-prepared.yml` | 373900761 / active | 仅 workflow_dispatch；现有 job guard 以 false 开头 |

C 指定复用 **ID 373900761 / `.github/workflows/cloud-signing-prepared.yml`** 的既有 main 注册，在唯一独立 QA branch `qa-shipping-observed-unqualified-20261007-v10`（`refs/heads/qa-shipping-observed-unqualified-20261007-v10`）内将同一路径定义为独立的 QA job。**main 和所有旧 ref 的文件及签名 authority 不变**。模板仅声明 `workflow_dispatch`，没有 push/create/workflow_run/workflow_call 入口；网页创建 branch/提交与手动执行是独立动作；不创建 tag、PR 或 release。

GitHub 要求手动入口的文件存在于默认分支；dispatch API 接受 workflow ID 和目标 branch/tag ref。这里使用 owner/C 已确认的既有注册路径，不能把仅存在于 QA branch 的新文件名当成已注册入口，也不能 dispatch fixed ID、main 或旧签名 tag。[GitHub 事件规则](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch)、[dispatch API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)。该注册路径已经用于已消费的 v1–v9；新的 `20261007-v10` branch 尚未安装或实际 dispatch，其注册可用性与目标内容需在执行前回读。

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

历史父线程转交的 owner 官方资源快照为 `2026-10-06T13:09:50Z`：免费余额 541.7、billable $0、budget $0、StopUsage Yes。当时观察 40 单位只预留一次；当时未入账保守预留 252.7 不释放，保守余量 `541.7 -40 -252.7 =249.0`。artifact `470095595 +2097152 =472192747 B <486539264 B`，余量 14346517 B。当前 worker 未重读 provider 原响应；这不是最终账单或本观察实际扣账，不填充实时 admission 占位。保持旧预留，避免重复扣账；安装后及 dispatch 前复核。

QA job 使用 Windows 2025，最多 20 分钟/40 免费单位；首步骤计时覆盖 checkout/setup/download。原签名账本 **13 已用 +22 保留 =35 分钟**保持原义，旧 main 的 30 分钟/fixed-v4 事实不是本 QA 限制。累计 artifact 上限 464 MiB；仅上传固定投影校验后的安全 summary，原文最多 64 KiB，上传预留不超过 2 MiB，留存 1 天；无二进制上传和 cache。

原始 binding/安装计划冻结 Signing run `37449626136` / attempt 1 / artifact `11406935685`、外层/内层 transport、payload、13 份 receipt、2.4.6 Setup/full 和工具锁身份，均不重建或重签。artifact 到期 `2026-10-07T10:28:57Z`；过期或原字节获取失败则阻断，不延长留存或替代输入。

诊断 CLI 的功能结果仍为 `passed=false`/exit 1。只有专用 observed checker 可在精确窗口绑定、其余守卫及清理无实际债务时完成观察目标；自然非零退出、安全/基础设施失败或不完整清理仍阻断。安全回执可保留失败事实，不把失败改为成功。本模板不授予窗口内容契约、无安全警告、公信任、安装器签名或正式 release 资格；Linux 合同测试不算 native Windows 验收。

## 当前入口：owner 静态安装，Control 单次 dispatch

旧 `install-plan.json`、原预算内嵌模板及已发布 41792446/62812d 材料保留为历史证据。已审 996e 的 tag 版本保留为历史；当前 branch v10 不接受它的 installation binding 或 receipt。旧一体安装 `--apply` 和旧 tag `--observe-only` CLI 已在 credential/API 构造前拒绝；当前规范材料为 [dispatch-plan.json](dispatch-plan.json)、[静态模板](signing-shipping-dispatch-only.yml)、共享 [准入引擎](../../cloud_shipping_admission.py)。修改引擎或已审 policy 必须同步模板中相同字节与全部 hash，再独立审核；不能跳过冻结检查。

### 同操作者最后准入（只准备；安装和点击仍需另行明确授权）

现有v5 helper的已有意图拒绝、history=0及只读恢复合同不支持“纯准入失败后再次提交”。不能换路径伪装第一次，也不能把37573988089抹掉；v6/v7/v8/v9也已消费，当前最小独立campaign为v10，绑定精确receipt诊断controls并复用原准入引擎。

仓库交付只需六份文件：helper及两份pending表放同一目录；engine、dispatch-plan、静态模板按原仓库相对路径放在该目录的 `frozen-materials/` 下。由现有授权CostFlow connector按材料commit取原始字节并核hash；不依赖任务私有ZIP、READY或新的传输服务。两份表均无实际HEAD/fresh值，分别复制为actual表后按真实证据填写。

1. **预算刷新之前**由同一操作者完成源/template/checker哈希、实际HEAD/main/旧refs、唯一父/完整diff、目标history/active=0、表单空inputs、唯一操作者与观察权限核对。按上述六文件组装并核对冻结材料，使用会话已有Python；将新实装HEAD在helper中预填并核对后冻结其哈希。UI gate记录真实核对UTC且仍须<=300秒。运行环境、路径、账本、两份official页面与目标提交表单全部预置；此阶段不启动finance窗口。
2. 保持同一已授权云端浏览器/terminal会话。**最后**刷新official usage和budget；`checked_utc`保留两项实际读数中较早时间，不填生成时间，不搬旧余额。输入真实余额/费用/StopUsage与完整账本后，由这一个操作者直接调用已准备的`prepare-once`，无需再把读数交给另一个线程/B操作者。
3. `python prepare_inputs.py prepare-once official-readback.actual.json ui-pre-click.actual.json` 使用原引擎校验原300秒policy、生成单行JSON/SHA，调用原exclusive intent/fsync/readback并再校验；只有这些全部通过才一次输出两个input字段。更严格的本地输出窗口要求读数到输出<30秒，不改变runner300秒。
4. 同一操作者立即将两字段原样填入已打开的同一目标表单，在实际checked_utc+60秒前直接点击；期望给队列/runner首步留至少240秒。若超过60秒尚未点击、HEAD/inputs漂移或提交结果不明，停止；不改真实时间、不删除/重建意图、不自动重试。队列余量是目标，不能保证调度时延。
5. 本工具不请求API、不带credential、也不点击或宣称控制器qualified。新run唯一ID由操作者回读后另存证据；本次只准备包，actualHEAD/fresh仍为空。

先完成已发布 commit/tree 的干净 checkout、现有 Python 3.13.7 锁定环境和审核，再离线检查：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE" --dispatch-only
```

该命令不读 credential、不建 API client、不请求网络，返回 `offline_prepared=true`、`ready_for_fresh_budget=false`。离线准备不是安装、实时 Git 可读、输入注册成功或 Windows 验收证据。

owner 后续获准安装时，使用既有已登录的云浏览器 owner 会话，按以下顺序操作（无需本地 gh 或 Git 写 PAT）：

1. 安装前回读 Signing main 必须仍为 `181cc0703fece4a6dbe187c068a3945497b437bc` / tree `7e41ee01d2d6cf33d8513e2038b8bdfe5fd8d9ae`，完整 refs 中该 QA branch 和同名 tag 均不存在；保存原 refs hash。实际 workflow closure 必须只有既有两份、均仅手动触发，prepared job guard 仍为 false。确认新 branch 的既有规则允许 owner 直接提交；不改规则。
2. GitHub 仓库 Branches → New branch，Source 选择刚验证的 main，名称精确为 `qa-shipping-observed-unqualified-20261007-v10`。这是唯一新 ref，不能另建安装分支。
3. 切换到该 QA branch，编辑 `.github/workflows/cloud-signing-prepared.yml`，粘贴当前静态模板完整原始字节，选择 Commit directly to 当前 QA branch，提交一次即停止。不要点击 Create pull request，不创建 tag/release，不提交 main。
4. Control 以 Signing Contents read 实时回读 installed commit/tree/blob、完整 refs。提交必须且只能有原 base 一个 parent；除 prepared path 和祖先 tree 外，其余路径/hash/mode 完全相等。workflow blob 必须逐字节等于模板；QA branch object type 为 commit 且 SHA 为该安装提交；同名 tag 一律拒绝。任何漂移先阻断，不自动补提交或重建 ref。
5. 填写下述无秘密 installation binding；安装及 readback 全部完成后才取得 fresh 官方预算，随后按另行授权发出唯一 dispatch。网页创建/提交本身不执行 QA。[网页 branch](https://docs.github.com/en/pull-requests/how-tos/commit-changes/managing-branches-within-your-repository)、[网页编辑提交](https://docs.github.com/en/repositories/working-with-files/managing-files/editing-files)。

installation binding 精确字段为 `schema=costflow.shipping_observation_installation.v2`、`repository=justintanghx/CostFlow-Signing`、`workflow_id=373900761`、`ref_type=branch`、`ref_name=qa-shipping-observed-unqualified-20261007-v10`、`ref=refs/heads/qa-shipping-observed-unqualified-20261007-v10`、精确 `base_commit/base_tree/source_commit/source_tree/template_sha256`、`owner_reviewed=true`、实际 `installed_commit/installed_tree/installed_blob`、`old_refs_sha256` 和 `input_registration_one_attempt_approved=true`，没有 `tag` 字段。source pin 是当前材料/协调器发布 commit/tree；controls pin 是模板内另行冻结的执行代码 commit/tree。

`old_refs_sha256` 必须等于安装前原 refs，也等于安装后实时完整 refs 仅排除该 QA branch 后的 hash。映射为 `{full_ref: [object_type, object_sha]}`，使用 `sha256(json.dumps(refs_without_exact_new_qa_branch, sort_keys=True).encode("utf-8")).hexdigest()`，保留 Python 默认 `ensure_ascii=True` 和带空格 separators，禁止忽略其他 ref。批准字段仅表示 owner 同意一次尚未证明的 branch 输入注册尝试，不表示 API 已接受；main 同路径注册不改，422 则停止并保留拒绝，不重 POST。

Control 只需要 Signing Actions read/write 与 Metadata read；**实时 Git preflight 还需要 Signing Contents read**。`ReadOnlyPreflightApi` 是必需前置，GET 每次真实回读 branch/commit/tree/blob 和全 refs。CLI 沿用现有 `GITHUB_TOKEN`，不增加 secret、scope、仓库或 token；当前 Actions-only token 会在第一次 Git GET 拒绝时 fail closed，零 POST，owner 的旧 receipt 不能替代该请求。历史 2026-10-06 交接约定后续准备 Signing Contents read + Actions read/write + Metadata read 的 Control；当前 v10 材料不创建或扩权凭据，自动协调器仍必须成功实时 GET 后才可执行。代码也允许显式注入既有获准只读 adapter，但没有自动发现、换凭据或备用网络路线。正常 Bearer 值与既有 proxy 原样保留。

安装、权限与源准备完成后，owner 才取得真实新预算。v2 admission 精确包含 policy 的 15 个固定字段和 `checked_utc/fresh_free_units_remaining/artifact_existing_bytes/reservation_ledger` 四个变量；计数/bytes/分钟必须为整数，布尔必须为 JSON boolean，USD 允许有限数值 0/0.0，其余数值必须有限。拒绝重复键、额外字段、非 UTF-8、超 8KiB、来源不符和假 UTC。使用此次实际官方余量、billable $0、budget $0、StopUsage Yes；不抄历史余额、不改真实时间。

reservation ledger 的来源为 `owner-reviewed-actual-ledger`，owner 为 justintanghx，`checked_utc` 与预算相同，`basis=official-remaining-before-reservations`。每项仅含唯一 `reservation_id`、正有限 `free_units` 和 `purpose`；本 QA branch 的 campaign reservation ID 必须且只能有一项 `this-observation=40`，其他项只能为 `approved-existing-work`。本次 policy 的已有保留最低403.7是 **2026-10-07 v10 campaign 的已审约束**，不是未来余额常量；真实其他保留可增加，必须全部保留，官方剩余需覆盖实际账本总和，不再额外扣第二个 40。降低本次最低约束或换 campaign 需新的已审 policy，不能通过预算 JSON 放宽。artifact 实际 bytes 加 2MiB 不得超过 464MiB，原 signed artifact 到期时间 `2026-10-07T10:28:57Z` 不延长。QA 不请求 unsigned artifact `11387335504` 或独立 manifest artifact `11387235747`；unsigned request 身份只与 signed ZIP 内已校验的 13 receipts 比较。下载后的 payload preparation 仍检查 signed 到期，因此只提前 dispatch/下载不足，必须在到期前跨过该闸；不因 unsigned/manifest 到期重跑构建。

在明确单次执行授权下，使用 checkout 外全新、绝对、无 `..`/UNC/link 的 receipt：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE" --dispatch-only --installation "$TASK_INSTALLATION_PATH" --budget "$TASK_BUDGET_PATH" --receipt "$TASK_RECEIPT_PATH" --confirm 'DISPATCH ONE INSTALLED QA BRANCH ONCE' --apply
```

唯一 POST 固定为 ID 373900761 / 精确 QA branch，inputs 只有 `resource_admission_json/resource_admission_sha256`，JSON 精确 UTF-8 字节及 hash 只经 step env 进入首步，不做 PowerShell 脚本插值。客户端和首步使用同一份引擎/已审 policy；首次校验前不 checkout、不 setup、不下载。首步使用 runner 已有 Python >=3.11，仅执行纯标准库准入引擎，缺失则失败；产品 setup 仍固定 Python 3.13.7。客户端、实时预检之后、intent fsync 后和 runner 首步均检查真实 UTC 0–300 秒；队列等待超过窗口则失败，不能替换时间或自动重试。300 秒不包含提前完成的安装，但包含取得预算到 runner 首步的等待。

journal 的 `posts_attempted/uncertain_post` 表示持久化发送意图，不证明 POST 已发出。fsync 耗尽窗口时不发送，仍保留意图。中断或未知结果后不得再次 apply、换路径规避或删除 journal；恢复只允许同 receipt 的 GET 观察：

```bash
python scripts/cloud_shipping_observation.py --source-commit "$TASK_SOURCE_SHA" --source-tree "$TASK_SOURCE_TREE" --dispatch-only --receipt "$TASK_RECEIPT_PATH" --observe-only
```

观察仍要求实时 Git adapter，不能用旧 refs 状态伪称实时成功。200 绑定唯一 run ID；204/未知只 GET 发现，多个匹配、身份/refs 漂移、明确 HTTP 拒绝均阻断，零匹配等待到界限。固定 controls source、artifact、工具锁、目标/安全 summary 和唯一 attempt/run 判据保持；`functional_passed/formal_trust_acceptance_qualified/release_qualified` 始终 false。新测试只证明离线 adapter、输入及准入合同；没有新的Signing安装、输入注册dispatch、Windows产品验收或正式资格证据；Linux PowerShell只验证合成调用/安全上传闸。

同操作者先从本次发布不可变CostFlow源码取得六文件，按上表原仓库路径放入frozen-materials，仅helper及两pending表置于同一工作目录。先完成head/main/旧refs/zero-history等慢核对并填入真实安装HEAD、冻结工具，再最后刷新真实官方budget/usage。运行 `python prepare_inputs.py prepare-once official-readback.pending.json ui-pre-click.pending.json`，使用原fsync/readback合同输出单行JSON/SHA；目标真实读数至点击小于60秒，runner300秒及队列余量不放宽。fresh字段没有真实读数时保持null，旧意图不可重置。模板/工具均由固定CostFlow源交付，本任务不写Signing、不点击、不创建实际意图。
