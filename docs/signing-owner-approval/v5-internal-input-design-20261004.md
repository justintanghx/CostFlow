# v5 内部测试签名输入契约：一页差异

**disabled proposal；不启动 CI、不读取私钥、不重建 v5。** 固定 run `37156911118` / artifact `11285802911`，源码 `550d14fb…` / tree `836b8ae9…`，版本 `2.4.7-rc.1`。完整身份、参数、官方来源及预算见[机器可读提案](v5-no-key-consumer-proposal-20261004.json)。

| v5 三份原始证据 | 证明范围 |
|---|---|
| `identity.json` | clean commit/tree、Windows/Python、源码/锁文件/脚本摘要 |
| `unsigned-build.json` | 同一源码的 `CostFlow.exe` 大小/SHA256、自测文件 hash |
| `self-test.txt` | 原构建执行过自测，末行 `SELFTEST_OK` 且无失败标记 |

**不能说“旧五报告只缺两份”：两组文件没有一一替代关系，旧五份都未保留。**

| 旧发布报告 | 应留到后续完成的真实验收 |
|---|---|
| `BUSINESS.json` / `candidate.json` | 真实业务 / 当前候选行为 |
| `full_gate.json` | 完整质量门禁、当前源码与各 lane 绑定 |
| `pytest_summary.json` | 完整测试、真实 PostgreSQL 零跳过 lane |
| `touched_source_ruff.json` | 当前源码新增诊断为零 |

它们不是已批准的独立内部签名试验的前置产品资格。原发布契约和五报告验证保留，不借用历史报告、不制造 GREEN；签名后仍须完成业务、GUI、安装、升级、回滚及发布验收。

独立输入 `costflow.internal_test_signing_input.v1` / 批准 `costflow.internal_test_signing_approval.v1`，明确 `existing-v5-internal-test-only`，保留真实 `push` 身份和三个原报告；只签 `CostFlow.exe`，第三方 DLL 不动。共享既有安全检查必须核对 API run/source/artifact、外层与 transport hash、全部成员 CRC/路径/类型/大小/hash、三个原报告绑定、源码 archive/recipe/lock、x64 未签名主 PE；私钥托管、固定工具、临时 Root、签名/时间戳/精确清理和输出读回沿用。只运行冻结工具代码，绝不在私钥可用时执行 payload/source。未知 schema 不自动降级；不把原 experiment 的 false 产品资格改成 true。

可行的取回是现有 CostFlow 源仓库一次标准 `windows-2025` 消费者，临时 token 只有 `contents:read/actions:read`，不引用 PFX Secrets。固定官方 download-artifact v8.0.1 commit `3e5f45b2…`，精确 repo/run/artifact ID、`skip-decompress:true`、`digest-mismatch:error`，原外层 ZIP 到本地后再严格核对大小/hash及所有内层字节。当前环境不下载。对预装 SDK 10.0.26100.0 x64 signtool 的固定普通路径、微软有效 Authenticode（如实记录 embedded/catalog）、PE/版本、image及前后不变 SHA256做读回；不下载备用工具。

仅上传 ≤128 KiB、一天保留的小回执：内部 manifest/inventory hash、文件数/总量、唯一 PE 描述、原报告 hash、SDK 身份。后续消费者由同一原包确定性再生成完整 manifest，与批准 hash/工具指纹严格匹配后才接触 PFX。回执只证明输入检查；产品、签名、时间戳、清理资格仍 false。

预算为一次检查 **10 分钟 / 20 weighted minutes**；后续签名单独 **30 分钟 / 60 weighted minutes**，合计预留上界 80（沿用本项目 Windows 2 倍保守口径，不是最新账单读回），不新增 196 MB 上传。父任务确认免费额度/$0 Stop usage 后才执行。原 artifact 到期 `2026-10-04T22:06:48Z`，到期停，不擅自重建。真正待决定只有检查额度/执行，以及测量后精确主 PE 的签名批次；既有内部信任和 Secrets 不再重复交付。
