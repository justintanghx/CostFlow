# Signing / QA 实际源码的关闭态准备

2026-10-12 当前后继：[已批准的 versioned scoped consent 关闭态实现](scoped-consent-20261011/README.md)。
Owner在2026-10-11T23:53:54Z批准限定单轮机制/测试范围；v3事前同意保留真实原批准时间，
v4机械binding及v2 receiver admission分别保存运行证据与原始60秒时钟。
新controller为b47a51d7/tree0d0fe87f（完整身份见packet），不能继续标96；产品仍e175。
完整关闭源码已冻结为c15a14476731ff0a1276441679c800511e337e37（tree851823065ffb02032d057c1f64ba8c9388f3911f）；
最新104项inert tests通过，定向7项单列；全部激活gates关闭，独审/真实inputs/安装身份和资源admission仍必要；
本轮不运行Actions/签名/native。下方transport-only的contradiction结论为此前历史状态。

接手用[既有签名交接的当前摘要](../../../../CLOUD_SIGNING_HANDOFF.md#current-closed-signing-entry-20261012)。当前V7 producer依赖应从固定7e628f5a8d036beeee997f8f3596d487ddab11ec读取；c15根旧generic workflow不自含该producer，不是当前构建入口。下方96／旧transport／1分钟阶段叙述按历史来源保留。

2026-10-11 后继：[关闭态 immutable file delivery 修正](immutable-file-delivery-20261011/README.md)
移除 d90 candidate 的 issue comment transport 和 `issues:read`，保留原 exact-run
consent、60秒/1170秒及所有 false gates。**纯云无人值守仍被原同意合同阻断**：
`challenge.created_utc <= approved_utc` 且原批准 body 必须绑定 exact run/SID/hash；
不能把事前批准改写为新同意。原 d90 packet 和此前独审/unsigned 证据原样保留。

控制实现固定为 CostFlow `96c23eed0ecbaa5be48df5050149ab666ddecbfa` / tree `d4ff8edfcc4db0d9368ad2b0ceb7c1bc93955755`。前次准备文档为 `9a0712d63734c43dd554b6187166f0c847e8d9c7` / tree `d627741fab2ec4d320f6930d8b6122ab0c219151`；本次后继也只交付文档及未应用的关闭态源码 patch，不成为另一个 controller 候选。

实际 Signing 来源为 owner `75549b7695e0bcd971e34e7a8b6072cb9404aa5c` 和 QA `a4c0d98de148048b8c93f71b8eb38f19ff8ec749`。主 workflows、公共 supplier、共享桥接及 input supplier 已逐份核验；新增交接 Library `libfile_e58b4bf193048191925d69123a2bef57` 连续三页完整读取 368 行，UTF-8 重建 71492B / SHA `05c14c5bf316afb84a4482f7d92b21d74811a2365882d82466ba9888f031180d`，四个实际原件 section 均匹配父线程的独立 size/SHA。这是完整文本读回，没有声称原件下载或 Git tree/modes 已认证。

`synchronized-controller-review.closed.patch` 同步八个已有 Signing 路径：owner checkout、QA 四个 controller 环境值、共享桥接 CONTROLLER 和两个 workflow 的内嵌字节/摘要、实际 profile implementation commit/tree/五个变化的 code pins、issuer pin 及 disabled owner authorization 的 controller/桥接摘要。25 个 implementation pins 均核对固定96的 Git 原字节。JSON/YAML/AST 精确差异及七路径独审已接受；新增 supplier pin 的 AST/内嵌摘要及原文副本应用检查通过；权限、所有关闭开关、issuer 首步 exit1、时限、资源空值、pending 和未选定 source/producer/root/stage 字段保持。

| 同步关闭态文件 | SHA-256 |
| --- | --- |
| owner workflow | c1bc99bf9dedf23deca647899ccb33b8b259ff2e4e75c233360b3bac5fd6dd63 |
| QA workflow | 2815ff623d9c1839e8514fcf168b38b5f5ff46a23a99e699162025507b01dc7c |
| 共享 exact_run_delivery.py | bd6a86c142126630ad1f2d16ce964da4b7774012bfe317adb07334b8f2b88d46 |
| input_delivery.py | c28985fc72a854e715056cfb780b7e80ab02179355e012a49686507a8a5d47df |
| 实际 profile.disabled.json | 847869ee51cddd966bfcfef110a2332326373017c09752ca8a2c6a9f9d4c9662 |
| issuer-pin.disabled.json | e065dc6a2d8fad8b9b85dd185b3a0a71005d678ceb0e356aaf016d6f67dffb1c |
| approval owner workflow | aec88f0b606a119f86ac3472904d03faef90d916b6d65e73edb893e62786df1e |
| owner-delivery-authorization.disabled.json | fc110b6a85664eda4b39731646921738dc0dd435080c84a5a0a4dc833b054aba |

同源调查结论：e175 的源码身份已认证，但既有 runs/artifacts 不足以满足固定96的正式 acceptance。缺 CI 本身不证明需要产品源码改动；在实际 profile 已选择的现有 generic producer 路线下，新的正式 producer 原件是独立必要条件。调查只读，不启动 CI/build，不查询 Signing 404，不重下二进制或旧失败 URL。

最短精确证据链：

1. Git API 与已有 Git 原对象一致：`e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d` / tree `8ecb5d37db7643e8ae795536a4a84cde1944d805`；该提交 CI workflow SHA `b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`、Python3.13.7 和 lock SHA `0cdf6ccf7022ca3345ab4d28c58c3aac7596ae4ec41f69bfc7c65c3523475f01` 经官方 contents 原字节读回。
2. CI workflow id `287329028` 的 exact-head e175 查询为0。全部 workflow exact-head 查询仅一个 run `38016567437` attempt1：native-minimum-diagnostic、workflow_dispatch、success，只有 `unsigned_package_retention` job。check-runs 也只有这一 job；不是正式要求的 windows-a/b/c、postgres-server/publication/coverage 六 job。
3. 该 run 的 Actions artifacts 当前为0。原件未丢失：immutable prerelease `409722520` 的 asset `630973901`，209733641B，SHA `aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a`；独立回执 asset `630974208`，1003B，SHA `19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84`。既有真实 reader/staging 和 unsigned Windows run38150392508可按原范围复用。
4. 诊断 run 是 branch 身份，标题无 source e175 后缀，artifact 名及 outer ZIP (`unsigned-package.zip` + `summary.json`) 与现有正式 tag producer / `costflow-unsigned-product` / 单成员 `unsigned-product.zip` 合同不同。Release 原件不能冒充已不存在的 Actions artifact 原 membership/expiry。
5. 刚读回的实际 profile 选择 `.github/workflows/cloud-unsigned-generic.yml`（selected workflow SHA e53066c044c9c817c921098c24c2a53c12df32a32efa777cfae6e9c2bf8d7a39，commit/tree/ref 仍为空）。该 workflow 全部4个 run 的 product source 均为 be96；唯一成功 `37404489708` 的 live artifacts 也为0。不能借另一个 source 的 success 给 e175 放行。

无需再查 e175 的既有 CI/已选 generic producer 历史；已在不可执行 runtime-input-plan 中推荐 e175 / 2.4.7-rc.1，并选定静态工程值；无需等待 filled profile 才推进。剩余项按工程选择、真实源码身份、未来 run 输出和 owner 权限逐项分类。该 filled profile 不在这两份 archive 内。如果继续选 e175，现有合同需要新增同源六-job CI 与 fresh canonical producer build，普通源码本身可仍为 e175；本次不批准或执行这些工作。

| 剩余操作 | 精确差距 / 权限 | 云端边界与验收 |
| --- | --- | --- |
| 冻结运行输入和真实 Git 身份 | 七路径 source templates 已齐；filled runtime profile、真实 Signing tree/modes/后继 commit/ref 尚未取得。空值不是批准。 | 云端只读交接/源码审查；不伪造 runtime 批准、SID、challenge 或 tree |
| 正式产品原件 | e175无六-job CI及 canonical producer 原件；旧 retained evidence 不改变正式门槛。 | 只运行父线程独审、选定 source 和资源 admission 后批准的必要工作；不重跑 unsigned 诊断 |
| 公共工具交付 | ZIP已固定17983993B / SHA `5c8e195119d0a98004d392ecd2e88bce22a71528b057ea2fba1f4354c24ed662`，104成员，sourcebbcbb30/tree2f583；缺 owner/QA artifact run/name/原 membership/digest 和交付绑定。 | 复用既有字节/compile/extract证据，不提出工具字节重资格。固定96工具锁的 operational flags 仍为 false，独立正式 promotion 未发生 |
| 原生密钥/信任/取消覆盖 | 先将已有精确 receipts 与选定 source、权限和 cases 对齐；unknown不自动触发一整套新资格测试。 | run38150392508证明同 bytes 编译1/提取3及成功路径进程清理；platform cancellation 明示 false，未使用 PFX/改变信任。3个 inert fixtures只是离线契约。只为真正缺失且经审查的 cases 制定后续界限 |
| signed root / 三角色包 | signing/custody、assembly、stage、temporary CurrentUserRoot 等独立范围仍由父线程确认。 | owner22分钟 / 条件上界44标准单位；三角色签名/时间戳、原件/单pack/清理证据 |
| 独立 QA 与外层验收 | QA CurrentUserRoot单独授权；installer/app、machine Root/TrustedPublisher、提权与交互不能继承普通测试授权。source templates未授予权限。 | QA Windows20分钟；当前scoped-consent issuer候选Linux3分钟，原job gate false／首步exit1不变。issuer先完成readiness，QA认证后首次生成challenge；后续原60秒／1170秒界限不重置。真实exact-run/SID binding、安装/升级/重装/UI及信任／安装清理 |
| 资源与收尾 | 新鲜余额、存储、并发、实际输出及重叠 retention 未 admission；父线程独审先行。 | 普通准备分支push已授权；全部activation closed、无production/main merge/signing publication |

84(owner+QA)、85(加入旧1分钟issuer)、270(六-job CI)保留为历史条件timeout上界；85不适用于当前3分钟issuer候选。须按完整最终owner/QA/issuer workflow和新鲜零预算admission重新核对，不能当实际计费预测或已作预留。没有自动加入一整套资格任务。存储按实际输出、重叠保留及可执行 cap核算；768MiB上限不是实际包大小，不能单凭 cap 判断预算不足。历史余额也不构成新 admission。

六个 QA 控制模块与旧controller原字节一致。纠正前次说明：`admit_role(..., *, expected_request_sha256)` 的 keyword-only 参数是 REQUIRED，没有默认 None，旧 positional 调用缺此 keyword 会拒绝。已发布 supplier不调用它，因此不阻塞这次源码同步；不声称接口普遍向后兼容。没有执行交接脚本、内嵌 Python/C#、CI 或 unsigned tests；既有14项定向和三个 inert依赖检查直接复用，旧34/105大套件未跑。

本机Linux；源码和公共字节准备继续云端。原生阶段优先已有云端Windows；仅对实际证明不支持的阶段考虑 owner 控制Windows，并保持同等权限。现有 owner/QA 强制 github-hosted身份，不可伪造GitHub环境作本地替代。

本次后继提供 [不可执行运行输入计划](runtime-input-plan-20261011/README.md)。推荐 e175 / 2.4.7-rc.1 作为应用源码，固定96作为构建controller，原2.4.6作baseline；当前 app tree/launcher/spec/runtime-lock一致。后来 ISS 的存在性/失败中止修复在96构建层，不能声称原e175包含这些后续字节。

新发现的 supplier gate 绑定已补齐：前次七路径同步改变了桥接摘要，原 input_delivery.py 的 BRIDGE_SHA256 仍为df9b，加载前会拒绝bd6a。只补一个常量及其QA内嵌字节/摘要；七路径独审不重做、不重跑历史测试。QA candidate新摘要2815ff，旧4c804仅是前次关闭态候选。315个字段的计划本身不是consumer profile、批准或global batch claim。

challenge计时在QA setup后启动，但在独立issuer的queue/setup前启动。最小安全源设计是同一既有issuer先准备、QA在认证就绪后首次生成challenge、随后接收独立owner精确输入；原60秒及1170秒上界不重置。当前dispatch输入不可更新，缺真正的延后材料交付接口，不能用改一个时钟变量冒充修正。本次仅交付源设计，未改计时协议。
