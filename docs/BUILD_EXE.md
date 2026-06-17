# 打包成 EXE + 发布前清空 + 自动更新（CostFlow_X 发布手册）

> 目标：把程序打包成 Windows EXE，用户双击即用；发布前清空云端+本地数据，发布后从空开始第一次录入；
> 以后只增量换代码、不重下整包。本手册同时记录哪些已就绪、哪些需在你这台机器跑/验证。

## 0. 已就绪（代码层，已合入分支）
- **依赖自检跳过冻结态** `bootstrap.install_requirements()`：EXE 里不再 pip 安装（`sys.frozen` 守卫）。
- **数据/代码物理分家** `paths.default_db_path()`：冻结版数据写 `%APPDATA%\CostFlow`，与安装目录分开
  → 自动更新只换安装目录代码，**永不碰用户数据**。
- **版本锁（旧版只读）** + **后台更新检查**：已实现（`updater.py` / `update_checker.py` /
  `_v2_guard_edit` 的 `_costflow_readonly_reason` 闸 / `_v2_on_update_check` 弹「发现新版」/「版本过旧→只读」）。
  清单地址 `update.manifest_url` 默认空=关闭；你在服务器配好 COS 放 `manifest.json` 后填入即生效。
- **翻译** 走本地 Ollama 模型 `maternion/hy-mt2:1.8b`（需在发布机 `ollama pull`）+ 云端 AI 网关兜底；
  **不把 GB 模型打进 EXE**（它是 Ollama 模型，不是 Python 包）。

## 1. 构建 EXE（在你这台 Windows 机器跑）
```powershell
pip install pyinstaller
pyinstaller CostFlow.spec --noconfirm
# 产物: dist\CostFlow\CostFlow.exe（one-folder，_internal 放代码）
```
`CostFlow.spec` 已写好（one-folder，便于增量更新；含 assets；排除 tests）。

**可能要处理的点（PyInstaller 通病，逐个看报错补）：**
- `xlwings`（Excel COM 导出/导入）：若发布机/用户用不到 COM 导出，可在 spec `excludes` 加 `xlwings` 瘦身；
  要用则装好 Excel + 保留。
- `playwright`（Lark/Ramp 抓取的浏览器内核）：内核 ~150MB 要 `playwright install chromium` 单独装；
  若 EXE 发布后用手动录入、暂不抓 Lark，可 `excludes` 去掉，日后再加。
- 缺 `hiddenimports` 报 `ModuleNotFoundError`：按报错把模块名加进 spec 的 `hiddenimports`。
- 首次 `dist\CostFlow\CostFlow.exe` 双击启动验证：能开窗、能登录、能录一条数据、翻译/AI 能调通。

## 2. 发布前清空数据（从空开始）
- **云端**（不可逆；保留登录账号，只清 `public.cloud_*` 数据镜像表）：在 OrcaTerm 整行粘贴
  `scripts/release_wipe_cloud.sql` 对应的 base64 一行（见交付报告里给的那条）。
- **本地**：EXE 不打包任何数据库；首次运行在 `%APPDATA%\CostFlow` 自建空库。你**自己机器**上若有旧
  `%APPDATA%\CostFlow`（开发期遗留），发布前删掉该文件夹即可真正从空开始。

## 3. 自动增量更新（需你的服务器放更新包，尚未端到端做）
就绪：版本比较 / 清单解析 / sha256 校验 / 旧版只读 / 启动后台检查 + 弹窗（全在 `updater.py`）。
**待做（需 COS + 打包产物，建议正式发布时单独一批）**：
1. 每次发版把 `dist\CostFlow` 打成 `CostFlow-<版本>.zip`，连同 `manifest.json`
   （`{latest_version, url, sha256, min_supported_version, notes}`）上传到你的对象存储/服务器。
2. 在软件设置或服务器配置里把 `update.manifest_url` 填成该 `manifest.json` 地址。
3. 写「下载→校验→替换安装目录代码→重启」的更新器入口（`updater.py` 已备纯逻辑，差这层副作用编排
   + 一个在主程序退出后换文件再拉起的小助手 exe）。
做完后：用户开软件→后台读清单→有新版弹「一键更新」→下增量包换代码重启，**不重下整包、不碰数据**；
旧版低于 `min_supported_version` 自动只读。
