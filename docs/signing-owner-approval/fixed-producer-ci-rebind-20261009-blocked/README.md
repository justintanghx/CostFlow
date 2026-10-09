# Signing producer/CI rebind — blocked before reference audit

本任务尚未交付下一版 Signing 合同或 patch。当前 Library 技能的受支持物化流程
首次返回 `library file transfer failed: download failed`（exit 1），唯一一次消费者
本地路径重试也以同样错误退出。参考 ZIP 未落地，无法确认实际 SHA-256、精确
41 文件、official tar、manifest 或 Signing commit/tree；继续制作补丁会缺少真实基底。
没有猜测 URL、改凭据/网络、绕过失败或通过 GitHub connector 访问 Signing 仓库。

## 已完成的独立核对

- 完整 Start 协议 exit 0，helper `status: passed`，doctor 成功。
  as-found 为三个 dedicated paths 均不存在；模式为 `initialized_in_task`。
  Python 3.13.7、113 个适用锁定依赖、pip check 通过。这仅是本任务本地准备，
  平台自动 Install/Start 注入、快照继承和可复用环境发布仍未获证明。
- 准备分支以 `a8e49b8d3d0f79d2ce1b5a0d64c80147a5f747a0` / tree
  `2ffce31f84ebc2cfd0b2943e775813423b86a452` 为唯一父基底，原工作区不切换。
- 已从 CostFlow Git 独立读取 producer 准备 commit
  `7e628f5a8d036beeee997f8f3596d487ddab11ec` / tree
  `fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9`；远端
  `prep/generic-producer-ci-binding-20261009` 当时仍指向该 commit。
- 当前产品基线 `.github/workflows/ci.yml` 为 46,225 字节，SHA-256
  `b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`。
  producerV7 源码为 52,480 字节，SHA-256
  `f2538a0188e099d2637e806231e101269eb93b0499c3e8de87ffc2c04a10916f`。
  15/15 控制文件均匹配其 policy pin。其 `enabled=false`、四项 authorizations
  全 false，required CI 绑定上述当前 CI，六个 job 名称未变。
- producer 准备分支自身的 CI 为 8,510 字节、SHA-256
  `0e627c5138851fe4c526d5736f3d411e75ea3a5b16a376828cc65e5cdead8f26`。
  它是独立的旧源字节，不能替代当前产品 CI。注册工作流仍是 V6；V7 模板
  在工作流目录之外。只读 `git ls-remote --tags` exit 0 未返回
  `costflow-unsigned-generic-v7` 或其 peeled ref；固定 tag 仍 pending。
- 沿用 producer 分支的 `tests/test_generic_producer_ci_binding.py`，实际
  **30 passed / exit 0**。这些纯离线测试覆盖 V7 接受新 CI 元数据、V6 拒绝新 CI、
  跨 source/run/job、attempt 2、缺失/重复/失败/跳过 job、旧 green 回退拒绝、
  原产物身份/大小/多余产物以及禁用时在 authority/control IO 前拒绝。
  没有调用 producer main、真实网络访问、产品 recipe、构建、签名或 Actions。

## 尚未完成，不能推定通过

所给已安装 Signing V7 的旧 producerV6/旧 CI bindings 尚未由参考包独立审计；
`4c39068ff2e5691da20cebba5f959406b87b088d` / tree
`d0fefbe9fdc7e544ed0f506cb06a5b475e2f1f72` 仅保留为用户提供的待核对身份。
期望 ZIP 为 version 0、336,429 字节、SHA-256
`a611c2f2ee4ee7cbe8429bb1e1ad186057a0e0435ddae3957436e49ee9a16ba7`；
本任务没有实际包哈希，不能以期望值充当验证值。

下一版最小 disabled patch、Signing sourcehash、正向新绑定以及跨来源/旧 CI/replay/
多余 target 的 Signing 拒绝测试全部 pending。先恢复同一 Library 文件的受支持
消费者物化，再核对原始源字节；本任务已经用完允许的一次本地路径重试。
未来固定版本/注册、真实 latest/same-source/attempt1/六 job 全成功 CI、原始产物/
回执/时间/主体/大小/清理门禁、鲜活授权和资源批次仍需各自独立验收。
此证据不能替代任何真实 CI、Windows、Signing 或完整云链验收。

安装器 wrapper 签名仍未实现且未获激活。EXE-only 合同重绑定不能代表完整签名链；
不增加 Setup、stub 或任意签名目标。

## 交付和验证边界

本目录只新增非秘密审计与原始失败/测试证据，未更改任何旧 source、policy、
执行开关或工作流。没有读取 Secrets/PFX/token，没有创建凭据/权限/tag/PR，
没有发起 Actions/签名/发布，也未接触用户本机或生产。普通 CostFlow 准备分支
和 Library 保存是用户明确要求的交付，不授予执行权限。

`source-audit.json` 保存独立原始 blob/字节哈希和明确的未验证字段；
`startup.log` 保存完整 Start 输出；`producer-ci-binding.log` 和同名 XML 保存
这次原始离线测试结果。没有 `costflow/` 或运行时代码改动，无需重生成 SYMBOLS。
本次仅运行适用的离线合同和证据检查；未运行完整产品、PG 或 Windows gate。
临时输入、日志和两个任务 worktree 是七日开发缓存，原文件和失败记录保留。
