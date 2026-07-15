# CostFlow 2.2.2 最终全量上云版实施计划

状态：**批准并执行中**
批准日期：2026-07-13
精确开发基线：`f353dc1c0ccbcafdee6474a3076eca16656ee497`
基线 tree：`9da186cc3aee70bcd99009c443979b4a3949f202`

本文件是 2.2.2 的 tracked 交付合同。最终 `main`、生产部署、签名包、COS feed
与 annotated `v2.2.2` tag 必须绑定同一提交。不得从基线以前的本地 `main` 开发，
不得把“代码存在”“接口已建立”或局部单元测试替代完整用户路径验收。

Plan text identity contract: `Plan SHA-256` is computed from UTF-8 logical
text after removing an optional UTF-8 BOM and normalizing only CRLF/CR line
endings to LF. No other character, whitespace, ordering, or content is
normalized; any such drift changes the binding hash and is release RED.

## 1. 完成定义

2.2.2 只有同时满足以下条件才可称为最终全量上云：

1. PostgreSQL 是唯一共享业务权威。
2. 普通运行时共享业务数据的本地读取、写入、回退、待同步队列和共享计算均为零。
3. 本地只允许在线校验 revision/hash 的加密只读云缓存，以及凭据安全引用、设备/UI
   设置、脱敏诊断、更新元数据、用户主动导出和任务临时文件。
4. 断网、manifest 不可达、revision/hash 不符或缓存半下载时，不展示旧业务数据并禁用编辑。
5. 相同 scope/event sequence 的所有用户得到相同 revision 和内容哈希。
6. 拆分、识别、汇总、重算全部由服务端任务产生权威 revision。
7. 14/14 视图、11/11 导入和全部保留编辑入口通过真实 PostgreSQL 验收。
8. 当前电脑 durable 本地业务数据作为一次性切换权威，完整重建云端业务事实；
   cache/runtime/schema/sync/conflict state 和可重建派生数据不上传为权威。
9. `api.costflowx.com` 公共 TLS 是唯一桌面生产入口。
10. 完整质量门、staging、签名包、宿主机 + Windows Sandbox 双客户端、生产 smoke、
    更新源推广和 post-promote smoke 全部通过。

## 2. 单一客户端云运行接口

建立深的客户端云运行模块，所有 UI 只依赖五类能力：

- 会话就绪；
- 加载权威快照；
- 提交业务 mutation；
- 启动/观察服务端任务；
- 订阅 scope 变更事件。

生产使用复用连接的 HTTP/SSE adapter；测试使用内存 adapter。模块统一处理 TLS、会话、
manifest、验证缓存、revision、幂等、冲突、重连、`Last-Event-ID` 补拉、hash mismatch
重新获取和 diagnostics。14个视图不得实现第二套网络协议或自行选择 SQLite fallback。

### 2.1 登录屏障

用户路径：登录窗口提交账号 → 云认证 → `/sessions/heartbeat` 返回显式 `active=true`
→ 才发布登录完成 → 主窗口首读。

- 登录网络全部离开 Qt UI 线程。
- active 前受保护读写不得发出。
- 只有结构化 `session_unknown` 可执行一次重新登记和一次重试。
- 其他 401 立即 fail-closed，显示 diagnostics ID，不回退本地。
- 服务端强制 session absolute age 不超过7天。

### 2.2 公网 TLS

| 能力 | 唯一生产 URL |
|---|---|
| Supabase/Auth | `https://api.costflowx.com` |
| Business API | `https://api.costflowx.com/business-api` |
| Admin API | `https://api.costflowx.com/admin-api` |
| AI Gateway | `https://api.costflowx.com/ai` |

使用 Windows 系统公共 CA 并校验 `api.costflowx.com` 主机名；生产删除 IP 默认值、内置
self-signed CA 注入和 `check_hostname=False`，且不提供旧 IP 静默回退。显式 dev/test CA
只能由非生产调用者主动配置。Nginx 提供证书到期、reload、gzip 和 SSE buffering-off 监控。

## 3. 云端 revision、事件与历史

- 字段 revision：普通单元格编辑。
- 行 revision：删除、恢复和整行结构。
- 集合/source revision：导入、批量操作和字段结构。
- projection revision：多页一致快照，只验证读取，不阻止无关字段编辑。

