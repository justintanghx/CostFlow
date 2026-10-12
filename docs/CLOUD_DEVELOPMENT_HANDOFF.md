# 云端开发交接 — 当前入口 2026-10-10

<a id="current-cloud-entry-20261009"></a>
<a id="当前启动入口与独立验收边界"></a>

## 当前已接受组件与冻结来源

已接受结果分别绑定下列实跑来源。2026-10-10 状态后继纳入父任务已接受的
原生 consumer 实跑记录；本次文档任务只读核验元数据并做 Linux 静态检查，
**没有发起新的 Actions、native、Staging 或完整云链实跑**。
默认 plan-only 和每轮显式执行授权仍有效，历史结果不授权重跑或扩大范围。

| 已接受范围 | 实跑 commit / tree | 终态与边界 |
| --- | --- | --- |
| Linux Business API、Admin、AI Gateway 三组件入口 | `190bb42ba0cfc4a46ab95ca20197cbb31746f349` / `6e6c8d6e5c3eb37cd4c8c5bd75cc74dca5a6dfc2` | 正式入口三组件通过、清理通过；AI 仅 pin/pip/import，未在此轮启动 AI lifespan 或 PG |
| 隔离 Linux AI/PG 功能入口 | `cda0fff0bbd49599e67908735289e5cf6cf708bf` / `cdffda97b4050d3e28aa190c5d85f7673d4f0c38` | 正常新镜像构建、0.2CPU 输入检查及 AI1CPU/PG1CPU 正式入口通过；仅该精确来源的隔离组件验收 |
| 十服务临时 Staging | S=`a8e49b8d3d0f79d2ce1b5a0d64c80147a5f747a0` / tree=`2ffce31f84ebc2cfd0b2943e775813423b86a452`；K=`58becaff214cc3f5a471b6863f024e14bbf8a724` | 唯一 run37961551103 **有限验收通过**；runtime/总清理完成，无生产调用；不覆盖新 Windows 准备改造、真实签名、安装升级或生产恢复 |
| 独立 Windows wrapper 前置 | `048f00a4c1235cc625620f41767d5d135aa4b34d` / `3089bbd17c2107c06e3b9059919a725c7a00a331` | run37977065881 attempt1 七项全过、零 skip；仅原子发布/Job 后代清理资格，不外推到 4e 整合、签名、Full Setup、完整 CI 或生产 |
| 独立合成加密 PG 恢复 | `6bb7734d24339a4f22133c8e89da57db2362c6d7` / `19fca0fba9637833f5110243075efb75c3bc5efd` | run37986034913 attempt1 八阶段通过、两个自有 PG 集群清理完成；仅临时合成密钥/rclone 本地模拟远端/真实隔离 PG 贯通，真实备份恢复 qualification 仍 false，不外推到整合来源 |
| 独立原生 Inno 工具 | `4f4aec62417c92d3ef4c4030d32f13b666b32e11` / `068069d9b108af4f72c6c6431a7aa186f4adfd4f` | run38000991945 attempt1 成功、总96秒；父任务摘要来源干净/209清理，仅工具资格；不覆盖 operational consumer、Full Setup、签名或安装升级 |
| 固定公开输入的原生 Inno 共享解包体 | `86f03d7541251eb497549eebf4a92764b2d4e535` / `9d8eac507dbd92efa1108c79960aec03bdd5fd26` | run38010785140 attempt1 成功；外层 `fixed_public_shared_extraction_body` 范围通过，95文件/15,554,931字节精确读回，108文件清理；CLI、生产 lock admission、Full Setup、签名、安装升级仍未取得资格 |

## 固定只读 Linux query-only 入口 — 2026-10-12

