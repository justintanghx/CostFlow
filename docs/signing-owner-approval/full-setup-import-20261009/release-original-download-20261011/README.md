# 固定诊断 release 原件下载：关闭接线准备

新增 `native-retained-original-download.py` 和 `retained-original-release.disabled.json`，接入既有关闭 carrier。用户对诊断 prerelease 资产创建/上传的确认尚待答复；本轮仅完成源准备和离线下载契约测试，没有创建 release/tag、上传资产、发起网络下载或运行 Actions。

当前配置的 `release_id`、两个 `asset_id`、`tag_name`、`target_commit` 均是 **null**。helper 先验证固定文件描述和 binding SHA，再拒绝未绑定状态；此时不读取运行时令牌、不创建网络客户端/下载目录、不启动子进程。workflow 的 `false &&`、driver 的 `DRIVER_ENABLED=False` 和 controller9a65 的 `FULL_CONSTRUCTION_ENABLED=False` 全部保留。普通合理 unsigned 阶段测试已有用户授权，不重复请求审批；本次关闭状态和资产上传等待遵从当前指令。

## 固定流程

同仓库 `justintanghx/CostFlow` **contents:read** 的现有 `github.token` 只在下载 step 的环境中提供，无 Secrets/PAT、权限扩展、凭据持久化或 Signing 仓库访问。API 基址固定；没有 latest、browser_download_url、用户输入 URL、其他仓库或失败 fallback。请求都是 GET，采用当前文档的 `2026-03-10` API header。[GitHub release asset API](https://docs.github.com/en/rest/releases/assets#get-a-release-asset) 支持 contents:read，二进制返回可为 200 或 302。

1. 先核对固定仓库的 full_name/private，下载后再核对；按固定 release ID 读取 metadata：非 draft、prerelease、固定 tag、恰好两个指定 asset ID；两资产名字/大小/状态、API URL 和可用 server digest 必须符合原件 pin。
2. 按该 tag 的 Git ref 验证固定完整 target commit；支持轻量 tag 或一个指向 commit 的 annotated tag，不支持嵌套/moving target。下载后重复 metadata/tag 核对并拒绝漂移。
3. 每资产仅一次二进制 API GET，无重试。API bearer 仅发给 `api.github.com`；若 302，允许**一次** HTTPS `release-assets.githubusercontent.com` 跳转，移除 bearer 和其他 API headers，拒绝任何二次/其他来源跳转。该固定资产域见 [GitHub 域名规则](https://docs.github.com/en/actions/reference/runners/self-hosted-runners#accessible-domains-by-function)。令牌、Location、私有签名 URL、response body 均不写日志/报告。
4. 两原件流式写入 RUNNER_TEMP 新建的私有 sibling 目录，分别限定精确字节数并核对 SHA；随后本地回读。metadata 重核后、publish 前再次完整回读，拒绝 staged 字节/文件 identity 漂移。
5. 两文件全部通过才在 hosted Windows 上一次 `os.rename` 整个目录到既有固定 `RUNNER_TEMP/costflow-retained-originals/`。Windows rename 拒绝既存目标；不 overwrite/reuse/replay，也不分别发布一个成功文件。已发布原件作为 driver 输入保留；不解析或执行 ZIP 内任何 PE，后续实际 driver 仍复用原完整 reader。
6. 失败只按固定两名字和创建时记录的文件 identity 清理自己的 partial staging。未知/替换/未由 helper 创建的文件保留，报告 cleanup incomplete；不递归删除、删除既存输入或扩大 cleanup 根。

| 原件 | 精确 bytes / SHA256 |
| --- | --- |
| costflow-unsigned-package-38016567437-attempt1.zip | 209733641 / aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a |
| costflow-unsigned-package-readback-38016567437-attempt1.zip | 1003 / 19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84 |

## Carrier 与资源约束

下载安排在原 wheel 和 native 之前。下载 step 非零立即阻断后续；native 额外要求 `success() && steps.originals.outcome == 'success'`。失败/数据下载成功但 native 未完成时，仅选择固定 download 小摘要；有 native 摘要时按原 native schema 验证。上传仍仅一份 ≤32768 B 摘要、保留一天，不能把 data download passed 当 native/签名资格。

沿用 job 8 分钟 / hosted Windows / attempt1 / 390 秒全局 envelope、原零付费及 ≥20 standard units / ≥2 MiB artifact 预检。下载 envelope 最多 120 秒，并在全局结束前保留至少 90 秒。request/read 的 10 秒 idle timeout 和 read 前后检查只作辅助；HTTP open/headers/body 均在固定 Python 子进程内，父进程按同一绝对 deadline 中止并 wait 确认退出后才清理。子进程无 descendants/后台线程，父进程使用普通临时文件收取小摘要，不创建 pipe reader 线程。不能确认停止则保留 staging 并失败；cleanup 截止另保留至少 60 秒给后续阶段。不会延长 deadline 或重试。磁盘沿用 4096128022 B 预检；后续 driver 保留自己的同一预检。真实 209 MB 网络吞吐、完整读取/compile/readback 及 Windows cleanup 能否在总窗口完成尚待实测，不以离线替身作资格。

## 待真实资产完成后的固定绑定

上传确认及真实原字节资产完成后，只需把 **实测** release ID、两 asset ID、诊断 tag 名和审核过的 tag target commit 写入既有 JSON，并更新 carrier 中 JSON SHA；下载算法无需另造。helper SHA、原件 pin、contents:read、现有 19 源锁和正式 signing profile 不改。实际 tag target 的 workflow 源需复核，不能套用其他 commit 的 release/tag 审计；不冒用已有正式/producer tag。

此处没有填猜测 ID，也未把用户尚未答复当作创建/上传授权。native 的既有三个关闭开关及其精确 source/hash 技术绑定仍需由协调流程按既有测试授权处理；本增量仅补齐已审可复用的下载过程。正式 profile、工具生产 qualification、私钥/签名/生产安全 floor 均保持原状态。

新增 **27 项下载契约测试通过**，仅假 HTTP 和小型惰性字节；包含直接/重定向/annotated tag、跨来源/错误身份、大小/哈希/截断、两阶段 drift、replay、partial cleanup/未知证据保留、未绑定时不触令牌/网络/子进程。原 15+2 接线测试和历史修复测试未重跑。Ruff、Python/YAML/3 个嵌入 Python block 编译及 2 个受影响 PowerShell block 的 AST 解析通过；没有执行这些 workflow block。详见 sourcehash、精确增量 patch、JUnit 和 offline-validation。

绝对 deadline 缺陷的后续修复、源哈希、7项新增测试及精确增量 patch 见 [deadline-fix](deadline-fix/README.md)。这里保留的原27项 JUnit/sourcehash/patch 是前次提交的历史证据；本轮未重跑。
