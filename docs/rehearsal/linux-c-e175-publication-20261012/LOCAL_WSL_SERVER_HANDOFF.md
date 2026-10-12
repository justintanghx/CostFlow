# 本地 Linux / WSL server632 交接与失败状态

## 最新状态：已执行一轮失败，后续复现已停止

以下本机事实来自作者报告及父任务已读取的结果；本代理没有读取本机原始字节，也没有将这些报告替换为亲自验证的原始收据。

- THUAIXIN 于 **2026-10-12 12:19:17–12:33:31 UTC** 在固定 e175/tree 上执行 server632，耗时 14 分 14 秒：**205 通过、1 失败、426 错误、0 跳过**。recovery15 通过；此前 publication42 未重跑。**server632 未通过。**
- 1 failure 为正常 `ComputeJobCancelled` 被误包装。本地两行修复候选为 `bc35ec5bb2b22a62b951c3e7ffc62bdf66cf688e` / tree `4ba15076c818de719b1a40a599985b7dc7d04274`；受控对照为旧版本失败、新候选通过，另有 14 项回归通过。这里只记录独立文本审查及作者/父任务报告；候选未 push、merge 或 publish，不构成新版本整体验收。
- 426 errors 是测试 PG 服务 abort 后的级联；真实触发原因尚未证实。纯 fixture 250 次通过不能替代业务负载，也不能排除原失败。
- 后续原前 192 节点复现被平台以 **cybersecurity risk** 拦截，已经停止；不得改写命令、换路径或其他方式重试绕过。14:32:55 UTC 的安全回查报告无本次进程/容器残留，既有 63 个容器、4 个卷保留。

本机证据位置（路径仅供父任务/本地执行者定位，未在本代理环境读取）：

- 原始结果：`C:/Users/thuai/Documents/Codex/2026-10-12/task-3/local-wsl-server-e175/results-server632-20261012/`
- 修复报告：同一任务根目录下 `focused-reproduction-results-20261012/RESULT.md`
- 安全证据：同一任务根目录下 `prefix192-safety-stop-evidence-20261012/safety-final-state.json`

**下面保留的准备、启动、数据库和测试步骤均为旧交接历史，已被本节状态取代，不是当前下一步执行指令。不得据此重复启动测试或复现。聚焦修复结果与此前 publication42 不能拼成修复候选的整体验收。** 本次纠错仅更新文档；没有数据库测试/复现、Docker 启动或下载。文档的持久保存不构成测试或复现批准。

## 原交接历史（准备时状态）

2026-10-12 UTC。供本地执行代理使用，无需非技术用户粘贴命令。本文件不构成启动授权：用户对启动已安装 Docker Desktop、必要下载、建立隔离影子数据库及执行 server632 的批准仍待父任务确认。未启动 Docker、WSL、下载或测试，未更改本地系统、main 或任何生产资源。

## 固定目标与已知边界

| 项目 | 固定值 |
|---|---|
| 执行源码 | `e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d` |
| 源码 tree | `8ecb5d37db7643e8ae795536a4a84cde1944d805` |
| 原源码分支 | `prep/unsigned-package-retention-20261010` |
| Python | `3.13.7`；应用运行时 113 个已锁定依赖 |
| cloud-dev.lock SHA256 | `f9b3e560dcd1f62a1ddde8c8f61447a1dd33944b3c9725b8a3e249fa19163477` |
| cloud-build.lock SHA256 | `bf8824b83da90e76b9bd4854d756d08ba3e85f934ffe13ca9ae529e83d500002` |
| 普通影子 PostgreSQL | `server_version_num=150008`，数据库 `costflow_shadow` |
| 已验证普通 PG 镜像 | `postgres@sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809` |
| recovery 固定镜像 | `supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b` |
| recovery Linux/amd64 manifest | `sha256:caae3d066f437332d593011e3e7ecf78ab005ce9b89378efd53f97f0410563ad` |
| 需执行集合 | 原生 Linux C `server` 分区：632 个节点，包含 recovery15 |
| 既有可复用结果 | 同 e175/tree 的 publication42 全通过，详见本目录原始收据与 JUnit |

没有原生的 server617/recovery15 子分区。不得自行编辑 selection、添加 skip/deselect、改变 PG 版本、替换固定镜像或补造分区收据。归档文档所在 prep 分支不替代执行源码。e175 与 integration `ad4b01434815ab6149fbd3b40e0b889be544bbf8` 已分叉；结果仅归属于 e175。

## 历史：批准后的前置判断

