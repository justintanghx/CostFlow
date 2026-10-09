# Disabled Signing V8 producer/CI contract preparation

已交付针对 Signing V7 非秘密文本源的最小离线重绑定 patch；**没有安装或激活**。
未来受审版本可按 V7 producer 模板及当前产品 CI 验证元数据。实际 producer 固定
安装 commit 尚未产生，policy 中 `code_commit=""` 明确拒绝真实 producer。
这份准备不会使当前 Signing V7 接受新产物，也不能替代真实 CI 或签名验收。

## 来源与原失败记录

完整 Start 协议已经 exit 0、helper `status: passed`、doctor 成功：
`initialized_in_task`，Python 3.13.7、113 个锁定依赖及 pip check 通过。
原始输出在相邻的
[阻断记录](../fixed-producer-ci-rebind-20261009-blocked/startup.log) 中保留。
这仅证明本任务本地准备，不证明平台自动 Install/Start 注入、环境继承或发布。

原 ZIP 两次受支持传输均在下载阶段 exit 1，未再次下载，也未改网络权限或 helper。
随后使用父任务提供的 Library 文本参考
`libfile_7bf9c8a9be4c8191981833c45e44cd25`，version 0：
`CostFlow-Signing-v7-source-reference.json`。通过 `read/next_read` 连续读取
10 页、9,996 行，恢复分页省略的行分隔 LF 后，完整 710,990 字节 SHA-256 精确匹配
`68b42a2c7aaf5257b0b830bce76b01fc1381a59c19f72d698ef607ddcfe9c780`。
无摘要、补写或下载 URL 回退。39 份可转移文本按 `content` 字符串数组顺序无分隔拼接，
全部原始大小、SHA-256 和 Git blob SHA1 匹配后才使用。

源身份为文本包中的 Signing commit
`4c39068ff2e5691da20cebba5f959406b87b088d` / tree
`d0fefbe9fdc7e544ed0f506cb06a5b475e2f1f72`。tree 从 39 份已验证文本及两份
证书的供应元数据重算一致；这不是直接 Signing Git API 或全部 41 文件字节证明。
commit 身份来自已校验的参考包。原 ZIP、official tar 及两份 DER 字节没有取得；
`costflow_signer_leaf.public.cer` 和 `costflow_ca.cer` 仍是
`transferable=false/content=null`，不得据此执行任何证书或签名操作。

CostFlow 工作基底保持 `a8e49b8d3d0f79d2ce1b5a0d64c80147a5f747a0` / tree
`2ffce31f84ebc2cfd0b2943e775813423b86a452`。producer 准备源独立核对为
`7e628f5a8d036beeee997f8f3596d487ddab11ec` / tree
`fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9`，源码 SHA-256
`f2538a0188e099d2637e806231e101269eb93b0499c3e8de87ffc2c04a10916f`。
其 15 个控制 pin 全部匹配，policy 与四项执行授权全 false。现行产品 CI 独立读取
基底 Git blob：46,225 字节、SHA-256 `b1a8ce43…e38bbf0`。
producer 准备分支自己的旧 CI 字节不替代该产品 CI。

## 实际旧绑定与精确变化

| 绑定 | 原 Signing V7 | 此禁用准备 |
| --- | --- | --- |
| producer 分支约束 | `costflow-unsigned-generic-v6` | 精确 V7；不增加通配或前缀 |
| producer code commit | `363b7da6395b3bcd162b4ceb7cb2f4c8b4516454` | 空值，真实安装身份 pending |
| producer workflow SHA | `d3e98d75…32ecf7` | V7 准备模板 `54cacb7b…d7b737` |
| required CI SHA | `9e9f0fd4…85ceac` | 当前产品 CI `b1a8ce43…e38bbf0` |
| Signing ref | 固定 V7 | 仅提议固定 V8；未创建 tag |
| 执行门禁 | 参考 policy 为启用状态 | `execution_enabled=false`、八项 authorizations 全 false、workflow 字面量 `false &&` |

旧 producer commit 的实际 CostFlow workflow 字节也已独立核对，匹配旧 policy
pin；其 required-CI hash 与 Signing V7 的旧 CI pin 一致。根因同时存在于 policy
和 `source_contract.py` 的硬编码 V6 分支，仅改 JSON 无法闭合。

[disabled-v8-rebind.patch](disabled-v8-rebind.patch) 共 7 个源文件、6,123 字节，
SHA-256 `ef15a1ae92ef8072ed933340203c52575a243e873d48b9ee48081a6c5537ce9c`。
除禁用开关、待定 commit 和两项来源绑定外，改动只涉及精确 ref 常量。metadata
reader、CurrentUser root adapter 和内层 preflight 同步替换 V7→V8；内层允许集合
是等量精确替换，未把 V8 追加到旧集合，也未扩大权限、custody 或签名目标。
仅在临时副本应用，当前 Signing 仓库、V7 tag、历史 source/policy 均没有改动。

