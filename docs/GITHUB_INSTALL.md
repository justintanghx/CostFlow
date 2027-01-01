# 从 GitHub 安装 CostFlow / Install from GitHub

Windows x64。请使用受信任的官方仓库 [justintanghx/CostFlow](https://github.com/justintanghx/CostFlow)。
[软件发布清单](releases/velopack/releases.win.json) 中的 Installer 指定当前安装包。请勿单独运行分片。

1. 从 [安装脚本](../scripts/Install-CostFlow.ps1) 页下载原始文件，保存到下载目录。打开脚本核对来源和内容。脚本只下载安装包，不会执行安装或改动数据库。
2. 在保存脚本的文件夹打开 PowerShell。请在有至少 8 GB 空间的本地磁盘运行下面的命令，安装程序还需要额外解压和安装空间。若本机策略阻止脚本，请遵循本机策略或使用 README 中的备用下载。
3. 等待 `SHA256 verified`。打开新建的 CostFlow-Setup 文件夹，核对文件名和完整 SHA-256，再双击对应的 Full Setup。安装向导会请求管理员权限并安装 CostFlow 内部签名证书。仅在确认来源且信任该发布者时继续。

```powershell
.\Install-CostFlow.ps1 -Directory "$PWD\CostFlow-Setup"
```

网络中断时在同一目录重试，可续传未完成的部分。校验失败时不要运行文件，改用空目录重试。也可从[对应版本的 Releases](https://github.com/justintanghx/CostFlow/releases) 手动下载 Installer.Parts 列出的全部文件，保留原名放入同一目录，再执行上述命令。合并和校验通过后可移走分片。

## 已安装用户

继续使用软件内更新，无需卸载。旧版（包括 2.4.39 r4）仍从原渠道检查更新。只有安装了包含新下载逻辑的正式版才会默认走 GitHub。过渡期间请保留原渠道。过渡期新版检查 GitHub 超时或连接失败时会尝试 COS。下载中断时会在本次任务内续传，重试耗尽后再次更新需重新下载。缺少本地增量基线时，请备份工作数据并核对安装目录后再按现有修复流程处理。不要删除数据、删除基线或盲目降级。

## Windows instructions

Download and review the raw [PowerShell script](../scripts/Install-CostFlow.ps1) from the official repository.
Run the command above in its folder with at least 8 GB free for download and assembly, plus installation space.
Retry in the same folder after interruptions. Use an empty folder after a checksum failure.
Only run Full Setup after seeing `SHA256 verified` and comparing the file with Installer in the [index](releases/velopack/releases.win.json).
The wizard requests elevation and installs the publisher's internal signing certificate. Proceed only if you trust the publisher.
Existing installations should use in-app updates. Versions through 2.4.39 still need the legacy channel until a signed transition release is installed.
