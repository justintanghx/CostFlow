# CostFlow 2.2.2 最终全量上云版实施计划

状态：**批准并执行中**
批准日期：2026-07-13
精确开发基线：`f353dc1c0ccbcafdee6474a3076eca16656ee497`
基线 tree：`9da186cc3aee70bcd99009c443979b4a3949f202`

本文件是 2.2.2 的 tracked 交付合同。最终 `main`、生产部署、签名包、COS feed
与 annotated `v2.2.2` tag 必须绑定同一提交。不得从基线以前的本地 `main` 开发，
不得把“代码存在”“接口已建立”或局部单元测试替代完整用户路径验收。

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

## 5. 一次性数据权威重建

1. 冻结旧客户端写入；备份本地 SQLite、云 Postgres、服务端代码/镜像、env、compose、Kong、feed。
2. 对源 SQLite 每张表作显式分类：durable业务事实、180天历史、可重建派生、cache/runtime、
   schema、sync/conflict control、local-private；任何未分类表阻断。
3. 源文件在打开前绑定 SHA-256；只读 immutable inventory 生成逐表行数和 canonical hash。
4. 仅上传 durable facts 和最近180天历史。cache、sync state、旧派生数据不上传。
5. staging 验证43业务表、实际最新计数、五层结果、14视图、FK 和内容 hash。
6. 生产切换：本地存在的业务事实权威 upsert；云端独有业务行写 tombstone；云账号、角色、
   MFA、session、permission/config、diagnostics、release state 保持不动。
7. 服务端重新运行识别、拆分、汇总和 projection jobs。
8. parity 全绿后，把旧 SQLite 加密移出运行路径；应用绝不读取。
9. 隔离30天后才可自动删除，且删除必须以 parity 证据为前提。

## 6. 不卡顿硬门

验收环境为 Windows 宿主机和4核/8GB隔离环境；冻结生产规模与2倍数据；正常网至少
10Mbps/RTT≤50ms，弱网3Mbps/RTT150ms。

| 操作 | 2.2.2 硬门 |
|---|---|
| 点击/导航反馈 | ≤100ms 或立即显示进度 |
| UI event-loop gap | P95≤50ms，最大≤150ms |
| 登录 session-ready | P95≤5s，最大≤10s |
| 主窗口可交互 | session-ready 后≤2s |
| 视图/筛选/排序/汇总 | 热P95≤1s；冷P95≤3s、最大≤5s |
| 单元格提交 | 100ms内pending；云确认P95≤2s、最大≤5s |
| 多用户传播 | 正常P95≤1s；弱网P95≤2s、最大≤5s |
| 编辑后增量重算 | UI不阻塞；P95≤2s、最大≤5s |
| 导入/导出/全量任务 | 进度≤500ms；取消≤1s；UI最大gap≤150ms |
| 大型传输 | `1.5s + gzip_bytes / 300KB/s` |
| 服务端500行查询 | P95≤300ms、最大≤1s |

实现要求：网络、转换、重算、Excel/PDF I/O 离开 UI 线程；generation/cancel 防旧结果 repaint；
同步 provider 进入受控 threadpool；有界 psycopg pool + query/pool-wait 指标；持久 HTTP 连接；
Nginx gzip、SSE 禁代理缓冲；导入流式读取；分页全部验证后一次发布。

## 7. 自动化与发布硬门

- 登录 race、一次 session_unknown retry、其他401关闭。
- 14视图触碰 DAO/fallback 即失败；所有 UI shared SQLite 写为0。
- 全 mutation/job/import 矩阵通过真实 PostgreSQL 权限、OCC、幂等、audit 和 revision 测试。
- 11/11 导入完成真实 UI→preview→confirm→Postgres→第二客户端一致。
- >500行、并发导入、漏SSE、断线、删除与旧编辑并发、180天 prune。
- diagnostics ID 贯通客户端/API/DB/job；30个既有AI工作流结果只落云。
- 不新增 skip/xfail，不弱化断言。