Mutation 必须包含 operation、entity type/id、可选 field key、expected revision、
idempotency key 和 client mutation ID。冲突返回当前云值、revision、修改人和时间；
用户只能采用云值或基于最新 revision 明确覆盖，本地不得自行比较时间戳。

服务端使用 durable change-event 表保存事件，以 `LISTEN/NOTIFY` 唤醒 SSE 消费；HTTP 负责
mutation，SSE 按 scope/sequence 推送。断线用 `Last-Event-ID` 从 durable 表补拉，漏事件或
hash 不符时重新获取完整权威快照。单元格/项目历史保留180天，删除行只在历史/恢复界面可见。

## 4. 云端权威闭环

### 4.1 14 个视图

流水、成本科目、费用类别、指标、供应商、成本科目字典、项目预算、合同台账、工人名册、
付款、成本报告、项目信息、成本汇总、流程外成本全部只能通过 API 或验证快照加载。

每个真实 UI 入口必须具备 read/edit/delete/import/refresh 用户路径矩阵；触碰本地业务 DAO、
fallback、SyncEngine、sync/dead queue、conflict inbox 或本地救援分支的参数化测试直接失败。

### 4.2 写入与任务

桌面实际发出的全部 typed mutation（包括合同归属覆盖、流程外成本、工人主数据、预算版本
rename/current/hard-delete）必须由服务端真实 handler 支持。每次 mutation 在一个事务中完成
权限、OCC、业务写、revision、audit/event、影响任务和权威回读。

所有可入队 job 必须有持久化 handler、lease/retry/dead-letter 和 output revision，至少包含
`fingerprint_source_rows` 与 `recalculate_contract_rollups`。完整识别、重新拆分、汇总和
重算只能启动/观察服务端 job，桌面不得执行共享计算。

### 4.3 验证缓存与分页

缓存 key 包含 account、org、project、view、revision、content hash。登录后先取 manifest；
完全一致才展示本地快照。变化投影的所有页必须同 revision/hash，全部完成后原子切换，旧或
半下载快照不得 repaint。用户编辑先提交云端，缓存只依据服务器确认更新。

`/source-transactions` 使用 revision-bound keyset cursor，不允许 `limit=500` 的首屏冒充全量。

### 4.4 财务权威与语义同源

服务端共享财务事实模块是所有适用视图的唯一公式入口：有合同已发生成本按每个合同
`max(合同金额, 归属付款明细合计)`；无合同已发生成本为付款明细合计；无流程成本主行金额
计入已发生成本，其已付款金额只由稳定父行 UUID 下未删除支付子记录累计；待发生成本为
`max(预算金额 - 已发生成本, 0)`；动态成本为已发生成本加待发生成本；剩余未付款为
`max(动态成本 - 已付款金额, 0)`。明确“不计入动态成本”的明细仍可查，但不得进入任何财务
汇总。客户端和各视图不得复制或改写这些公式。

`BUSINESS_SEMANTIC_PARITY_GATE` 必须盘点 11 类导入、识别、拆分、合同/付款/无流程成本、
删除恢复、revision/幂等、AI 写回及 14 视图，逐项标记共享权威复用、纯 adapter、独立重实现
或用户批准变化。未经批准变化和尚未覆盖项必须为零。所有重实现规则必须复用共享纯业务模块，
或对同一归一化输入执行 legacy 纯逻辑与完整 API→job→PostgreSQL 路径逐记录、逐字段差分。
拆分结果必须按叶行语义键形成 multiset，比较父身份、叶行数量、项目、科目、金额/币种、
识别/人工修正、合同/供应商归属、删除状态、record key/occurrence 和舍入守恒；不得用总行数、
总金额或整体 hash 代替。全部 active 真实来源的缺失、多余、字段差异、金额不守恒、重复持久化
和未识别状态漂移必须全部为零。

## 5. 一次性数据权威重建

1. 冻结旧客户端写入；备份本地 SQLite、云 Postgres、服务端代码/镜像、env、compose、Kong、feed。
2. 对源 SQLite 每张表作显式分类：durable业务事实、180天历史、可重建派生、cache/runtime、
   schema、sync/conflict control、local-private；任何未分类表阻断。