1. 保留本地现有 dirty/ahead 工作；创建单独、明确绑定 e175/tree 的干净工作树，不移动 main。遵守 AGENTS 的工作树数量及生命周期限制。WSL 内使用任务专属 Linux 文件系统目录、venv、Docker client 配置和输出目录，避开桌面凭据及真实用户资料；不修改 HOME 等系统变量，不直接删 WSL/Docker VHDX。
2. 父任务仅报告 Docker Desktop 29.8 已安装但未运行，Ubuntu/docker-desktop WSL2 已注册，C 盘约 383 GiB 空闲；这些事实未由本代理复验，**不证明 WSL、Docker 数据盘容量或启动授权**。批准后先启动已有环境，验证 Linux/amd64、可用 Docker daemon、WSL 到影子数据库的实际 loopback 连接。不可把故障改成 `0.0.0.0` 发布或远程 DSN。
3. 仅记录 daemon ID、Name、ServerVersion、storage driver、CPU/内存、实际 backing 容量/配额/inodes、运行容器/卷/缓存清单；不输出 endpoint 中的凭据、Docker config、进程环境或密码。核对是已授权的本地 Desktop daemon。云端失败 daemon ID 为 `9f6fba0b-e4dd-4f6f-8834-90902c7d7cef`、driver `vfs`；Name 变化不能证明存储独立。同 ID 或 backing 仍不可见时不能仅凭客户端剩余空间盲目拉取。
4. 用原 `docker image inspect <精确镜像引用>` 判断两镜像是否已缓存并核对 RepoDigests/platform。缺镜像需进入用户批准的下载范围；ENOSPC 或其他失败时停止，不自动重拉、换 tag、prune 或扩大磁盘。Supabase 48 层压缩约 680.8 MB，VFS 会累计复制；此前估计仅是规划情景，真实展开量未知。Desktop backing 空间必须独立核实。
5. 应用 Python 必须为 3.13.7，锁及运行时通过原 `scripts/cloud_dev.py doctor`。缺运行时按原 `scripts/cloud_dev.py setup --venv <新任务venv>` 准备，禁止覆盖现有 venv。该命令会下载锁定 wheels，并为 crcmod 构建源码；缺 Python、编译工具或 Qt 系统库需明确标出新依赖/权限，先交父任务判断，勿擅自 apt/sudo 或改锁。e175 原 Linux CI 的库列表为 libegl1、libgl1、libglib2.0-0、libxkbcommon-x11-0、libxcb-cursor0、rclone；不要宣称本地已具备。

## 历史：仅测试环境及数据库准备

由执行代理构造最小子进程环境，允许必要本地 PATH/locale 等，不继承腾讯、生产数据库、登录会话、浏览器 profile、PGSERVICE 或其他 libpq 路由。空白任务 Docker client 配置不加载桌面 registry 凭据；若匿名固定镜像获取失败则停止，不配置凭据。Docker transport 只能使用已核实的本地 route；test fixture 的 `docker` 调用须到同一个已绑定 daemon。

需要的测试变量如下（端口由执行代理实际保留并验证，路径为其任务目录）：

| 变量 | 内容 |
|---|---|
| `QT_QPA_PLATFORM` | `offscreen` |
| `PYTHONFAULTHANDLER` | `1` |
| `PYTHONDONTWRITEBYTECODE` | `1` |
| `COSTFLOW_TEST_POSTGRES_TARGET` | `shadow` |
| `COSTFLOW_TEST_POSTGRES_DSN` | `postgresql://costflow_business@127.0.0.1:<port>/costflow_shadow` |
| `COSTFLOW_TEST_POSTGRES_ADMIN_DSN` | `postgresql://postgres@127.0.0.1:<port>/costflow_shadow` |
| `COSTFLOW_CI_SOURCE_COMMIT` | 固定 e175 完整 SHA |
| `COSTFLOW_TEST_APPLICATION_PYTHON` | 通过 doctor 的任务应用 Python |
| `PGPASSFILE` | 新建空白 0600 任务文件，避免读取私人 pgpass |
| `DOCKER_CONFIG` | 新建空白任务 client 配置目录 |
| Docker route | 原 Docker 调用及 fixture 均使用验证过的本地 endpoint；无远程凭据 |

保留 `PYTEST_ADDOPTS` 为空；不设置真实 schema、业务 policy override、PGSERVICE、PGHOSTADDR、生产 URL 或任何生产 secret。recovery helper 自行生成一次性容器密码，执行者不读出或保存其值。