[sourcehash.json](sourcehash.json) 给出每一文件的基底与候选大小、SHA-256、Git blob，
以及 patch、原绑定、待项。39 文本文件候选内容 sourcehash 为
`1485022cf3e2879f22912b8d3bd5596107a93bac5acfacdc262b46ba5ebe1f4b`：
它是按 path 排序的 `{path,sha256,bytes}` 列表之规范 JSON SHA-256，明确排除 DER。
它不是官方 installation commit/tree。独立 policy 在
[policy.disabled.proposed.json](policy.disabled.proposed.json)；现有 authority 文件保持
`enabled=false` 和空 implementation/workflow/batch pins。历史 `source-map.json` 与
native receipt 不改，不能冒充下一版本的安装 manifest 或资格。

## 离线测试与保留门禁

复用 `7e628f5a` 上的既有 `test_generic_signing_integration.py` 和
`test_cloud_fixed_signing.py` 数据、fixture 及拒绝测试，未建立另一套验证框架。
适配测试在临时文本副本以零 fuzz 应用 patch，并核对全部源哈希和原文件无变化。
最终 **39 passed / exit 0**，Ruff 通过。初次 Ruff E731 已在测试辅助函数中修正；
patch 与参考源未受影响。

- 合成的两个产品、push/owner PR，用真实已核对的 V7 模板/当前 CI 字节通过数据验证；
  原 V7 拒绝新 producer，候选拒绝真实旧 CI fixture。
- 跨来源/跨 run/错误 workflow、主体、fork、attempt2，六个 job 各自 skipped，
  多 run 拼接，以及 replay/cancelled prior/truncated history 均拒绝。
- EXE 额外 target、第二个同名 EXE、原字节/大小漂移和 readback 后变化均拒绝；
  即使重算 manifest hash，新增 Setup 或 stub 仍拒绝。
- 空安装 commit 拒绝 producer；禁用 policy 在 native readiness 检查前拒绝，
  生成的 dispatch plan 所有 execution/signing/release/deploy 标志均 false，未发送请求。

合成安装 commit `cccc…` 只存在于测试内存，未写入 policy、tag 或真实回执。
没有把 producer 准备 commit 当成安装 pin。latest/same-source/attempt1/全部六 job、
原产物/回执/时间/主体/大小、history consumption 与清理门禁的函数、限额及权限
保留原字节；metadata reader 的最新 run 选择代码没有改动。本次没有真实 CI，
也没有 native、Windows、PG 或完整产品 gate。没有 `costflow/` 实现改动，无需生成 SYMBOLS。

复跑需要已校验的 39 文本参考目录和固定 producer checkout，并使用既有获验证 runtime：

```bash
COSTFLOW_SIGNING_TEXT_REFERENCE=/workspace/costflow-signing-v8-input/verified-text-source \
COSTFLOW_PRODUCER_TEXT_REFERENCE=/workspace/CostFlow-producer-v7-reference \
PYTHONDONTWRITEBYTECODE=1 /workspace/CostFlow-Recovery-venv-95fda64d/bin/python -B \
  -m pytest -q -p no:cacheprovider \
  docs/signing-owner-approval/fixed-producer-ci-rebind-20261009/test_rebind_contract.py
```

## 实际待项与交付边界

`costflow-unsigned-generic-v7` 只读 tag 查询没有匹配，安装 commit/tree、实际注册
workflow 和新固定 Signing V8 tag 均 pending。未来审查必须填入真实冻结 producer
安装 commit，核对模板是否与注册字节一致，再形成真实 final implementation/tree、
installation manifest、policy/workflow/standing authority 摘要和全新未消费批次。
本任务没有创建这些身份、授予任何执行权限或把空值当成功。

真实 latest 同源 CI attempt1/六 job、producer 原始产物及回执、native private profile/
signing/timestamp/readback/owned cleanup、费用和 custody 仍需独立新验收。现有历史
core 或 source-map 资格不能继承。两份 DER 缺少字节也不形成 native 资格。

**安装器 wrapper 签名仍未实现且未获激活。** 本补丁保持 `CostFlow.exe` 唯一签名
目标，不加入 Setup/stub，不代表完整签名链或完整云交付已验收。

无 Signing connector 访问、Secrets/PFX/token 读取、凭据/权限扩展、正式 tag/PR、
Actions/签名/发布或本机/生产操作。交付仅保存非秘密 Library 包并推送普通 CostFlow
准备分支。原下载失败记录完整保留；临时文本和测试产物为七日缓存，阻断与本次通过
证据各自保留，不能重标历史失败。