`scripts/check.ps1` 只运行一套无 maxfail 的 `pytest -n 8 --dist loadfile` 完整门，并保留
compile、JUnit 解析、ruff 和 docs 检查。最终精确提交只运行一次完整门。

独立验收使用 Windows 宿主机 + Windows Sandbox、两个账号、同一项目、独立安装/缓存；
如实报告为两套隔离 Windows 环境，不冒充两台物理电脑。覆盖业务操作、事件/revision/hash、
弱网、旧缓存哨兵，以及遮挡窗口/任务栏/二次启动/最小化恢复/NumPy/pandas/零错误弹窗。

### 完整 Supabase 裸机重建硬门

完整 Supabase 平台角色、ACL、扩展及数据裸机重建验证必须在发版前通过，且只允许在本机
Docker/WSL 创建的一次性隔离环境执行。验证不得连接、覆盖或重建生产数据库，不得删除或
重建真实用户账号，也不得把 Docker/WSL 变成桌面客户端的运行依赖。

硬门必须：

- 绑定已验证备份、精确 Supabase 镜像 digest 及该镜像对应的初始化/迁移流程；
- 等待初始化阶段结束后的最终 PostgreSQL 实例持续稳定健康，不能以中间阶段的
  `pg_isready` 作为完成证明；
- 恢复并验证平台角色和 ACL、`auth`、`storage`、`graphql`、`cron`、`net`、RLS、
  `costflow_business NOLOGIN`、43 张 CostFlow 业务表；
- 验证账号 UUID/MFA、对象权限、业务计数和内容哈希，不在日志或证据中泄露密码 verifier、
  token、邮箱或其他敏感值；
- 生成绑定精确 commit/tree/source archive、镜像 digest、备份 SHA-256 和底层机器结果的
  不可变证据，并在成功或失败后只清理该验证创建的容器、卷和临时文件。

精确镜像来源、初始化链、角色权限、数据一致性或恢复过程任一无法证明时，发布必须停止。

### 公网 8443 关闭硬门

2.2.2 不保留 2.2.1 的公网 8443 过渡期。在 `api.costflowx.com` 的 Auth、Business API、
Admin API 和 AI Gateway 全入口 smoke 通过后，必须审计有界的近期 8443 访问日志并证明无
外部系统依赖，随后在发版前只关闭公网 8443 入口。容器内部端口、Kong 与服务间通信不得
因该操作改变。

关闭前必须保存可验证、可执行且不含秘密的重新开放回滚步骤；关闭后必须同时证明旧公网
入口不可达、`api.costflowx.com` 全入口仍正常。日志依赖结论、入口变更、回滚材料或双向
可达性验证任一无法证明时，发布必须停止。

### 发布顺序

1. 提交版本号2.2.2、tracked plan/attestation、文档。
2. 在本机 Docker/WSL 一次性隔离环境通过完整 Supabase 裸机重建硬门并清理隔离环境。
3. 保存完整回滚材料。
4. 先部署向后兼容的增量迁移、API、worker、SSE。
5. 通过 `api.costflowx.com` 生产 smoke。
6. 审计近期 8443 访问日志；确认无外部依赖后仅关闭公网入口，保存重新开放步骤，并验证
   旧入口不可达、`api.costflowx.com` 全入口仍正常。
7. 从精确提交无缓存构建并签名 EXE/Setup；独立 GUI 验收。
8. 上传版本化资产并逐项回读 size/hash；最后上传 `releases.win.json`。
9. feed 可下载后才提升 `MIN_CLIENT_VERSION=2.2.2`。
10. 宿主机/Sandbox 更新后 post-promote smoke。
11. 快进 `main` 并创建 annotated `v2.2.2` tag。

发版入口不得修改源码版本；必须只接受已提交版本、生成 immutable promotion manifest、
强制 feed 最后上传并回读验证。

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