3. 源文件在打开前绑定 SHA-256；只读 immutable inventory 生成逐表行数和 canonical hash。
4. 仅上传 durable facts 和最近180天历史。cache、sync state、旧派生数据不上传。
5. staging 验证43业务表、实际最新计数、五层结果、14视图、FK 和内容 hash。
6. 生产切换：本地存在的业务事实权威 upsert；云端独有业务行写 tombstone；云账号、角色、
   MFA、session、permission/config、diagnostics、release state 保持不动。
7. `flow_transactions` 的本地权威固定为30,141条 active 源记录：`speed_lark=24,295`、
   `ramp=3,076`、`payment_lark=2,770`。本地源表没有删除语义，因此三类记录必须全部
   active upsert；不得把 Ramp 与 Payment 的5,846条记录解释为墓碑，也不得用24,295条
   speed_lark 代替生产 active 基线。必须逐来源核对 record key 集合、计数和内容 hash，
   并恢复曾被 Golden fixture 覆盖的真实 Payment 内容。
8. 以下四条既有 Golden fixture 必须从生产 parity 中排除并在验收后清理：
   `ramp/ramp:request:20260714`、
   `phase9.acceptance.20260708T145909Z/phase9-row-1`、
   `pg-source-ec4c7676954a4a86af88a0ed4078c912/row-1`、
   `pg-source-ec4c7676954a4a86af88a0ed4078c912/row-2`。新的验收 fixture 也必须使用隔离
   source namespace 并在场景结束后清理，不得覆盖真实来源键。
9. 服务端重新运行识别、拆分、汇总和 projection jobs。
10. parity 全绿后，把旧 SQLite 加密移出运行路径；应用绝不读取。
11. 隔离30天后才可自动删除，且删除必须以 parity 证据为前提。

## 6. 不卡顿硬门

验收环境为 Windows 宿主机和4核/8GB隔离环境；冻结生产规模与2倍数据；正常网至少
10Mbps/RTT≤50ms，弱网3Mbps/RTT150ms。

云端计算结果必须持久化为版本化、不可变的权威投影，并绑定输入 revision/hash、主数据
revision 和规则版本。启动、登录、切视图、排序、筛选及无关字段编辑不得触发重算；只有
真实依赖字段、主数据、源数据或规则版本变化才按受影响记录/项目增量重算。相同输入指纹的
任务必须幂等复用，旧任务不得覆盖新 revision。普通编辑不得等待全量任务。

| 操作 | 2.2.2 硬门 |
|---|---|
| 点击/导航反馈 | ≤100ms 或立即显示进度 |
| UI event-loop gap | P95≤50ms，最大≤150ms |
| 登录 session-ready | P95≤5s，最大≤10s |
| 主窗口可交互 | session-ready 后≤2s |
| 视图/筛选/搜索/排序/汇总 | 热缓存P95≤1s；冷加载500行P95≤3s、最大≤5s |
| 单元格提交 | UI pending≤50ms；正常网服务器权威确认P95≤400ms、最大≤800ms |
| 当前客户端确认重绘 | P95≤500ms、最大≤1s |
| 第二客户端传播 | P95≤800ms、最大≤1.5s |
| 单记录增量投影 | P95≤500ms、最大≤1s；不得触发全量任务 |
| 导入/导出/全量任务 | 进度≤500ms；取消≤1s；UI最大gap≤150ms |
| 大型传输 | `1.5s + gzip_bytes / 300KB/s` |
| 服务端500行查询 | P95≤300ms、最大≤1s |
| 全量权威重建 | 30,141条原始流程、43,315条既有拆分及实际重建后的精确投影数：目标≤15s、发布硬上限≤30s |
| 2倍规模权威重建 | 目标≤30s、发布硬上限≤60s；相对生产规模中位数耗时比目标≤2.2、发布硬上限≤2.5 |

