# CostFlow_X 2.4.4 Windows 构建与发布手册

**2.4.4 补丁候选：** 修复较大来源差分在客户端超过 8 MiB 而失败的问题，并修正缺失指纹时的来源比对。保留网络 8 MiB 限额；经服务器协商和权限检查后支持有界无损压缩。用户批准最小相关 Gate；保留签名、哈希、COS 锁、feed-last、真实 Sandbox 升级和整包读回。使用已发布 2.4.3 作为升级基线；需要部署新 API 镜像，迁移 086 和最低版本 2.4.0 保持不变。详见 [2.4.4 候选记录](RELEASE_2_4_4.md)。

下文 2.4.0 全栈升级流程保留为历史操作记录。当前 `release_226_*` 工具绑定 2.4.3 → 2.4.4；候选准备不能代替生产部署、发布或真实升级验收。已有 2.4.3 资产、tag 和证据保持不可变。

> 当前发布顺序固定为：冻结提交与版本 → 执行一次 retained Gate → 从 Windows 本地证书库签名并只生成
> 本地产物 → 部署/smoke → 固定发布前 feed 基线 → 独立 release tail 按 feed-last 发布 → 真实更新 canary →
> 提高最低版本 → main/tag/GitHub readback → final/terminal。
> 发布不清空云端或本地业务数据，也不覆盖任何既有版本的标签、版本化资产或已保存的 feed/release 证据。

**2.4.0 当前候选：** 保留V2已验证功能与P1—P5收益，进一步性能研究及P6延期。已发布2.3.4为升级基线，迁移目录至086；最终提交须通过完整门禁。当前只准备非生产交付，签名、部署及发布仍须独立授权。旧性能失败和历史Gate豁免均不改写为当前通过。

**2.3.0 历史发布例外（2026-09-07）：** 用户明确要求不重复执行完整门禁。保留候选
`e85257d2efaedb08a63072711339d6cdbcd33055` 已通过的完整门禁，本轮审计修补和发布适配只执行定向检查；
不将该旧回执标为最终提交的门禁通过。此次 Build 使用 `-ProductOwnerGateWaiver` 替代
`-FullGateEvidence`，签名构建和发布证据保留 `full_gate.status=waived` 及明确授权原因。
签名、哈希、真实 PostgreSQL 迁移/恢复、部署冒烟及实际更新 canary 仍按下述要求执行。


## 0. 已就绪（代码层，已合入分支）
- **依赖自检跳过冻结态** `bootstrap.install_requirements()`：EXE 里不再 pip 安装（`sys.frozen` 守卫）。
- **数据/代码物理分家** `paths.data_dir()`：冻结版数据写 `%APPDATA%\CostFlow`，与安装目录分开
  → 自动更新只换安装目录代码，**永不碰用户数据**。
- **版本锁（旧版只读）** + **后台更新检查**：已实现（`updater.py` / `update_checker.py` /
  `_v2_guard_edit` 的 `_costflow_readonly_reason` 闸 / `_v2_on_update_check` 弹「发现新版」/「版本过旧→只读」）。
  清单地址 `update.manifest_url` 默认空=关闭；你在服务器配好 COS 放 `manifest.json` 后填入即生效。
- **内容翻译已退役**：不打包翻译模型、Ollama 运行时或翻译服务；静态中英文界面及独立 AI 功能保留。
- **全量 app 中英 i18n**：产品拥有的菜单、窗口、标签、按钮、动作、工具提示和导出表头均在调用点持有
  稳定 translation key，并通过 `i18n.t()` / `i18n.t_for_language()` 显式渲染；运行时不安装全局 Qt
  文本挂钩，也不通过显示文字反查 key。公司字典、项目名、源文件单元格和其它业务值始终原样显示，
  未知自定义值不会被系统词条误翻译。

## 1. 构建 EXE（在你这台 Windows 机器跑）
> **历史候选已在本机（Python 3.14.4 / PyInstaller 6.21）实际构建并自检通过**，产物
> `dist\CostFlow\CostFlow.exe`（one-folder，约 573 MB，含 PyQt6/pandas/xlwings/playwright 等）。
> 你只需双击运行验证；要重建时：
```powershell
pip install pyinstaller
pyinstaller CostFlow.spec --noconfirm
# 产物: dist\CostFlow\CostFlow.exe（one-folder，_internal 放代码）
```
`CostFlow.spec` 已硬化（one-folder；含 assets + xlwings 数据；补 keyring/win32 动态后端隐藏导入；
保留 playwright/xlwings；排除 tests）。

