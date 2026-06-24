# 新用户安装 CostFlow

针对**第一次装 CostFlow** 的用户. 老用户更新走 app 内 "检查更新", 不需要这份文档.

## 你会收到什么

owner 给你一个 **`CostFlow-Full-Setup-x.y.z.exe`** 文件 (约 1.4 GB).
这就是离线安装包, 含全部素材 (代码 + 翻译模型 + Ollama 引擎 + CA 证书),
**装好后无需联网下载任何东西**.

## 5 分钟装好 CostFlow

### 第 1 步: 双击 `CostFlow-Full-Setup-x.y.z.exe`

可能看到 **SmartScreen 警告** ("Windows 已保护你的电脑"):
- 点 "**更多信息**"
- 点 "**仍要运行**"

这一步**首次必经**——这是 Windows 给新软件的提醒, 装好之后再开就不会再警告.

### 第 2 步: UAC 弹"是否允许此应用进行更改?"

点 **"是"**.

这一次 UAC 是因为安装器需要把 CostFlow CA 证书装到系统信任库
(这样以后 CostFlow 自动更新就不会再弹任何警告).

### 第 3 步: 等待安装

安装器会显示进度:
```
正在安装 CostFlow CA 证书 (一次性)...
正在解压翻译模型和 Ollama 引擎 (约 1.1GB, 2-3 分钟)...
正在安装 CostFlow 代码 (Velopack)...
```

整个过程 2-3 分钟. 不要中途关闭窗口.

### 第 4 步: 自动启动

装完后 CostFlow 会自动打开. 这一步看到的是登录界面.

## 装好后

- **桌面会有 CostFlow 图标** (绿色 "流" Logo)
- **开始菜单可找到 CostFlow**
- **数据在 `%APPDATA%\CostFlow\`** (升级永不丢)
- **代码在 `%LOCALAPPDATA%\CostFlow\app-x.y.z\`** (升级走 Velopack 增量, 每次只下 5-20 MB)

## 以后怎么更新

不用再下 1.4 GB 的 Full Setup! 每次 CostFlow 启动会**自动检查**新版本, 弹"发现新版本"对话框
点"是"就行. 每次更新只下载 ~5-20 MB 差量包, 不到 1 分钟.

## 如果你之前装过老版 CostFlow

如果你之前用过 CostFlow (Inno Setup 装的, 一般在 `%LOCALAPPDATA%\Programs\CostFlow\`),
新版安装器会检测到并弹一个提示框:
```
检测到您机上已有老版 CostFlow.
新版会装到 %LOCALAPPDATA%\CostFlow\, 您的数据完全不动.
装好新版后, 建议您手动到「控制面板 → 卸载程序」卸载老版 CostFlow.
是否继续安装新版?
```

点 "**是**" 继续装. **你的数据不会丢**——数据在 `%APPDATA%\CostFlow\`, 新老 CostFlow 共用.

装好新版后, 建议手动卸载老版:
1. 控制面板 → 程序和功能 (或 Win 10 设置 → 应用 → 应用与功能)
2. 找到 "CostFlow" (老版)
3. 点 "卸载"
4. 这一步只删老代码, **数据不删**, 卸载完桌面再多一个 CostFlow 图标也是新版的

## 故障排查

### Q1. SmartScreen 拦下载文件 (Edge / Chrome 提示"可能损害设备")
按 浏览器右下角 `...` → "保留" → "仍要保留", 文件就会下到本地.

### Q2. 双击 .exe 后什么都没发生
- 看 `%TEMP%\Setup Log <date>.txt` (Inno Setup 装错日志)
- 看任务管理器是否有 CostFlow-Full-Setup-x.y.z.exe 在跑
- 如还不行, 把 setup .exe 右键 → 属性 → "解除阻止" 后再双击

### Q3. 装到一半被杀软删了
- Windows Defender / 公司杀软可能把 Full Setup 当成"可疑"
- 解法: 装之前给安装包加白名单, 或临时关闭实时保护几分钟
- 真正的解决: owner 把 Full Setup 提交给 Microsoft Defender 攒声誉 (耗时 1-2 周)

### Q4. 装好后启动 CostFlow 报错
- 看 `%APPDATA%\CostFlow\boot.log` 末几行
- 把内容截图发给 owner

### Q5. 装好后翻译功能不工作
- 装好后翻译模型已经在 `%APPDATA%\CostFlow\bundles\translation_model\`
- 应该开箱即用. 不工作的话翻译会自动走云端 AI 网关兜底
- 真坏了: 删 `%APPDATA%\CostFlow\bundles\` 整个目录, 然后重跑 Full Setup
