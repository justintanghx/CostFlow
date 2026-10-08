# 云端开发交接 — 2026-10-04

2026-10-06 最新资格统一见[既有完整方案资格表](CLOUD_FULL_PLAN_STATUS.md#latest-qualification-native-ten-service-synthetic-chain)：
native 十服务 synthetic run37412719979 已通过，原 summary/安全审计已归入既有目录，停止重跑。
生产备份/恢复/迁移/部署/回滚仍待[现有 owner 恢复页](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#read-only-recovery-inventory--2026-10-06)
中的真实私有输入和实际执行终点。下列开发身份与历史批次不自动继承最新固定源码资格。

## 当前启动入口与独立验收边界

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