**冻结自检（无需开窗即可验证打包完整性）：**
```powershell
dist\CostFlow\CostFlow.exe --self-test dist\CostFlow\_selftest.txt
# 看 _selftest.txt 末行是否 SELFTEST_OK：逐个 import 重型/原生依赖 + 建离屏 QApplication +
# 校验显式 i18n 词条注册及 Qt key 渲染。
```
当前候选完成冻结构建后，必须重新取得：所有 import OK / QApplication OK /
explicit i18n registry + Qt key render OK / `SELFTEST_OK`；在此之前不得沿用历史包的自检结论。

**仍可能要处理的点（换机/重装环境时）：**
- `playwright` 浏览器内核 ~150MB **不在包里**（它不是 Python 包），用 Lark/Ramp 抓取前需
  `playwright install chromium`（本机已装，故本机 EXE 直接能抓）；分发给别的机器要带上或让对方装。
- `xlwings` 需运行机装有 Excel（COM 导出/导入）。
- 缺 `hiddenimports` 报 `ModuleNotFoundError`：按报错把模块名加进 spec 的 `hiddenimports`（已预补常见的）。
- GUI 实跑验证：双击 `CostFlow.exe` → 能开窗、能登录、能显示已授权视角及独立 AI 入口。

## 1.5 翻译组件退役

正式构建不再镜像或分发旧翻译模型。旧安装中的已知私有模型按已提交的精确文件哈希清单处理；
未知、修改、链接或占用中的文件保留并提示。不得执行全目录清理，也不触碰用户另行安装的模型。
新版本应核对实际安装包清单与尺寸，不能沿用历史约1.3GB包的结果。

## 2. 发布前数据保护（禁止清空）

- 发布只替换经过签名和哈希验证的程序资产，不删除或重置 PostgreSQL、用户配置、缓存或本地私有数据。
- 数据库迁移必须是已提交、可演练、可回读的增量迁移；生产环境不能成为迁移或回滚的第一次真实执行环境。
- 若发布前需要清理测试夹具，只能处理本次任务明确创建且已核对绝对路径/数据库身份的临时资源；不得把它写入发布流程。

## 3. 2.4.0 自动更新与发布顺序

`release_226_*` 文件名保留用于现有调用兼容；当前提交中的发布契约为 2.3.4 → 2.4.0。
2.3.4 历史工具和资产仍由原不可变标签保留。

客户端仍通过已验证的 Velopack feed 获取更新，但生成资产、生产部署与 feed 发布是三个独立事务。任何一步
缺少 exact-H、签名、哈希、备份/回滚或 readback 证据都必须停止，不能用旧版本证据补齐。

### 3.1 冻结候选并执行 retained Gate

先把 `costflow/__init__.py`、`CHANGELOG.md`、发布入口和文档冻结到 2.4.0，提交并推送候选，随后在具备真实
PostgreSQL 连接的发布环境只执行一次：

```powershell
powershell -File scripts/check.ps1
```

保留其 `costflow.quality_gate.v2` 回执；回执中的 commit、tree、tracked-clean、PostgreSQL 模式和所有 gating
section 必须与待构建提交完全一致。`-AllowMissingPostgres` 仅供本地开发，不能作为候选或发布证据。

### 3.2 从本地证书库生成一次签名资产

当前 Build 只接受 `Cert:\CurrentUser\My` 中含私钥的证书 thumbprint，不读取文件式签名密钥或密码：

```powershell
.\scripts\release.ps1 -Version 2.4.0 -ReleasePhase Build -DryRun -FullSetup `
  -ReleaseWorkspace <仓库外的新目录> `
  -SourceArchivePath <exact-H-source-archive> `
  -DeltaBaselineNupkgPath <CostFlow-2.3.4-full.nupkg> `
  -PreviousFeedPath <verified-2.3.4-releases.win.json> `
  -FullGateEvidence <exact-H-quality-gate.json> `
  -SignerThumbprint <40位证书指纹> `
  -CaCerPath <CA公钥证书>