生产规模与2倍规模必须在同一4核/8GB环境、同一候选H和相同数据库配置下测量；每个
数据集先预热一次，再连续测量3次；中位数用于评估15秒/30秒目标及计算比例，但30秒/60秒
发布硬上限适用于三次正式测量中的每一次，任一单次超限即为RED。2倍数据必须保持真实来源、字段、
项目和成本码分布，并使用独立主键，不得复制相同键值制造缓存优势。比例≤2.2为GREEN；
2.2＜比例≤2.5为AMBER，仅在30秒/60秒绝对门及全部结果/hash/parity门通过时允许发布，
且terminal报告必须记录两个实际中位数、未舍入比例和警告；比例＞2.5为RED并禁止发布。
比例状态必须与整体性能状态分开记录：即使比例为GREEN，只要生产或2倍规模中位数未达到
15秒/30秒目标，整体状态也只能是AMBER/PASS WITH WARNING；任一单次硬上限、结果、hash或
parity门失败时整体状态为RED。
不得通过抬高生产规模基线耗时、舍入比例或改变2倍数据分布规避判断。

实现要求：网络、转换、重算、Excel/PDF I/O 离开 UI 线程；generation/cancel 防旧结果 repaint；
同步 provider 进入受控 threadpool；有界 psycopg pool + query/pool-wait 指标；持久 HTTP 连接；
Nginx gzip、SSE 禁代理缓冲；导入流式读取；分页全部验证后一次发布。14视图、mutation、SSE
和job查询必须在生产及2倍数据执行 `EXPLAIN ANALYZE BUFFERS`，消除 N+1 和不合理全表扫描，
并按真实谓词建立组合/部分索引；批量投影写入必须使用 COPY 或集合式写入。

全量与2倍规模验收必须逐项核对结果行数、金额、识别结果、revision 和内容 hash 与权威基线
完全一致。不得用24,295条 speed_lark 或3,076条 Ramp scoped Golden 代替完整生产规模，不得
跳过识别、削减字段或弱化规则换取速度；启动、登录、切视图和无关字段编辑不得触发全量重建。

## 7. 自动化与发布硬门

- 登录 race、一次 session_unknown retry、其他401关闭。
- 14视图触碰 DAO/fallback 即失败；所有 UI shared SQLite 写为0。
- 全 mutation/job/import 矩阵通过真实 PostgreSQL 权限、OCC、幂等、audit 和 revision 测试。
- 11/11 导入完成真实 UI→preview→confirm→Postgres→第二客户端一致。
- >500行、并发导入、漏SSE、断线、删除与旧编辑并发、180天 prune。
- diagnostics ID 贯通客户端/API/DB/job；30个既有AI工作流结果只落云。
- 不新增 skip/xfail，不弱化断言。

`PRODUCT_BEHAVIOR_AND_PERFORMANCE_GATE` 使用同一份自动生成入口矩阵同时验证功能、展示、
稳定性和性能，不建立第二套重复体系。最后一个成熟纯本地行为参考只允许使用版本 `2.1.27`、
commit `08a6e0c0662752ee8797a8a0af288ae02d3932a2`、tree
`4edf410f21026441a88e772648a331e3187629db`：它仅用于只读确认功能目录、入口操作和成熟业务
语义；现存 nupkg 仅作来源未绑定的隔离 UI 辅助证据。禁止修改、优化、重构或重新打包 2.1.27，
禁止采集或比较其性能，禁止从中恢复 SQLite DAO、`SyncEngine`、`sync_queue`、本地业务计算、
本地写入或旧同步路径。

性能 profiling、修复和验收唯一目标是当前 2.2.2 exact H，证据必须绑定其 commit/tree，并覆盖
真实 Qt 入口→Cloud Runtime/API client→HTTPS→Business API→PostgreSQL/job→SSE→验证缓存
→Qt 原子 repaint。入口 inventory 与实测 operation IDs 必须完全相等；每个入口在生产/2倍数据、
正常网/3Mbps 四维记录反馈、稳定显示 P95/最大值、event-loop gap、HTTP 次数/字节、服务端
query/job、受影响记录/投影、repaint、revision/hash 和第二客户端可见时间，并证明本地业务写为
零、无全表读取/全量重建/循环同步/UI线程 I/O。热路径 P95≤1s；冷路径 P95≤3s、最大≤5s；
mutation 服务端确认 P95≤400ms、最大≤800ms；当前客户端确认重绘 P95≤500ms、最大≤1s；
第二客户端传播 P95≤800ms、最大≤1.5s；单记录增量投影 P95≤500ms、最大≤1s；长任务每
500ms 内持续进度。空表竞态必须保留旧结果并显示 loading，拒绝过期 generation 覆盖；同一
revision 的行 ID/数量/hash/汇总必须稳定，真正空结果必须显示显式空状态及 revision。报告输出
所有入口 GREEN/RED 和最慢 Top N，并明确
`performance_target=2.2.2_exact_h`、`oracle_performance_usage=REFERENCE_ONLY_NOT_MEASURED`。
候选代码变化后，只在唯一新 final H 上运行一次正式性能门；最终签名字节在 Windows Qt 入口
抽样复核。

