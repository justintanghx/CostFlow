# 私有验证修复与无秘密 Windows 提案：不执行

已找到并修复确定性阻断：原 Check-Leaf 强制一个 BasicConstraints，而真实公开 leaf 没有该扩展。
原始 1396B DER 的实际 .NET 调用重现旧拒绝；修复保留精确身份、EKU、时效和链绑定，并要求唯一
DigitalSignature KeyUsage、拒绝 CA/KeyCertSign/重复/损坏扩展。不能据此推断原批次最先失败点或密码。

源码 9aaa38c36c8f8d01fb904815fc9856820a92df85，tree 48498dd37d1693705ce98e926f1f1a910ac89066。
适用 538 项测试通过，0 失败/错误/跳过；独立新 profile 30 项通过、0 阻断，坏行注入返回 exit2。
同格式 33 行矩阵含 RSA4096、两层链、无 BasicConstraints leaf、PBES2/PBKDF2-HMAC-SHA256/
AES256-CBC/SHA256 MAC；六种合法 PFX 在实际 .NET 导入/RSA proof/RSA2 RAM blob 检查通过。
这仍是 Linux/.NET9.0.8/pwsh7.5.3；Windows CNG 与真实 PFX/key/trust/signing 均未合格。

Windows 提案在 .github 外、literal false、三项批准 false、activation/dispatch null，无执行入口。
可优先复用同一 fixture 到下一批准的签名 job 取用秘密前；若另行 Windows 无秘密验证，提案最多
一标准 windows-2025 job/attempt1/5分钟/10weighted/$0、32KiB JSON/64KiB服务artifact/一天。
执行前 parent 仍需当前免费配额与精确 activation/ref/history 的新批准，不自动运行或重试。

owner 共用最少步骤见 CLOUD_SIGNING_PRIVATE_VALIDATION.md：一次明确单批批准；原加密 PFX
若仍匹配旧公开指纹则无需重导出，本地隐藏输入密码一次；旧 PAT 已报告撤销，只新建 CostFlow
Contents/Actions read 短期 token、本地隐藏输入一次；三项临时 Secrets 通过既有安全 stdin 通道
交付，结束后删除并核对，再撤销本批 token。长期留存和持久/机器 Root 另需明确决定。

包里只有公开源码绑定、公开证书证明、合成公开结果、测试证据和禁用提案；没有任何 PFX/key/
密码/token 值。原 v6 诊断包只用于历史，不要使用其旧 helper/source hashes 激活修复后的入口。

Git HTTPS 缓存认证不可用，App 发布提交与测试过的本地 34bd469effaea93524869d8ded5239954574aacf 源码树完全相同；九个原字节封印不变。真实公开 DER 已在同一 CostFlow 仓库存在，经回读证明完全相同后自动审查通过；未访问真实 PFX/key/password。