```

`-DryRun` 对 2.2.3+ Build 是强制的无远端写保证，不代表跳过签名或验证。该命令只在新建的仓库外目录
生成一套资产和 `signed-build-2.4.0.json`；不能重用或覆盖 2.3.4 的文件。若签名证书、2.3.4 full nupkg
基线、已核验的 2.3.4 公共 feed、source archive 或 Gate 回执缺失，应在产生发布字节前 fail closed。
Build 会验证公共 feed 中的 2.3.4 Full 条目与本地 delta 基线为同一字节，保留全部历史条目，并仅为新生成的
2.4.0 full/delta 包写入内容寻址文件名；旧版本包和旧 feed 证据不被改名或覆盖。

### 3.3 独立 release tail（部署、feed 基线、feed-last、canary、终结）

在任何 main/tag/Release 写入前，`gh auth status` 必须成功，且
`gh api repos/<owner>/<repo>/immutable-releases` 必须返回 `enabled: true`。
启用该仓库设置需要独立授权；终结器只检查，不会自动改设置。GitHub 的不可变保护只适用于今后的新发布，
不追溯改变已有发布，详见 [GitHub 官方说明](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/establish-provenance-and-integrity/prevent-release-changes)。

先用独立执行器完成生产等价演练、备份/回滚与磁盘预检，再部署 exact-H 服务镜像并取得 deploy、production
smoke 回执，并以绕缓存 readback 固定发布前仍为 2.3.4 的 feed 基线。此时尚未发布 2.4.0，因此不能提前
声称已经完成 2.3.4→2.4.0 更新 canary。`scripts/release_226_tail.py` 是这些回执的控制/验证适配器；真实
COS 独占发布锁与真实写入由 `scripts/release_226_cos.py` 提供，不能把纯验证入口描述成单独一条命令即可完成线上上传。

2.4.0 deploy 使用 `--release-version 2.4.0`。`--business-image` 可传入预载的不可变镜像 ID，
无需为该非密钥参数改写受保护环境文件；镜像标签不能作为正式输入。
在任何远端写入前，还须读取镜像内置的 `com.costflow.source.commit`、`com.costflow.source.tree`
和 `com.costflow.source.archive-sha256` 标签并与 exact-H 来源逐项相等；运行时覆盖环境变量不能代替来源证明。
`--expected-business-current-image-id` 是部署前线上镜像，`--expected-business-image-id` 是新候选镜像，
`--expected-business-rollback-image-id` 是原有旧回滚镜像。部署 Gate 的 current/candidate/rollback 三集合
须分别绑定这三个身份；三个受管服务的现场读回必须与 current 一致。失败恢复应回到部署前 current，
而非更旧 rollback。部署验收后保留「新 current + 部署前 current 作为 rollback」；提高版本下限时重新
采集这两个集合的 Gate，不沿用部署前的三集合快照。

2.4.0要求已安装迁移目录至060，验证完整目录身份后，仅在同一事务执行缺失061—086，并读回最终结构、索引、RLS及表/列权限。当前发布拒绝固定059的历史配置，不传 `--candidate-migration-profile`。若具体发布方案选择保留已验证原子编辑路径，须显式绑定 `BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1` 与 `BUSINESS_SCALAR_EDIT_MODE=atomic_v1`；默认不会自动启用，API和executor均须回读一致。发布前须按现有入口新鲜采集并验证预写完整备份；维护内另建同机、禁连的数据库副本，作为精确静止点回滚数据。副本不是外部备份，也不代替现有云端备份控制。

2.4.0 恢复路径限定到已演练的 PostgreSQL15.8：先核对并停止9个应用/网关容器，拒绝未完成的外部HTTP请求、启用的cron任务、未知数据库连接、逻辑复制和预备事务，再禁止原库新连接并仅终止已核身份的pg_cron/pg_net后台进程。原库静止后创建任务专属副本，复制并核对数据库owner、ACL、角色/数据库配置及注释摘要；敏感配置正文不输出。运行061—086的事务迁移及结构/权限读回、供应商退休、候选容器就绪读回后，才恢复内部服务，最后开放Kong入口。两个一次性升级进程以本次任务名称、镜像及标签识别。

维护内失败先停本次升级进程及候选写入者：未完成副本校验时只重新开放原OID；升级后则在同一事务交换库名，保留故障库，恢复原配置与旧服务，并在旧服务就绪后开放入口。入口已开放或启动结果不确定时，禁止用旧副本覆盖新用户写入，也不能直接启动2.3.4旧服务器；必须保留当前数据库与两库证据，采用已验证兼容的向前修复，保留V2账本决定、付款人工更正、原值、Lark身份及内容根协议。配置写入失败也按已保存哈希复原，程序源码目录不移动。当前仅保留本次必要恢复资源，后续按既有存储规则与显式清单处理。

上述行为须通过真实同版本恢复及故障测试后才可执行apply。完整门禁C lane中的恢复测试使用独立任务容器，不对配置DSN执行数据库改名；发布环境预先具备固定镜像 `supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b`。测试保留真实pg_cron/pg_net、数据/权限/配置读回和第二次改名失败的原子回滚断言。

2.4.0 apply 要求
`--provider-firewall-snapshot` 与 `--expected-provider-firewall-snapshot-sha256`：只读快照必须来自
当前准确实例，包含全部规则，捕获时间不超过 10 分钟，并绑定预写备份中的 provider-firewall 文件。
控制台读回必须如实标记 `console_read_only`，不得伪装成 tccli 执行或编造已删除的 8443 规则。
更新与回滚都保留现有防火墙；旧 2.2.2 入口的重开凭证规则保持不变。

部署还必须从三个运行服务读回同一条有序 Compose 配置链，逐文件核验及备份，在链末追加本次候选
镜像/来源身份/日志轮转配置。部署、后台任务、版本下限与回滚均使用完整链；不能只运行 base compose。
候选覆盖层用 `build: !reset null` 清除继承的源码构建配置，并为三个服务设置 `pull_policy: never`。
停服务前核验合并配置中的镜像 ID、无构建配置和禁止拉取策略；升级命令使用 Compose 2.27.1 支持的
`run --rm --no-deps -T`，不传该版本 `run` 不支持的 `--no-build` 或 `--pull` 参数。
旧容器日志是否已轮转是现场记录，不是阻止修复的前置要求；候选部署后的 `10m × 3` 仍为硬性检查。
迁移执行及 ledger/schema 读回也复用现有 Docker/无交互 sudo 兼容入口；不得假定部署账号可直接访问 Docker socket。

```powershell
python scripts/release_226_cos.py baseline `
  --phase9-env <受保护的phase9环境文件> --target prod `
  --signed-build <signed-build-2.4.0.json> --prefix costflow/velopack `
  --json-out <feed-baseline-2.3.4.json>

python scripts/release_226_tail.py prepare `
  --signed-build <signed-build-2.4.0.json> `
  --deploy <deploy-readback.json> `
  --smoke <production-smoke.json> `
  --feed-baseline <feed-baseline-2.3.4.json> `
  --json-out <promotion-prepared-2.4.0.json>
