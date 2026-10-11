# Signing / QA 实际源码的关闭态准备

这份准备只冻结可审查的源码差异，不激活 Signing、QA、PFX、信任库或安装操作。已完成的 unsigned run `38150392508` attempt1 和三项 inert 依赖检查直接复用，未重跑；正式签名和产品验收仍未完成。

固定实现为 CostFlow `96c23eed0ecbaa5be48df5050149ab666ddecbfa` / tree `d4ff8edfcc4db0d9368ad2b0ceb7c1bc93955755`。本目录后续文档提交不是另一个 controller 候选。

实际 Signing 来源：owner `75549b7695e0bcd971e34e7a8b6072cb9404aa5c`，QA `a4c0d98de148048b8c93f71b8eb38f19ff8ec749`。owner workflow 原件 SHA `c040a71097f6b734f2a19510c09070e4ea7ad03cd1bbcb3a080981d0498cf6de`；QA workflow SHA `a82da2ba6d8fc2fce1326d8eee25e103015b00c74adbf0585d159465315670a2`。QA 通过 Library `libfile_12ce939930148191aaeaabc4fba32166` 连续三页完整读取 351 行，UTF-8 重建为 114554 字节且 SHA 一致；未声称成功下载原件。Signing tree/modes 尚未独立取得，保持 null。

`paired-controller-review.partial.patch` 针对实际 Signing 原文，不应用到本仓库的旧模板。它仅同步 owner checkout、QA 四个 controller 环境值、已有桥接代码的 CONTROLLER 两个值及内嵌字节/摘要。所有关闭开关、权限、时限和空资源字段保留。QA 的公开工具供应、原始输入交付和独立审批接收已存在，不建立第二套工具。

| 候选文件 | SHA-256 |
| --- | --- |
| owner workflow | c1bc99bf9dedf23deca647899ccb33b8b259ff2e4e75c233360b3bac5fd6dd63 |
| QA workflow | 4c804d6f55c109c86492e7e920f356cd8f2ce8a0a9bb71922b1ea2fde4f90bc4 |
| 共享 exact_run_delivery.py | bd6a86c142126630ad1f2d16ce964da4b7774012bfe317adb07334b8f2b88d46 |

以下前置必须先完成，由父线程独审、复核资源与权限后统筹执行；本次没有 dispatch，也没有新增预留或预算。

| 剩余操作 | 精确阻塞 / 权限 | 环境与边界 | 验收证据 |
| --- | --- | --- | --- |
| 完成关闭态配对源码 | 实际 profile、issuer pin、审批 owner workflow 原文未读；Signing tree/modes 未验证。不能拿本仓库模板冒充实际 profile。 | 云端只读交接与离线数据核对；无 Actions | 原件 SHA；25 个 implementation pins；issuer 共享桥接和 pin 摘要同步；真实 commit/tree/ref/workflow 读回 |
| 固定正式产品原件 | e175 unsigned 源码只读查询 CI 为 0；正式产品 source/version 尚未选定。普通 unsigned reader 不新增六-job 条件。 | 优先复用已认证同源 CI；不启动新 CI | 正式 owner 要求最新同源 push/PR attempt1 六 job 成功，以及 root/unsigned 原件和 runtime/lock 绑定 |
| 固定公共工具与资源 | bundle run/name/size/hash 仍为空；旧余额不构成新 admission | 数据准备可在云端完成；未压缩工具成员 17969725B；实际 ZIP 大小需核验 | 正确原始公开工具、严格成员/哈希、现有独立资格；新鲜余额、存储、并发与预留账本 |
| 原生托管与取消/清理资格 | unsigned 成功不证明平台取消、PFX 或 Root 清理；普通测试授权不覆盖私钥/信任 | GitHub hosted Windows 优先；资格任务时限/单位尚未冻结 | Job 身份和 kill/wait；attempted/completed/unknown；密钥/证书/信任基线恢复 |
| signed root / 三角色包 | 私钥托管、签名、assembly、stage、temporary CurrentUserRoot 等独立权限仍由父线程确认 | owner 22 分钟，按 Windows×2 条件上界 44 单位；controller 1200 秒 | stub/setup/full_setup 签名/时间戳、单次 pack、原件哈希和原生清理 |
| 独立 QA 与外层验收 | QA CurrentUserRoot 单独授权；installer/app、machine Root/TrustedPublisher、提权与交互不能从普通测试授权继承。issuer 必须与新桥接源码一致。 | QA Windows 20 分钟条件上界 40 单位；issuer Linux 时限未读、另计；challenge 60 秒 / batch1170 秒 | exact-run/ref/run/attempt/SID/batch 的独立批准；原件 intake；真实安装/升级/重装/UI 和信任/安装清理 |
| 收尾 | 父线程独审、批准并新鲜复核全部条件之前禁止运行 | 普通准备分支 push 已授权；无生产、main merge、正式发布 | terminal run/attempt/job、原件读回、清理与资源账本；最终关闭开关读回 |

owner+QA 的条件资源上界合计 84 标准单位，尚不包含资格任务和 issuer；六-job CI 时限合计上界另为 270 单位。历史 15:21:26 的 88.3 单位不能证明全链可执行。768MiB package cap 也超过历史 0.5GB 免费空间：必须以真实存储和兼容、可强制执行的输出计划重新 admission，不能将下载 cap 当作新增占用或自行降低验收标准。

本机为 Linux。源码读回、静态配对和公共字节准备不需要搬到本地 Windows。原生阶段先用已有云端 Windows 路径；只有实际证明云端不支持的阶段才考虑 owner 控制的 Windows，并保留相同权限边界。现有 owner/QA 强制 github-hosted 的 workflow/run 身份，不允许伪造 GitHub 环境来本地运行。

本次检查仅为原文 size/SHA、AST、YAML 精确差异和六个 QA 控制模块字节一致性。owner 的 admit_role 增加可选 keyword-only 参数，未被已发布 input supplier 调用；没有导入或执行交接脚本、内嵌 Python/C#。控制代码未改，已有 14 项定向检查和三个 inert 依赖检查不重跑；旧 34 / 105 大套件不运行。
