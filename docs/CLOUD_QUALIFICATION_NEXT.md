# 财务资格验证计划与后续门禁

下一轮完整回归/恢复的最新本地审计、精确分区、预算拆批与未完成资格见
[CLOUD_REGRESSION_RESTORE_NEXT.md](CLOUD_REGRESSION_RESTORE_NEXT.md)。
这是本地准备，不授权第四次 CI、push 或 PR；下文 P1 时间预算为此前建议。

更新：计划中的P0已获批准并于run36822848577通过（Windows19/PG15.8 33），无重试。
准确提交、耗时、费用估算和限制见 `CLOUD_DEVELOPMENT_HANDOFF.md` 最新终态。
下文保留触发前的预算/准备记录；后续P1–P3不是自动执行授权。

基线为本地文档提交 `773ecdb6e8fccf732b42253c2e983ff7ed8f3ff0`，保留不重写。
远端仍为 `fca65ca3143f1672aa49e591bc43c939ac4b652e`。前两次run及回执保留。
本文件不是push、付费运行、staging、签名或生产访问授权。

## 已证实与剩余终点

首次Linux：contracts 17 pass/1 Windows skip、smoke 308 pass、PG15.8 41 pass。
第二次Windows：contracts 18 pass（真实DPAPI）、smoke 308 pass。
这些成绩不覆盖下列五个财务业务终点，不能用DPAPI单测代替业务成功：

1. `test_financial_ledger_desktop_postgres.py` 的空项目文件映射、私有重开、记账。
2. 同入口的40000行/438项目参数：保留原规模及断言，不因慢而删掉。
3. `test_real_file_entry_private_decisions_close_reopen_without_accounting`。
4. `test_real_qt_private_decisions_preview_atomic_accounting_and_display`。
5. `test_financial_ledger_network_postgres.py` 双独立Qt客户端、真实SSE、记账及重导入冲突。

上述5项此前在Linux草稿DPAPI保存处失败，后续业务未执行。本次应让原入口完整运行，
发现下游真正失败，不替换草稿保护器或跳过断言。测试使用offscreen Qt：可证明原生Qt对象、
持久化和网络路径，但不能证明真实桌面绘制、输入焦点、UAC或现场点击至可见延迟。

## P0：建议下一次有界运行

只增加 `scripts/cloud_dev.py` 两个子命令，复用现有锁定安装、DSN安全校验、原测试和JUnit。
不修改产品代码、CI事件过滤器或依赖锁。本地collection为19项Windows、33项PG；
collection不是执行通过。成功条件为pytest零退出、JUnit与 `scripts/cloud_qualification_nodes.json` 的固定节点集合完全一致、
无失败/错误/跳过。拒绝外部PYTEST_ADDOPTS；将来增删测试须显式复核更新节点表，不能自动缩减。
缺PG配置先失败；Windows命令在Linux先失败，不借跳过制造绿色。

| job | 固定环境和测试 | 硬时间上限 | 算力费上界，不计免费额度 |
|---|---|---|---|
| financial-windows | windows-2025标准2核/8GiB，Python3.13.7，PG17.11；finance-windows的5财务+14快照/SSE取消测试，串行 | 45分钟 | $0.450 |
| financial-pg15 | ubuntu-24.04标准2核/8GiB，Python3.13.7，PG15.8；finance-pg的33项财务预览/记账/退款/原子性/锁序/权限/汇总，串行 | 30分钟 | $0.180 |

runner标签是滚动镜像，不是不可变OS。下一入口必须记录ImageVersion、Python、PG版本及锁哈希，
并固定checkout同一最终提交。setup沿用现有SHA固定actions和哈希锁，关闭pip/Actions依赖缓存。
标准资源依据GitHub私有仓库runner规格；不能宣称模拟4GB生产主机。

Windows复用 `ci.yml` 的独立loopback initdb/pg_ctl流程，只用新RUNNER_TEMP目录，
不启动预装默认集群；先检查PGBIN的postgres版本为17.11，再创建非superuser业务role和
`costflow_shadow`。在always清理步骤停止该专属集群。正式版本由新命令再次读server_version_num
确认170011；若镜像滚动成其他版本则失败，不静默接受或自行安装新版本。
官方清单当前列PG17.11，但远端新实例仍须读回：
https://github.com/actions/runner-images/blob/main/images/windows/Windows2025-Readme.md

Linux采用第一次成功CI实际拉取的PG15.8镜像digest：
`postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809`。
证据来自run36815167769的docker pull输出，服务日志确认15.8；新命令要求150008。
沿用 `.devcontainer/init-test-db.sql` 建合成角色。两个job各自独立数据库，
不可只换schema然后同时跑共享advisory lock的对照。

入口命令（先执行已有setup；显式设置loopback runtime/admin DSN）：

```text
python scripts/cloud_dev.py finance-windows --output <全新仓库外目录>
python scripts/cloud_dev.py finance-pg --output <全新仓库外目录>
```