```

`promote` 默认仅 dry-run；真实 COS CLI 如下。先不带 `--apply` 和 `--confirm` 运行并核对计划，
再以新回执文件名执行授权的 apply。只读检查同名远端对象后，apply 取得同存储桶、同发布频道共用的
独占锁，并在锁内重新核验 feed 基线，逐个写入并回读明确列出的 2.4.0 资产，最后才写
`releases.win.json`；禁止递归上传目录。任一同名资产或 feed 基线身份不一致时必须停止；取得锁后的
异常保留锁供核验，不自动释放。

锁不按版本另建，不设超时、续租或自动抢占。锁内记录随机持有者标识、来源提交、准备清单与 feed
哈希；正常完成全部回读并保存 `ready=false` 的 `.locked.json` 中间记录后才释放。确认释放成功后才
生成最终 `ready=true/released` 回执；后续 canary 和版本下限步骤拒绝中间记录。COS 控制请求关闭自动重试，PUT 只接受实际 HTTP 200、
DELETE 只接受 204，不能把 SDK 未抛异常当成功。当前目标的真实验证已证明 `If-Match` 不能阻止
过时覆盖，因此本协议不声称 feed 替换是 COS 原子比较交换。新资产和锁只允许创建，不允许覆盖；
取得锁前须确认存储桶版本控制从未启用（返回值中 `Status` 缺失）；`Enabled`、`Suspended`、
未知状态或读取失败均拒绝执行。

中断、超时或写入结果不明时不得直接重跑、自动删锁或恢复旧 feed。先停止旧发布进程并确认无在途
请求，读取锁持有者、当前 feed 和全部相关资产的准确哈希，再按明确授权恢复；不以锁的年龄判断失效。
解锁请求至多发送一次，结果不明不能重试删除，以免误删后续发布者的锁。此锁约束共同使用本入口的
发布程序，不阻止有凭据的操作者绕过程序直接写 COS；发布期间必须保持单一写入者。旧的裸 coscmd
发布/回滚与未签名上传入口已退役，其只读历史证据验证仍保留。

```powershell
python scripts/release_226_cos.py promote `
  --phase9-env <受保护的phase9环境文件> --target prod `
  --prepared-manifest <promotion-prepared-2.4.0.json> --prefix costflow/velopack `
  --apply --confirm "PROMOTE COSTFLOW 2.4.0 FEED LAST" `
  --json-out <feed-promotion-readback.json>