普通 PG 容器沿用本目录已实际验证的隔离规格：精确普通 PG digest、唯一任务名称/run-id 标签、127.0.0.1 绑定、`costflow_shadow`、synthetic trust、1 CPU/2 GiB/256 pids，无用户目录挂载；启动后读取实际 ID、image、labels、绑定和 SQL version150008。原 `.devcontainer/init-test-db.sql` 创建 NOSUPERUSER/NOBYPASSRLS 的业务角色及 synthetic 角色。随后执行原 `scripts/prepare_ci_postgres.py`，它只接受空的 loopback shadow 并运行原 synthetic baseline/migrations。任何非空库、身份/版本/路由漂移或非 loopback 绑定均阻塞。

本目录 `prepare-shadow.py` / `run-publication.py` 是云端已发生动作的原始证据，含固定云端绝对路径，**不是可直接在本机重放的安装器或新 runner**。本地执行者只沿用其中已验证的隔离步骤及原源码入口。

## 历史：唯一 C server 入口与证据

在干净 e175 工作树、已验证 runtime 和上述测试环境中，使用原入口，输出必须为新的任务目录：

```text
<application-python> -B scripts/ci_postgres_partition.py --platform linux --lane c --partition server --output <new-server-output>
```

这是原交接时尚未本地执行的既有 runner 参数组合；当前已完成一轮失败，后续复现已被拦截并停止，不能按本段再启动。collection 应与归档 `server-nodeids.txt` 的完整 632 节点集合相同（不仅计数）。先前完整 C collection 为 737：server632、publication42、Windows63。保存整个调用 stdout/stderr、UTC、退出码、elapsed、timeout/中断状态，保留原 runner 生成的 collection 日志、canonical nodeids、selected nodes、partition.json 和 JUnit；不截断成功前日志。父任务已有 35 分钟 C 调用硬限时实践；本地可沿用该有界调用，超时属于失败/不完整，不能强记通过。

成功须原收据记录 clean e175/tree、Python/locks、150008、executed=true、passed=true、精确节点匹配、632 tests、0 failure/error/skip，且实际退出0。用 e175 原 `read_partition` 解码并校验所有引用。失败、拒绝权限、下载失败或中断时保留已产生证据及环境状态，标记未执行/不完整节点，不为跑绿修改源码。只跑缺失的 C server；不运行 A/B、Actions、发布、部署、签名、恢复真实库或任何 Tencent 命令。

原 `.github/workflows/ci.yml` 的同一个 Linux job 还包含 A/B 的 SDK、age/Nginx、PG16 native prerequisite 等步骤，它们不等于 C server 的新增资格要求。本次不照搬整个 job。C runtime/collection 若出现具体缺依赖，报告实际阻塞，再交父任务处理；不要凭猜测预装整套 A/B 工具链。

## 历史：资源清理与结果使用

批准执行后记录初始 inventory 及每个新资源的完整 ID/name/image/labels/mounts/run-id。recovery15 使用原 fixture / ownership-bound helper 创建自己的 loopback Supabase 容器和 synthetic seed；原 finally 清理机制保持不变。中断遗留时，仅在重新验证精确归属和无其他用户之后，按明确资源清单用 owning tool 处理本轮容器/卷/任务目录；不按名字前缀批量删，不 `system prune`，不删除既有 images、桌面文件或 VHDX。先保全证据再清理，并记录 absence readback。镜像是否保留作为缓存须父任务决定；不得把 zero-links 当作全局删除授权。

publication42 可在同 source/tree 下复用为该分区的已完成证据，不需为本次缺失 server 重跑。server632 成功仍仅是本地 Linux C 部分；它不会单独满足完整 A/B/C 合并验证（还缺同源其他分区证据）、Windows/DPAPI、hosted authenticated CI、platform Install/Start、diverged integration candidate、正式恢复或 release。不要仅将 server+publication 两份 receipt 传给原完整 verifier 并声称整门通过。

## 历史：当时云端可独立完成事项

已有权限下的 publication 归档、节点/配置核对与本地交接已完成。server632 缺精确 Supabase cache/已验证可用 backing storage；另一已有迁移 client 的相同 daemon ID 和不同 Name 不构成可用环境证明。现阶段没有额外已授权、能解除该阻塞的云端实作：停止重拉/重复审计。其余完整门、Windows、签名/发布及 production/恢复工作均不能由本次 C 部分结果替代；具体后续执行需父任务既有授权与相应环境，不新增资源或扩大权限。