[已有标准入口及验收边界](TLS_QUERY_ONLY_RECOVERY_ENTRY.md#qualification-and-platform-boundary)
记录父任务转交的实际通过结果：控制来源 `0e3dd7cddfe95e272ab8e58ef67f80022b5165a8` /
tree `46c73ac465f32b5853a3605a95a7790456ef5300`；默认 plan 网络调用0，显式入口仅固定 Describe 查询，Invoke/远端写入/custody 写入0。
[转交摘要](rehearsal/tls-fixed-diagnostics-20261012/query-only-entry-acceptance-summary/forwarded-summary.json)与
[完整非秘密入口输出](rehearsal/tls-fixed-diagnostics-20261012/query-only-entry-acceptance-summary/entry-result.forwarded.json)
已归档；原始完整收据未由归档任务取得或重算哈希。仅接受复用已有源码/custody cache 的固定只读入口：历史报告 `report_qualified=false`，不代表新鲜 TLS 观测或全空缓存重建。平台自动 Install/Start 接线与部署权限仍未完成，不外推到完整云链、产品发布或生产资格；本次索引更新不执行查询或恢复。

## 当前原生 consumer 记录与下一段实包缺口 — 2026-10-10

[run38010785140](https://github.com/justintanghx/CostFlow/actions/runs/38010785140)
的外层报告只接受 `fixed_public_shared_extraction_body`：
`native_consumer_qualified/shared_extraction_body_qualified/checks_passed=true`。
reader 单次调用绑定 SHA-256
`4da678ffcb0d584ca5c45dc1fd18b1f842e2bfbaad4661c6b9602bfa7e23ce58`；
反斜杠 listing、精确内容及外层清理通过。内层阶段报告在外层清理前保留的 false
不应被改写，也不应被读成外层终态失败。总运行112秒、job107秒、诊断4.755秒。

本次只读核实 GitHub run/job/artifact 与源/tree；原 Library
`libfile_3ddbf989ec78819184936f125d1e877d` 保留1584字节 ZIP，API摘要
`edefea63cd3a29b25bcc87a113aea85bddf5dcf8c62d6a22f012fa543ad7eea7`。
一次受支持下载失败，未声称本任务独立复验 ZIP 正文；内容/来源干净/108清理
按父任务已接受报告记录。精确证据和计费边界见
[本次状态](CLOUD_FULL_PLAN_STATUS.md#accepted-native-inno-consumer-38010785140)。

此文档后继建立在集成 `f6c6ca48d3b56c0ddae87adc27d62d278a13490d`，tree
`e189b04804aa9c763a10f2b99e51df153ca9ee13`，没有合入86来源的诊断实现或 workflow。
集成 reader 的755a摘要与实跑4da摘要不同，不能把实跑资格外推到整合CLI/生产路径。

下一段最小真实发行物构建仍是既有 CostFlow build/self-test → 单次未签名 Velopack
pack → full/portable/Setup 精确读回 → 有界真实包留存及清理。历史 run37156911118
已走过构建/打包，但上传仅保留 payload/源码/provenance，安装器字节未留存且独立
artifact 读回未完成。Linux 已生成源绑定的 disabled packet；实际 Windows 构建、
当前候选真实 payload、包留存修复和新的独立执行授权仍有缺口。具体文件、验收终点、
既有限额与激活 gate 见[下一阶段准备记录](signing-owner-approval/full-setup-import-20261009/native-consumer-status-20261010/README.md)。

## 当前安全 lint 整合与工具验收边界 — 2026-10-09

在远端回读确认 `797fbd798233ff67c6cd4cda71cdcb318aaacae9` 后，仅普通快进已独审接受的
`4a4ddf50365abb43b3216b183e357b25a8b609ef`，tree
`49a0f1276acd990dbb8b6126d22ae9ff64f999fd`。14 个 Python 文件的狭窄等价修复保持
原注解/导入、运行时别名、Enum、ProjectMatch 导出及 FormulaError 原异常链；
生成 SYMBOLS 保持已核验字节。只清除23项全量lint，**全量 Ruff 仍1955项、退出1**；
base095增量592→568、新增0。安全来源208项及2项subtests通过，13模块608对象元数据
比较一致；这不是完整产品或 Windows 验收。最终文档后继来源及离线检查由任务回执绑定。

广泛改造 `e8adfc33…` 原准备了1728项减少，但反射兼容未建立，**冻结且不合入**。
安全补丁 Library `libfile_b95e3048cbf88191a7504e5f108119a9` v0、独立复核 Library
`libfile_5f9d75670b0c81919e3503e005af40e8` v0 保留证据。
详细计数、原始失败探针与边界见[安全整合状态](CLOUD_FULL_PLAN_STATUS.md#safe-lint-integration-20261009)。

原生 Inno 的 GitHub run/job/artifact 与精确4f4/tree068069已只读核实；原 Library
`libfile_c95d7cd989f88191a38f356fe84bad85` 保留1867字节 ZIP。正文读取无可读内容，
一次受支持下载失败且未重试；来源干净/209清理按父任务已接受摘要记录，未声称独立复验
ZIP字节。该4f4结果仅工具资格；上方86实跑单独接受共享解包体，operational CLI/生产
consumer 接线、Full Setup/签名/安装升级与完整云链仍待验收，
见[精确工具记录](CLOUD_FULL_PLAN_STATUS.md#accepted-native-inno-tools-38000991945)。
本任务不运行Actions、不合入工具probe或广泛注解改造、不改变main、tags或生产。

总准备集成分支 `prep/cloud-chain-integration-20261009` 在此前组件集成步骤已普通非 force 快进至
上述 cda 来源，推送时旧值 190 和远端回读均核验，其余远端引用未变化。
这次 ref 移动没有复跑或验收 cda 的完整云链，也未改变 main、PR4、tags 或 CI。

随后总准备集成分支普通合并 Windows 准备任务，整合提交为
`f8defc81a9f13bb0422fad7bc91cd62f69af8729`，tree
`ea6b2bead014dfbec109b7e154a58fe42bc7b1e0`。该准备合并及本次文档后继提交均未获得
上述 Staging 实跑资格；Staging 的原 S/K 绑定保持，生产恢复 qualification 仍为 false。

最终 AI/PG 一次执行合计 **65.44 秒**：构建/输入入口 47.47 秒（正常构建 36.35 秒），
正式功能入口含收尾 **17.96 秒**。观察器在约 **4.05/4.11 秒**看到两个 worker 启动完成；
这是相对观察器启动的单调轮询时间，不是服务器精确发出日志的时刻。
健康与稳定 worker、完整启动/关闭、五表/六个有效 ready 索引及 owner/权限、
provider-secret 行数为零、连接归零均通过；无强杀、超时、OOM、重启或捕获截断。
四个受管容器、一个内部网络、临时目录和 81 个受管宿主进程组均已清理并回读缺失。

新 AI image 为 `sha256:d589f6fd26257c653debeb68b238cc19b2928e48cea2979b05bee5d42653f5da`，
固定 PG cache 为 `sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d`；
未复用或重标记旧 a163 AI 镜像。两次 0.2CPU 失败及同源 1CPU 对照保留，支持修正
隔离测试的资源配置；**不能证明唯一的 ping 死因或保证 CPU 容量**。
2 worker、384/768MiB、no-swap、PID、时限、数据库/生命周期/cleanup 断言保持原有约束；
ai-inputs 仍为 0.2CPU，生产业务、native/recovery 和十服务门禁未改变。

同一证据 Library 文件 `libfile_a29ab91734448191bdc5411539e45d15`，
`CostFlow-cloud-component-entry-offline-20261009.zip` 的 version14 保留完整历史。
三组件实测见 `actual-entry-190/execute/components.json`，最终 AI/PG 见
`actual-ai-functional-cda0fff0/database/ai-database.json`，集成回执见
`final-source-integration-cda0fff0/integration-receipt.json`。仅最终隔离 AI/PG 报告的
`ai_database_live_acceptance=true`；完整云链、Windows、native、release 和生产恢复尚未验收。
来源、镜像、历史准备与后续实测细节见[已有 AI README](rehearsal/ai-database-startup-preparation-20261009/README.md)。

## 十服务 Staging 实跑证据索引：2026-10-09

[唯一运行37961551103](https://github.com/justintanghx/CostFlow/actions/runs/37961551103)
单 job6分22秒、总6分27秒。十服务双快照正常、OOM/restart0；15项认证/会话、
管理操作及拒绝、SQL/provider金额50.00一致、TLS1.2/1.3及staging retention通过。
`runtime.cleanup_complete=true`、总清理complete；65个自有镜像清理、6个原有镜像保留。
摘要两条命令returncode1的原因未核实，终态清理无错误不能推出所有中间命令成功；
GitHub临时VM最终销毁未直接观察。16:55UTC账户1867.3/2000分钟、剩132.7，
相较前次增加7分钟，应付0美元；仅账户级观测，不是逐任务计费证明或重跑授权。

Library证据 `libfile_e42babac109881919cebd24797e4c777`，
`ten-service-cloud-summary-37961551103.zip`，5286字节，提供的SHA-256
`37271081b545e409037d4e5bb046a4276c690bddcac715a57c84f6b365a7b801`。
本轮只读确认Library名称/大小；受支持下载一次失败，未重试，未重新核验ZIP字节/哈希。
记录依据已提供的实跑摘要。通过范围与仍待真实输入的事项见
[当前有限验收与边界](CLOUD_FULL_PLAN_STATUS.md#latest-ten-service-staging-20261009)。
旧Library上传失败记录保留；本次不运行测试、不修改实现、不执行Actions或签名。

<a id="synthetic-encrypted-restore-37986034913"></a>

## 合成加密 PostgreSQL 恢复实跑索引：2026-10-09

[唯一运行37986034913](https://github.com/justintanghx/CostFlow/actions/runs/37986034913)
attempt1、workflow `375069873`、单 job `114008151578` 成功；总54秒，父任务记录
job50秒。精确来源为上表6bb commit/tree；原 headroom、固定工具/镜像、两个隔离
PG 集群、真实 dump、既有加密复制、核验下载/解密、保留 owner/ACL 的实际恢复及
独立 oracle 八阶段全通过。三行总金额25.00、逐行10.25/20.50/-5.75、两索引、
`probe_owner`、SELECT允许/INSERT拒绝均匹配。

`synthetic_encrypted_restore_qualified=true`；`cleanup.complete=true`、
`owned_clusters=2`、`ephemeral_material_retained=false`；来源前后干净，
`production_touched=false`，**`real_backup_restore_qualified=false`**。
原容器环境 `fresh_cluster:hidden_memory_ancestors` 失败保留，未放宽门禁或重试该环境。
本轮成功仅绑定 hosted 上的精确6bb来源和合成范围。

Library `libfile_9b0cbe65da2c8191959049e03291f979` 保存2199字节完整安全摘要；
ZIP1208字节、摘要和ZIP SHA、八阶段、历史失败及验收边界见
[已接受合成贯通记录](CLOUD_FULL_PLAN_STATUS.md#accepted-synthetic-encrypted-restore-37986034913)。
本次只读核对完整 Library 摘要和 GitHub run/job/artifact 元数据，不重新下载或核验
ZIP字节。20:19UTC父任务账单观测应付0；本轮精确扣量未确认，不能从54秒推算实际计费。

这次只在预期整合 `11418620385e51b38ae11ff988fbe9fca05d64ae` 上更新进度/交接索引，
不合并独立6bb的专用脚本、测试或 workflow。整合后继没有实跑资格；真实密钥 custody、
OneDrive/OAuth、完整组件 coverage、真实备份语义恢复/迁移/oracle/cleanup、完整云链
与生产恢复仍待验收。本次不重跑，不修改实现，不启动任何运行，不改 main 或标签。

## 加密备份接入准备与整合：2026-10-09

独立审查已接受 `84ec2ac2548919dc88d78502fb2f65eac446d828`，tree
`8104651d8225105ab8a8f3733d39125f17661315` 的有限接入/隔离恢复计划用途。
[既有格式的接入适配器](../scripts/encrypted_backup_restore.py) 默认本地 plan；
显式 fetch 才下载、核验密文和独立明文 SHA/大小并解密。仅复核后的 PGDMP 可进入
原 current staging plan，owner/ACL、来源、coverage 和 cleanup 门禁保持。
tar 不自动解包或映射组件，不执行真实恢复。

来源定向 **118 passed / 14.05秒**，包括完整性/格式与失败清理反例；真实 age1.3.2
加临时合成密钥/rclone 本地后端通过。095e488 增量 Ruff 覆盖122个 Python 文件、
新增诊断0。普通合并至原 `6a1e29be26773536264a70ccdfd417b080fe033c` 无冲突，
实现与测试字节不变；整合复用118项证据，只核对字节、compile/import/CLI 和 Ruff。
上方 Staging run37961551103 的原 S/K 绑定及进度记录保持。

Library `libfile_83de5778a23c8191a96047545dcd572b` version0 保存审查证据；
本地 ZIP SHA、通过范围及边界见[既有进度记录](CLOUD_FULL_PLAN_STATUS.md#encrypted-backup-intake-preparation-20261009)。
真实密钥 custody、OneDrive/OAuth 刷新、完整组件 coverage 和 PostgreSQL 语义恢复/
迁移/oracle/cleanup **在真实备份范围仍未验收**；后续独立合成贯通仅按
[37986034913精确范围](#synthetic-encrypted-restore-37986034913)接受。
本次不访问真实备份、生产或 provider，不激活恢复、
不执行 Actions，不修改原运维权限、命令或台账。

## 禁用签名合同与 wrapper 检查点整合：2026-10-09

在预期整合 HEAD `d92906d506222f604241cfb806a68e2b34af891c` 上普通合并已审查
`f0101e27284fa83256bd9f5ec661ee9bc1f38eed`；共同祖先为 `a8e49b8d…`。
无冲突、无手写代码解决；保留 Windows 当前来源/回执和 controller/application alias、
加密备份接入/恢复计划的原字节，未用旧进度文档覆盖已有 Staging 或恢复记录。
新增 V8 禁用重绑定、wrapper 调用/进程/截止时间及原子发布准备，原历史来源证据封存。
39/133/17 项通过证据随不变源码复用；仅补充八项交叉接口及静态兼容核对。
具体范围、回执和待项见[当前禁用准备状态](CLOUD_FULL_PLAN_STATUS.md#disabled-signing-wrapper-integration-20261009)。

所有合同、导入、签名和 promotion 执行授权仍为 false，未知固定安装/tag/真实 CI
与 authority pins 仍 pending。当前 Windows QA 调用仍未接入 wrapper opt-in，不能把
EXE 合同重绑或 wrapper import 准备标成完整签名通过。当时 Windows rename/Job 尚待
实测；后续独立 048 来源的有限通过见[Windows 前置实跑索引](#windows-wrapper-prerequisite-37977065881)。
vpk/原生签名、真正的 wrapper 签名及 Full Setup 签名/build/消费者链仍待实现或实测。
本整合不触发 Actions，不启用合同，不改变 main、tags、权限、凭据或生产。

## AI 与固定 PG 镜像输入入口：2026-10-09

独立准备选项 `cloud_dev.py verify-components --mode ai-inputs` 默认 plan-only，
只计划 AI Gateway 构建/无网络依赖检查与固定官方 PostgreSQL 15.8 digest 获取。
执行必须另获本轮授权，绑定独审后的精确 commit/tree，先 plan，再对同一参数加
`--execute --output <新外部目录>`；需要时沿用已批准的单 CA 指纹/说明和既有无认证
`--build-proxy-config`。该选项复用 ComponentRun、derived_recipe 与既有精确 pull：
缺失仅拉取固定官方 digest 一次（180 秒），精确 ID/platform 回读；禁止 alias/fallback。
仅构建 AI，不构建 Business/Admin，不启动 PG 或 AI lifespan；保留来源/archive/recipe、
锁/HTTPS、资源及 cleanup 门禁，未确认拉取完成仍失败。CPU 可见诊断不代表保底容量，
AI 容器实际 memory/swap/CPU 限制必须回读一致。旧三组件默认及 native 门禁不变。
准备报告中的 AI image ID 可交给同一源码的 `--mode ai-database --ai-image-id <ID>`。
单 CA/代理参数只用于输入构建；数据库选项不得携带这些参数。输入准备通过不等于
AI 临时数据库、Windows、原生或完整云链验收。上表 cda 来源的最终输入入口已实际
正常构建新 AI 镜像并通过 0.2CPU 导入检查，精确复用 PG 缓存，pull 次数为零。
本次文档收口不重建镜像或复跑该入口。

## AI 临时数据库选项：准备历史与已接受实测

在 `190bb42ba0cfc4a46ab95ca20197cbb31746f349` / tree
`6e6c8d6e5c3eb37cd4c8c5bd75cc74dca5a6dfc2` 上准备一个独立
`verify-components --mode ai-database` 选项，默认 plan-only、cached-only。
执行另需显式开关、精确源码/AI image 身份与新输出目录；沿用 ComponentRun capture
和 OwnedStack 内部网络、PG tmpfs/nonroot 及身份清理。原 network=none 三组件模式、
0.34 单 worker 规则和 GHA 十服务入口不变。新选项要求真实 0.32.1 两 worker 完整
生命周期、五表/索引/owner、无 provider-secret 行、连接释放及 owned cleanup；
最初准备阶段只做代码和离线验证，其原始回执保留；上表 cda 的后续一次授权实测
已通过独审接受，运行时仅创建隔离临时数据库与受管资源，不访问生产或运行 Actions。
独审修复使用完整 builder Env 精确匹配、PG 正式 TCP/目标库核验和 psql `\getenv`；
CPU 可见配额与 cpuset 只作容量未知诊断，不新增 1.2 CPU 余量门槛。
两容器自身 cgroup 限制必须匹配，既有时限、清理和 native 层级门禁保持不变。
新模式内存准入读取可见 cgroup 各层、主机 MemAvailable 与 Docker MemTotal 的快照，
保留 2432MiB 阈值；隐藏祖先未知，不称作完整有效余量或保证。原恢复函数不改。
190 三组件结果保留其原始来源；最终 cda AI/PG 功能验收有独立来源/镜像绑定，
两者均不绑定本次新文档 commit，也不提供完整 Windows/native/release/生产恢复资格。
详见[边界、固定镜像与历史及实际证据](rehearsal/ai-database-startup-preparation-20261009/README.md)。

## 三组件可复用入口：准备历史与 190 实测

`prep/cloud-component-entry-20261009` 基于冻结候选
`239db8047fdae317ad324297cb4cb2803c60f6bf` / tree
`0aa42f45e21557abd99f73fa80e8285434351007`，新增
[`cloud_dev.py verify-components`](../scripts/cloud_dev.py) 薄接线与
[`service_component_validation.py`](../scripts/service_component_validation.py)。
范围仅 Business API、Admin、AI Gateway 的 Linux 组件，没有完整十服务执行、PG、
AI lifespan、伪造 GitHub runner 身份、发布或部署入口。main、PR4、Actions 接线不变。

协调 agent 仍先执行下文 canonical Start、核对本轮独立 source，再调用
`verify-components --expected-commit <固定commit> --expected-tree <固定tree>`。
默认只读本地输入、OCI 绑定与 wheel closure 并打印计划，不调用 Git、Docker、网络或 API，
不创建输出目录、不自动发现 CA/代理。计划的 `source.verified=false` 表示未执行 Git 源绑定，
不能当作干净检出证明。执行必须另行显式 `--execute --output <新外部目录>`：普通 Linux
用户、既有 Docker socket 权限/资源帽、准确干净源码、缓存的官方固定 base image 和
至少 8GiB Docker 存储余量均须通过；缺失明确失败，不下载修补或扩大权限。

三服务串行构建，每次 180 秒、1GiB/1CPU；总预算 1200 秒内留 60 秒收尾。
复用既有 Git archive 路径/大小校验、受管 capture runner 与 OwnedStack 身份清理。
逐阶段写小报告，执行中的每个子进程更新有界 receipt，每流捕获最多 2MiB。
运行客户端配置为空、network=none、64 PID、cap-drop=ALL；Business/AI 为 384MiB/0.2CPU，
Admin 为 192MiB/0.1CPU，资源/挂载/代理隔离必须回读。Business/Admin 检查健康和
Uvicorn 0.34.0 单 worker CLI 收尾：TERM 要求 `-15`，INT 要求 `0`，同时要求完整关闭日志、
实际子进程回收和原进程组消失。错误、超时、强杀、截断、残留或清理失败均失败；
AI 仅 pin、pip check、import，不启动 lifespan。
classic builder 超时/取消后若不能证明 daemon 构建结束，即使已清除本任务随机 label 的
容器，cleanup gate 仍失败。镜像只留本地缓存，沿用 7 天生命周期，不成为部署载荷。

`--build-proxy-config` 只从显式给定的既有配置提取无凭据的 `proxies.default`
httpProxy/httpsProxy/noProxy，原值转交且丢弃 auths。私有配置 0600、登记路径清理，
不输出代理值；不改 DNS、镜像源或网络白名单。需要单根公共 CA 时，调用者必须取得
**本轮明确授权**，同时提供 `--trust-existing-proxy-ca --ca-file --ca-sha256 --ca-der-sha256
--ca-authorization`，说明格式 `current-task:<本轮id>:<本轮授权范围说明>`。
布尔开关、说明字符串或历史 receipt 都不自行授予授权。仓库外 CA 拒绝 symlink、私钥、
多证书与错误 PEM/DER SHA-256；默认不扩大信任，不读取全宿主信任库、不改系统 CA。
临时派生 recipe 在依赖 RUN 中使用 stock bundle 加唯一批准根、显式 pip `--cert`、trap 删除，
保留 isolated/require-hashes/only-binary/官方 PyPI，源码 Dockerfile 与锁保持原样。
classic builder 会把公共 CA 写入镜像 history，批准此模式前必须接受该可见性。
报告只留指纹、授权说明哈希及 source/archive/原 Dockerfile/派生 recipe/image 绑定，
不留证书字节、代理值、私有配置或 server 原始日志。

### 历史临时验证与 190 正式入口

此前临时验证在 `239db804… / 0aa42f45…` 完成单 CA 派生 recipe 三组件实测：
Business 构建 72.36 秒，复用同一原 image 重验健康/收尾 12.64 秒；Admin 构建 36.93 秒、
检查 15.94 秒；AI 构建 35.44 秒、pin/pip/import 4.82 秒，没有 AI lifespan。
Business/Admin 实际 TERM 均 `-15`，进程回收、进程组消失、容器清理通过。
原始失败和修正顺序保留，不能回填最早错误的 zero-exit 判断为通过。

非 secret 证据索引：Library `libfile_01268ff059ac8191b39ee25685a93846`，version **4**，
`CostFlow-three-component-single-ca-verified-20261009.zip`，1338228 字节 / 566 entries，
SHA-256 `4a0ecac62b23a03d5e51a34dd44e634eb421ed2d9ec8c4c283ee34e43ebde04a`。
不把旧证据 ZIP、CA 字节或配置搬入 Git。

**新入口最初准备阶段只做离线正反例、plan-only CLI、分区归属和四个真实 Uvicorn 子进程回归，
当时未重新运行三组件 Docker 链。** 随后上表 190 冻结来源经正式维护入口完成
真实 Linux 三组件执行，三组件及清理均通过；旧临时 runner 结果未被回填为正式入口结果。
classic builder 取消/清理与精确 image 复用约束继续有效，没有 mutable tag 捷径。
完整 native chain、Windows、恢复、生产和迁移资格未证明；AI/PG 后续验收只绑定上表 cda。
新测试整模块 Linux owner、Windows 导入前排除，四个历史 optional
skip、其他 job、270 上限、55MiB 与 1day 契约不扩大。

## 当前入口：先验证 bootstrap，再选择冻结工作源码

换电脑、AI 或云 agent 时，先读本节。协调 agent 自动取得并核验
[canonical Start 全文](https://github.com/justintanghx/CostFlow/blob/6cdc60dd7c90bd8f7f88c8952d311102d6dd5f5a/docs/cloud-environment/task-start-95fda64d-20261005/Start.md)，
在环境 Start-skill 注入不可观察时，把**完整文本**带入新任务 prompt 并执行其中完整协议。
仓库链接本身不证明新任务收到了协议；不要求用户再次粘贴命令或向环境编辑器会话发送命令。
这份协议是外置控制定义，不在本轮冻结源码树中；不要创建本地假副本或改用 latest HEAD。

| 身份 | 固定值与用途 |
| --- | --- |
| canonical Start | commit `6cdc60dd7c90bd8f7f88c8952d311102d6dd5f5a`；path `docs/cloud-environment/task-start-95fda64d-20261005/Start.md`；Git blob `cd6c093d5589406be41ea5fe3e9947305459dd81`；SHA-256 `f413b15c6c55f0fef7d8a074255917b8f857814234b0009d6d59490b9fb64b61` |
| 稳定 bootstrap application | commit `95fda64de9e06ddd31be23edcf09319dee42740a`；tree `b95947a2c40e6131159b4c882e0fb7982ac72009`；干净 detached `/workspace/CostFlow-Recovery-task-95fda64d` |
| bootstrap runtime | Python **3.13.7**；`/workspace/CostFlow-Recovery-venv-95fda64d/bin/python`；113 个当前 Linux 适用锁定依赖；pip check 通过；应用 venv 无可选 Tencent SDK |
| 外置 helper | [固定定义](https://github.com/justintanghx/CostFlow/blob/ce15e7364e4fd615b47489dc493a2904af02d3f9/scripts/cloud_environment_bootstrap.py)：commit `ce15e7364e4fd615b47489dc493a2904af02d3f9`，tree `88ca2d9e34e58d925407146f7457c4a6c685a3ce`；SHA-256 `b824b9f5a67e688dff2fce663e396f250dddeb7c3c1ea67916583f10bc5b5b1d`；执行位置 `/workspace/CostFlow-Recovery-bootstrap-b824b9f5a67e.py` |
| 固定 Install | [Install.sh](https://github.com/justintanghx/CostFlow/blob/74ba3e166dfc19c18bacaf181fc160ddd8bbb912/docs/cloud-environment/validated-95fda64d-20261005/Install.sh)：commit `74ba3e166dfc19c18bacaf181fc160ddd8bbb912`；SHA-256 `14b74e11dc39b66305f2563fef3159d27b3d92fc67bbf5e2a4b4943aa1ac42e6` |
| 本次文档修改前冻结 source | commit `cda0fff0bbd49599e67908735289e5cf6cf708bf`；tree `cdffda97b4050d3e28aa190c5d85f7673d4f0c38`；独立 docs-only 分支 `prep/cloud-handoff-component-acceptance-20261009` |

上述 Start/blob/SHA、Install SHA、helper tree/SHA 保留此前任务的核验身份；本次文档
修改前 source/tree 通过 Git 对象读取核对。bootstrap 是稳定的启动基线，**工作 source 是独立冻结候选**，
不是 bootstrap HEAD，也不自动继承历史候选、main、Windows 或生产资格。
本次文档提交形成自己的新 commit/tree，未重跑已接受组件；验收仍分别绑定上表 190/cda。
早期交接任务的 `55abd62… / 084ac7…` 和 `prep/cloud-handoff-refresh-20261009` 保留为历史身份。

### 自动启动的执行与报告

canonical Start 先记录三条专用路径的 as-found 状态：checkout、venv、helper 均不存在时，
本任务明确授权唯一一次固定 Install；三条路径全部存在时仅严格 verify，不安装。
部分存在、symlink、dirty、错误 source/helper/运行时均拒绝，原状和失败保留。
失败停止后续依赖工作；不重试、不 reset/覆盖/修依赖，不回退 e7/2c 或移动分支 HEAD，
也不为访问失败改变网络、凭据或权限。

只有 exit 0、helper 的 `status: passed` 和 doctor 成功同时满足，才继续工作。
verify 绑定实际 cwd、干净 detached commit/tree、七项依赖输入/锁、解释器和 venv 身份、
113 个适用锁定依赖、pip check 与 Tencent SDK 隔离。不要执行 application checkout
中的历史 `scripts/cloud_environment_bootstrap.py`；只执行上表 SHA 验证后的外置 helper。

早期 docs-only 交接任务实测三条路径均不存在，唯一一次初始化及严格 verify/doctor 返回 0，
因此记为 **`initialized_in_task`**。完整有效状态的后续验证才记为 `verified_existing`。
两种结果都只证明任务内准备/身份核验；都不证明平台自动执行 Install、注入 Start、
继承已发布文件系统、更新可复用环境或完成产品验收。
后续组件任务在原 boot 严格验证完整既有状态，记录 `verified_existing`。本次文档收口
复用该工作区，仅做文档校验；没有初始化、修补运行时或复跑组件。

### 已保存环境与历史定义

协调任务交接记录的已发布保存环境为 **CostFlow-Recovery**：

- config：`3115a433-67bd-4254-b7a9-a301c3e96374~asenvcfg_00391ccd87988191be40374d87d01166`
- version：`263744a6-11b3-41aa-a0d1-90e9ac171c77~cecfgver_6ac59dd48c8881a091d7e8c3c716190c`

本次文档收口没有读取平台当前配置或发布环境；上述保存身份来自协调交接，
**平台自动 Install/Start 行为仍未验证**。保存 config/version、Git 定义保存、任务内初始化
和新任务 as-found 继承是四种独立证据，不能相互替代。

[95fda Install/Start 原始归档](https://github.com/justintanghx/CostFlow/blob/74ba3e166dfc19c18bacaf181fc160ddd8bbb912/docs/cloud-environment/validated-95fda64d-20261005/README.md)
及其 `settings-pair.json` 的 `candidate_not_published` 描述该归档当时的准备状态，
原 Start SHA 为 `6fbe0bee…`，并非上表扩展任务协议的 SHA；不能把它改写为当时已发布。
仓库内 [2c 环境候选 JSON](cloud_environment_installation_settings.candidate.json) 仍为
`owner_review_only_not_installed`；[2c 候选叙述](CLOUD_FULL_PLAN_STATUS.md#bootstrap-repin-and-migration-candidate--2026-10-02)
和下文 e7 材料均是历史，不是当前启动配置。本轮原样保留这些定义和失败记录。

### 无 secret 的恢复与工作 source 选择

GitHub 保存应用源码、锁、外置 helper/Install/Start 的可核定义，云环境保存 config/version
及已发布准备状态。私密凭据继续在既有 owner 管理的 Secrets/凭据存储中；浏览器凭据、
profile 和 Windows DPAPI 留在原桌面安全边界。Git、文档、Library 证据和任务日志不保存真实
密钥、token、DSN、私有配置或生产备份字节。公开定义不能重建这些私密材料。

协调 agent 在已有授权 Git/package 访问下完成以下步骤，不依赖用户手动粘贴启动命令：

1. 从固定 commit/path 读取 canonical Start，核对 Git blob 和 SHA-256，把完整协议传给
   新任务；如环境也提供 Start，核对实际注入内容，不能仅凭环境名称推定一致。
2. 按协议记录 as-found 并运行唯一初始化或 verify。保留 stage/error 和退出码；权限或
   访问不足就停在原始失败，不扩大权限。完整 preflight 通过后才进入所选工作 source。
3. 在 bootstrap 之外的新路径建立独立仓库/工作树。先 fetch 明确的源码 commit，核对
   `commit^{tree}` 等于任务指定 tree，再 `git worktree add -b <任务分支> <新路径> <commit>`。
   记录 cwd/root/branch/HEAD/tree/dirty。早期交接任务为 `55abd62… / 084ac7…`，路径
   `/workspace/CostFlow-cloud-handoff-refresh-20261009`；本次文档任务复用已核且干净的
   `/workspace/CostFlow-CI-integration-20261008`，在上表 cda 基线新建独立文档分支，
   未创建重复 worktree。bootstrap 保持干净 detached 不作开发编辑。
4. 以后选择其他 source 时，新任务必须明确给出完整 commit **和** tree，并单独核对。
   分支仅供发现和保存，不能默默跟随 latest HEAD；保存新 docs 提交也不改变 bootstrap pin。
   早期交接核得 source 与 bootstrap 的七项依赖输入/锁及 manifest 字节相同，但运行时功能、
   系统库和完整 gate 仍需对应 source 的证据。[Linux runtime 准备](CLOUD_TEST_RUNTIME.md)
   是独立测试能力，不能冒充保存环境自动配置或稳定 bootstrap 全功能通过。
5. 按改动层选择必要检查，把完成工作普通非 force、带预期旧 SHA 检查地保存到任务分支，
   再回读远端 commit/tree/文件；保留 diff、检查结果和 Library 代码证据。旧任务/partial
   目录保留，不原地迁移。仅文档交接不启动 Actions、完整 pytest、镜像下载或生产操作。

| 锁的位置（固定 bootstrap source 下） | SHA-256 |
| --- | --- |
| [requirements/cloud-locks.json](https://github.com/justintanghx/CostFlow/blob/95fda64de9e06ddd31be23edcf09319dee42740a/requirements/cloud-locks.json) | `0cdf6ccf7022ca3345ab4d28c58c3aac7596ae4ec41f69bfc7c65c3523475f01` |
| [requirements/cloud-build.lock](https://github.com/justintanghx/CostFlow/blob/95fda64de9e06ddd31be23edcf09319dee42740a/requirements/cloud-build.lock) | `bf8824b83da90e76b9bd4854d756d08ba3e85f934ffe13ca9ae529e83d500002` |
| [requirements/cloud-dev.lock](https://github.com/justintanghx/CostFlow/blob/95fda64de9e06ddd31be23edcf09319dee42740a/requirements/cloud-dev.lock) | `f9b3e560dcd1f62a1ddde8c8f61447a1dd33944b3c9725b8a3e249fa19163477` |

### 当前验收状态与待证明事项

新 Recovery 任务已取得独审后的**受限终态**：默认 cwd 初始无有效 checkout，
默认 Python 为 **3.12.14**，三条专用路径初始均缺失。原样显式 Start 一次通过，
耗时 **257.843 秒**。冻结 cda0fff0 的独立干净 detached checkout 中，9 项依赖文件
与所用 runtime 一致；候选 doctor 与三个 plan-only 合计 **1.461513 秒**，退出码均为 0。
首次候选 clone 无 refs 的 exit128 保留为历史，随后在新的 `-2` 路径 exact fetch 成功；
这是候选源码获取的两个独立记录，**不是 Start 初始化失败后的重试**。
迁移证据 Library ID 为 `libfile_a1c115afd7248191b481515b210949af`。
受限通过只覆盖显式准备、冻结源码/依赖一致性及 doctor/plan：自动 Install/Start 注入、
保存文件继承、该新环境实际服务运行及完整迁移仍未验证，不继承原环境的组件实跑资格。

协调任务已核 Linux 分项：PG9 在 runtime3301；41 个 ABI 分项及 21 个增量分项；
合并 109 项在 `55abd62e85d675549648f01aad04a0bc2ac9d93f` 真实通过，6.43 秒。
这些是较早协调交接的源绑定结果，保留在其原来源上；本次文档任务不重复测试。
190 正式三组件与 cda 最终隔离 AI/PG 的报告已从同一 Library 归档回读，当前接受范围见本页上表。
[runtime 文档](CLOUD_TEST_RUNTIME.md) 中 October8/早期 October9 的缺库、下载、权限和
source closure 失败仍属各自检查点；后续分项结果不抹去原始失败，也不扩大资格。

| 迁移/开发验收项 | 当前状态 | 仍需真实证据 |
| --- | --- | --- |
| 固定 Git 定义与既有 bootstrap | 历史唯一初始化及后续 `verified_existing` 通过，范围仅 source/runtime | 后续任务仍须原样记录 as-found 和严格检查 |
| 已发布环境自动 Install/Start、Start 注入与文件继承 | **仍未验证；显式 Start 一次通过** | 初始三路径 absent 与任务显式初始化不能证明自动注入或保存文件继承；仍需平台行为及原始 as-found 证据，不重初始化遮盖原状 |
| 换电脑/AI 后继续指定工作 source | **冻结 cda 获取、9 依赖一致及 doctor/三个 plan-only 受限通过；完整迁移未验收** | 保留首次 clone exit128 与新 `-2` 路径 exact fetch 两个记录；新环境实际服务运行、完整门禁与迁移终点仍须独立证据 |
| Linux 已接受组件 | 上表 190 三组件与 cda 隔离 AI/PG 已接受；本次文档不复跑 | 不等于 cda 完整云链、retained full Gate、native chain 或完整 CI |
| 发布完整保留门禁 | **预算与执行范围待核对，尚未运行** | 冻结 source，核对完整保留节点/分区、平台前置、时限与可读资源/费用预算并取得当前授权；270 上限、55MiB/1day 及原始覆盖/失败/cleanup gate 不扩大 |
| 当前候选真实 Windows/完整 CI | **未验收；有独立平台前提** | 精确冻结来源、真实 Windows/runtime 前置、完整节点覆盖、DPAPI/GUI/安装升级和原始 CI/清理回执；Linux 组件及历史 Windows 结果不继承 |
| 签名与 release | **未验收；有独立载荷和 owner 前提** | 可用且来源/hash/签名可核的固定载荷、明确 owner 授权、签名门禁及部署/回滚准备；不复用过期 artifact 或把 unsigned 结果当作签名通过 |
| 生产备份/恢复/迁移/部署/回滚 | **未验证** | [既有 owner 恢复页](../deployment/server-reference/OWNER_RECOVERY_SETUP.md) 中真实私有输入、覆盖、独立 oracle 和实际终点；本任务不执行 |

这套交接减少重新找定义和粘贴命令的工作，不承诺服务器、私密凭据、AI 上下文或整机秒迁移。
本次收口只改本文件及已有 AI 启动准备 README，在独立文档准备分支保存。
文档分支回读后，仅在远端总集成仍精确 cda0fff0 时按当前授权普通非 force 快进到文档最终提交；
远端已变就停止，验收始终绑定 190/cda，不追认新文档提交。不改业务、执行脚本、测试、锁、CI、AGENTS、生产 reference、凭据、
环境发布、main、PR4 或 tags；不重建镜像或复跑已接受组件。恢复仍须既有 owner 页的
真实私有输入、覆盖、独立 oracle 和实际终点，不因文档更新取得授权或验收。

## 历史交接 — 2026-10-04 至 2026-10-06（原始材料保留）

以下“最新”“当前”“保持”和命令均属于所标历史批次，不代表 2026-10-09 的远端或启动身份。
尤其旧分支 clone/setup 不是当前 Start，不得据此选择移动 HEAD 或重跑既有资格。

2026-10-06 最新资格统一见[既有完整方案资格表](CLOUD_FULL_PLAN_STATUS.md#latest-qualification-native-ten-service-synthetic-chain)：
native 十服务 synthetic run37412719979 已通过，原 summary/安全审计已归入既有目录，停止重跑。
生产备份/恢复/迁移/部署/回滚仍待[现有 owner 恢复页](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#read-only-recovery-inventory--2026-10-06)
中的真实私有输入和实际执行终点。下列开发身份与历史批次不自动继承最新固定源码资格。

## 历史启动入口与独立验收边界 — 2026-10-04

云端开发继续推进，不以签名待批为总开关。GitHub `main` 保持
`1178b2ccca247d526ae3dd564d209f341b588ab3` / tree
`79a1d5df0d5bfd1a542adad41cdba45186e1af50`。本轮从两个开发整合 ref 的共同
`f24723401114199b5a34f500d48c3516f133a71e` / tree
`c69ff45e8037872635eb56f10f4f381451df59fe` 出发，完成 `57176e8` 的复建交付，只修复既有
`scripts/cloud_dev.py` 的运行时检查，不引入另一套安装器或编排框架。
每次任务用 Git 和 `doctor` 记录实际 checkout HEAD/tree/dirty，不把 main、
整合分支、已发布环境快照或历史原生资格当成同一身份。

已有整合祖先包含 e7、合格 synthetic signing ownership 源码/结果
`0c155cba` / `84e2fa22`、host V3 `effdf736`、host 验收文档 `3929121c`、
exact-command/read-client `098283b4` 和 fixture `77c25ac9`，无需重复拣选。
e7 后的实际改动包括有界 Git/source 预检、unsigned 字节/自检绑定、禁用的签名和
Windows 准备，以及已归档的 auth/session/restore/component 合成资格。
后续组合源码不自动继承这些固定原生源的通过资格；原回执和失败历史保留。

独立可运行入口仍为同一个 `scripts/cloud_dev.py`。在已获授权的云端 Linux
机器、Python **3.13.7** 下，从 GitHub 新建 checkout 和仓库外的新目录：

```sh
git clone --single-branch --branch cloud/cloud-chain-integration-20261002 https://github.com/justintanghx/CostFlow.git /workspace/CostFlow-task
cd /workspace/CostFlow-task
git rev-parse HEAD HEAD^{tree}
git status --porcelain
python scripts/cloud_dev.py setup --venv /workspace/CostFlow-task-venv
/workspace/CostFlow-task-venv/bin/python scripts/cloud_dev.py doctor
/workspace/CostFlow-task-venv/bin/python scripts/cloud_dev.py static
/workspace/CostFlow-task-venv/bin/python scripts/cloud_dev.py smoke --output /workspace/CostFlow-task-smoke
```

setup 继续严格校验原输入/锁 SHA、锁定构建后端，且仅为 crcmod 开放源码构建。
它现在在新解释器中执行同一个 doctor 作为安装终点。doctor 必须通过准确 Python
版本、七文件锁绑定、当前平台适用的全部锁定 distribution 版本及有界 `pip --isolated check`，
并维持可选 Tencent SDK 与应用环境隔离；失败返回非零，不能只输出缺失包然后成功。
版本检查不证明已安装包文件未被篡改；新安装的下载哈希由 setup 验证。
existing venv 和输出目录继续拒绝覆盖，所有产物都是七天缓存。

本轮验收是**干净 checkout → 全新 hash-locked setup → 严格 doctor → static →
既有 smoke**。Windows `build-unsigned` 保持真实 Windows 门禁，Linux 在创建输出前
拒绝执行。禁止把这一拒绝、Linux 离屏结果或历史 Windows build 写成当前构建通过。
最终实测身份、退出码、JUnit 和文件摘要归入
[本轮复建证据](rehearsal/cloud-rebuild-20261004/validation.json)。
实际干净检出为 `065608cf2fae3b1520f0d5d2d55d6dcf0ca8db55` / tree
`8822e92b4ef385f6b1f9933e9b7744f8fb3ea12a`，全新环境的 113 个适用锁定依赖
均匹配，安装日志有 109 次下载、零缓存命中。doctor/static 成功，smoke **308 passed**，
相关最终契约 **161 passed / 1 Windows-only DPAPI skipped**；无失败/错误。
保留一条锁定 Starlette/AnyIO 弃用警告。真实错误解释器和未准备的 3.13.7 进程均
返回 1，原 doctor 在缺包的 3.12.14 上返回 0 的证据保留。
Linux build 实际返回 1 且未创建输出；e7 原 helper 的只读 verify 返回 0。
`57176e8` 的最终交付仅补记本文和验证 JSON，复建入口运行时代码/测试字节
与上述实测提交一致；后续独立终点整合保留该结果，不再重复全量 setup/smoke。

保存的 `/workspace/CostFlow-Recovery-task-e7a82530`、runtime 和独立 helper SHA256
`7930b5796d12243d21507a3cd5565107e37927dbc6206851eec421169d9933e9` 不改。
仓库内 `cloud_environment_bootstrap.py` 仍是旧 `2c56322e` 候选，并非已发布 e7 helper；
不得拿它更新快照或启动配置。复建源码交付不会自动执行 SETUP/Republish/Start skill，
也不证明下一台机器已经继承最新准备文件。

后续只取 D `0bb8e50cf56fbae27d1b76d8dd289e560af80893` / tree
`1d4be0c0e037a81cf0a8438fd831bf13ca28a7b1` 的既有 backup 终点修正，以及
B metadata 实现 `a347e732` 和交付 `373fd13b7ea002950efbd3d2ab4238c57982dbc5`
/ tree `d7e866d2f85df81a56dcd323a7f9f120cd38dce5`。不合并 B 的 native-upgrade
准备祖先或任何 activation ref，不改变现有禁用输入。原始回执保留独立源身份；
整合只复测 legacy/encrypted backup、offline recovery audit 和 release metadata/acquisition
共享 validator 的受影响契约。当前组合不继承新的 Windows/生产原生资格。

D 的原始 **157 passed** 包含 PG17.11 有效/坏头 custom archive 的实际 `--list`；
这是 TOC 资格，Docker argv 使用 adapter，未进行生产恢复。本次整合保留原记录，
不重复启动 PG/Docker/host；加密复制函数的 5394 字节保持 SHA256
`27b1ab161f5c31d420124c2ea4236a40c246fc3dbd63e7c0ca72e86d7a3f28f6`。
B 的 34 项新契约和 connector 观察只证明 metadata：四个原始资产、两个 annotated tag
匹配。直接 CLI GET 的一次实际尝试失败，`kind=network`、`http_status=null`，无 staging
或 binary bytes；不能将 connector 读回写成 CLI 成功，也不由此推断仓库缺失/权限错误。
CI→Setup→Update.exe 等待旧 PID/替换/自动重启的源码顺序见
[原始链路审计](qualification/windows-asset-metadata-20261004/audit.json)，实际 shipping
UpdateNow、当前安装/升级/回滚仍未验收。未来 acquisition 必须重新读 metadata 并验证字节。
整合后受影响契约 **344 passed，零失败/错误/跳过，10.321 秒**；仅显式排除原 PG17
native-archive case，原 TOC 结果保留，当前执行器无该已记录 PG17 client，不下载/重启。
B/D 原始 archive hashes 复核一致，四个记录资产通过共享 validator、两个 tag 绑定一致；
本轮新增 metadata 网络读取和原生备份操作为零。Bash/Ruff/定向编译通过，offline recovery audit 保持
`ready=false execution_supported=false`。详见[整合证据](rehearsal/independent-terminal-integration-20261004/validation.json)。

2026-10-05 再只取 D `25aaf10b9bd309e1052664950133f777de7f9a86` / tree
`ffc5ec6811599b4f8c368ac59d6f630e634f5a67` 的既有 Compose 渲染修正。
effective argv 的原始哈希保持；只在 Compose 输出双写 `$`，保留 Supavisor
`$(cat ...)` 容器内求值并阻止 caller-env 插值。声明为 RW 的 PGDATA/custom
挂载不能误配 RO，模板直接推导 RO/RW。canonical runtime/vendor/migration、既有
备份和复建入口不变；本轮不导入 C producer 或 signing activation 身份。
整合复核 **134 passed，零失败/错误/跳过，3.055 秒**，另明确排除三个需缓存 Ubuntu
镜像的 shell case；当前 Docker 缓存为空，不拉取/构建镜像或启动容器。实际编译入口
和两条 native Compose config 路径返回 0，十服务、八个源命令和 PGDATA/custom RW
读回一致。D 原始 **137 passed**、两次 config 和 shell **0/7/9** 保留独立源身份；
本轮只核对公共 archive hashes，不把不可用的原始私有 JUnit 当作当前复跑。
首次手动无 env 解析漏 `--no-interpolate`，失败回执保留，按既有完整参数补齐后通过；
Compose 省略默认 `read_only=false` 的规范化字段也已正确核对，无需改实现。
详见[本次整合证据](rehearsal/compose-startup-integration-20261005/validation.json)。

| 独立链路 | 成熟源码/已完成证据 | 仍需真实终点 |
| --- | --- | --- |
| Linux auth/session、合成冷恢复与十服务 | [现有完整方案资格表](CLOUD_FULL_PLAN_STATUS.md)；native 十服务 synthetic/TLS/SQL/worker/cleanup 已通过，保留先前 native、四容器及 fresh-cluster 原始回执 | 生产配置/资源/image parity、生产 TLS/权限与实际应用恢复；停止十服务 CI 重跑 |
| D components | [run37198736182 原始交付](rehearsal/components-delivery-native-attempt-20261004/README.md)，源 `917d4520`；两库/globals/sequence/六文件/反例及 owned cleanup | [既有 owner recovery setup](../deployment/server-reference/OWNER_RECOVERY_SETUP.md) 中的真实覆盖、独立 oracle、私有捕获/存储及生产恢复 |
| Compose 启动边界 | [渲染修复与原始实测](rehearsal/compose-startup-repair-20261005/README.md)、[既有操作定义](../deployment/server-reference/STAGING_RESOLUTION.md)；argv/RW/current/rollback 映射保持；[最新 native 十服务资格](CLOUD_FULL_PLAN_STATUS.md)另有实际 GoTrue/Supavisor/SQL/tenant/readiness 证据 | 当前生产 effective config、物理 bind 权限、真实数据恢复和部署/回滚仍未闭合；生成 Compose 本身不执行恢复/迁移/启动门禁，不能由语法推断完成 |
| 既有 legacy backup 终点 | [终点修正与原始检查](rehearsal/backup-terminal-repair-20261004/README.md)、[操作边界](../deployment/server-reference/BACKUP_TERMINAL.md)；缺 rclone/复制失败退出 5，保留本地备份并停止轮转；TOC、partial/发布冲突和目录锁 guard | 当前 server 安装/调度/配置/资源事实、源 oracle、完整数据库/globals/files 覆盖及加密目标实际字节读回；legacy 仍是单 `postgres`/plaintext daily-copy，exit 0 不证明完整或安全异地恢复 |
| 原始 Windows 资产可用性 | [独立 metadata 审计](qualification/windows-asset-metadata-20261004/audit.json)，connector 四资产/两 tag 绑定匹配；新增只读 CLI 复用既有 validator，显式凭据选项，不下载 binary | 直接 CLI 的官方 JSON GET 网络路径尚未通过；metadata 不能证明完整下载/hash/Authenticode、tag 签名、origin freshness、自动更新或当前产品资格；不扩展原禁用升级输入 |
| Host inventory/read-client | [既有操作交接](READ_ONLY_HOST_INVENTORY.md)：October5 固定 host report 与 October6 三项 Lighthouse GET 均成功；UID998 仍为 report-only | TAT 已消费不可复用；GET 不读取 DB/备份/cron/OneDrive，也不刷新内存/磁盘测量，真实 backup coverage/恢复资格仍未通过 |
| 签名与当前 Windows 产品 | 独立 preparation 分支上的固定串行修正和历史 ownership/Root/Pack 资格，仅保持准备 | 用户最新指示：v3 不安装、不新 run；旧 artifact `11285802911` 已报告过期，任何后续输入必须重新验证可用性、完整字节和当前授权，不能复用过期输入 |

本轮不改 main、生产、权限、凭据、服务器、发布或签名安装，不新增资源或费用，
不合并 activation refs。以下章节保留较早批次的证据/预算/授权历史；它们不能覆盖
上述当前入口和执行边界，也不再作为当前输入有效性或重跑授权。

## 历史批次与原始证据

当前隔离基础状态以 [性能栈交接](CLOUD_PERFORMANCE_FOUNDATION.md) 和
`.devcontainer/perf/foundation.json` 为准：run36858782580已通过真实Linux容器
1k源行/1.5k叶行/四编辑器场景，75项计算任务全部成功，无跳过。
支持入口会自动调用产品构建器初始化空FLOW，再释放真实worker；无须手工初始化数据库。
[干净克隆、锁定安装及一条命令启动](CLOUD_PERFORMANCE_FOUNDATION.md#supported-clean-start-on-another-authorized-linux-cloud-computer)
使用 `python -m scripts.cloud_perf smoke`。相同输出路径重复调用会拒绝并保留已有数据。
原始空库直接启动worker绕过此入口，已保留的失败不代表支持入口损坏。
仍未取得首次安装、Windows GUI、整机4GB或完整A/B/C资格。
累计费用估算约$1.09003，加$0.50缓冲为$1.59003/$2；实际账单未知。
同范围必要修复及复测已获批并完成；无须再运行CI来重复此次小场景。

## 财务资格批次已完成（最新终态）

[run36822848577](https://github.com/justintanghx/CostFlow/actions/runs/36822848577)
于2026-10-01 06:10:50 UTC成功结束，attempt1，无重试。
入口 `d17975ab001941c44d74b396b7321fbea5768c30`，固定测试
`0e98b7eb99d8018d4f28f4f36b189c93c51da8e9`，两个job读回干净checkout。
Windows2025/原生PG17.11：19 passed，pytest236.15秒，job395秒；
Linux/固定digest PG15.8：33 passed，pytest73.56秒，job160秒。
两者严格匹配固定nodeid集合，无失败/错误/跳过。原五项财务入口及40k参数均完成，
不再停在Linux DPAPI前置阻断；这是hosted Windows offscreen资格，不是现场GUI验收。
Windows临时PG正常停止，Linux容器清理成功，没有后台自有测试。

Windows8条警告为5项record_property/xunit2格式提示及3项依赖弃用；Linux1项依赖弃用。
不隐藏警告、不修改财务断言，没有新增产品修复或复测。两份报告共5672字节，保留7天。
API billable.total_ms仍返回0，账单金额未知。按任务分钟向上取整、本批计算费估算
$0.088（Windows7分钟、Linux3分钟），三批累计$0.162；五份报告共23149字节，
七天存储估算低于$0.000002。另留$0.50税费/计量缓冲，未把缓冲当实收税额。
本地回执 `/workspace/costflow-financial-ci-20261001/final-receipt.json`。
完整A/B/C、Docker恢复、安装升级、真实交互GUI、4GB整机与生产现场仍未取得完整资格。
本批已结束，不自动扩大付费运行；以下保留准备/批准前历史。

财务资格批次已获用户批准：固定测试本地准备提交
`0e98b7eb99d8018d4f28f4f36b189c93c51da8e9`，Windows19项/45分钟、Linux PG15.8 33项/30分钟。
只在原累计$2内处理本批必要修复与复测；每次触发前重新核算最坏累计费用，
不扩展main/PR/发布/部署。下方及计划文档中的“尚未批准第三次CI”是批准前历史。
实际运行结果须以新run回执为准，不将此执行计划视为通过。

下一批财务/Windows/PG15资格的本地准备见
[CLOUD_QUALIFICATION_NEXT.md](CLOUD_QUALIFICATION_NEXT.md)。这是未触发CI的计划与入口，
不把本地collection或编排单测算作业务通过；第三次付费运行仍需批准。

## Windows后续验证终态（本节仅本地补记，未另行推送）

[run 36815932655](https://github.com/justintanghx/CostFlow/actions/runs/36815932655)
于2026-10-01 04:39:44 UTC成功结束，attempt 1，仅一个Windows2025任务。
入口提交 `fca65ca3143f1672aa49e591bc43c939ac4b652e`，固定测试修复提交
`88ee40f55796f21918aee23c0cc50b58807fb5af`。任务2分48秒、运行总历时2分52秒。
严格哈希和锁定安装通过，contracts 18 passed（含真实DPAPI往返），smoke 308 passed。
一条Starlette/AnyIO弃用警告，没有测试失败或跳过。未重跑Linux或启动第三次CI。
报告artifact `11140779807` 共7539字节，2026-10-08到期。

第二次timing API的WINDOWS billable.total_ms仍为0；实际账单金额未知，不能宣称免费。
按实际任务分钟向上取整、不计免费额度，第二次估算 $0.030，连同首次 $0.044 共 $0.074；
两轮三份报告共17477字节，七天存储估算低于 $0.000002。实际税额未知；
此前预留的 $0.50 税费/计量缓冲仍未作为实收计入，累计估算远低于 $2。

本轮证明最小换行修复在真实Windows runner上解除了setup阻断，且所选测试通过。
它不证明此前五项财务完整流程、完整产品gate、交互Windows GUI、4GB整机或生产验收。
此前Linux PG15.8的41项定向测试已通过，但不能替代完整迁移/恢复资格。
没有main/PR/合并/部署、账户或权限修改。首次失败记录保留，不能被后次成功抹去。
本地最终证据：`/workspace/costflow-crlf-20261001/final-receipt.json`。

## 最新进展：首次 CI 与本地 CRLF 修复（优先于下文历史状态）

用户已批准并完成一次定向 GitHub Actions：
[run 36815167769](https://github.com/justintanghx/CostFlow/actions/runs/36815167769)，attempt 1。
入口提交 `f1ece89ad99eb069ac0685898b3db029d0b74e4f`，固定测试
`afcf2b7fd18fce8d51ed30a58b3583581d287415`；没有 PR、main 合并或部署。
Linux 3分02秒：static 通过、contracts 17 passed/1 Windows-only skipped、
smoke 308 passed、PG15.8 41 passed。Windows 1分28秒：setup 在严格哈希校验
`Dependency input/lock drift: requirements.txt` 处失败，安装及 DPAPI/业务测试未运行。
两份报告共9938字节，保留7天。GitHub timing API 返回 billable=0，但最终扣费未知；
按实际任务分钟向上取整的计算费估算为 $0.044，不能当作账单金额。

本地修复提交 `88ee40f55796f21918aee23c0cc50b58807fb5af` 只新增 `.gitattributes`，
对 manifest 中七个依赖输入/锁文件指定 `text eol=lf`。不更改文件内容、记录哈希或校验器。
在 Linux 上使用真实 Git 干净检出分别设置 `core.autocrlf=false/true`：
旧提交在 true 模式七个哈希均失败；修复后14项原始字节哈希均通过、均无CRLF；
逐文件内容篡改的14项反例均被原校验器拒绝。两个候选检出最终均干净。
相关 contracts 再测17 passed/1 Windows-only skipped。这验证Git换行机制，
不是远端失败工作区取样，也不提供Windows安装或DPAPI资格。
已有工作区不保证因新增属性自动重写；应使用干净检出，不全仓库重整换行。

证据仅本地保存：`/workspace/costflow-ci-20261001/final-receipt.json`（保留原件）；
`/workspace/costflow-crlf-20261001/checkout-evidence.json`、`contracts.xml`。
执行器路径不是下载链接。首次记录保持原件。用户随后已批准一次Windows-only验证，沿用累计$2预算；
以下是这次单次推送前的实施范围，终态须以新run记录为准。

### 已批准的下一次Windows验证（推送前计划）

建议只跑 Windows 2025 标准runner一次，45分钟上限；固定checkout上述修复提交。
测试为锁定setup、doctor、contracts（包含真实DPAPI）和现有308项smoke；不构建、
不跑workload或PG。Linux已通过，换行跨平台机制已本地覆盖，无需再花费重跑Linux。
保持原严格依赖校验；若Windows安装暴露新问题，记录并停止，不自动重试。

本次批准下，在现有 `cloud-foundation-first-run.yml` 中仅保留Windows任务，
把固定ref改为修复提交，把before保护改为当前远端 `f1ece89ad99eb069ac0685898b3db029d0b74e4f`，
仍要求attempt=1，保留指定分支及自身路径过滤。核对远端未变、无已有运行后，
一次推送本地修复/文档及入口修改；不得先推修复再推入口。若远端已变化先重新核对，
不强推。不改manual workflow、main或创建PR；旧首次before条件不被继续复用。
新入口提交与固定测试提交应分别记录；固定旧afcf提交不会包含换行修复。

报告仍仅白名单JUnit/身份文件，内部归档不超过49MiB，为上传包装留出余量，
最终单附件不超过50MiB、保留7天；无依赖缓存、无自动重试、无账户设置改动。
按当前Windows $0.010/分钟、存储 $0.25/GiB月且不计免费额度，45分钟计算费 $0.45，
50MiB七天按28天月保守估算 $0.003052，本次新增约 $0.4531，加首次计算费估算 $0.044，累计约 $0.4971。
另预留 $0.50 税费/计时/存储偏差缓冲，合计约 $0.9971，仍在累计 $2 内；
实际税率及账单未知，缓冲不是实收税额。不得自动启动第三次付费CI。
这不是账户硬预算设置或结算承诺。触发前再次核对费率与可读监控，运行后报告实际用量。

下文“未推送/未运行CI”等描述是此前准备阶段历史，不代表上述最新状态。

本文件是当前云端准备工作的交接，不是部署授权或发布通过记录。用户已改变方向：
不再依赖 THUAIXIN 或其他个人电脑开发；GitHub 为代码权威，云端可替换执行环境负责开发、测试与构建。
本轮只准备本地云端文件，未经批准不得推送、创建远端分支/PR、运行远端工作流或配置凭据。

## 已保留的产品候选

- 仓库：`https://github.com/justintanghx/CostFlow.git`；当前分支 `work`。
- 基线 HEAD：`1178b2ccca247d526ae3dd564d209f341b588ab3`；源码版本 `2.4.6`。
- frozen43：43 个修改文件；补丁 `candidate43.patch`，215802 字节。
- SHA256：`54272cde1f98025f0c825957a1336d249a6780a331c70a29992c2136c2d3311f`。
- 已确认 Library 身份：`libfile_f9afd05f4f548191ad6adb88b2dc339f`，版本 `0`。
- 当前云端原件目录：`/workspace/costflow-read-20261001`。这是本次执行器路径，
  不是其他机器可用的下载链接；新机器必须获取已确认的补丁并核对哈希。
- 先在独立基线 checkout 执行 `git apply --check candidate43.patch`，再应用；
  不重复应用到已有候选或覆盖脏工作区。此前 frozen36/38/40 和失败实验保留。

已实施的候选涉及单元格人工金额保护、来源结果展示、inventory、SSE/普通读取取消、
版本选择与发布查询、发布公平性及兼容完整 JSON 返回路径。云端权威、金额精度、
OCC、来源部分接受和版本/内容一致性规则不能因环境改造而削弱。

## 未达发布资格

真实 SpeedLark“长等待→冲突→时间不变”尚未在真实 Windows 客户端完整现场验收，未部署。
此前完整 gate 非绿；206 条门禁问题记录不等于 206 个独立产品缺陷。
五项财务流程曾在 DPAPI 前阻断，不能把后续财务业务写成通过。
历史只有 `is_user_modified` 的记录保守保护金额；旧 writer 降级写入再升级会产生标记风险，
未经混合版本验证不得宣称该回退安全。

最新冻结恢复后编码/bundle/cache及诊断反例 299 passed；此前定向 PG 75 passed、1 deselected。
这些是局部历史证据，不是新环境、新提交或完整 gate 的通过证明。
本轮 CPU 优化 ABBA 中解析中位数 12.573→15.187 秒，已撤回，不存在新的45文件候选。
旧实测为4核配额/16GiB、PG16.2/psycopg3.3.6，不代表生产4核4GB、PG15或锁定驱动。

## 当前关键性能边界

同轮30k来源/45k叶子，首次/100/1000变化的来源ACK为6.347/0.979/1.390秒；
worker发布22.354/18.936/26.321秒，后两项混合四编辑者任务。普通成功编辑ACK约1秒量级，
受来源投影影响的合法409仍存在，不能计作保存成功。
默认首/次观察者连续计时至Linux DPAPI失败为51.824/27.455秒，冷manifest25.237秒，
bundle约14秒，两次验证各约6秒。不是Qt可见时间，不能把各轮最佳成绩拼成端到端速度。

## 下一步工作顺序

1. 建立云端环境/依赖/检查入口，保留产品补丁与环境增量独立身份。
2. 批准后发布独立任务分支和PR；固定提交运行Linux/API/PG及Windows DPAPI门禁。
3. Windows云端交互桌面完成默认缓存、双客户端显示、安装/升级和取消验收；
   hosted offscreen Qt不替代交互桌面、Excel COM、真实来源登录和更新终端。
4. 在隔离staging演练PG15迁移/备份恢复和30k/45k、100/1000变化、四编辑者；
   staging尚未证实存在，不连接生产代替。
5. 失败逐项归因，固定候选通过后才另行申请签名、部署、发布和生产只读检查。

禁止将真实数据库、来源文件、浏览器profile、密码、签名私钥加入Git、镜像或CI artifact。
跨AI交接先读 `AGENTS.md`、本文件及 `docs/CLOUD_DEVELOPMENT.md`，记录实际提交/脏状态，
不能将历史计划、旧日志或工具配置当作当前验收。

## 发布前测试契约复核

锁定FastAPI0.115.6/Starlette0.41.3后出现的headers_disconnect失败，已定位为框架异常包装
与旧测试预期不兼容。仅测试文件变更：严格对比原生框架包装，验证注入错误身份、仅头无body、
超过两块缓冲的背压、共享完成和peer/缓存完整数据；移除detach的隔离变异被识别。
原frozen43及首轮61文件组合补丁保留不变，新修订补丁另存，不覆盖旧检查点。
GitHub仓库已确认private；非main/master新分支push不匹配已检查的CI触发器，PR会触发。
外部webhook/集成未完整枚举，尚无任何远端写入或CI启动。

<a id="windows-wrapper-prerequisite-37977065881"></a>

## 独立 Windows wrapper 前置实跑索引 — 2026-10-09

[run37977065881](https://github.com/justintanghx/CostFlow/actions/runs/37977065881)
在 hosted Windows 2025 X64、attempt1 实际成功；固定来源/tree 为上表 048/3089，
冻结分支 `prep/windows-native-prerequisite-20261009`。七项 exact cases 全通过、零 skip，
源前后干净；原子发布、真实 Job 成员及零 active、PID/创建时间消失、句柄关闭和迟到
写入检查通过，post-job cleanup 成功，无自动重试。120 秒为协作式测试预算，外层
probe step 3 分钟/job 10 分钟硬限制保持，报告上限16KiB/保留1天。

artifact `11639756922`：ZIP1962B，SHA-256
`cef85fb3d987c811260a32656c5aabd99ac42a8613ff1964fbf3c9b04ed37de8`；summary1814B，
提供的SHA-256 `107360ffad4a0fda396768c03d5ab191195944bd419a479c26344f82d0319f48`。
Library `libfile_e631bd9196608191b735399e9c4b2400`，
`windows-prerequisite-37977065881-safe-summary.json` v0；本轮只读核对完整摘要和运行/
job/artifact元数据，未重下载ZIP或重跑测试。19:02:31UTC账户1870.7/2000、剩129.3，
应付0美元；较执行前增长3.4额度单位，仅账户观测，不是逐任务独立计费证明。

本次仅从指定整合 HEAD `4e59709705e4c125b6d9dabb2cdd5ddb106c1240` 更新两个既有
文档，保留 Full Setup 合并和历史证据，不修改实现、诊断 workflow 或冻结前置分支。
确切文件 SHA 比较显示整合的 wrapper/packer 已不同，探针 runner/tests 不在整合中；
不能把整个整合或本次文档提交冒报通过。哈希、七项名单与边界见
[建设进度](CLOUD_FULL_PLAN_STATUS.md#windows-wrapper-prerequisite-37977065881)。
真实签名、vpk 回调、Full Setup、完整 CI/云链和生产仍未验收，不新增重跑授权。

# Full Setup 默认禁用准备的审查后集成 — 2026-10-09

在指定集成基点 `a23d39834f7002f24c76428bd51e5a2164114a5e` 上普通合并已通过限定
源码复审的 `84fb3470691969089baa6eab17f13f40d89b2c51`（tree
`ac0ddbceacc931fa0d305b20616298c8ae5be7f9`）。无冲突，所有实现与测试字节保持
审查来源；仅增加本交接索引、进度说明和[集成证据](signing-owner-approval/full-setup-import-20261009/integration-20261009/validation.json)。
复用原 48 项历史准备检查和阶段顺序修复的 46 项检查，未重跑测试或增加运行资格。
当前入口区分固定预计划与本轮完成后选择的 completion；完整新鲜 seal、原政策 SHA、
native result 依赖及嵌套内容仍严格核对。所有默认执行/导入/签名/提升授权仍禁用。
Windows 编译器目录锁、抽取器身份以及原生编译/抽取/版本/验签/Job 资格仍 pending；
真实 wrapper 签名生产与完整云链未验收。独立无密钥 Windows 前置任务的固定来源
`048f00a4c1235cc625620f41767d5d135aa4b34d` 不属于本次合并，未修改该分支，也未把
其检查结果外推到 Full Setup。此前 accepted 来源与证据保留；无 Actions、权限、main
或标签变更。
