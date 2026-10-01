# GitHub 优先、仅云端执行的开发基础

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

状态：2026-10-01，首次定向CI的Linux通过、Windows锁文件校验失败；最小换行修复后，
第二次Windows-only CI的18项契约（含真实DPAPI）及308项冒烟通过。
之后财务定向批次Windows19项、Linux PG15.8 33项均通过；详见交接最新终态。
未创建staging或部署，完整产品gate仍未取得通过资格。
先读 [当前交接与非绿门禁](CLOUD_DEVELOPMENT_HANDOFF.md) 和 `AGENTS.md`。
本方案不依赖开发者个人电脑、某个 AI 的历史对话或专属工作目录。

## 实际架构与最小目标

仓库是 Python/Qt，不是 Node 应用：桌面 PyQt6/WebEngine、Playwright、Excel COM，
云端 FastAPI/psycopg/PostgreSQL，另有 admin_service、ai_gateway。
不引入没有证据需求的 Redis、任务平台、前端框架或第二套备份服务。
业务权威和存储继续在云端；人工覆盖以单元格为边界，生产协议不因基础配置变更。

| 层 | 云端执行位置 | 能证明什么 | 不能代替什么 |
|---|---|---|---|
| 代码/任务 | GitHub commit、branch、PR | 可审查、跨AI交接 | 未提交执行器目录的持久保证 |
| Linux 开发 | 可丢弃 VM/容器/Codespaces | API、纯逻辑、离屏Qt、合成PG | Windows DPAPI/COM/安装升级 |
| Windows 自动化 | 独立Windows云端runner | 真实DPAPI、冻结包自检、离屏Qt | 消费版Windows、UAC、交互桌面 |
| Windows交互 | 待批准的独立云端桌面 | 双客户端绘制、登录、取消、安装升级 | 自动由hosted runner取得资格 |
| staging | 尚未建立的隔离API/PG | 迁移/恢复、混合版本、4GB预算 | 直接拿生产当实验环境 |
| production | 现有经确认部署目标 | 已审批签名/哈希绑定资产 | 现场编译、自动接受PR部署 |

GitHub标准Windows runner是Server2025/2022、管理员/UAC关闭；私有仓库标准资源可能为
2CPU/8GB，公开仓库可能为4CPU/16GB。OS标签也会滚动，不是不可变镜像。
均不等于用户4CPU/4GB或实际桌面。Codespaces为Linux，不能提供Windows资格。
以实际账户配额、runner元数据和计费规则为准，不承诺零费用。

## 审计发现

- 远端 `origin/main` 只读核对为 `1178b2ccca247d526ae3dd564d209f341b588ab3`；
  `v2.4.6` 为annotated tag `1b03f1173239b27f833b4521fbe532b53a722fec`，
  peeled commit `095e488d85ac9c5540d8383992054922af42d2c0`，**不能与main混称同一版本身份**。
- 已有 `.github/workflows/ci.yml`：Windows retained A/B/C、Linux Docker恢复分区和
  两分区完整性核对。保留不删减；原工作流仍有浮动action标签、Python3.13、未完整锁依赖，
  Windows `PGBIN`实际PG版本也未固定。新foundation不能替代其完整门禁。
- 已有API/admin/AI Dockerfile和部署片段；无完整开发Compose/devcontainer。
  生产Dockerfile未在本轮替换，镜像digest/系统包快照仍须发布资格核对。
  本次lock覆盖桌面开发/测试、Business API和unsigned打包；admin_service/ai_gateway独立
  运行镜像的依赖锁定尚未实施，不能称为全服务构建闭环完成。
- 已有迁移、真实恢复、发布来源身份和签名工具；部分构建文档仍含历史2.4.4及个人路径。
  `build_test_unsigned.ps1`已显式退役，不调用；新入口只做不发布的测试构建。
- `requirements*.txt`含大量下限依赖。新lock固定此次解析结果，不将历史测试成绩迁移到新依赖。

