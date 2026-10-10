# 真实未签名 CostFlow 包留存准备 — 2026-10-10

后续预 dispatch review 已接受 `03b805b4` token隔离。授权后继仅去掉job首个hard-false，
同步门禁测试；下文hard-false描述记录原始准备状态，其余门禁和所有帽不变。
未dispatch；旧预算证明不充当新鲜证据，实际执行前须重新完成≤15分钟预算复核。

独立分支 `prep/unsigned-package-retention-20261010` 从
`8d6968cd60c9752370a6844aa6b189f240eacece` / tree
`c06f0dd18a9b17223300a7098f0cd9777f6e16cc` 准备。
实现检查点 `9a8c382d303b91155f15b326fbe7170705064a53` / tree
`bf79730a44b25969c9f3461cd34b15c21f149aae` 已保存；最终文档后继和文件摘要由任务回执绑定。
此准备未运行 Actions、Windows build、vpk、安装器、签名或生产操作。
已注册 workflow `375069873` 的现有路径 `native-minimum-diagnostic.yml` 只接入一个
Windows job，保留 **hard-false**。旧生产 v5 workflow/approval/verify_packet 拒绝规则保持。

## 真实执行入口与终点

显式诊断入口 `scripts/cloud_unsigned_product.py --diagnostic run` 校验精确当前
commit/tree、干净Git bytes、Python3.13.7、原锁、owner/hostedWindows/attempt1，以及
这个准备分支在已注册 workflow 下唯一一次真实 dispatch。API还要求仓库为private；
公开仓库不能上传真实产品包。它不使用旧生产 fresh-push v5 allocation，也不调用缺失的
`generic_producer` 或承诺最新全量CI通过。

入口在仓库外新建私有 work/output，执行既有 `cloud_dev setup`、
`cloud_dev build-unsigned`（真实 `CostFlow.spec` PyInstaller及既有exe `--self-test`），
然后调用共享 `_package_unsigned`。版本固定2.4.7-rc.1、锁定vpk1.2.0，仅提取原锁六个
允许成员，工具入口是 `tools/net8.0/any/vpk.dll`，只使用预装.NET8。只生成一次unsigned
pack，不重建、不patch。依赖和build前先用有界owned command确认预装.NET8，缺失即停止。
full.nupkg、Portable.zip、Setup.exe及feed原精确读回全部保留。

生产 `package_product` 仍在共享主体前后执行原 `verify_packet`，继续拒绝诊断上下文。
build/vpk子进程只有明确白名单环境，不接收GitHub读token或签名Secret；只读token仅用于
诊断run-history和真实artifact API。所有release/signed/real_signing/product acceptance/
Full Setup/signing intake/installer/trust/key/production flags始终false。
诊断authority显式把同一白名单环境传入source检查，覆盖commit/tree/clean及material-byte
全部Git子进程；API reader的token不会通过Git preflight的默认环境继承外溢。

新transport明确留存 **真实 `CostFlow-win-Setup.exe` bytes**、source.zip、原限定metadata
和artifact-manifest.json。Setup已经内嵌完整nupkg，因此不再复制payload、full.nupkg和
Portable.zip三份大数据；portable原始bytes不上传，其大小/hash及原精确读回结果仍在
experiment中。manifest记录三种实际package的hash/size、Setup的嵌入offset/length、full
内容digest、精确源/version及false资格边界。此布局不是旧payload-only transport。