```

feed-last 写入和绕缓存 readback 完成后，必须由真实已安装 2.3.4 客户端从该 feed 更新至 2.4.0，并通过
self-test、首次启动与第二次启动激活检查；只有这份发布后 canary 通过，才允许提高 `MIN_CLIENT_VERSION`。
`scripts/release_226_canary.py` 使用仓库外的新目录及 Windows Sandbox；它不会重用用户的已安装目录。
需要传入 signed-build、prepared-manifest、feed-readback、从官方 2.3.4 便携包提取的已签名 Update.exe、官方已发布的 2.3.4 Setup、
CA 公钥证书和输出路径；先用旧 Setup 在 Sandbox 中真实首装并核验 2.3.4 字节，不能在空目录用更新器代替首装。
Update.exe 必须与该基线安装后的更新器逐字节一致；不要使用新版本中重新签名的副本。
打包和 canary 的 CA 必须来自实际签名证书链的根证书。`scripts/Test-SigningCa.ps1` 在构建前及
Full Setup 打包前验证该绑定，不修改主机信任库，也不替代安装包的 Authenticode 检查。
2.2.7 候选因打包 CA 与签名链不匹配而撤回更新源，资产和失败证据保留；2.2.8 继续使用已接受的
2.2.6 feed/full 包作为升级基线，不能按目标版本号减一推算基线。
2.4.0 使用当前正式发布的 2.3.4 feed/full 包为基线。
正式执行的确认文本为 `RUN COSTFLOW 2.3.4 TO 2.4.0 WINDOWS SANDBOX CANARY`。

canary 在隔离窗口中启动真实 2.3.4 客户端，由操作者走「检查更新 → 下载 → 安装」入口；不能直接调用
Update.exe 应用 2.4.0 full 包来替代用户路径。验收应保留实际下载/应用日志、delta 或明确 full fallback
结果，并把安装后的 CostFlow.exe SHA-256/大小与已签名 full nupkg 内的唯一 EXE 对比；同签名但不同
字节也必须失败。人工点击本身不是通过证据。
操作说明保留在 `ATTENDED-CANARY.txt` 并由执行者提示，不依赖 Sandbox 中的记事本组件。
第二次启动前必须验证主窗口确实已最小化且不在前台，再验证第二次启动恢复并激活原窗口。

随后由 `scripts/release_226_finalize.py` 以非 force fast-forward 更新 main、创建 annotated `v2.4.0`，
按「创建草稿 → 无覆盖逐项上传 → 完整草稿读回 → 公开发布 → 不可变读回」完成 GitHub Release。
精确身份的未完成草稿可续传；已公开但非不可变的发布会被拒绝。该入口默认 dry-run，正式确认文本为
`FINALIZE COSTFLOW 2.4.0`。最后由 `release_226_tail.py finalize` 与 `terminal` 验证全部终结回执。
公共 `v2.3.4` 标签、版本化资产、feed 快照和历史证据在全过程保持不变。

若发布后需要恢复更新源，以下入口只恢复准备清单中已经绑定的 2.3.4 feed，不接受另选旧文件，
也不改服务镜像、业务数据或最低客户端版本。若版本下限已经提高，必须先按对应服务恢复方案核验
旧客户端仍可使用，不能把 feed-only 成功当作整个系统回滚成功。先去掉 `--apply/--confirm` 只读预检；
实际恢复与推广共用同一频道锁，锁内核验当前 feed 只能是该候选或其已绑定的旧 feed，同时验证旧版
安装包仍可下载且哈希正确。已有锁必须先经过前述人工中断核验，不能用回滚入口绕过。

```powershell
python scripts/release_226_cos.py restore-feed `
  --phase9-env <受保护的phase9环境文件> --target prod `
  --prepared-manifest <promotion-prepared-2.4.0.json> --prefix costflow/velopack `
  --apply --confirm "RESTORE COSTFLOW 2.3.4 FEED" `
  --json-out <feed-restore-readback.json>
