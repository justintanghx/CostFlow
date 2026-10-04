# CostFlow 单次内部签名：owner 冻结交接包

这是**禁用候选包**，仅内部测试；默认命令可离线检查。此包不启动 CI、不读取私钥，也不写入私有 Signing 仓库。真正签名尚未合格。原产品发布门禁保留。

保留同一已检查原包：producer `37156911118`、artifact `11285802911`，不重跑消费者、不重建 payload。原包 **2026-10-04 22:06:48 UTC** 过期；届时停止，过期不授权重建或重跑。

## Owner 最少步骤

1. 将公开 ZIP 解压到独立目录。在现有 Windows PowerShell 控制台切到该目录，仅检查：

   ```powershell
   powershell -NoProfile -File .\Start-CostFlowInternalSigning.ps1
   ```

   成功结果为 `passed:true`、`dispatch_requested:false`。当前包即使加 `-Execute` 也会在调用 `gh` 前拒绝。

2. 把**一份公开审批包**交给团队：既有 PFX 的 custody/access 审查及 owner 公共声明哈希（如实选择独占凭据或可信客户端模式）；parent 的本批 $0 额度/范围批准；明确同意仅在一个一次性 `windows-2025` job 的 `CurrentUser/Root` 添加这个公开内部 CA 一次，且只删除本批新建的精确上下文。无需再次导出、粘贴或提交 PFX/密码。团队据此生成并复核新的精确可执行包；**此处所有批准字段仍为 false**。

3. 收到团队复核后的新包后，用既有缓存登录的 `gh` 运行同一入口一次：

   ```powershell
   powershell -NoProfile -File .\Start-CostFlowInternalSigning.ps1 -Execute
   ```

   它注册禁用工作流、创建本批精确 ref、只 dispatch 一次，并核对签前原包、签后签名/时间戳、非目标文件、完整 ZIP 及 owned cleanup。失败或外部状态不确定即停，先交回读回结果，不自动重试。

4. 成功后，把原样保存的 `internal-signing-result-<runid>.json` 交回团队；不需要下载大包。接受读回后，owner 按约定删除三个本批 Secrets，并撤销 source-read token。该生命周期动作与实际 Secret 消费、私有 Signing 仓库变更均留在 owner 交接范围。

## 额度与信任边界

仅一个标准 Windows job / attempt 1，30 分钟、60 weighted minutes 上限；两个输出合计不超过 240 MiB、保留一天、增量费用 $0。入口只下载小结果 ZIP（128 KiB 上限；其中原始 JSON 64 KiB 上限），大型签后包只读 API 元数据。

已有 leaf/PFX 的加密、密码、内部证书身份及真实 key/signing 尚未实测合格；未来单次签名必须经过现有导入、身份与不可导出 owned key 检查。离线测试不能替代这次真实读回。内部 CA 没有 CDP/AIA，publisher revocation 仍未合格，TSA revocation 采用现有 online 检查。GitHub Free private 没有付费 environment 审批门，必须审查可能保有写凭据的可信客户端。

本批不包括生产发布、运行应用、FullSetup/安装、持久或机器信任；内部证书不承诺公开 SmartScreen 声誉。临时 Root 所需权限不可由先前 intake 成功推定。

## 精确冻结与证据

`freeze.json` 绑定实现、原生 receipt、PE/SDK/manifest、两个禁用候选 Git 对象及逐文件哈希；`validation.json` 和 JUnit 记录分层离线验证；`independent-review.json` 记录独立复核。6 份静态发布文件及 21 份关键实现文件均经过真实正常 Git clone / `core.autocrlf=true` 原始字节检查。

实现：`86160a25186174b0e674ec81e7a42b0748412e72`，tree `391e83323b69f2777ca1567345c9e163fa2509cf`。

本包 owner-launch SHA256：`8f06a8b608a48ae7f8bab2e762b3eed17c92e8118f190dae4e07961541a55d57`。候选 activation `15770c9ec2e8a0debe05dafb24a2ef1160e322e3` 尚未发布且保持禁用。

注意：未来 owner 输出的 `summary_sha256` 表示下载的整个小 ZIP 的 API SHA256，含 `sha256:` 前缀；它不是保存的原始 JSON 文件的 SHA256。团队读回应分别记录两者。
