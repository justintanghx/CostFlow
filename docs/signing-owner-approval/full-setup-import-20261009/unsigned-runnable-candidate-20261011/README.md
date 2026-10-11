# 一次 unsigned Windows 候选：源码转换完成，未 dispatch

精确起点 `efd73538acdc66b228b7755f5cbd0c3e8202b74d` / tree `a9933853327e862606678f1aecb57b5f23e665b3`。仅在 `prep/full-setup-retained-inputs-20261011` 接续；旧任务、恢复文档、main、生产、release/tag 和正式签名 profile 不改。

controller 固定为 **bab047bb00a6b48bd33ef30dedd9f13353af5796** / tree **2a7897da634054b494b5c64d67040396eb551072**。该提交仅把 unsigned adapter 的 literal `FULL_CONSTRUCTION_ENABLED` 打开；其余18个源锁及该模块其余代码与已审9a65相同。driver 的 `DRIVER_ENABLED=True`、workflow 去掉 `false &&`，仍仅 manual dispatch、指定分支、指定 owner、attempt1、精确 source SHA/tree 和预算输入。普通 unsigned 阶段测试使用已有授权；正式签名、PFX、信任、权限、installer执行和promotion仍不开放。

| 冻结文件 | Bytes | SHA256 |
|---|---:|---|
| native-retained-full-setup-driver.py | 22730 | be67f1e77a655c43a7095c3dfcb802567539545c28be9e8bc71af4c5cf439f9e |
| native-minimum-diagnostic.yml | 14175 | d875f39bca6220ca9b7fd4e86c90763cc17bab2dd9831908905af8593a2ab36c |
| cloud_unsigned_product.py | 84601 | 14ca7f4cd1f6887e96beff8e93ab6204b6f42fe7e46636b095cada7a5d412703 |

完整19项pins、下载器/binding/requirements摘要、supplier、原件身份和资源见 `candidate-resources.json`。最终 carrier commit/tree 由普通分支推送后的远端回读和任务最终交接提供，不能用移动HEAD代替。controller是本分支中的较早不可变提交，carrier通过checkout固定它。

workflow源码内已有固定release下载步骤，保持120秒绝对deadline、固定worker kill/wait后cleanup、一次storage跳转且不传bearer、原子两文件发布不变。下载器 SHA `d61c75fbfaf3abfb6498c3152f8863471da3c1c9c4f35ecca5455ca73f10fdcc` 和 binding SHA `4372335be7e04572f655dcf61367fe705092cdef7f6844c75c7a60c6fb024b57` 原字节复用。新摘要验收要求一次compile、三次extract的attempted/completed/exit0/完整tree cleanup，以及compiler1/extractor3完成计数；target_started和旧executed继续保留unknown，不伪造目标进程启动证据。

## 真实数据消费证据

本环境标准 `gh` 已有授权访问：同仓库release409722520 metadata成功；经固定tag及精确文件pattern一次下载两原件，未提取、搬运、修改或记录凭据，没有凭据fallback。产品209733641B / SHA `aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a`，回执1003B / SHA `19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84`，本地实测匹配。

在最小adapter转换前已导入efd数据reader，实际driver receipt reader和`prepare_retained_full_setup`完整outer/transport/full/nested及staging通过，约10.94秒。精确producer仍为e1753a97/tree8ecb5d37/run38016567437/attempt1；详见 `data-only-readback.json`。没有读取无关最新六job作为unsigned数据准入。没有compiler/extractor/installer/签名/native调用；Linux数据消费不证明Windows下载器、快速退出、Job cleanup或签名链。

独立新runtime按完整hash核验canonical Start初始化一次，exit0、strict verify、doctor通过，113锁定依赖、pip check通过；`startup.log`保留as-found三路径absent和`initialized_in_task`，不声称平台自动Install/Start成立。随后独立Windows工作树保持精确起点，稳定bootstrap不作开发编辑。

本地803127001B数据staging按已审10文件literal manifest核对identity后清理，回读不存在；见 `data-cleanup-manifest.json` / `data-cleanup-readback.json`。两个原件保留于 `/tmp/costflow-windows-originals-20261011`，供父线程读取；路径只表示本环境可读，不保证其他环境可读，普通临时数据7天到期。原release资产未改。

## 检查与执行前剩余条件

本轮14项独立定向case通过：首次6通过/1旧关闭断言失败，更新该历史fixture断言后仅复验受影响case及新增摘要反例，后续8通过。原失败JUnit保留。Ruff四个受影响文件、AST四文件、YAML和三个嵌入Python块通过。PowerShell解释器本环境不可用；未重跑历史PS AST，外部PS语法保持，仅改Python和pins。不重跑旧34/27/7或完整产品gate；脚本和诊断操作说明范围，无costflow产品代码变化，不运行gen_docs。

26个候选workflow仅为本次普通branch push核对触发条件；无该分支push匹配、release/create/workflow_run/repository_dispatch触发，见 `branch-push-trigger-check.json`。标准 `gh` registry只读回确认workflow **375069873** / path `native-minimum-diagnostic.yml` **active**；当前可定位manual入口，不声称已dispatch。

父线程必须先独审最终source/tree、上述hash、19源锁及完整步骤，再重新核对预算新鲜度、并发与预留。本轮没有独立账单新读回，也未占用Actions额度。14:42:47UTC的1905/2000、剩95、billable0和14:43:04UTC的budget0/spent0/Stop usage Yes仅为已接受父证明；`0/0.5GB`与6%取整不能推出精确可用storage。dispatch时须<=1小时新鲜证明、至少20未占用standard units和至少2097152B未预留included artifact额度，确认无其他任务占用；不改预算、不新增付费。

保留8分钟单job、390秒envelope、120秒下载、30秒literal清理窗口及原小摘要post窗口、4096128022B磁盘预检、Python3.13.7/windows-2025/psutil7.2.2固定hash wheel、只读contents权限、attempt1/不重试。实跑仍须证明目标runner的真实原件下载、wheel import、一次unsigned compile/extract/nested读回，以及Windows Job assign→身份→释放、快退出、正常/失败清理和<=32768B单摘要。无任何Windows/native/签名资格在本轮新增。父线程独审及预算复核后才通知dispatch；本任务在推送和回读后停止。
