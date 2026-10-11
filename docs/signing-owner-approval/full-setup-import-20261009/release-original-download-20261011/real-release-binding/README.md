# 已发布诊断原件的真实绑定（仍关闭）

基于已审 `237e382a6d161b941a359135e72a5db04cab693a` / tree `76212464c4916a27720010ff4a15f0a03279fc3b`。用户在14:34批准父线程上传；本消费者只做固定 JSON 身份绑定、workflow 中 JSON SHA 更新和4项定向离线检查。下载器绝对 deadline 修复源码及其 SHA `d61c75fbfaf3abfb6498c3152f8863471da3c1c9c4f35ecca5455ca73f10fdcc` 完全不改，没有重构、重跑原27/7项测试或自扩展下一轮。

Release **409722520**，tag `costflow-diagnostic-inputs-38016567437-20261011`，target `d0b28eb3f588a16757019b27d3382e40cd2c5019` / tree `3925df1d158c53657213c34147e861e13daa7161`；`draft=false / prerelease=true / immutable=true`，published `2026-10-11T14:38:57Z`。本消费者经当前 GitHub connection 的官方 GET 独立读回 release、两 asset 和 tag。额外 GET latest 的 ID 为399073136，诊断 release 非latest；没有按 latest 选资产。

| 原件 | Asset ID | Bytes | SHA256 |
|---|---:|---:|---|
| costflow-unsigned-package-38016567437-attempt1.zip | 630973901 | 209733641 | aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a |
| costflow-unsigned-package-readback-38016567437-attempt1.zip | 630974208 | 1003 | 19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84 |

release 恰好两指定uploaded资产，API digest符合原件SHA；官方 metadata 是身份/readback证据，不等于消费本机已收到字节或运行完整 reader。

## 本消费者的实际消费边界

实际 ZIP 接收/二进制下载/完整 reader/staging均为 **0**。当前可调用 GitHub fetch 明示只接收 JSON/UTF8，拒绝 oversized/non-UTF8且不支持 binary downloads；工具列表没有 release binary download action。workflow-artifact 下载只能接收Actions artifact ID，不能把release asset ID冒用为它。没有读取/搬运令牌、改用其他凭据、猜signed URL、绕过连接限制，也未把旧Library失败当本入口失败。元数据入口本次成功，这里的阻塞是二进制能力缺失，不能伪报API权限拒绝或data-only验收通过。

当批准的消费者入口实际能获得两原件时，仍应按固定ID/大小/SHA/120秒绝对deadline/一次storage跳转/原子落盘合同消费；随后复用现有 `cloud_unsigned_product.read_diagnostic_artifact` / `prepare_retained_full_setup` 和 driver receipt reader，以原producer e1753a97 / run38016567437 / attempt1完整读全部outer/transport/full成员并仅作data staging，不native、不重建。此处没有运行或替代这些 reader。

## 发布源及关闭的 Windows 候选

固定tag target的5个workflow已从官方Git blob读回并验Git blob SHA/文件SHA：CI仅main/master branch push及pull_request，其余4个仅manual workflow_dispatch；无release/create/delete/workflow_run/repository_dispatch/schedule或tag push路径。详见 `tag-target-trigger-readback.json`。这不是对任意未来tag的保证。registry按文件名的URL被连接路由明确拒绝，停止该查询并未换入口绕过；dispatch可用性仍待父/Fast任务核验。

`windows-candidate-resources.json` 固定了当前driver/hash、controller9a65/tree dcdd、supplierbbcbb30/tree2f583、19项源锁、两原件、原psutil wheel/hash、hosted windows-2025/Python3.13.7、8分钟/20标准单位、390秒全局/120秒下载、4,096,128,022 bytes磁盘及唯一小摘要/原literal cleanup。最终候选commit/tree由普通分支官方回读和交接给出，禁止用移动HEAD替代。

当前workflow `false &&`、driver `DRIVER_ENABLED=False`、controller `FULL_CONSTRUCTION_ENABLED=False` 全保留。**这份冻结是关闭源码，不冒充可运行Windows测试源。** 如父线程最终审查决定执行既有授权的unsigned测试，需在下一Fast任务做最小源转换：三个unsigned开关及新controller commit/tree/对应pin、driver/workflow SHA一并绑定，然后核新鲜预算/并发再dispatch。不得把该转换扩展到正式签名profile、私钥、信任或生产。普通测试授权不重复向用户询问；本轮按明确未dispatch/不自扩展约束停止。

父线程14:42:47账单证明1905/2000 included、剩余95、billable$0；14:43:04 Actions budget$0/spent$0/Stop usage Yes。storage `0/0.5GB`和`6%`都是显示/取整，未伪造精确free bytes；同时引用其14:39:32 Actions406/latest38104669194且无新发布触发的观察。这些是父线程转交证明，不冒充本消费者独立账单读取。dispatch前仍须<=1小时新鲜、并发未预留额度、至少20标准单位及>=2MiB未预留artifact allowance；不改预算。

4项新增离线检查通过，34项旧case deselected；测试只用实际metadata的小型模型及假响应/令牌，无真实binary/network/native动作。两条旧null测试的fixture改为独立null JSON，避免真实已绑定配置令历史拒绝测试失真，但没有重跑它们。Ruff和静态JSON/YAML/编译检查通过。所有真实网络/Windows/完整reader/签名链资格仍未成立。