Setup/source/metadata均ZIP_STORED，先计算所选布局的精确ZIP大小，再创建transport。
超限时保留source/setup/metadata/transport/cap/**excess_bytes**实测数，不降低断言或拆包补传。
原包输入在封装前后重新hash。独立新进程完整重开transport、重新取出Setup内嵌nupkg，
验证其hash、CRC和全成员内容digest，并读回source recipe/lock/version。

## 包含构建、清理和下载的预算帽

| 边界 | 硬帽 / 含义 |
| --- | --- |
| 唯一job | windows-2025，40分钟；只有一run/attempt，不matrix、不运行六jobCI |
| Included units预留 | **80 normalized units**，使用40×2的保守预留换算；这不是声称当前账单的精确Windows乘数或实际扣量 |
| 全局操作截止 | 首个job step起1800秒，包含checkout/Python、依赖setup、真实build/self-test、pack及本地独立读回；后续stage不续期 |
| 清理截止 | 首个step起1920秒，额外120秒只供受管进程/私有work清理及summary |
| 上传 | 120秒；包含真实包artifact或128KiB失败ZIP |
| 下载/独立读回 | 240秒；其中最后60秒保留下载scratch清理。全局最晚2280秒；父owner可终止超时reader |
| 尾部 | 120秒，包括小终态回执上传、严格gate和post steps；job最终硬杀不是build/pack唯一超时措施 |
| 子阶段帽 | setup480秒，真实build+self-test900秒，package worker780秒（含原pack≤600秒），本地读回180秒；均取全局剩余时间与阶段帽的较小值，不能把每项上限相加预测成功 |
| 私有stdout/log | 每个受管command最多1MiB落盘；超出部分只计数且触发失败，无参数/env/内容进入进度回执 |
| 实际payload / 临时全部packages | 1GiB / 805,306,368字节，保持原生产者上限 |
| source archive | 134,217,728字节，保持原上限 |
| retained transport | **249,561,088字节（238MiB）**，包括Setup、source和metadata/ZIP头 |
| 总上传预留 | **251,658,240字节（240MiB）**，覆盖外层artifactZIP和独立小回执；包外层须≤总预留−131,072字节，小回执JSON≤32KiB，预留128KiB含其ZIP头 |
| 留存 | 两个限定private artifacts最多1day：一份真实包/失败ZIP，一份小独立读回终态；不保存raw logs，不借第二artifact绕过大包帽 |

113.3是父任务给出的旧normalized余额。按80预留，算术剩余为33.3；这不证明运行时仍有
余量或$0费用。启动review须≤15分钟，所有后续authority检查须≤1小时，绑定具体预算
证据SHA、unreserved included units≥80和storage≥240MiB/1day；owner还需确认无paid
overage及当期累计存储余量。这些freshness/confirmation inputs不会由代码自动填成true。

基点8d实际源码archive为 **13,851,212字节**，238MiB扣除此项剩235,709,876字节，尚需
扣除metadata及ZIP头。最终源archive由任务回执实测绑定；当前没有真实新Setup大小，
不承诺它一定装得下，也不把历史约196.6MB payload transport当作当前Setup测量。
历史 [run37156911118](../run-37156911118.json) 全run465秒只证明该历史来源曾完成真实
构建/pack；当前timing、真实包尺寸和功能资格仍待本次精确源实际执行。

[GitHub账单规则](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
说明私有仓库有独立included用量、存储按小时累计，删除不消除已累计存储费用，存储
用量显示可能延迟6–12小时。因此不能只看瞬时artifact大小或旧$0截图授权下一run。

## 在运行前准备实际artifact下载与读回

同job上传后，使用固定
[upload-artifact动作输出](https://raw.githubusercontent.com/actions/upload-artifact/b7c566a772e6b6bfb58ed0dc250532a479d7789f/action.yml)
的artifact-id/digest，以Actions read临时token调用
[官方artifact API](https://docs.github.com/en/rest/actions/artifacts#download-an-artifact)。
先校验artifact名称、run/head/branch、API size/digest和未过期状态，再处理唯一302到
允许的HTTPS storage origin。Authorization只发送给精确api.github.com路径，绝不转发
到storage；不自动跟随第二重定向，不记录signed URL、token或原始异常内容。

真正下载的 **外层ZIP** 必须匹配官方digest/实际size、CRC及精确两成员
`unsigned-package.zip/summary.json`。随后核验内层transport、原summary的清理终态、
source绑定和嵌入full bytes。超时、Blob缺失、未知redirect、coverage/hash/size/cleanup
差异都使job失败；最终小回执单独留存，所以成功上传本身不能充当独立读回通过。
操作/下载均复用既有 `cloud_wrapper_checkpoint.OwnedCommand` 的Windows Job Object与
Linux process-group机制；它们保留现有strict cleanup gate。

本云环境预检：官方GitHub connector成功取得已有1584字节artifact的文件引用，但一次
受支持Library materialization仍返回 `download failed`，未重试。**当前workspace的大包
本地交付路线未建立**。本准备采用官方同job API下载与独立读回；该HTTP契约已经离线
验证，但真实hosted下载仍是本次实际run必须通过的门禁。owner可从private artifact原
链接取实际包；不能把文件引用、metadata或本地unit fixture冒充已交付真实package bytes。

## 离线检查与最后启用门禁

canonical Start仅verification-existing、strict helper与doctor通过，没有重新初始化。
229项定向检查通过：原unsigned producer36项、既有unsigned packaging/vpk mechanics及新retention/control
contracts。新增覆盖正常子进程、无输出hang、超时、严格1MiB落盘/截断计数、重复取消、
清理失败、Setup/full/transport/outer ZIP源与hash/CRC/覆盖、unsafe paths、大小拒绝、token
不转发和redirect拒绝，以及诊断整段成功/失败留存。现有synthetic package模型仅作
字节测试，不作为新生产者或当前产品验收结果。

Linux真实grandchild对照保留严格边界：协作回收通过；容器init未回收非协作后代时，
既有owner返回TREE_CLEANUP_INCOMPLETE，本入口保留失败而不写cleanup success。
没有改动这个判断。Windows Job Object、实际dependency setup/frozen self-test、vpk当前
来源产出、实时disk/temp边界、真实约200MB API下载及全部native门禁仍需预算批准后的
实际Windows运行。本次未运行完整产品/六jobCI、PostgreSQL、Docker、root或生产。

最后启用只允许在父任务核实新鲜预算后，精确移除本准备job的hard-false，冻结新的
commit/tree并填写匹配的dispatch inputs；不改生产workflow/approval、签名、locks或
其他job。不应对hard-false来源发“试跑”，因为该分支任何已有run都会消耗唯一allocation。
本任务不dispatch、不重试或删除重建分支，不更改main/tags/PR4及Windows A接线。