## 一次性环境与统一命令

基础目标为Python **3.13.7**，这是显式选择的复现基线，不声称最新安全版。
`requirements/cloud-dev.lock`是通用平台、完整传递依赖与distribution hash锁；
`cloud-build.lock`锁pip/setuptools/wheel。`crcmod==1.7`是保留COS SDK的源码依赖，
只为它开放源码构建，关闭build isolation，使用已锁后端。Linux需编译工具；
Windows原生wheel/源码构建仍需实际runner验证。锁不保证二进制bit-for-bit重复或无漏洞。

任意授权云端checkout，在Python3.13.7下：

```sh
python scripts/cloud_dev.py setup --venv /tmp/costflow-task-venv
/tmp/costflow-task-venv/bin/python scripts/cloud_dev.py doctor
/tmp/costflow-task-venv/bin/python scripts/cloud_dev.py static
/tmp/costflow-task-venv/bin/python scripts/cloud_dev.py smoke --output /tmp/costflow-task-smoke
```

Windows云端对应新目录 `D:\task\venv`，解释器路径为 `D:\task\venv\Scripts\python.exe`。
setup拒绝覆盖已有虚拟环境；失败目录保留，选择新目录重试。输出目录必须新建且在仓库外。
`requirements/cloud-locks.json`绑定输入及lock哈希；输入变化不重新锁定会拒绝执行。
doctor仅报告版本/哈希/脏状态，不打印环境变量或DSN。
static是编译、新工具Ruff、生成文档和diff检查；不是所有产品源文件lint/完整gate。
smoke是字段保护、编码、bundle和缓存定向测试，不是业务发布资格。

开发容器（有Docker且可拉镜像时）：

```sh
docker compose -f .devcontainer/compose.yaml config --quiet
docker compose -f .devcontainer/compose.yaml up -d --build
docker compose -f .devcontainer/compose.yaml exec dev python scripts/cloud_dev.py pg --output /tmp/costflow-pg-check
docker compose -f .devcontainer/compose.yaml stop
```

Compose不发布宿主端口，不挂载Docker socket，不运行生产服务；测试DB使用tmpfs，停止即丢失。
仅合成数据允许trust认证；不要复制到生产或接入不可信共享网络。开发者容器非root。
服务共享网络namespace以使用严格loopback DSN。不同并发任务使用不同Compose项目名/数据库实例；
只换schema不能隔离advisory lock。容器全套内存/OS包和镜像digest尚未通过4GB资格。
可用 `docker compose -p <独立任务名> ...` 分离任务，禁止全局prune。

无Docker时由云环境提供独立测试PG，明确设置两条loopback `costflow_shadow` DSN，runtime角色
为`costflow_business`（NOSUPERUSER/NOBYPASSRLS），admin为`postgres`，同一显式端口。
脚本拒绝远程主机、其他库、错误角色及替代libpq路由；绝不能填生产地址。
禁止通过SSH/代理把生产转发到该loopback端口；地址检查不能证明转发后的真实目标。
现有测试schema和非shadow TARGET也会被拒绝，避免改动另一任务已存在的对象。
定向fixture自行创建独立schema。完整public-schema门禁才在全新空库调用
`scripts/prepare_ci_postgres.py`，重复执行会拒绝已有public数据；不增加“强制覆盖”选项。

## 合成规模与正确性

```sh
python scripts/cloud_dev.py workload --rows 1000 --output /tmp/costflow-workload-1k
# 在小规模通过且资源预算获批后，分别新目录运行10000/30000。
python scripts/cloud_dev.py workload --rows 30000 --output /tmp/costflow-workload-30k
```