`scripts/check.ps1` 只运行一套无 maxfail 的 `pytest -n 8 --dist loadfile` 完整门，并保留
compile、JUnit 解析、ruff 和 docs 检查。最终精确提交只运行一次完整门。

独立验收使用 Windows 宿主机 + Windows Sandbox、两个账号、同一项目、独立安装/缓存；
如实报告为两套隔离 Windows 环境，不冒充两台物理电脑。覆盖业务操作、事件/revision/hash、
弱网、旧缓存哨兵，以及遮挡窗口/任务栏/二次启动/最小化恢复/NumPy/pandas/零错误弹窗。

### 应用级恢复硬门与平台 DR 延期

2.2.2 发版前保留应用级恢复硬门：使用已验证备份在一次性隔离 PostgreSQL 中恢复 CostFlow
业务数据库，验证 43 张业务表、CostFlow 角色/RLS、账号 UUID/MFA 关联、对象权限、ledger、
计数与内容哈希，并证明生产数据库回滚/重新应用步骤。验证不得连接、覆盖或重建生产数据库，
不得删除或重建真实用户账号，也不得把 Docker/WSL 变成桌面客户端的运行依赖；证据不得包含
密码 verifier、token、邮箱或其他敏感值。

2.2.2 保留 Business API 当前实际使用的 `costflow_business LOGIN`。恢复门必须证明该角色
同时为 `NOSUPERUSER`、`NOCREATEDB`、`NOCREATEROLE`、`NOREPLICATION`、
`NOBYPASSRLS`，并继续严格验证 RLS、对象权限、43 张业务表、计数及内容哈希。本次不得
直接改为 `NOLOGIN` 或中断生产连接；“独立 LOGIN 服务角色 + `costflow_business
NOLOGIN`”的角色拆分随完整 Supabase 平台灾备延期，不阻塞 2.2.2。

完整 Supabase 平台角色、ACL、扩展以及 `auth`/`storage`/`graphql`/`cron`/`net` 的裸机重建
不属于 2.2.2 发布硬门，延期为发版后的独立平台 DR 工作。该延期不得削弱上述应用级恢复、
数据一致性或生产回滚硬门，也不得在 2.2.2 发布过程中触碰生产平台身份。

### 公网 8443 关闭硬门

用户已明确确认 2.2.0 以来没有实际用户、没有旧兼容需要且没有已知外部系统依赖公网 8443，
因此 2.2.2 不设置 24 小时访问日志审计门，也不保留 2.2.1 的公网 8443 过渡期。关闭前必须先
通过 `api.costflowx.com` 的 Auth、Business API、Admin API 和 AI Gateway 全入口 smoke，
并使用真实腾讯云 Lighthouse 工具、版本、脱敏身份上下文和 provider 只读 readback 验证精确
关闭/重开/核对命令、原始规则哈希及实测耗时；自写 `exit_code=0` 不构成回滚证明。

随后只关闭公网 8443 规则，不改变容器内部端口、Kong 或服务间通信。关闭后必须由绑定已知
外部执行器身份和全局可路由出口 IP 的公网探针证明旧入口不可达，并立即复验
`api.costflowx.com` 全入口健康。任一关闭后检查失败时必须执行已验证的真实 provider 重开
命令并回读证明原规则恢复；缺少站外探针、provider 工具/readback、回滚或新域名健康证据时
发布必须停止。

### 发布顺序

