# GitHub 优先、仅云端执行的开发基础

**2026-10-09 三组件入口候选：** `prep/cloud-component-entry-20261009` 的
`scripts/cloud_dev.py verify-components` 默认 plan-only，不调用 Git/Docker/网络；
显式执行仅 Linux Business/Admin/AI 的 bounded 组件检查，复用现有 archive、runner、
receipt 和 owned cleanup。单根外部 CA 必须有本轮授权说明及准确 PEM/DER 指纹，
代理仅转交既有无凭据 default、运行配置为空和 network=none，原 Dockerfile/锁不变。
详见[当前交接](CLOUD_DEVELOPMENT_HANDOFF.md#三组件可复用入口候选2026-10-09)。
旧 Library v4 记载临时 runner 的三组件实测；新入口本轮只有离线/四进程 Uvicorn 回归，
未实际构建 Docker 链，不是 native、Windows、PG、恢复、部署或生产通过。

**2026-10-09 当前启动入口：**先读 [云端交接当前入口](CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009)。
协调 agent 自动携带完整 hash-verified canonical Start 到新任务并执行，不要求用户粘贴命令。
稳定 bootstrap 固定 `95fda64de9e06ddd31be23edcf09319dee42740a` / tree
`b95947a2c40e6131159b4c882e0fb7982ac72009`、Python3.13.7 和113锁；工作 source
另选完整 commit/tree，在独立工作树核对，本轮基线为 `55abd62e85d675549648f01aad04a0bc2ac9d93f`
/ tree `084ac7ee8ef8eddd4e558c0fbfa6454fe8507334`。任务内初始化不能证明平台自动 Install/Start。
已发布保存环境的 config/version、外置控制定义、无 secret 恢复和未验证验收项统一见该入口。
以下历史性能/CI 结果与底层命令参考不授予启动、重跑或生产权限。

历史隔离性能基础状态以 [性能栈交接](CLOUD_PERFORMANCE_FOUNDATION.md) 和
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

<a id="审计发现"></a>

## 历史基础审计发现 — 2026-10-01

本节 main/CI/镜像叙述是当时检查点，不代表当前远端；本轮不修改 CI，相关修正由独立任务负责。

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

本节是既有 `cloud_dev.py` 的底层 API 参考。新 CostFlow 任务先执行
[当前 canonical Start](CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009)，不把下面 setup
当作 Start 缺失、partial 状态或失败后的替代路径；当前协议禁止自动重试与原地修复。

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
setup拒绝覆盖已有虚拟环境；失败目录保留。新的独立安装需有对应授权，不能用于掩盖当前
Start 的原始失败或自动重试。输出目录必须新建且在仓库外。
`requirements/cloud-locks.json`绑定输入及lock哈希；输入变化不重新锁定会拒绝执行。
setup结束前在新解释器执行同一个doctor。doctor先检查准确Python版本、七文件锁绑定、
当前平台适用的全部锁定distribution版本、应用环境中的可选Tencent SDK隔离，以及有界
`pip --isolated check`；通过才报告版本/哈希/脏状态，不打印环境变量或DSN。
错误解释器、缺失/漂移包和依赖冲突均返回非零。新建checkout的当前运行顺序与
当前启动与独立验收边界统一见[云端开发交接](CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009)。
static是编译、新工具Ruff、生成文档和diff检查；不是所有产品源文件lint/完整gate。
smoke是字段保护、编码、bundle和缓存定向测试，不是业务发布资格。

<a id="published-filesystem-and-task-source-identity"></a>

### Historical published filesystem and task source identity — 2026-10-02

This section preserves the e7 observation and lifecycle description at that
checkpoint. The current 95fda bootstrap, saved config/version and canonical
task-start extension are in the [current handoff](CLOUD_DEVELOPMENT_HANDOFF.md#current-cloud-entry-20261009).
Neither this historical e7 report nor a task-local initialization establishes
automatic platform Install/Start or fresh inheritance for the current version.

[Official Cloud Environments lifecycle](https://learn.chatgpt.com/docs/environments/cloud-environments)
distinguishes saved configuration from published prepared files. Editing Install
script text alone does not execute it or create its checkout/venv. To update the
reusable environment, open **Edit/SETUP**, execute and test the reviewed setup
there, resolve failures, save, and **Publish/Republish**. Then start a fresh task
and verify its files **as found**, before any clone, fetch, installation or repair.
Existing tasks retain their own state. Background repository refresh preserves
caches and does not rerun installation/startup commands; it is not setup proof.

The coordinating task reported fresh inheritance only after the owner executed
setup and republished at **2026-10-02 13:15 UTC**. That observation concerns the
prepared `e7a82530ea6c2cbd1a886192da50636cb5bc23d9` snapshot, not later development
commits or Docker cache availability on every fresh VM. Running a bootstrap in
an ordinary task proves only that task's preparation; it does not update the
published reusable environment. Never repair missing files before recording an
as-found failure and then present the repaired task as successful inheritance.

Keep the published snapshot pin separate from the latest development branch.
Before task edits, record actual cwd, checkout root, HEAD/tree/branch, dirty set,
SHA-verified standalone helper, Python identity, lock checks and pip check. The
current published workspace is `/workspace/CostFlow-Recovery-task-e7a82530`;
its final helper is `/workspace/CostFlow-Recovery-bootstrap-e7a82530.py`. Refuse
old a32b/base-main fallback. After that preflight, authorized development may
use its explicitly selected newer branch/checkout and must record that separate
identity; GitHub integration publication alone does not advance the environment
snapshot, helper or Start skill. Updating those requires separately coordinated
SETUP preparation, republishing and fresh as-found verification. Preserve existing
work, secrets, network, privacy and owner settings; no automatic repin here.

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

### Retained product CI platform ownership — 2026-10-05 candidate

Windows owns desktop, DPAPI, Qt and client integration, including both independent
Qt/SSE process tests. Linux owns server-only PostgreSQL/API tests and Linux host,
bootstrap, Bash, filesystem, fixed-CA, migration and extractor contracts. The
reviewed C split retains 63 Windows client tests and executes 672 server/recovery
tests on Linux; the Linux operational A selection contains 757 parent tests and
Linux B executes the one native age/PTY round-trip contract.
The local retained full Gate keeps all tests. Hosted receipts for A/B/C on both
platforms must prove one clean source commit/tree, Python 3.13.7, matching lock
hashes, Windows PG 17.11 and Linux PG 15.8, and a disjoint complete node union.
An empty platform selection claims no execution; the complementary receipt must
cover its complete lane. Every required selected node must pass with zero skips.
The original three real-user-database oracle tests and the supplied native VPK
consumer test retain their explicit opt-in status on Windows A. Their exact
skipped node identities remain in the union receipt, explicitly unexecuted and
unqualified; no production data or permission is inferred from this allowance.
Successful
unittest subtests remain in the original JUnit total and are counted separately
from parent node identities; failures in either block qualification.

The Linux job tests optional Tencent SDKs in an isolated runtime with exact pins
common/lighthouse 3.1.177 and TAT 3.1.106. Application runtimes receive no Tencent
SDK, credentials or production access. Before creating the SDK sidecar, CI records
the application interpreter as `COSTFLOW_TEST_APPLICATION_PYTHON`; local Linux A
runs from a sidecar must likewise set it to the Python 3.13.7 application runtime
with the 113 locked requirements and no optional SDK. The real doctor CLI retains
its dependency-isolation checks. Ten-service orchestration tests place their
owned target beside the checkout on the root filesystem; receipts may remain in
pytest's temporary directory. A separately mounted `/tmp` is not a supported
runtime target, and the production filesystem guard remains in force.
The final candidate runs six jobs:
`windows-a`, `windows-b`, `windows-c`, `postgres-server`,
`postgres-publication`, and `postgres-coverage`, with respective caps of
25/35/40/40/25/5 minutes: 170 raw job-minutes, at most 270 conservative units.
Each test job owns a fresh PostgreSQL instance. Linux server C retains 630
nodes; publication C retains its complete 42-node module serially. The coverage
job verifies all seven A/B/C receipts from the five test-job artifacts.
Complete reports reserve 55 MiB (15 MiB per Windows artifact and 5 MiB per
Linux artifact), with one MiB per artifact reserved for packaging overhead,
at most 256 files per artifact, one-day retention and no cache.
Oversize evidence blocks upload rather
than truncating reports. A changed CI workflow hash requires a new reviewed
immutable producer control binding and the matching signing intake binding;
previous control tags and historical receipts remain unchanged. This candidate
section records preparation, not a new CI, producer, signing or release pass.

Linux receives rclone plus the already-qualified age v1.3.2 archive/binary hashes;
only the ordinary `age/age` member is extracted into a private runner directory.
The real source-ingress proxy tests use nginx 1.27.5-alpine, resolved to its
immutable Docker digest before the tests, with that readback included in reports.
These disposable test prerequisites add no application SDK, backup destination,
provider credentials, production container, signing permission or cache.

`cloud-foundation.yml` 的 `workflow_dispatch` 默认仍为foundation，不跑大规模、不构建Windows包；
contents只读、不持久化checkout凭据，actions固定已核对的v6完整SHA。
Linux PG service与Windows job分离；foundation只上传测试文字证据，保留7天，不上传dist。
手动触发不是独立审批：有写权限者可能触发。原CI仍在main push/PR触发，
所以未来创建PR也可能消耗原完整门禁费用，批准时必须单独列明。
当前没有配置生产deployment/environment/secret，不暗示私有仓库已有required-reviewer能力；
其可用性需实际GitHub计划核对，不能把未购买的Enterprise保护当作已生效控制。
当前main仅有ci.yml；workflow_dispatch需工作流存在于默认分支，`--ref`不能代替此条件。
定向unsigned入口另用一次性新建 `cloud/windows-unsigned-activation-20261002` 分支的push，
且只监听cloud-foundation.yml路径变化、created=true、零before SHA、attempt 1；普通任务和
integration分支发布不会触发。激活前必须分别取得现有Actions分钟/共享存储零增费证明及明确CI批准，
然后核对激活分支尚不存在，再将审核过的激活入口commit正常push到该精确分支；不改main、不强推。
入口commit的两个固定source SHA/tree指向已审核实现commit，与入口自身commit分开记录。

`windows-unsigned`只分配标准windows-2025、45分钟上限、一次attempt：验证干净不可变源码，
执行固定锁setup、doctor、PyInstaller和冻结包self-test；Linux job、PG、性能和额外smoke均不运行。
不签名、不安装证书、不生成Setup/feed、不发布release。exe仅在runner临时目录验证大小/hash后丢弃；
只上传identity.json、unsigned-build.json、self-test.txt、receipt.json，合计原文≤1MiB，
compression-level 0、上传计划≤2MiB、保留1天。成功收据要求真实exe字节一致及明确SELFTEST_OK终态；
失败/缺失证据不升级为成功。未来实际run还须读取artifact大小/到期时间，局部ZIP测试不是上传实测。
该入口只准备unsigned冻结包门禁，不证明签名、安装/升级、交互GUI或完整发布资格。

### One frozen signed Windows client acceptance — 2026-10-02 (disabled)

The later user preference is one final frozen source/artifact set followed by a
combined suitable test. Do not activate the earlier unsigned branch as a separate
trial. `cloud-windows-acceptance.yml` prepares one standard `windows-2025` job,
45 minutes, creation push/attempt 1, with a literal **false** job condition that
prevents runner allocation. Its separate activation branch is
`cloud/windows-unified-activation-20261002`; task/integration publication never
matches. The integration writer owns final pins and enabling; this preparation
does not dispatch CI or change main. Reverify existing $0 hard-stop budget,
remaining included minutes and shared-storage headroom immediately before execution.

`scripts/cloud_windows_acceptance.example.json` is deliberately `ready=false`.
Freeze one source commit/tree and eight exact local files: known 2.4.5 Velopack
Setup/full package/updater, candidate 2.4.6 Setup/full package/feed, signed-build
provenance and source archive. The source/archive/signed product bytes must agree;
historical 2.4.6 release hashes do not bind a newer candidate. Specify existing
authorized Actions input artifact ID/run and manifest hash only after readback.
The same disabled workflow can now acquire exact existing GitHub release assets
with its ephemeral same-repository `GITHUB_TOKEN` and `contents: read`.
Pin `acquisition.json` by SHA-256 and choose `setup-245` or `staged-244-245`;
`cloud_release_assets.example.json` is blocked until the final source is pinned.
The adapter checks retained asset IDs, release/source/publication state, sizes
and SHA-256 before any executable use. A single HTTPS redirect to the scoped
GitHub release-asset origin receives no token. A completed GET/open may retry
twice only for typed transient network errors or HTTP 429/500/502/503/504, using
1/2-second backoff and a supported numeric Retry-After of at most thirty seconds
within the original deadline. Unsupported or longer hints stop. HTTP 401/403/404,
body reads, abandoned wall timeouts, metadata/identity/hash failures never retry;
there is no automatic job rerun or alternate source. Failure stderr records fixed
stage/type, observed HTTP status, GET attempt and cleanup states, without exception
text, credentials or signed URL queries. Response close is requested asynchronously,
not proved completed; failed close requests stop and preserve the first cause.
No persistent credential, COS proxy bypass, signing, asset upload or new storage
are introduced. Transfer
is capped at 1GiB, a ten-minute network deadline and a thirty-second wall limit
on each HTTP operation; filesystem/source checks remain under the job's
forty-five-minute bound. A fresh
flat input assembly is separately capped at 1GiB/256MiB per file and rejects
duplicate files between downloaded assets and the existing input artifact.
Dry validation verifies immutable inputs and actual clean source before setup.
Native Authenticode must be Valid with the exact existing CostFlow signer;
the hash-bound Velopack updater must also have a Valid native signature. No
certificate import, new key, private-key export or trust fallback is implemented.
If the retained self-signed chain is untrusted on the stock runner, acceptance
stays blocked. `cloud_windows_signature.py` reports cache-only WinVerifyTrust
separately from process-local CMS signature, pinned publisher, self-signature
and custom X509 chain checks. Certificate objects stay process-local; public
CMS stdin uses transient regular files and no certificate is imported.
CMS/chain verification alone does not bind the PE image digest:
that diagnostic explicitly reports `pe_image_binding=unsupported-not-verified`
and `qualified=false`, without replacing native Authenticode, online revocation
or timestamp policy. No custom result upgrades system trust or permits an app
to run when the existing native gate rejects it.

The separate `cloud_windows_staged.example.json` preserves the original 2.4.5
Setup gate. Its explicit `staged-244-245` profile starts from the published,
hash-bound signed 2.4.4 Setup/full package, uses the exact real 2.4.5 delta,
then tests the separately frozen current candidate. The first hop requires
the exact retained historical 2.4.5 feed hash and its valid all-member content
digest; metadata availability or a successful patch is not lineage proof.
The verified native updater reconstructs a task-local ZIP; every member is
checked against the anchored content digest before the target executable's
identity/signature and any installer/application invocation. Recompression
does not recover original full ZIP SHA or the original signed 2.4.5 Setup.
Both hops must use the shipping GUI download/apply/restart path, preserve the
synthetic settings/DPAPI envelope and observe exact installed version/image,
native UIA, updater ancestry and second launch. The first local feed exposes
only its bound delta binary; an unbound full fallback fails. Recovery is a
fresh-root 2.4.4 reinstall in this profile. It does not qualify the missing
2.4.5 fresh-Setup path, true rollback, authenticated BUSINESS or full Gate.
Missing retained feed/content identity, bound updater, native trust, or a
signed-current-source candidate keeps execution blocked; historical 2.4.6
assets from source `095e488d...` cannot qualify current integration source.

In that same fresh VM the sequence checks signatures/integrity, the frozen
portable executable's native self-test, known baseline installation, actual
signed installed login UIA, shipping Update Now against a loopback full-only
feed, observed updater child/restart ancestry, exact installed candidate bytes,
second launch and old-version reinstall into a second fresh root. EXE/Velopack
commands are used; Full Setup/Inno/MSI are outside this lane. Synthetic remembered
username must remain visible through UIA ValuePattern, selected real settings
must survive, and the structured encrypted read cache must decrypt under the
same Windows account. No authentication or production feed/API is invoked.
Actual native selectors remain a freeze input; unavailable/ambiguous/hidden
controls fail. Process creation alone is not UI proof. Close native owned windows
and verify cleanup; leftovers or source drift prevent a passing receipt.

The prepared lane covers the stated automated signed-client checks; none has
been qualified by a Windows run yet. Release and cloud-business qualification
remain separate. Old-version reinstall is **not true
in-place rollback**; supported downgrade/checkpoint compatibility is still
unverified. Windows Server/admin/UAC-off cannot establish ordinary Windows 11
or consumer UAC/manual-wizard acceptance. Authenticated BUSINESS/GUI and the
retained full release Gate remain separate. One sanitized receipt is capped at
1MiB raw, uncompressed upload planned below 2MiB, retained one day; no package,
exe, screenshots, raw UI tree, credentials or native logs upload. Read back actual
artifact size/expiry after the eventual run; offline fixtures are preparation only.

Microsoft documents hosted UIA smoke tests and the pinned CLI's command/JSON
contract: [hosted testing](https://learn.microsoft.com/en-us/windows/apps/develop/ai-assisted/testing),
[v0.7.0 UIA](https://github.com/microsoft/winappCli/blob/v0.7.0/docs/ui-automation.md),
[setup action](https://github.com/microsoft/setup-WinAppCli).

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

## Bounded TLS staging and Windows 2.4.6 preparation — 2026-10-02

This preparation is against published integration
`2c56322e67256647ccafb540c9e614921fdba4b3`, tree
`cc3b9b1dcf2fbe2cf9c9df61159754c96d8e9130`. It adds no execution authority.
The final packaged source H may differ; all source, archive, fixture, runtime,
BUSINESS, Gate and signed-byte evidence must then be recollected/bound to H.
Do not rebind the historical 2.4.6 release or archive to this integration.

### Reuse these existing owners

- [Full-plan manifest](cloud_full_plan_manifest.template.json) and
  `scripts/cloud_full_plan_preflight.py`: source/locks, existing-resource cost
  policy, staging isolation/TLS/account, Windows license/access, signer custody
  and explicit approvals. Its complete result is `evidence_bound_unverified`,
  exit 3; it grants no runtime or acceptance PASS.
- [Staging restore manifest](staging_restore_manifest.template.json),
  `scripts/staging_restore_binding.py` and the existing application restore gate:
  reviewed source/target fingerprints, isolated PG15.8, immutable backup bytes
  and explicit current-snapshot-086 mode. Their owner must prepare/approve the
  restore and migrations; this plan does not change their scripts or inputs.
- `scripts/phase9_windows_sandbox_config.py`,
  `costflow/app/signed_gui_acceptance.py`, `scripts/release.ps1` and
  `scripts/release_226_canary.py`: existing generator, source/byte/signature
  guards and historical update witness. No second signer, certificate generator,
  installer harness, restore stack or acceptance schema is introduced here.

The remaining preparation gaps are a portable TLS edge configuration and an
explicit manual Windows terminal matrix. The following template/matrix fill
those gaps; neither proves an existing staging stack or a real Windows result.

### Portable loopback TLS topology and stop conditions

Use [the standalone nginx template](../business_api/nginx-staging-loopback.conf.template)
only on an already paid/included **nonproduction** isolated host. It represents:

```text
approved client on the same host
  -> https://localhost:18443
  -> existing isolated gateway at 127.0.0.1:18080
  -> isolated auth, REST, Admin, Business API, worker and synthetic PG15.8
```

The fixed upstream is a gateway with those routes, not a raw Business API.
The template provides only the TLS edge; it does not deploy or initialize any
of those services. The production Compose snippet joins production Supabase
and uses production service names/proxy defaults; do not use it as a staging
base. `.devcontainer/perf/compose.json` uses synthetic token authentication and
an ephemeral fixture/driver protocol, not real Full Setup login. Do not silently
repurpose it, start its driver or call it persistent TLS staging.

For a Windows GUI run, `localhost` means the executing Windows host. Both the
current generator and signed-GUI plan reject nonloopback endpoints. A separate
Linux staging host is not reachable through that Windows loopback URL by itself.
Unless the approved existing gateway/runtime is local to Windows, this lane is
blocked pending a separately reviewed local transport design. This template
does not authorize a tunnel, DNS/hosts edit, relay, firewall change or a weaker
endpoint validator. A Linux-only TLS rehearsal would cover that host's transport
scope, not Windows login/install acceptance.

Before any later syntax check/start, bind in the existing private full-plan
manifest and owner approval:

1. Exact provider/account/host and gateway, auth, database and worker identities;
   task-only network/storage/test accounts and synthetic fixture; approved
   image/source hashes and PG15.8 identity. Verify neither loopback port belongs
   to production. Review the gateway's actual forwarding/redirect configuration
   and trusted-proxy scope; do not inherit production proxy IP defaults.
2. Existing nginx binary/build with HTTP SSL, IPv6 and TLS1.2/1.3 support;
   actual path/version/hash and an unprivileged task runtime. The template uses
   task-prefix `logs/`, `temp/client-body` and `temp/proxy`; owner-created private
   directories and their bounded disk quota must exist. No new package install
   or root/sudo/service-manager permission is part of this plan.
3. Existing TLS certificate with SAN `localhost`, validity/chain/key matching,
   owner-approved key custody and successful trust in each actual client TLS
   stack. Copy the template outside Git and replace the two certificate paths
   with reviewed private paths; do not copy key bytes into Git/artifacts/chat.
   A signing certificate is not a TLS substitute. Do not generate/purchase a
   certificate, install a root, use `-k`/`verify=False` or accept hostname mismatch.
   Missing existing trusted TLS material blocks the lane.
4. Actual headroom/quotas on that isolated resource, maximum runtime, bounded
   task output and incremental cost USD 0. An included cloud allowance needs
   remaining-quota and existing-overage-block evidence. No new VM, paid minutes,
   storage overage or spare-capacity assumption on the production Lighthouse.
5. Separate approval for the exact start/check/stop targets and private evidence
   paths. Keep one task PID/prefix and stop only that owned process; preserve
   failed evidence, do not stop a system nginx or use broad cleanup. No start,
   syntax check against private keys, trust change or deployment occurred here.

The template binds only IPv4/IPv6 loopback, rejects other Host values, uses a
fixed upstream and permits only the four listed route prefixes. It overwrites
forwarding headers, disables proxy retries/cache and response buffering, and
retains the existing 1 MiB ordinary / 8 MiB source-inventory/delta body limits.
HTTP between edge and gateway is local cleartext on the approved isolated host;
this is TLS termination, not remote end-to-end TLS. Access logging is disabled;
critical error logs/temp files still require private bounded storage and
sanitization before evidence sharing. See the official nginx
[proxy directives](https://nginx.org/en/docs/http/ngx_http_proxy_module.html) and
[SSL directives](https://nginx.org/en/docs/http/ngx_http_ssl_module.html).

Future separately approved transport checks must use the real certificate
verification path: correct-host success; wrong SAN/untrusted/expired identity
rejection; unknown Host/path rejection; no public listener; matching gateway
identity; login/session enforcement; API health/edit/readback; and SSE delivery
through TLS with buffering off. Verify API/worker runtime configuration,
migration ledger and approved fixture identity separately. No benchmark or
capacity/performance qualification belongs in this bounded preparation.
Normal staging additionally needs an initialized synthetic business schema,
reviewed migration/role/RLS state, real auth/test-user/session configuration and
an observed ready API/worker. A restore snapshot or the performance driver's
private schema/seed-ready marker does not establish ordinary GUI/login readiness.

### Disposable Linux TLS transport fixture — 2026-10-02

`tests/rehearsal_loopback_tls_transport.py` is explicitly invoked outside default
`test_*.py` discovery and requires Linux. It exercises the real Business API
over an owned IPv4 loopback Uvicorn listener with the existing locked Python
dependencies and existing `openssl`. It creates a one-day `localhost` certificate
in a private temporary directory, trusts it only in individual test clients,
and removes the certificate/key after stopping and verifying the owned process
and port. No global trust, proxy setting, browser exception or install is used.
The fixture declares TLS1.2/1.3 and explicit TLS1.2 ECDHE/AES-GCM ciphers rather
than relying on Uvicorn's default cipher selection; TLS1.3 uses OpenSSL's default
suites. Tests cover verified health/version
readback, wrong-host and untrusted identity rejection, plaintext rejection,
missing/invalid bearer rejection and unknown-route rejection.

From a separate task checkout with the prepared venv, run:

```sh
PYTHONDONTWRITEBYTECODE=1 /workspace/CostFlow-Recovery-venv/bin/python -B -m pytest -q \
  -p no:cacheprovider -o junit_family=legacy \
  tests/rehearsal_loopback_tls_transport.py tests/test_phase9_synthetic_api_rehearsal.py \
  --junitxml=<new-task-evidence-directory>/focused.xml
```

Health intentionally reports `configured=false`. This is offline API transport
evidence, not the nginx/gateway topology, real login/session, database-backed
worker, persistent staging, Windows or production acceptance. The existing
synthetic API/worker helper still requires its exact cached PG15.8 digest and
fails closed without it; this TLS fixture does not replace that rehearsal.

### Current 2.4.6 Windows inputs and generator boundary

The source version is 2.4.6, but a version string does not identify an artifact.
[The published 2.4.6 release record](RELEASE_2_4_6.md) binds product source
`095e488d85ac9c5540d8383992054922af42d2c0` and historical signed bytes. Those
results are not current-integration acceptance. Preserve the public tag/feed
and assets. Do not overwrite them or attempt a same-version 2.4.6 update.

`scripts/cloud_release_assets.py --metadata-only --manifest <SOURCE_BOUND_JSON>
--manifest-sha256 <SHA256>` can separately inspect the retained published
immutable original assets without staging or binary transfer. For this private
repository, add `--metadata-use-existing-token` to use the existing `GH_TOKEN`
for fixed official metadata GETs only; anonymous mode never reads that token.
It reuses the acquisition metadata validators and resolves the actual official
tag to the pinned product commit, including up to four annotated tag objects.
The dated observation requests cache revalidation but does not prove origin
freshness, downloaded-byte integrity, tag signatures or Windows acceptance.
It grants no execution authority; acquisition must read metadata again and
verify bytes. Existing prepared Windows source/fixture pins are not rebound by
this separate development check.

Use the verified preceding **2.4.5** Setup/full package/feed and its exact
installed Update.exe as the upgrade baseline for the existing 2.4.6 release
tooling. Validate its actual hash, Valid Authenticode and continuity with the
same selected existing signer; no thumbprint inferred from version numbering
or certificate rotation. The historical signer reference is
`91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`; current certificate/private-key
availability, validity, chain/custody and eligibility remain unverified.

Before generation, the current path requires all eleven release-binding fields
(version, commit, tree, source archive path/hash, migration ledger hash,
canonical snapshot, fixture/runtime manifests, oracle profile and database
fingerprint), exact artifact bytes, `costflow.product_recovery_signed_build.v1`,
an exact-source passed full Gate and executed GREEN BUSINESS scenario/Gate.
Candidate behavior, operation inventory and retained oracle provenance must
also validate. Existing v2 checks must not be waived, relabelled or fed synthetic
PASS receipts. Missing oracle/full-Gate/BUSINESS evidence keeps generation
blocked. Formal performance and final signing retain the master release order;
this preparation does not authorize either to resolve that blocker.

Once those inputs and a licensed snapshot-ready interactive Windows session
are separately approved, the existing host-generator argument set is:

```text
python scripts/phase9_windows_sandbox_config.py
  --execution-target host --release-version 2.4.6 --installer-mode interactive
  --source-commit <APPROVED_FINAL_H> --source-tree <APPROVED_FINAL_TREE>
  --release-dir <PRIVATE_RELEASE_DIR> --signed-build-manifest <SIGNED_BUILD>
  --candidate-behavior <EXECUTED_CANDIDATE_REPORT>
  --fixture-manifest <FIXTURE_MANIFEST> --runtime-manifest <RUNTIME_MANIFEST>
  --operation-manifest <OPERATION_MANIFEST>
  --business-scenario <EXECUTED_BUSINESS_SCENARIO> --business-gate <GREEN_BUSINESS_GATE>
  --install-dir <NEW_TASK_INSTALL_DIR> --evidence-dir <NEW_TASK_EVIDENCE_DIR>
  --output <NEW_HOST_PS1>
  --business-api-health-url https://localhost:18443/business-api/health
  --supabase-url https://localhost:18443 --admin-api-url https://localhost:18443/admin-api
```

This is an argument inventory, not a multi-line shell command or permission to
run the generated PowerShell. Paths must be reviewed Windows paths; use a new
task install target and separate test user, never the owner's live installation,
DPAPI store or profile. Credential references use the existing env/DPAPI-ref
mechanism; values remain private. Current full-evidence paths require `host`,
not Sandbox mappings; the historical 2.2.2 default is deliberately retained.

The shipping `installer/CostFlow-Full-Setup.iss` is an elevated Inno bootstrap
(`PrivilegesRequired=admin`, `Uninstallable=no`). It invokes `InstallCert.ps1`
to write LocalMachine Root/TrustedPublisher, stops CostFlow processes and grants
write ACLs to its selected install directory. Existing certificates do not
make those operations read-only. **Full Setup execution remains blocked under
this preparation's no-certificate-install/no-access-change scope.** A later
owner authorization must explicitly cover those exact side effects, account,
trust/ACL before-state and recoverable disposable-machine checkpoint; do not
skip steps or modify the bootstrap to call the original installer accepted.
Uninstall cases use the actual registered Velopack uninstall entry, not a
guessed Inno unins executable. No bootstrap file is changed by this plan.

### Exact manual Windows terminal matrix (all unverified)

Use separate reviewed VM/fixture checkpoints for fresh install, baseline
upgrade, cancellation, uninstall and rollback. Each row needs operator/session,
source/tree/archive, baseline/candidate artifact and signer hashes, actual
launched path/PID/image identity, fixture/runtime identity, sanitized before/after
readback and terminal observation. Checkpoints must cover the exact isolated
client/test data they claim to recover. No snapshots, signing or execution were
performed by this preparation.

| Case / required gate | Entry and terminal evidence required |
| --- | --- |
| W246-SIGN / prerequisite | Verify Setup, Full Setup, installed executable and baseline embedded executable with Valid Authenticode, same approved signer/chain and exact byte hashes. Modified bytes, wrong signer, non-Valid signature/timestamp/chain or asset/source mismatch must be rejected before installation. Reuse existing key only; no new certificate or trust installation in this signature-check case. |
| W246-FRESH / fresh_install_interactive | From a verified empty target/profile, open the actual signed Full Setup wizard; observe first launch, fresh authenticated login, DPAPI isolation and package self-test. Match installed image to the signed archive, without replacing files manually. Silent installer success is separate limited evidence. |
| W246-LAUNCH / launch_interactive | Observe real focus/paint, minimize/taskbar restore, second-launch single instance and two-client revision/content convergence on approved synthetic data. Bind the actual running image; offscreen Qt/hosted Server automation does not prove visible desktop/UAC behavior. |
| W246-UAC / fresh_install_interactive and cancellation | Observe actual declared installer privilege behavior under the intended non-admin user and UAC policy. If a prompt occurs, test both accept and deny from independent checkpoints; denial must leave the before-state intact. A missing prompt on an elevated/UAC-disabled session is not UAC coverage. |
| W246-UPGRADE / upgrade | Install and verify signed 2.4.5 via its Setup. Use that shipping app's Update Now/download/apply/restart path from a separately approved isolated candidate feed/channel. Bind the exact downloaded delta or explicitly observed full fallback, installed 2.4.6 bytes/signature and second-launch behavior; verify user config/DPAPI/data are retained. Direct Update.exe apply or file replacement is not this path. No public feed publication is authorized. |
| W246-AUTOMATIC / automatic_update | From an independent verified 2.4.5 checkpoint, launch normally with its approved isolated update configuration and observe shipping startup/background detection and notification, then the supported confirmation/download/apply/restart path. Record the actual check interval, feed response/package/image identities and retained data, plus offline/no-update/cancel behavior. No manual Update Now or direct checker invocation substitutes for background detection. Record any required user confirmation; do not claim unattended apply when the shipping contract prompts. |
| W246-CANCEL-INSTALL / cancellation | In a separate empty target, cancel the actual Full Setup wizard before apply and at each installer-supported cancellable phase. Re-read target, shortcuts/registration, processes and test profile; no usable partial install, user-data drift or orphan process. Record the actual native cancel/nonzero/timeout code and terminal observation; those remain failed installer observations, never a GUI PASS. Record phases that cannot be cancelled explicitly. |
| W246-CANCEL-UPDATE / cancellation | From verified 2.4.5, cancel each supported update-download/apply boundary in the application UI; observe acknowledgement, usable baseline/recovered image and unchanged synthetic data/config. Do not infer rollback from an exit code. Noncancellable commit phases require an explicit documented terminal/recovery observation. |
| W246-UNINSTALL-CANCEL / cancellation | Cancel the real uninstall confirmation/progress where supported; existing signed installation and synthetic profile/data remain usable and unchanged. This case is distinct from import-preview Cancel in the GUI matrix. |
| W246-UNINSTALL / uninstall | Run the actual registered uninstaller under the intended account. Verify owned application files/shortcuts/registration/processes are removed while test user config, DPAPI credentials and business data are retained according to the shipping contract; preserve unknown/unowned files. No directory deletion substitutes for uninstall. |
| W246-ROLLBACK / rollback | Rehearse the approved previous signed 2.4.5 client and coordinated isolated fixture checkpoint/recovery procedure. Prove source/image/signer and data/manual-cell/ledger safety before enabling any old writer. If compatibility is unproven, keep rollback blocked rather than connecting an old writer to post-upgrade state. No production rollback or restore execution is authorized. |

The existing generated v2 aggregate deliberately keeps
`fresh_install_interactive`, `upgrade`, `automatic_update`, `cancellation`,
`launch_interactive`, `uninstall` and `rollback` as `unverified`, with
`ready=false`/`terminal_status=unverified`, even when scoped GUI checks succeed.
Do not edit that receipt to mark manual rows passed. Retain independently
reviewed observations. The read-only checkpoint below inventories those
observations; it cannot supply a machine PASS.

#### Current rc/source-bound offline checkpoint — 2026-10-09

The current source version is **2.4.7-rc.1**. The W246 labels above describe
the retained manual cases, not current rc qualification. Reuse the existing
native install/Setup upgrade/shipping update/restart implementation in
`scripts/cloud_windows_acceptance.py`; its payload functional entry still
requires the isolated github-hosted Signing job. Do not broaden it to a desktop
or relabel its Server result as consumer/UAC, authenticated BUSINESS GUI or true
rollback. The current generator's 2.4.6 full-Gate/BUSINESS checks and deliberately
unverified v2 aggregate remain unchanged.

The missing seam is now an **offline audit mode in the existing generator**:

```text
python scripts/phase9_windows_sandbox_config.py audit-checkpoint
  --checkpoint <PRIVATE_LOCAL_CHECKPOINT_JSON>
  --checkpoint-sha256 <INDEPENDENTLY_SELECTED_SHA256>
  --source-commit <APPROVED_CURRENT_COMMIT> --source-tree <APPROVED_CURRENT_TREE>
  --release-version 2.4.7-rc.1
```

This is an argument inventory. Audit reads local ordinary files only and prints
JSON; it does not generate/run PowerShell, install, log in, sign, fetch artifacts,
change trust/ACL or grant execution authority. The CLI checks a clean exact
checkout/tree and its actual version before and after reading. It always exits
**3**: complete consistent inputs produce `contract_consistent=true` with
`terminal_status=unverified`; missing, conflicting or expired inputs produce
`blocked` and named `missing_or_conflicting` items. `ready`,
`receipt_authenticated`, `native_acceptance_qualified`, `release_qualified` and
`execution_supported` remain false in both cases.

The local checkpoint contract is defined by `audit_windows_checkpoint` in that
same file, with synthetic examples in `tests/test_windows_acceptance_checkpoint.py`.
Those fixtures are contract examples only, never inputs to a release gate.
It reuses `release_signing_preflight`'s duplicate/nonfinite JSON rejection,
owner-selected hash and ordinary-file checks, plus the existing acceptance
asset descriptor validator. It does not replace the existing whole-payload,
packaging, signed-build, full-Gate, BUSINESS or native signature validators.

- Top-level fields are exactly `schema=costflow.windows_acceptance_checkpoint.v1`,
  `source`, `baseline_source`, `artifacts`, `cases`. Both sources contain exact
  `commit`, `tree`, `release_version`; the baseline must have different source
  identities and an older version. This is claimed build/source consistency,
  not independent proof of binary provenance.
- Required artifact roles are `candidate_setup`, `candidate_full_setup`,
  `candidate_full`, `candidate_exe`, `candidate_updater`, `candidate_feed`,
  `baseline_setup`, `baseline_full`, `baseline_exe`, `baseline_updater`.
  `candidate_delta` is optional. Each has `source`, `file` and
  `available_until_utc`; `file` is the existing flat `{name,bytes,sha256}`
  descriptor. Exact local bytes, distinct names, links/private-material rejection,
  source agreement and availability strictly after audit time are required.
- Case keys are `fresh_install`, `launch`, `uac_accept`, `uac_deny`, `upgrade`,
  `automatic_update`, `cancel_install`, `cancel_update`, `cancel_uninstall`,
  `uninstall`, `rollback`. Each has distinct hashed `checkpoint_id` and hashed
  `target_id`, `session_id`, plus `evidence` descriptors for seven separate
  records: `target`, `entry_terminal`, `before_state`, `after_state`,
  `signatures`, `data`, `dpapi`. Missing cases/parts are blocked individually.
- Each record has exactly `schema=costflow.windows_acceptance_observation.v1`,
  `binding`, `part`, `origin`, `producer_sha256`, `observed_utc`, `capture`,
  `facts`. Binding repeats both sources, case/checkpoint/target/session and
  `artifact_set_sha256`, computed as SHA256 of UTF-8
  `json.dumps(artifacts,sort_keys=True,separators=(",",":"))` without a newline.
  `capture` binds separate original local observation bytes using the same file
  descriptor. Reusing a record/capture for another part or case is rejected.
  Observations must be UTC, no future timestamp and at most seven days old;
  prerequisite, before, terminal and after readback order is checked.
- `entry_terminal` is a `manual_declaration`; the other six are labelled
  `tool_measurement`. These labels and producer hashes **do not authenticate
  who measured anything**. Preserve original sanitized captures and private
  operator/tool provenance for independent review; never promote a transcript
  or manually filled booleans into a measured native PASS.

The bounded facts checks require consumer Windows 10/11 x64 `product_type=1`,
an interactive standard user with UAC enabled and an unelevated starting session.
They bind the actual entry image, native exit/timeout observation, shipping
Update Now versus startup/background detection, downloaded full/delta/feed and
restarted candidate image. Before/after records include image/inventory,
registration, shortcuts, process count, trust-store/ACL/profile and unowned-file
hashes. Cancel/denial require unchanged state; uninstall requires no owned
image/registration/shortcuts/process and retained profile/unowned files.
Every PE role, including Setup/Full Setup/updaters, needs its own hash-bound
Valid/native-chain/timestamp record with the existing complete signer identity;
the payload EXE's signature never covers its wrapper.
Data scope/business/manual-cell/ledger/config hashes and DPAPI same-account
readback/other-account rejection are separate records, with preservation checked
for upgrade, cancel, uninstall and rollback. Empty denied/cancelled-install
stores are explicitly labelled absent rather than claiming a DPAPI round trip.
Rollback also requires its coordinated checkpoint hash and observed compatibility.
Raw captures must enumerate supported cancel phases, noncancellable terminals,
background offline/no-update/cancel behavior and exact native UAC behavior.
The audit cannot independently prove those capture contents or producer truth.

**Manual endpoint remains mandatory.** The release owner must review originals,
authority and recovery scope against every row above and the unchanged product
release gates. A format-complete packet, even one filled entirely with fabricated
positive values, stays unverified. No automation PASS emitter is introduced.
Current missing inputs include current-source signed payload **and wrappers**,
unexpired artifact availability, separately authorized consumer/standard-user
observations, all eleven cases with data/DPAPI readbacks, and independent original
evidence review. The retained payload-247 binding names source `be96ac21...`
and artifact expiry `2026-10-07T10:28:57Z`; it is a different source from this
task's `55abd62...` baseline and is expired at this checkpoint. Its
`product_installer_present=false` also cannot establish signed wrapper identity.
Keep that binding, historical packets and results byte-for-byte; this audit
does not renew them, reconstruct software, or authorize another run.

The optional `cloud_windows_acceptance.py --profile current-source` and
`cloud_release_assets.py --current-source` reuse the existing payload QA path;
neither changes a workflow or enables a run. They require explicit controller
`--source-commit/--source-tree`, separate `--expected-application-commit`,
`--expected-application-tree`, `--expected-application-version`, and an independent
SHA-256 for the accepted input (`--freeze-sha256` or `--manifest-sha256`). The
controller checkout is checked against its own pins; it never supplies the
application identity from HEAD. Plans make no network or credential reads and
always report `execution_ready=false`.

The input envelope has schema `costflow.current_source_payload_qa_input.v1`,
`enabled=false`, `controller_source={commit,tree}`, an actual accepted immutable
signing `binding`, and `receipts` containing the same thirteen root JSON names,
each with `bytes`, `sha256`, and its exact schema (null for request/context).
Its run/artifact IDs, signing commit/tree/tag, both ZIP hashes and receipt hashes
must come from independently authenticated accepted output. Missing or expired
software cannot be recovered from this metadata. Receipt source checks retain
the full five-field application source, except normalized-input's exact
`{commit,tree}` schema. A verified timestamp binds its actual authority SHA-256,
rather than requiring the historical V6 timestamp leaf. New producer output
still needs acceptance by the fixed signing controller; this adapter does not
relax that controller's producer pins.

An authorized future Windows execution packs the complete verified directory
with `cloud_velopack_fixture.pack_verified_payload`, records Setup/full/feed/stub
identities in `reports/package-manifest.json`, and preserves the existing native
signature, isolation, deadline and updater-window guards. Setup and stub remain
explicitly unsigned. Release, native trust and consumer qualification remain
false. Offline fixtures demonstrate adapter behavior only; this preparation has
no current signed payload, Windows execution or installation acceptance.
The reference ZIP download and one consumer retry returned `download failed`.
Supported Library text reads then reconstructed the complete 710990-byte JSON
(SHA-256 `68b42a2c7aaf5257b0b830bce76b01fc1381a59c19f72d698ef607ddcfe9c780`)
and verified all 39 UTF-8 source files by bytes, SHA-256 and Git blob SHA-1.
The two DER certificates remain metadata-only. Receipt schema checks use the
verified V7 runtime/authority/context contracts, including original producer
request, per-run approval, native key cleanup and public Root cleanup; they do
not replace authentication of the actual future run/artifact/receipt bytes.

The October 9 integration also retains the independently reviewed, default-disabled
[V8 and wrapper preparation](CLOUD_FULL_PLAN_STATUS.md#disabled-signing-wrapper-integration-20261009).
`pack_verified_payload` adds optional `wrapper_checkpoint` and
`wrapper_checkpoint_sha256` arguments; omitted arguments preserve this QA entry's
unsigned wrappers and qualification flags. This entry does not forward either
option or activate a contract. The prepared import path binds current invocation,
atomic exclusive JSON publication, owned descendants and shared deadlines.
Windows rename/Job/vpk/native signature behavior still needs native rehearsal;
actual wrapper signing and the Full Setup build/signature/consumer chain remain
unimplemented or unqualified and unactivated. An EXE rebind is not a complete chain.

Operational blockers remain exact isolated gateway/auth/PG/worker ownership,
initialized normal synthetic business-schema/auth/session/API/worker readiness,
Windows-local loopback transport, existing TLS trust/key custody, no-charge
headroom, licensed interactive Windows access, current signing identity/assets,
an isolated candidate update feed and exact-source Gate/BUSINESS/oracle evidence.
Full Setup additionally requires explicit future authorization for the shipping
bootstrap's certificate, ACL and process-stop effects on the disposable host.
No resource was provisioned, certificate installed, access changed, workflow
run, host inventory/TAT invoked, restore executed or artifact published here.

### Separate historical Windows infrastructure diagnostic

`scripts/cloud_windows_historical_diagnostic.py` and its disabled workflow use only
the immutable ordinary 2.4.6 Velopack Setup and full package. The source of the
diagnostic harness is pinned independently from published product source
`095e488d85ac9c5540d8383992054922af42d2c0`. A small byte-bound public inspection
proof supplies the real Setup/image/updater hashes, positive PE/CMS/timestamp
checks and the public CA DER pinned by SHA-256
`5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`.

This separate diagnostic reports public issuer signatures and native OS trust
independently. It preserves the existing release acceptance requirement for native
`Valid`; it never marks a current candidate, 2.4.5 baseline, upgrade or production
release qualified. One Windows 2025 attempt, at most 18 minutes, performs one
ordinary Setup installation, two distinct cold native launches with read-only UIA
username discovery, and real same-user DPAPI persistence in separate Python
processes using a task-owned synthetic profile. Installer auto-launch is observed
separately. The local 2.4.6 feed is an explicitly new synthetic fixture.
The package manifest must declare no runtime prerequisites before Setup runs;
no prerequisite download or installation is permitted.

The reviewed historical window guard keeps security-process counts as telemetry;
process presence alone does not establish an OS denial. Two complete bounded
input-desktop snapshots bind session, PID/birth/path/hash and HWND/TID/class/owner
identity. Visible security-associated and all unclassified baseline/new windows,
unreadable/non-Default or disconnected desktops, identity drift, ambiguous
controls, source/byte drift and timeout block. Baseline windows are not a benign
allowlist. Silent installation rejects every visible installer/product window;
the later explicit scope covers owned shipping splash/login visibility only.
Interactive installer flow and full UI acceptance remain unsupported.

The separate `--observe-preexisting-paging-notice` scope permits read-only UIA
inspection of an exact hash/path/held-process-bound app root after successful
root/owner/parent/type/provider-PID/provider-HWND checks. Its already-read
nonmodal aggregate is informational: receipts retain each of its five predicates
and fixed property/error states. Normal app login dialogs may be modal. Closing
requires a fresh visible, nonpassword remembered-username control/value proof
and a final native identity/session readback before `WM_CLOSE`; ownership alone
does not authorize an action on an unknown confirmation or security warning.
The broader baseline guard and existing step/observer/output budgets remain intact.

The [2026-10-03 historical milestone receipt](qualification/archive/2026-10-03-windows-historical-milestone/run-37155692769/receipt.json)
archives actual run `37155692769`, source `1cd42f80`, with Setup 2.4.6 exit 0,
synthetic same-user DPAPI persistence, two distinct native cold launches and two
normal owned `WM_CLOSE` completions without forced termination. The last sampled
login root was dialog/modal with all six identity checks passing. Cached native
trust remained `false / 0x800b010a`; broader qualification flags remain false.
The receipt contains fixed states, counts and hashes, without private argv,
selectors, native identifiers, screenshots or profile contents.

The separately prepared `--baseline-freeze` / `--baseline-freeze-sha256` path is
fixed to public original 2.4.4 → public original 2.4.6. Each version needs its own
immutable Setup/full inventory and positive external Setup/image/updater public
PE proof; both provenance checks finish before any profile or packaged execution.
One synthetic profile is seeded once. The same driver installs 2.4.4, cold-reads
the remembered login and cache, closes the exact owned login and proves old kernel
objects exited, then overlays ordinary 2.4.6 Setup in the same installation
directory and performs two cold reads without reseeding. Baseline loopback
metadata advertises 2.4.4; it switches to 2.4.6 after the overlay. This is limited
functional in-place installation evidence; shipping Update Now, formal native
trust/security upgrade, current-source and business qualification stay false.
Real 2.4.4 PE/member hashes and independent cryptographic proof are still missing;
the existing four-member 2.4.6 fixture/workflow cannot execute this pair unchanged.
The prepared fixed seven-member fixture uses
`tests/fixtures/cloud_windows_historical_244_246/inputs.zip` and three additional
independent SHA-256 pins for the baseline freeze, public proof and canonical
evidence. It permits exactly the four original Setup/full assets; no delta or
reconstructed release is an input. All source/tree/blob/hash, member-count and
128 KiB bundle / 64 KiB member bounds remain enforced before extraction.
No new native run is authorized by this preparation or the archived milestone.

The separate `--native-trust-required` option prepares the same fixed applied
upgrade using `costflow.historical_native_signature_input.v1` inputs containing
only `schema`, `product_source` and the pinned public `root_der_base64`. It needs
no temporary external inspector or asserted PE/timestamp proof flags. Original
Setup/full hashes remain mandatory; bounded image/updater hashes are measured
from that original full package. The existing public certificate/CMS checks and
Microsoft SignedCms attribute reader require one embedded primary signature,
allowing only ordinary timestamp unsigned attributes. Cache-only WinVerifyTrust
must then return zero, `trusted: true` and `state_closed: true` for all three PEs
of both versions before profile access or Setup. Any chain failure, including
the previously observed `0x800b010a`, blocks this path. Timestamp, revocation,
consumer SmartScreen and formal release qualification stay false. The external
proof profile and existing fixtures are unchanged. The separate disabled
`cloud-windows-native-upgrade.yml` binds the five JSON inputs under
`tests/fixtures/cloud_windows_native_upgrade_244_246/inputs.zip`; it derives the
same pinned public DER only after source/tree/blob and every input hash pass.
The proposed single standard Windows job holds a temporary CurrentUser/Root
lease through all six public PE checks, both ordinary Setup installations, four
actual installed image/updater native checks, one baseline and two post-upgrade
cold reads. It reuses the native owned-context/targeted-confirmation design from
Root-only run `37167446084`. Preexisting roots remain untouched; normal cleanup
must prove introduced absence, the complete baseline hash multiset and store
close before the combined result can qualify even limited functional retention.
Unknown input or abrupt termination leaves cleanup unqualified. This new trust
batch still requires exact approval; workflow and approval stay disabled.
The job cap is 18 minutes, with 60-second Root stages, a 480-second functional
stage and 660-second total importer cap. Root mutation may begin only within the
first 330 job seconds, reserving cleanup/evidence time. Four original assets
require 727,475,878 downloaded bytes; only the 1 MiB diagnostic receipt and
128 KiB Root evidence ZIP may be uploaded, below the 240 MiB output ceiling,
with one-day retention. This is offline preparation; no new Windows run,
asset retrieval, Root mutation, standalone 2.4.6 rerun or 086 rehearsal occurred.

Observation uses the verified base Python image with `-I -S -B` and the existing
venv site-packages appended after stdlib, without executing `.pth` files or
changing prefixes. Interpreter path overrides are rejected. The direct worker
has a 15-second deadline plus at most five seconds to kill/reap that exact owned
process; the internal observation budget is 12 seconds. Image reads reject
remote/device/reparse paths and are capped at 256 MiB to admit the recorded
184 MB Setup. Fixed failure stages, process lifecycle and exact direct startup
method/argv/flags are retained; arbitrary captions/commandlines are omitted.
Polling cannot establish warning absence elsewhere or rule out every transient
or same-owner HWND recreation. No prior run is relabeled a false positive.
Source preparation and archived results do not authorize future
native execution or activation. The older external-proof profile has no
certificate import; the separate disabled native upgrade proposes only the exact
temporary public CA and its owned Add/Delete confirmations. There is no
FullSetup execution, unblocking, elevation, unrelated warning dismissal,
policy change, authentication, or external application feed. Acquired binaries
are used in place without stripping existing ADS/MOTW; this hosted API acquisition
path does not qualify consumer SmartScreen behavior. Receipts are capped at 1 MiB,
uploaded alone without compression and retained for one day. Exact source,
manifest/proof and parent review are required before activating the literal-false
workflow. Only this separate historical lane uses the public ZIP fixture under
`tests/fixtures/cloud_windows_historical_246/inputs.zip`: its independent commit,
tree, Git blob and SHA-256 are pinned, and its four JSON members are hash-checked
before extraction outside both checkouts. Runtime source and full fixture
checkouts are siblings. Freeze implementation first, then regenerate only the
source-bound freeze/acquisition inputs in a separate fixture commit; canonical
evidence and public-proof bytes remain unchanged. This saves an input-upload
Actions run. Original unified release artifact/run-ID requirements are unchanged.

Source and fixture Git reads close stdin, forbid credential prompts and missing-
object fetches, and fail after 30 seconds. Sanitized phase names go to stderr;
machine-readable stdout stays unchanged. Fixture binding has a two-minute step
limit. Its full checkout avoids the checkout action's implicit `blob:none` sparse
clone after temporary credentials have been removed. Missing objects or dirty
state fail closed; no fixture or source identity assertion is relaxed.

The earlier separately prepared historical lane uses `--provenance-only`: it verifies the
package, image, updater, Setup and embedded package without launching packaged
code, creating a loopback feed, or reading/seeding DPAPI or a device profile.
Its applied step is limited to three minutes; the full historical CLI mode
remains separate. Receipts/logs identify fixed per-role/subcheck codes, bounded
PE structure lengths, and sanitized PowerShell availability/exit/timeout/phase
metadata. Raw exception text, child output and certificate bodies are omitted.
The PE parser accepts only one exact DER envelope plus the zero bytes required
for eight-byte WIN_CERTIFICATE alignment, whether dwLength excludes or includes
that padding; nonzero suffixes, partial padding and extra quadwords fail closed.
See Microsoft's [PE attribute certificate format](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format#the-attribute-certificate-table-image-only).
CMS input uses transient regular files; no trust store is changed. CMS subprocess
waits are limited to 30 seconds. Native WinVerifyTrust has no internal timeout;
the enclosing step deadline may leave only the last-started log on cancellation.
Every qualification flag stays false in this read-only mode. No further Actions
trigger is authorized by the prepared workflow or by prior execution receipts.


### Qualified historical 2.4.6 native milestone — 2026-10-03

The exact historical source `1cd42f80…` passed run37155692769 attempt1: ordinary
Setup exit0, installed image/updater/version,55 provenance checks, synthetic DPAPI,
two distinct cold launches, expected username and two normal owned WM_CLOSE
completions with no forced cleanup; three held handles closed. See the
[source-bound public receipt](qualification/archive/2026-10-03-windows-historical-milestone/README.md).
Native cache-only trust remains false (`0x800b010a`). Current candidate/source,
upgrade, BUSINESS, consumer and release gates remain unqualified. Recovery copied
only selected qualified preparation/dependencies and public inputs; all workflows
remain disabled, no activation ancestry is merged, and no native rerun occurred.

## Explicit synthetic restore-component profile

The additive `requirements/cloud-test-runtime.json:restore_component` and
[component runtime notes](../.devcontainer/restore-component/README.md) preserve
the separately reviewed PG15.8/Python3.13.16 component configuration. The normal
PG16.15/Python3.13.7 definitions remain unchanged. Use the existing
`cloud_dev.py restore-component` entry for a non-executing bound plan.
Execution is explicit and requires a reviewed clean integration commit/tree,
frozen generator12282/backendbdc6/prerequisite362cb, exact public runtime files
and an absent state directory under an external owned0700 parent. Private state
may not overlap any checkout or build context. No private dump or credentials
belong in Git or images.

The sixth original isolated component passed with30685 active synthetic sources,
three restored databases and matching full manifests. That historical evidence
does not qualify this newly relocated code or a new image/clean environment,
the original same-host entry, production recovery, migration rollback or desktop.
Original workflows remain disabled; no automatic pull, Actions activation or
extra budget follows from a plan. Source/RECORD verification does not claim the
compressed wheel archives were all rehashed.
