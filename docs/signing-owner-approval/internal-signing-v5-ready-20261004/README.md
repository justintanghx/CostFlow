# CostFlow 已批准的单次内部签名包

用户已批准本批；parent 已分配 60 weighted minutes / $0。本包 `execution_ready:true`，**尚未写入私有 Signing 仓库或启动**。团队/父线程先完成受支持的 owner 既有 `gh` 执行路径检查；不通过被排除的 Codex App 获取 Signing 访问权。

无需再次导出、上传证书或输入密码；复用 owner 已存的两项 PFX Secret 和只读 token。保留本地原证书。实现仍为 `86160a25186174b0e674ec81e7a42b0748412e72` / tree `391e83323b69f2777ca1567345c9e163fa2509cf`。

## 唯一启动命令

在已有 `gh` 登录的 owner Windows PowerShell 控制台，将此 ZIP 解压到独立目录并切到该目录，运行一次：

```powershell
powershell -NoProfile -File .\Start-CostFlowInternalSigning.ps1 -Execute
```

省略 `-Execute` 只做离线检查。脚本不会登录、创建凭据或读取 Secret 值；实际 PFX 消费限于独立 runner 的既有签名步骤。入口核对私有 owner 身份、原禁用 bootstrap、三项 Secret 名称及零 runs，注册六个公开静态文件，创建精确 activation ref，dispatch 一次并读回。

完成后，它在同目录保存原始 `internal-signing-result-<runid>.json`，将该小文件交回团队即可。接受读回后，删除本批三项 Actions Secrets（两项 PFX、`COSTFLOW_BUILD_READ_TOKEN`）并撤销读取 token；launcher 不自动删除 Secrets。失败/未知状态先保留读回并停止，不自动重试。

## 本批边界

1 个标准 `windows-2025` job / attempt 1，最多 30 分钟、60 weighted minutes，新增费用 $0。两个 artifacts 合计 API 大小最多 240 MiB、保留 1 天；签后 inner ZIP 最多 238 MiB，小结果 ZIP 最多 128 KiB / JSON 最多 64 KiB。日志沿用仓库既有规则。

只签同一已检查原包的 `CostFlow.exe`；三个固定 TSA 最多依次尝试三次，首次成功即停，每次从原始未签字节开始。TSA 只接收 SHA256 签名摘要和 RFC3161 请求信息。原 producer `37156911118` / artifact `11285802911` 不重跑、不重建；**2026-10-04 22:06:48 UTC 过期后必须停止**。

仅本批临时 `CurrentUser/Root`，只删除新建且归本批所有的精确上下文；不运行应用、FullSetup/安装，不改变机器或持久信任，不作生产发布或公开 SmartScreen 声誉承诺。单次入口不安排下一次执行；activation ref 不自动撤销，凭据撤销是本批结束闭环。

owner-launch SHA256：`95fd68334c3c604dee75ee5f4fdd43dc694c2f332236d3b956d2f8c43c17b600`；activation `6eaca346f22113ef7bce9ee82a8a787113548f06`。`freeze.json` 给出其余精确 hash 和独立复核；三个公开授权记录区分原 owner 声明、用户本批批准、parent 额度分配。批准和离线通过不代表实际密钥、签名、时间戳及 cleanup 已合格。

未来 `summary_sha256` 是整个小结果 ZIP 的 API SHA（带 `sha256:`），不是保存 JSON 的 SHA；团队分别记录两者。