1. 提交版本号 2.2.2、tracked plan/attestation、文档；中间阶段只运行受影响测试且不构建包。
2. 通过应用级恢复硬门、focused/static 证据和真实 PostgreSQL `STAGING_STABLE` 后，自动运行
   且仅运行一次 pre-freeze 计划符合性检查；它把 staging 如实记录为 `passed`，核对完成定义、
   已有硬门与后续硬门排程，不要求尚未发生的构建或生产证据。
3. 审计全绿后冻结唯一 final commit/tree/source archive，并对该 final H 运行唯一一次无 maxfail
   八线程完整质量门。
4. 对同一 final H 进行唯一一次无缓存签名构建，并只对最终签名字节进行唯一一次独立 GUI
   验收；不得以中间构建或重复 GUI 验收替代。
5. 保存完整回滚材料，部署向后兼容的增量迁移、API、worker、SSE，并通过
   `api.costflowx.com` 全入口生产 smoke。
6. 通过真实 provider 回滚预验证后只关闭公网 8443；由真实公网探针证明旧入口不可达、新域名
   全入口健康和内部通信未变。失败立即执行并证明重开。
7. 生成独立且不可变的 prepared 清单，绑定 final H、全部发布硬门与版本化资产；上传并逐项
   回读 size/hash，最后上传 `releases.win.json`。
8. feed 可下载后才提升 `MIN_CLIENT_VERSION=2.2.2`，完成宿主机/Sandbox 更新和
   post-promote smoke，快进 `main` 并创建 annotated `v2.2.2` tag；随后创建与 tag、final H、
   prepared 及 post-promote evidence 一致的正式 GitHub Release 并回读其不可变身份。
9. 生成新的独立不可变 terminal 清单；terminal 引用 prepared 及 GitHub Release evidence 的
   SHA-256、绑定相同 final
   commit/tree/source archive，且仅当 `ready=true` 才认定 2.2.2 发布完成。terminal 不修改
   prepared，也不重复运行计划审计；自动计划符合性检查全程只有 final-H 冻结前的一次。

发版入口不得修改源码版本；必须只接受已提交版本、生成上述两阶段 immutable manifests、
强制 feed 最后上传并回读验证。完整 Supabase 平台裸机重建在发版后独立执行，不得重新打开
本次已经通过的应用级恢复门。

## 8. 回滚与停止

- migration 仅增量和可逆 tombstone。
- feed 前失败：恢复旧服务端/env/DB，保持2.2.1 feed。
- feed 后失败：恢复服务端，2.2.2 写入 fail-closed；绝不恢复本地写或 fallback。
- 不依赖 Velopack 强制降级，采用前向修复。
- 数据 hash、权限、历史、性能、签名、rollback 任一红即停止推广。
- secret emission、不可逆删除、新成本、生产 identity mismatch、P0/P1/高危安全问题强制停止。

## 9. 并行组织与工期

| 宏 | 内容 |
|---|---|
| A | session barrier、TLS、CloudRuntime、验证缓存、SSE客户端、冲突UI |
| B | typed mutations、revision/events/history/jobs、pool、session期限 |
| C | 14视图无fallback、本地写保护、异步/取消、导入导出和性能 |
| Root | 数据重建、唯一集成、文档、质量门、签名、生产与feed |

- T+0–3h：第一轮候选与缺口矩阵，不称正式版。
- T+3–8h：14视图/writes/jobs/events/performance 完整实现并唯一集成。
- T+8–11h：完整门、真实PG staging、数据演练、弱网性能门。
- T+11–14h：无缓存签名构建、宿主机+Sandbox验收。
- T+14–17h：生产备份/部署/smoke/feed/post-smoke及首轮红项余量。

## 10. 明确排除

- 完整 Web 版复刻、字符级多人光标、OT/CRDT。
- Redis、Kafka、新数据库、新付费服务。
- 重写11类parser、Business API、Kong、备份或签名体系。
- 修改 frozen Lark/Ramp transformer。
- 把文件选择、界面渲染、导出排版迁到服务器。
- Docker/WSL 成为用户运行依赖（只用于隔离 staging）。
- 用 silent fallback、旧本地计算、旧缓存、skip/xfail 或 waiver 换工期。
