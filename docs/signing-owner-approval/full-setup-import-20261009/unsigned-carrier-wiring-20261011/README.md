# 封闭的 retained unsigned Full Setup 载体接线准备

本准备把旧 c3df1886 载体的 controller71/历史 profile 代码测量，换成已独立接受的不可变 controller **9a65e152d15a1b575269a7c0175d379fb222f743**、tree **dcddb2743d794bb009d04bac48a38ca56e1c72db**。实际导入的 `cloud_wrapper_checkpoint.py` 为 42817 B，SHA256 **26e1757a084749884868f9f09893d6e20777c32dc0d85a25c49e7da20f7129ed**。不改变 controller 的已审运行时代码，不重复上轮 wheel/快速退出修复，也不重跑其已接受测试。

载体、driver 和 controller adapter 三处均仍封闭：workflow job 条件以 `false &&` 开头；driver 的 `DRIVER_ENABLED=False`；9a65 adapter 的 `FULL_CONSTRUCTION_ENABLED=False`。环境变量、输入和 caller 均无打开开关。当前源树不能执行 native；仅打开 workflow 仍会失败。未来打开 adapter 将产生另一个需独立审核的不可变 controller commit/tree，届时必须同步更新 driver 的 commit/tree、19 个源输入 pin 和载体里的 driver hash，不能声称原 9a65 已授权执行。

## 接线及历史边界

`native-minimum-diagnostic.yml` → 新的 `native-retained-full-setup-driver.py` → 实际导入的 `cloud_unsigned_product.construct_retained_full_setup` → 原 `cloud_full_setup.command` / `cloud_wrapper_checkpoint.OwnedCommand` → 原 compiler 参数和严格 extractor/nested-full reader。

driver 在 import 前校验当前 controller 的 19 个源码/公共输入的大小和 SHA，import 后核对模块 `__file__`、ROOT、scripts namespace 和共享 builder/wrapper/gate 对象，拒绝缓存的其他来源模块。源码/工具在清理前再次核对。controller 的 `FULL_INPUT_SOURCE=71a3...` 仍表示未变化的 ISS/builder/公共输入历史来源，不表示当前导入的 controller，也不提供执行权限。

固定 supplier **bbcbb30cf33f0b19efba64eb3623d8948dfb2273 / 2f58307b3b0b05d12e3753eb86f630eca772de8a**、104 文件的原公共 bundle、原 helper 和历史 profile 均原字节不变。profile 为 6821 B / SHA256 `7e142c419e6539b5526dbfb4edcb50dbed26655678e8deac3ec42c1b383c7d23`；只核对其固定身份和全部 false 权限，**不拿它的旧 implementation.code 校验 9a65，不把公共测量输入升级为正式签名 policy**。新测量仅向既有 `public_inputs` / `cleanup_inputs` 提供当前未变化的两个工具锁和公共 CA。helper 的 operational/owner/Secret 路径不调用，两个 checkout 参数都指向 CostFlow controller；不读取实际 Signing 仓库。

carrier patch 是对 c3df1886 的两个有效文件差异，需求文件已经存在且原字节相同；独立 index 精确应用已验证。当前普通准备分支的完整 patch 基于 9a65，覆盖 workflow、driver、原 317 B requirements 副本、定向测试和说明。旧 c3 分支、历史产物源、CI 和正式签名控制不改变。

## 终态与测试

交付设计核对完成后的单次运行只消费原 ZIP，编译一次 unsigned Full Setup，通过原 reader 重开所有原产物成员、三项外层公共文件及 nested full，再按既有 literal inventory 清理公共工具和自己新建的工作目录；原输入目录不删除。进程树清理不完整、源码或公共工具漂移则保留证据、失败，不伪造 cleanup complete。沿用 8 分钟 / hosted Windows / attempt1 / 390 秒全局 envelope：其中保留 30 秒 literal cleanup，另外 90 秒给摘要与 job post。只上传 ≤32768 B 摘要、保留一天；编译候选为本诊断临时数据，随成功清理删除，不把它当正式可交付产物上传。

