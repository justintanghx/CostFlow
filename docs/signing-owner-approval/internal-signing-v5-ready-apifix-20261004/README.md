# CostFlow 同一已批准批次：修正 owner API 入口

只修复 owner launcher 的空 suffix 仓库 URL：`repos/justintanghx/CostFlow-Signing`，去掉此前造成 404 的尾斜线。原 bundle、approval、三个授权记录、六文件内容、registration、activation 及签名范围全部保持原值；无需重新批准或提交私钥。

parent 已报告旧入口在写入/dispatch 前停止，`dispatch_requested:false`、`external_state_requires_readback:false`；只读确认 Signing main 仍 `6896550fc696b6c18fe79f9dafa8c51c4a973396`、runs 0。同一批签名 job 尚未消耗，可使用此修复包继续。

在已授权的本地执行路径解压到新目录，先离线检查，再运行一次已批准入口：

```powershell
powershell -NoProfile -File .\Start-CostFlowInternalSigning.ps1
powershell -NoProfile -File .\Start-CostFlowInternalSigning.ps1 -Execute
```

144 个 owner/adapter 测试通过，包括直接执行实际 API 适配器及全部调用表达式的回归。修改仅使用经典 `if` 和字符串拼接，没有新增 .NET API；PowerShell 5.1 语法 surface 核对通过。本环境实际 runtime 是 7.5.3，最终本地 5.1 Check 由同一入口完成，不宣称 Linux 已执行 Windows PowerShell 5.1。

此封包未访问 Signing、未启动 job、未读 Secret 值。source runner 实现仍为 `86160a25186174b0e674ec81e7a42b0748412e72`；本地 helper 修复源码为 `cba21dcf990ff3a737e6ac002be0100e3fc6cb06`。这两个角色分开固定，六文件发布对象不变。

原 bundle SHA256 `95fd68334c3c604dee75ee5f4fdd43dc694c2f332236d3b956d2f8c43c17b600`；activation `6eaca346f22113ef7bce9ee82a8a787113548f06`。

保持 1 个标准 windows-2025 job/attempt 1、30 分钟/60 weighted/$0、两个产物合计 240 MiB/1 天、唯一 CostFlow.exe 和最多 3 个固定 TSA 摘要请求。成功后交回自动保存的小 JSON，接受读回后删除三项本批 Actions Secrets、撤销只读 token，保留本地原证书。失败/未知状态先读回，不自动重试。原包 **2026-10-04 22:06:48 UTC** 过期即停；不重跑 intake、不重建 payload，不运行应用、安装或改变机器/持久信任。