`scripts/cloud_workload.py`移植已用合成harness：30k来源→45k叶子、100/1000变化、
四编辑者备注/金额、固定到达顺序、幂等重放、人工字段保护、全量身份/金额和双观察者内容根收敛。
直接pytest也在fixture之前检查DB路由。脚本不在默认 `test_*.py`发现范围；不自动把大规模实验塞入日常CI。
`FAIR_RECOVER=1`保留过期worker实验，`FAIR_WORKERS`为实验控制，不是生产开关。
观察者是HTTP适配器/验证函数，不是默认完整DPAPI缓存或Qt绘制；不得称为完整客户端可见时间。
内存仅采Python进程树，**不包含外部PG/容器/宿主**；SQL耗时含等待，不能当纯CPU；
外部监控必须补全总RSS/PSS、PG锁、磁盘和队列，才可讨论4GB组合预算。

## CI与构建的授权边界

新增 `cloud-foundation.yml` 只有 `workflow_dispatch`，默认不跑大规模、不构建Windows包；
contents只读、不持久化checkout凭据，actions固定已核对的v6完整SHA。
Linux PG service与Windows job分离，artifact仅测试证据/可选unsigned测试构建，保留7天。
手动触发不是独立审批：有写权限者可能触发。原CI仍在main push/PR触发，
所以未来创建PR也可能消耗原完整门禁费用，批准时必须单独列明。
当前没有配置生产deployment/environment/secret，不暗示私有仓库已有required-reviewer能力；
其可用性需实际GitHub计划核对，不能把未购买的Enterprise保护当作已生效控制。
新manual workflow尚未发布；workflow_dispatch在目标仓库/默认分支上的可调用条件须在发布审批时核对，
不承诺仅推送任务分支就能立即触发该新工作流。

Windows测试包命令（干净已提交云端checkout）：

```powershell
python scripts/cloud_dev.py build-unsigned --output D:\task\new-unsigned-build
```

只PyInstaller one-folder和`--self-test`；不改版本、不签名、不打正式安装包、不上传feed、不部署。
真实release仍须完整gate、固定身份、签名资产、备份/回滚和升级canary。DPAPI依赖用户/机器，
不能将旧用户加密缓存复制到新runner并假设可读；用户私有数据迁移与可丢弃云端重建分别设计。
自动化认证资料必须测试专用、短期且权限最小；本轮不创建任何凭据。

## 迁移、恢复与安全配置

沿用 `scripts/phase9_migration_rollback_reapply.py`、`phase9_application_restore_gate.py`、
`phase9_ops_backup_restore_monitoring.py` 与 `tests/test_phase9_database_recovery_postgres.py`。
先读各参数/目标身份，再在隔离实例执行；不在本轮调用生产部署脚本。
备份资格包含DB数据/迁移版本、角色/所有权/权限、扩展、必要非DB文件及解密所需外部控制，
不能假设pg_dump包含cluster角色，也不能假设提供商策略覆盖容器PG。
按 [存储生命周期](STORAGE_LIFECYCLE_RUNBOOK.md) 核对既有备份目标和恢复证据，不新建重复备份平台。

真实.env、浏览器profile、源表、DB导出、密钥和签名材料不进入Git或镜像；
`.dockerignore`用于构建上下文过滤，**不是Git秘密扫描替代品**。
CI不从个人电脑读取路径，不持有生产admin DSN。发布前需独立秘密检查和最小权限复核。

## 更新锁与未完成门禁

显式依赖更新才使用uv **0.12.19**（本轮解析器），不让CI每次重新解析：

```sh
uv pip compile requirements/cloud-build.in --universal --python-version 3.13.7 --generate-hashes -o requirements/cloud-build.lock
uv pip compile requirements/cloud-dev.in --universal --python-version 3.13.7 --generate-hashes -o requirements/cloud-dev.lock
```

审查变化、两平台全新安装、浏览器版本和原生库，再跑受影响测试。系统apt仓库、Docker tag和
hosted runner仍可变；要取得更强发布复现，需批准固定镜像digest/OS清单和构建证明，不能捏造digest。
playwright浏览器是额外下载，完整门禁仍须显式安装；不得复制个人profile。
更新后同时按实际文件字节刷新 `cloud-locks.json` 的sha256，审查输入与锁差异；
不得只改manifest来掩盖未经解析、安装验证的依赖变更。