```

从 `deferred_v1` 返回2.3.4前，停止新的写入并处理完物化任务，由仍运行的候选完成全量 eager 发布；保留059和上线后已接受的修改。详见 [CLOUD_PUBLICATION_CLIENT_BOUNDARY.md](CLOUD_PUBLICATION_CLIENT_BOUNDARY.md)。

## 4. 历史 Inno Setup 路径（不用于当前正式发布）
`CostFlow.iss` 已写好。装好 Inno Setup 6 后构建：
```powershell
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" CostFlow.iss
# 产物: release_out\CostFlow_X-Setup-2.0.0.exe（历史安装目录快照）
```
特性：**每用户安装**到 `%LOCALAPPDATA%\Programs\CostFlow`（无需管理员；自动更新换码也不需要管理员）、
建开始菜单/桌面快捷方式、带卸载、安装器图标=绿色徽标、用户数据（`%APPDATA%\CostFlow`）卸载不删。
当前正式发布只使用 §3.2 生成并签名的同一资产清单；本节保留历史迁移说明。
> 向导文案目前是英文（Inno 默认未带简体中文语言包）；要中文向导可后续加 `ChineseSimplified.isl`。

---

## 7. ★Velopack 自动更新流程 (2026-06-24 起新方案, M5 完成)

owner 决策 2026-06-24: 老 Inno Setup + 手糊 cmd helper 流程经历 4 轮翻车,
迁移到 Velopack 框架. 详见 `docs/MIGRATION_TO_VELOPACK.md`.

### 7.1 一次性准备

```powershell
# 装 Velopack CLI (需 .NET 8 SDK)
winget install Microsoft.DotNet.SDK.8
dotnet tool install -g vpk
# 另需安装 Inno Setup，并把获批代码签名证书及私钥导入 CurrentUser\My
```

用 `Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert` 核对证书指纹、有效期与私钥可用性。2.2.3+
Build 只接收 40 位 `-SignerThumbprint`，不会从命令行或环境变量读取文件式签名密码。

### 7.2 生成普通更新与 Full Setup

不要直接调用 PyInstaller、vpk 或 Full Setup 子脚本拼装正式发布。正式资产必须由 §3.2 的一次
`scripts/release.ps1 -ReleasePhase Build` 生成，确保 Portable、Setup、Full Setup、full/delta nupkg 和 feed
来自同一 exact-H invocation，并由同一证书签名、哈希和清单绑定。

### 7.3 发布与客户端更新

按 §3.3 取得部署、smoke 与发布前 feed 基线后，由独立 release tail 对明确资产逐个条件写入和 readback，
并把 feed 留到最后；随后再取得真实 2.3.0→2.3.1 更新 canary。老用户由 Velopack 从已验证 feed 更新；
新用户只接收同一清单中的 Full Setup。任何资产都不能
通过目录级上传绕过清单、条件写入或远端哈希核验。

### 7.4 老用户 Inno Setup 路径 (过渡期保留)

迁移期内老 Inno Setup 装的用户继续用老的 `CostFlow.iss + setup.exe + fix_update.cmd` 路径,
所有手糊代码保留不删. 6 个月后全员迁移到 Velopack 再删 (M7 收尾).

## 随包业务数据库

随包数据包含项目、流程、预算、合同等业务明细，以及本组织的历史成本报告目录和正文。可以在断网时打开已保存的报告。正式报告使用已发布的快照内容，历史 HTML 版本保留原文。在已恢复的源库中，通过报告版本记录和项目归属核对旧报告所属组织。

已安装随包数据库的客户端通过“检查更新”逐版应用增量包，使用本机基线重建并核对每一版的完整内容。更新源须保留这些版本的增量资产和完整包摘要。增量链缺失或损坏时，客户端报告更新失败，用户可继续打开当前本地数据。

正式构建的输入包括独立核对的 `business.sqlite` 文件及其 SHA-256。将 `-BusinessEditionPath` 和 `-BusinessEditionSha256` 传给 `scripts/release.ps1 -ReleasePhase Build`。发布脚本比对打包目录和完整更新包内的实际数据库字节，并将摘要写入签名构建记录。

从隔离恢复的 PostgreSQL 副本导出，先核对备份时间、组织、项目目录和当前业务发布修订。配置指向该副本的 libpq 连接，运行 `python -m scripts.export_business_database --org <组织> --captured-at <备份时间含时区> --output <私有构建路径>/business.sqlite --master-key-file <私有密钥文件>`。归档凭据、登录会话和密钥保留在发布包之外。数据库格式按记录加密；客户端第一次登录从匹配的业务 API 取得组织读取密钥，Windows 用户配置保存离线读取所需身份及密钥。修改通过原在线权限和提交入口执行。

API 的 `COSTFLOW_BUSINESS_EDITION_MASTER_FILE` 与导出器使用同一私有密钥。`COSTFLOW_BUSINESS_EDITION_PUBLICATION` 指向按组织发布的补丁目录。`python -m scripts.publish_business_edition_patch --org <组织> --previous <旧库> --current <新库> --publication <目录> --master-key-file <私有密钥文件>` 写入不可变补丁，再发布版本转换信息。联验时用真实登录验证密钥、旧库持续可查、变化后的修订和内容一致，并检查实际网络传输量。产品包与服务均完成联验后再提升正式更新源。

导出新库时可同时传入 `--update-from <旧库> --publication <目录>`。导出器根据实际内容目录判定是否产生补丁。完全相同的两次导出传输零字节；同一事件之后才完成的财务结果或保存的报表按快照时间顺序独立发布。各页面继续使用原有业务修订。正常飞书登录在现有 `/auth/me` 响应内返回该组织的读取密钥，也可通过已认证的密钥接口补取。

业务 API 启用随包数据库时，同时加载 `business_api/docker-compose.business-edition.override.yml`。在主机上设置 `COSTFLOW_EDITION_HOST_KEY` 为导出时使用的私有密钥文件路径，设置 `COSTFLOW_EDITION_HOST_PUBLICATION` 为补丁发布目录。API 以只读方式挂载这两处。先在隔离环境验证同组织首次登录取得密钥、重启离线读回以及补丁内容，再切换正式客户端。回退到原 API 和原客户端时保留已发布的基线与补丁文件，供使用该基线的客户端恢复。更新传输中断时，客户端继续显示上一次完整提交的数据。

### 持续发布业务数据

在隔离环境演练 `094_business_edition_notifications.sql` 后，由后台发布负责人在源数据库启用。触发器随事务提交通知发布器，通知只表示有业务变化。同一事务的多行变化合为一次通知。数据库回滚和空闲期间不会发送该通知。

在独立 Linux 构建主机上，以专用服务用户运行下列命令。使用和导出器相同的 Python 构建环境、组织及密钥，在服务用户的 libpq 配置中登记两个连接。主库连接负责接收通知，源连接读取同库的一致快照。可将源连接指向同集群的物理只读副本。发布器校验集群标识、数据库名和回放位置，两个连接都需要读取 `pg_control_system()` 的权限。为状态目录预留当前库、暂存库和一次完整导出的磁盘空间，并限制目录访问。

```sh
python -m scripts.follow_business_database --org <组织> --seed <首版已签名安装包内的库> --state <私有状态目录> --publication <API只读挂载的补丁目录> --master-key-file <密钥文件> --primary-service <主库连接名> --source-service <源库连接名>
```

由系统服务监督该进程。首次启动和监听连接恢复时核对当前数据，随后等待已提交的变化。生成新库和补丁期间，客户端继续读取上次完整提交。发布器在本地保存前次生成的基线，重启后会续完已经写出的补丁。后继安装包取同一发布链上已核对的完整库。回退时先停止发布器，再切回已核验的服务与客户端。保留当前库、补丁和原签名安装包。需要撤回 094 时，在数据库迁移控制器内用单一事务执行 `scripts/rollback_business_edition_notifications.sql`，并核对原有业务行、修订和迁移记录。
