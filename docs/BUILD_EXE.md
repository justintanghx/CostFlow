# 打包成 EXE + 发布前清空 + 自动更新（CostFlow_X 发布手册）

> 目标：把程序打包成 Windows EXE，用户双击即用；发布前清空云端+本地数据，发布后从空开始第一次录入；
> 以后只增量换代码、不重下整包。本手册同时记录哪些已就绪、哪些需在你这台机器跑/验证。

## 0. 已就绪（代码层，已合入分支）
- **依赖自检跳过冻结态** `bootstrap.install_requirements()`：EXE 里不再 pip 安装（`sys.frozen` 守卫）。
- **数据/代码物理分家** `paths.data_dir()`：冻结版数据写 `%APPDATA%\CostFlow`，与安装目录分开
  → 自动更新只换安装目录代码，**永不碰用户数据**。
- **版本锁（旧版只读）** + **后台更新检查**：已实现（`updater.py` / `update_checker.py` /
  `_v2_guard_edit` 的 `_costflow_readonly_reason` 闸 / `_v2_on_update_check` 弹「发现新版」/「版本过旧→只读」）。
  清单地址 `update.manifest_url` 默认空=关闭；你在服务器配好 COS 放 `manifest.json` 后填入即生效。
- **翻译** 走本地 Ollama 模型 `maternion/hy-mt2:1.8b`（需在发布机 `ollama pull`）+ 云端 AI 网关兜底；
  **不把 GB 模型打进 EXE**（它是 Ollama 模型，不是 Python 包）。
- **全量 app 中英 i18n**：`services/uitext.install_global_ui_translation()` 在 `main()` 建 QApplication 后
  装一层全局挂钩，让 `QMessageBox/窗口标题/标签/按钮/动作/工具提示` 落地前都过 `i18n.label()` 反查英文；
  词条表 `i18n_strings.py`（手工 + 930 条自动收割）。**零风险**：中文界面或未登记串原样直通。

## 1. 构建 EXE（在你这台 Windows 机器跑） ✅ 已实测通过
> **已在本机（Python 3.14.4 / PyInstaller 6.21）实际构建成功并自检通过**，产物
> `dist\CostFlow\CostFlow.exe`（one-folder，约 573 MB，含 PyQt6/pandas/xlwings/playwright 等）。
> 你只需双击运行验证；要重建时：
```powershell
pip install pyinstaller
pyinstaller CostFlow.spec --noconfirm
# 产物: dist\CostFlow\CostFlow.exe（one-folder，_internal 放代码）
```
`CostFlow.spec` 已硬化（one-folder；含 assets + xlwings 数据；补 keyring/win32 动态后端隐藏导入；
保留 playwright/xlwings；排除 tests）。

**冻结自检（无需开窗即可验证打包完整性）：**
```powershell
dist\CostFlow\CostFlow.exe --self-test dist\CostFlow\_selftest.txt
# 看 _selftest.txt 末行是否 SELFTEST_OK：逐个 import 重型/原生依赖 + 建离屏 QApplication + 装 i18n 挂钩。
```
本机已验证：所有 import OK / QApplication OK / i18n hook OK / `SELFTEST_OK`。

**仍可能要处理的点（换机/重装环境时）：**
- `playwright` 浏览器内核 ~150MB **不在包里**（它不是 Python 包），用 Lark/Ramp 抓取前需
  `playwright install chromium`（本机已装，故本机 EXE 直接能抓）；分发给别的机器要带上或让对方装。
- `xlwings` 需运行机装有 Excel（COM 导出/导入）。
- 缺 `hiddenimports` 报 `ModuleNotFoundError`：按报错把模块名加进 spec 的 `hiddenimports`（已预补常见的）。
- GUI 实跑验证：双击 `CostFlow.exe` → 能开窗、能登录、能录一条数据、翻译/AI 能调通。

## 1.5 附带本地翻译模型（让用户免下载 1GB）✅ 已就绪
> owner 诉求：翻译模型随软件发，用户不必单独 `ollama pull`（1GB 下载很慢）。
> **做法**：把本机 Ollama 里的模型（manifest + blob）镜像进安装目录，运行时再「移植」进
> 用户机器的 Ollama 仓库（**纯本地文件拷贝，零下载**，模型行为与 `ollama pull` 完全一致）。

构建完 EXE 后，在**有该模型**的机器上跑一次，把模型打进 dist：
```powershell
# 需先 ollama pull maternion/hy-mt2:1.8b（本机已有）
python scripts/bundle_translation_model.py dist\CostFlow\translation_model
# → dist\CostFlow\translation_model\{MODELS.json, manifests\..., blobs\sha256-...}（约 1.13 GB）
```
本机已执行：模型已打进 `dist\CostFlow\translation_model`。运行时：
- **开机自动**后台把附带模型移植进用户的 `~/.ollama/models`（已就绪/开发态自动跳过，纯文件拷贝免下载）；
- 也可手动点 **AI 菜单 →「安装本地翻译模型（已附带·免下载）」**（`services/model_provision`）。

注意：
- 用户机器**仍需安装 Ollama 并启动**（这是既有设计）；本功能只消灭「漫长下载」，模型可在装 Ollama
  前就预置好，装完即见。
- 体积换免下载：dist 因此 +1.13 GB（owner 已认可）。分发产物时把 `translation_model` 一并带上。
- 模型权重再分发的许可由 owner 把关（团队内部使用）。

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