新增 **15 项**离线接线测试通过，Ruff、Python compile/AST、YAML 和 6 个 PowerShell block 的 AST 解析通过。完整 driver 路径测试使用公共字节/host/source/native 接口替身，实际复用 inventory cleanup；不是 Windows native 证据。未安装 wheel，未运行 compiler/extractor/installer/签名，未 dispatch Actions。上轮 9/14 等已接受测试未重跑。详见 `offline-validation.json`、`wiring-offline.xml`。

## 首轮 native 的完整剩余条件

普通 unsigned 的合理阶段测试已有用户持续授权，无需重新请求审批。本轮依照当前指令仅固定真实回执、纠正文档和只读审计触发条件，保持所有执行开关为 false；交付设计验证完成前不接下载步骤、不启动 workflow。以下技术条件仍需真实目标 runner 的证据，安全 floor 范围的签名、私钥、凭据权限和生产事项继续独立治理：

| 条件 | 当前事实与所需真实输入 |
| --- | --- |
| 已有授权与精确源核对 | 用户已有合理 unsigned 阶段测试授权，无需重复审批。当前指令要求本轮不启动 workflow，且要先验证完整交付设计；随后在既有授权范围核对不可变 carrier/controller commit/tree、三个 literal 开关和全部受影响 hash。这是技术及交付核对，不是重复申请普通测试权限。正式签名 profile、工具生产 ready/enabled、owner、promotion 和安全 floor 事项不随之开放。 |
| 原产品 ZIP | Library `libfile_959982384bf88191809dd98d3c4071c3` / `file_00000000605c8230b5af14af46a5508b`，`costflow-unsigned-package-38016567437-attempt1.zip`，209733641 B，SHA256 `aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a`。协调方 dot 消费端已实测匹配；本消费端下载失败记录保留，未重试、未重建、未判为丢失。 |
| 原独立回执 | Library `libfile_700be2ee7a988191b471f49c59563077` / `file_00000000a0dc82309300d40c351123d9`，`costflow-unsigned-package-readback-38016567437-attempt1.zip`，1003 B。协调方已独立实测 ZIP SHA256 **19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84**，并确认真实 JSON body 符合 driver；本任务消费该非秘密核对结果固定 driver/关闭载体，不重下原件。该 hash 不再由 dispatch 输入替换。源码依据是单成员 `artifact-readback.json`，terminal/actual/inner readback 三层、同源/run、全部 false 权限、退出 0、无 timeout/cancel 和完整 cleanup；测试模型不是原回执。 |
| 原输入进入目标 runner | 两 ZIP 必须经受支持、已授权的真实交付路径进入 **该次** `RUNNER_TEMP/costflow-retained-originals/`，使用上面的固定文件名。当前 fresh runner 没有这两个文件。新增关闭下载接线按固定同仓库 release/asset ID 下载、校验并一次性 rename 两文件目录，失败跳过 wheel/native；实际 release/asset ID、tag 和目标 commit 均仍为 null，未绑定便在令牌/网络使用前失败。协调方的诊断 prerelease 资产创建/上传确认尚待答复，本轮不创建 tag/release、不上传、不执行网络下载。新流程及精确增量见 `../release-original-download-20261011/`。Library ID、其他执行器路径、猜测 URL、200 MB base64 或另一次构建都不能替代。不得为补齐交付扩大 Secret/凭据权限。 |
| 真实产物来源 | 独立只读 metadata/source 核对的预期生产源为 `e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d / 8ecb5d37db7643e8ae795536a4a84cde1944d805`，run `38016567437`、attempt1。原 ZIP 内 source/manifest/summary 和回执需由实际完整 reader 再验证；当前 `authenticated_api_provenance_verified=False`，不能把 metadata 预期或原回执当新签名 intake。 |
| 目标平台与依赖 | GitHub hosted `windows-2025`、Windows X64、Python **3.13.7 -I -B**，新 fresh checkout、字节不换行转换；标准同仓库 `contents:read` checkout，不持久化 credentials，不增加 token scope。原已审 wheel **psutil7.2.2 cp37-abi3-win_amd64**，SHA256 `eb7e81434c8d223ec4a219b5fc1c47d0417b12be7ea866e24fb5ad6e84b3d988`，requirements 317 B / SHA `d4997cea130e03820992a3684b983a1ca58753a93c6158b15c7ae57c8414ff60`；hash-locked/no-index/no-cache/no-deps 步骤及实际 import 可用性需在该 runner 验证。此诊断不要求全产品 113 依赖、dotnet、SDK SignTool、PFX、Signing 仓库访问。 |
| 公共工具与路径 | 原 bundle 17983993 B / SHA `5c8e195119d0a98004d392ecd2e88bce22a71528b057ea2fba1f4354c24ed662`，compiler93/extractor11 + 公共 CA1，原 helper SHA `2585e23eea3b5564f1761ae293afe162f2977640bebb4790b0497994556133c8`。固定 `C:\CostFlowPublicTools\inno-6.4.0-666bbba8` 必须 fresh、普通可写无 reparse/link，在 checkout 外；其父级允许原 helper 仅创建一个容器层，ledger 必须 fresh。原锁/manifest/profile 的历史 controller71 记载保持不变；工具生产 qualification 仍 pending，未改为 ready。 |
| 资源与时限 | 同一份 ≤1 小时的新鲜 owner review、真实 SHA 和确认：零增量付费、≥20 未占用 standard units、≥2097152 B 一天 artifact 额度；不沿用旧收据冒充当前额度。8 分钟不延长、不重试。临时空间新增数据预检按现有包 caps/原输入/工具计算最少 **4096128022 B**；实际峰值、209 MB 全成员读取、一次 compile/extract/重读加清理能否在剩余窗口完成尚未实测。额度不够或超时则停止，后续资源变更必须单独审核。 |
| 首次 Windows 运行验证 | 固定二进制实际可执行、Inno 6.4.0.1(unicode) 拒绝未知版本、三文件和 nested full 全字节一致；真实 Windows Job 的创建/assign/冻结 identity/launcher release、快速退出、正常及失败清理必须取得实际报告。当前运行事实、Windows qualification 和平台取消清理证明均 pending；接口替身不能证明 OS 行为，平台强制取消仍不宣称已证。 |
| 摘要交付 | 只上传小摘要的原权限与额度足够才可运行；原 ZIP 保留在输入交付方，诊断自己的大候选成功后清理。若另要保留/传递真实 Full Setup EXE，需另审 artifact 存储、保留和交付约束，不能挤进当前 2 MiB 摘要额度。 |

以上是首轮 **unsigned** native 条件。仓库现有 stub/setup/full_setup 三角色 wrapper 签名实现仍封闭、未获本轮激活、未获 Windows 签名链验收；本接线没有补齐实际签名链。正式 EXE intake、固定 producer/tag、当前 same-source latest/attempt1 全六 job CI、各原产物/签名回执/时间/主体/大小/清理及 owner custody 等门禁继续属于独立的签名审核范围，不能用本摘要替代，也不把它们伪装成 unsigned 诊断的运行权限。

本轮增量的实测回执固定、授权措辞纠正和完整 release/tag 审计见 `../receipt-pin-trigger-audit-20261011/`。原 1c0caf95 的 sourcehash、patch 和 15 项离线证据保留其历史版本；当前候选由它加本轮精确增量 patch 构成。

最新关闭下载接线见 `../release-original-download-20261011/`。1c0caf95 与 a8dd9944 的 patch/sourcehash/测试保留其历史源绑定；新下载增量基于 a8dd9944，不改正式 profile 或已审 19 项 controller 锁。
