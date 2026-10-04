# 新单批签名诊断候选：待批准，不执行

此前真实批次 37183301604 已失败，单次授权已消耗。这里只准备安全诊断：明确卡在哪个固定步骤，保留第一个失败，分别记录清理错误，并保留临时 Root 最终回执覆盖前的安全字段。不认定密码错误，不读取或重传真实 PFX。

新的实现已通过 499 项适用离线测试，独立复核 0 阻断。合成证书的导入和 RSA 证明使用实际 .NET 操作；KSP 差异使用公共 double。运行环境为 Linux / PowerShell 7.5.3，不证明真实 Windows 密钥、签名、时间戳或清理成功。原合格 C# ownership body、Root 适配器和签名策略保持字节一致；原成功验收格式和严格门槛保持不变。

always 步骤从已存在的 workspace 启动，只输出白名单 JSON；源码或运行时缺失也给固定安全状态。Root 最终失败状态与 native_receipt_before_override 分开呈现。诊断 JSON 最多 16 KiB、原始 ZIP 最多 32 KiB；仅失败或取消时新增一个诊断 artifact，一天保留，服务端包建议上限 64 KiB，全部产物仍须计入原 240 MiB 总上限。禁止原始异常 Message、ErrorRecord、参数、环境值、证书/PFX/密钥值、stderr、截图或整目录打包。

本包的 approval 四项批准均为 false，静态 workflow literal false。只有禁用 registration 的离线描述；没有 activation/dispatch 候选、Execute 入口或自动重跑。旧入口以首批 bootstrap/runs 0 为前提，不能继续用于已消耗状态。

按 parent 安全读回，三项 Actions Secrets 已删除并确认名称缺席；owner 于 07:10 UTC 确认删除本批 source PAT，parent 已核对报告的名称/到期信息。临时凭据收尾按报告已完成，本线程没有查看截图或独立查询 PAT 状态，旧 token 不可复用。删 Secret 本身不等于撤销 PAT。下一批需新的安全交付及 source-read token、当前仓库/历史读回、新的确切激活计划、$0/配额检查及新的明确单批批准。原 source artifact 报告于 2026-10-04T22:06:48Z 到期；执行前必须重新验证，过期则停止。本包不会自动构建替代品。历史 PFX 指纹只是预期绑定，不是新 custody 的证明；若 owner 选择不同加密封装字节，须更新并重新冻结精确公开指纹。

每批结束后，无论成功或失败，删除本批三项 Secrets 并撤销本批 source-read token；保留原本地证书/PFX。长期留存未获批准。内部 CA 的临时 CurrentUser Root 范围不扩展到机器或持久信任；不提供公开 SmartScreen 声誉或发布资格。