## 本轮实测与失败账本

- 新建Python3.13.7虚拟环境按hash锁安装成功，`pip check`通过。实际锁定
  fastapi0.115.6/starlette0.41.3/psycopg3.2.3；与之前诊断环境0.141.1/1.6.0/3.3.6不同。
- 首次只允许wheel安装因crcmod1.7无匹配wheel失败；固定构建后端且仅允许crcmod源码后成功。
- 新工具安全契约（含Windows DPAPI单独跳过）、Ruff、编译、文档一致性、JSON/YAML语法及Compose config已检查。
- 首次定向产品smoke：307 passed、1 failed。失败为
  `test_live_flow_encoding_starts_before_completion_and_retains_shared_cache[headers_disconnect]`；
  该测试在基线HEAD已存在，期待ClientDisconnect，而锁定starlette路径返回含OSError的ExceptionGroup。
  后续定向修订测试：以同栈原生StreamingResponse为包装对照，但异常必须追溯到同一个
  注入socket_error，禁止额外子异常；头失败后不能发送body。gzip等价64字节分块超过两块缓冲，
  校验共享构造、peer及缓存完整性。两套依赖五种模式各5 passed；隔离移除detach的变异被超时识别。
  最终锁定环境smoke为308 passed（12.92秒），安全契约17 passed、1 Windows skipped。
  这是测试契约兼容修复，不是API升级或产品逻辑修复。完整gate仍未通过。
- 初版一次性PG初始化遗漏anon/authenticated/service_role，导致41项fixture error及工作负载1项error；
  修复环境初始化后41 passed（16.18秒）、1k/1.5k四编辑者工作负载1 passed（13.63秒）。
  使用现有受支持native PG16.2，**不是容器PG15**；30k/45k参数支持已移植，本轮未重跑大规模矩阵。
- Docker默认工具缓存不可写，安全改用任务临时缓存后，python基础镜像元数据请求仍Forbidden；
  未绕过网络策略。故容器完整build/up、PG15和远端CI均未验证。
- 独立只读审查后补齐既有schema拒绝和 `identity.json`（源码内容摘要、两锁、脚本、版本）。
  尚无Windows云端安装/打包/DPAPI实测；完整gate保持非绿。

只有新的隔离开发定义，不是完整云端迁移完成。frozen43补丁检查点保持原哈希；
后续只调整其快照传输测试文件，应用产品代码保持不变。

### 发布前只读触发器核对

GitHub元数据已确认仓库为private、默认分支main。远端main仍是交接基线；
该提交树 `.github/workflows` 只有 `ci.yml`，监听 `push.branches: [main, master]`
以及未加分支过滤的 `pull_request`。候选新增工作流只有workflow_dispatch。
因此，全新非main/master任务分支的单独push、没有PR或显式dispatch，不匹配这两份工作流的触发器。
新建PR（包括draft）不能据此假设不运行CI；推main/master会触发现有完整门禁。
Shell GitHub Actions列表API返回Forbidden，未绕过；未完成webhook、GitHub App及外部部署集成枚举，
结论限于已检查的仓库工作流，不能保证所有仓库外部系统无反应。
仅发布分支的申请应排除PR、merge、main/master/tag写入、dispatch、部署和secret设置。

下一次远端申请应明确：目标任务分支/PR、补丁和基础增量身份、会触发的CI、允许次数/超时/费用上限、
artifact范围/保留期；随后独立申请Windows交互云桌面与staging资源/账户权限。
后续签名、secret、生产配置、迁移、部署和feed发布分别审批。本轮仅文件准备不包含这些操作。

官方限制参考：[GitHub hosted runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)、
[deployment environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)、
[Windows DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)。