测试自身使用既有隔离schema/合成数据，必要baseline沿用 `scripts/prepare_ci_postgres.py`，
其非空public拒绝规则保留。无生产DSN、真实来源、凭据或整库。
每个job仅上传JUnit/身份文件，沿用49MiB内部归档限制（最终≤50MiB）、7天保留；
两job合计≤100MiB。不上传数据库dump、原始日志、源代码或二进制。

新增计算费最坏 $0.630，100MiB七天按28天月和$0.25/GiB月为 $0.006104，
合计约 $0.6362。加前两次估算 $0.074及其微量存储，再预留 $0.50税费/计量缓冲，
规划累计约 $1.211；税额及结算未知，不能保证账单准确金额。
费率来源：https://docs.github.com/en/billing/reference/actions-runner-pricing 和
https://docs.github.com/en/billing/concepts/product-billing/github-actions#storage-pricing 。
即使仍低于原$2，本次第三次运行也未获准，不能自行消耗剩余额度。

未来批准后才原地改当前bootstrap：使用当时远端before、新固定测试commit、attempt=1和
原分支/自身路径过滤，一次push，不新建PR，不动main/manual入口；禁止自动重试。
目前未修改任何workflow，所以本地准备不会触发CI。执行前重新查已有runs防重复，
确认可读监控、镜像/runner版本和预算；超时、缺报告、版本漂移、跳过均记失败。

## P1：完整保留门禁，另批执行

`phase7s_pytest_lanes.py`：A为gate_a且排除performance_experiment，Windows默认2workers、
按文件分发、worker不重启；B为gate_b，模块隔离串行。C需要真实PG。
`ci_postgres_partition.py`：Windows执行C除Docker恢复模块，Linux执行恢复模块，
聚合核验相同commit/tree、完整nodeid并集且无交集、无跳过。不能只运行P0就宣称A/B/C全绿。
现有ci.yml仍有浮动Python/actions和非锁定pip、WindowsPG版本未钉住、
附件未统一限量，聚合任务未设timeout。不是本次顺手启动完整CI的理由。
后续应沿用既有脚本并固定依赖/资源/报告约束，建议Windows120分钟、Linux90分钟、
聚合5分钟，单轮计算上界$1.77，存储和税另留；需要独立预算审批，不能偷偷纳入P0。
历史206条门禁记录不是206个独立缺陷，仍需固定新候选的真实分类结果。

## P2：打包、安装升级和恢复

已有 `cloud_dev.py build-unsigned` 调PyInstaller及冻结exe `--self-test`，要求Windows和干净提交；
它未打正式安装器，也不验证签名、安装升级或真实GUI。下一批不执行它。
`test_full_setup_installer.py` 含脚本文本断言及合成证书链检查，不代表真实安装；
真实安装/升级/卸载、旧用户DPAPI私有状态、双客户端GUI仍需一次性可交互Windows VM，
明确基线安装包和回滚包。付费VM、信任存储变更、签名密钥使用均须相应新授权。
旧writer降级写入再升级的人工标记风险不能用unsigned自检证明安全，仍禁止未验证的回退流程。

迁移/恢复复用 `test_phase9_database_recovery_postgres.py` 和
`phase9_migration_rollback_reapply.py`、`phase9_application_restore_gate.py`、
`phase9_restore_business_verify.py`。恢复模块有既定Supabase镜像digest及容器身份校验，
与普通postgres15.8镜像不能互换。当前工作区此前镜像403不能绕过；付费CI中新跑恢复另获批准。
普通schema测试通过不等于pg_dump/恢复、角色/RLS、失败回滚、应用读回已通过。
真实备份恢复演练需要明确隔离staging、脱敏/合成基线和目标身份，不能用生产首试。

## P3：实际4GB和交互终点

复用 `scripts/cloud_workload.py` 的30k来源/45k叶子、100/1000变化、四编辑者固定到达顺序，
先1000行资源预检，再实际规模；这是单独性能运行，不并入P0或全套门禁抢资源。
记录ACK、事务/锁、worker发布、manifest、下载/解析/校验及独立观察者版本/金额/人工字段一致；
真实Qt绘制另采样，不能把worker时间当用户可见延迟。
当前4核配额/16GiB工作区和hosted2核/8GiB都不代表4GB整机。API、PG、worker是否同机
未确认；需要获准的整组服务4GB资源预算、明确CPU/磁盘/交换区和进程布局，不改安全cgroup。
不凭40GB容量推断IOPS、不凭300GB/月推断速率，不直接建议扩容替代测量。
生产仅需获准的只读版本/开关、脱敏operation_id/任务ID/阶段时间和规模，不索要密码或整库。

## 本轮本地验证边界

新增编排的本地契约30 passed/1真实Windows跳过；新集合仅collection（19/33），
未启动Windows、PG17.11、PG15.8或付费CI，也未跑新性能实验。
证据位于 `/workspace/costflow-qualification-20261001`；路径仅供当前执行器交接。
当前实际权限阻塞仅为未授权下一次push/付费CI及后续VM/生产访问；本地准备可继续。
Windows native PG17.11的可用性、Docker拉取和测试时长是待执行前置条件，不伪称已验证。
