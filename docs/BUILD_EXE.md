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
- **全量 app 中英 i18n**：产品拥有的菜单、窗口、标签、按钮、动作、工具提示和导出表头均在调用点持有
  稳定 translation key，并通过 `i18n.t()` / `i18n.t_for_language()` 显式渲染；运行时不安装全局 Qt
  文本挂钩，也不通过显示文字反查 key。公司字典、项目名、源文件单元格和其它业务值始终原样显示，
  未知自定义值不会被系统词条误翻译。

## 1. 构建 EXE（在你这台 Windows 机器跑）
> **历史候选已在本机（Python 3.14.4 / PyInstaller 6.21）实际构建并自检通过**，产物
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
# 看 _selftest.txt 末行是否 SELFTEST_OK：逐个 import 重型/原生依赖 + 建离屏 QApplication +
# 校验显式 i18n 词条注册及 Qt key 渲染。
```
当前候选完成冻结构建后，必须重新取得：所有 import OK / QApplication OK /
explicit i18n registry + Qt key render OK / `SELFTEST_OK`；在此之前不得沿用历史包的自检结论。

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

**★ 彻底免装 Ollama（owner 2026-06-18）**：连 Ollama 引擎也打进包 —— 用户**什么都不用装**。
```powershell
# 在装了 Ollama + 拉了模型的机器上跑一次，把 CPU 引擎(~70MB)收进 dist：
python scripts/bundle_ollama.py dist\CostFlow\ollama_runtime
# 只拷 ollama.exe + lib\ollama 的 CPU 件，跳过 cuda/rocm/vulkan(~3GB GPU 件不要)。
```
运行时 `services/ollama_runtime`：优先用系统已跑的 Ollama（若用户自己装了且有模型），否则**拉起内置引擎**
（私有端口 11435 + `OLLAMA_MODELS` 指向附带的 `translation_model`，模型直接可用、无需移植），翻译照常。
关软件时自动关掉内置引擎进程。**本机已端到端验证**：CPU-only 70MB 子集翻 “Invoice Number”→“发票编号”。

注意：
- 体积：dist = 代码 + `translation_model`(~1.13GB 模型) + `ollama_runtime`(~70MB 引擎)。分发产物三者都带上
  （安装程序已包含；绿色版要发整个 `dist\CostFlow`）。
- 模型权重 / Ollama(MIT) 再分发的许可由 owner 把关（团队内部使用）。

## 2. 发布前清空数据（从空开始）
- **云端**（不可逆；保留登录账号，只清 `public.cloud_*` 数据镜像表）：
  `scripts/release_wipe_cloud.sql` 只是受控数据清理输入，必须先通过备份/回滚和统一存储门禁，
  由可审计的迁移任务执行。禁止在生产 shell 或 SQL 编辑器中手工粘贴执行。
- **本地**：EXE 不打包任何数据库；首次运行在 `%APPDATA%\CostFlow` 自建空库。你**自己机器**上若有旧
  `%APPDATA%\CostFlow`（开发期遗留），发布前删掉该文件夹即可真正从空开始。

## 3. 自动增量更新 —— ✅ 客户端已接完，差服务器放包
**客户端已全做完**（`updater.py` 纯逻辑 + `update_apply.py` 副作用层 + `update_checker.UpdateDownloadWorker`
+ 主窗「发现新版→是否立即更新」弹窗 + 工具菜单「检查更新…」+ 旧版只读）：
- 一键更新流程：下载更新包 zip → 校验 sha256 → 解压 → 起 PowerShell 小助手（等本程序退出 → robocopy
  镜像 `_internal` + 换 `CostFlow.exe` → 重启）。**只换几十 MB 代码**，**不重下 1GB 翻译模型、不碰用户数据**
  （模型在 `translation_model`、数据在 `%APPDATA%\CostFlow`，都不动）。

> **★版本号铁律（2026-06-23 根治「更新后还弹更新」）**：`manifest.json` 的 `latest_version`
> **必须等于** 打包二进制里的 `costflow.__version__`。否则——比如 manifest 写 2.1.3 但包里代码是
> 2.1.2——用户更新后装好的版本号永远追不上 manifest → 无限弹更新。`make_update_package.py` 现已把
> 版本号**单一锚定**到 `costflow/__init__.py` 的 `__version__`：**不传版本号就自动用它**；传了就
> 必须与它一致，否则脚本报错中止。所以**每次发版的唯一动作是先改 `__version__`，再构建、再打包**。
>
> **★更新后会强制完整重算一次**：客户端检测到 `__version__` 变了（=更新过），首次加载完成后会自动
> 跑一遍完整重拆+重识别（界面提示「软件已更新，正在按新版本重新计算…」，约 1–2 分钟，一次性）——
> 确保更新了算法/代码后，显示的数是按新逻辑重算的，不会「只更新不重算→数据还是旧的（错的）」。

**每次发版放到你的 COS（轻量对象存储，你当初就为这个买的）——三步**：
```powershell
# 0) ★发版前必做两件事:
#    a) 把 costflow/__init__.py 的 __version__ 改成新版本号(如 2.1.5)——这是唯一的版本来源。
#    b) ★更新「软件信息」About 窗口(owner 铁律, 别遗忘): 编辑 costflow/about_content.py 的版本演进表
#       (中文ZH + 英文EN 两处 history + heading 范围); 「当前版本」已显示 V{schema}·{__version__}, semver
#       随 a) 自动反映, 只有 schema(costflow.db.SCHEMA_VERSION)变了才需补版本演进表新增一行。
# 1) 重建 EXE(见1.)+打模型(见1.5)+打引擎(见1.5) 后，打更新包(只含代码，几十MB):
#    版本号不用传(自动取 __version__, 默认从 dist\CostFlow 打到 release_out); --url 填 zip 的 COS 下载地址:
python scripts/make_update_package.py --url https://<桶名>-<APPID>.cos.<地域>.myqcloud.com/costflow/CostFlow-2.1.3.zip --notes "修了X"
# → release_out\CostFlow-<__version__>.zip + release_out\manifest.json（latest_version 已=__version__, 含真实 sha256）
# （注: --url 文件名里的版本号要跟 __version__ 对上, 否则下载 404; 但 latest_version 已自动对齐, 不会再无限弹更新。）
```
2. **上传到 COS**（二选一）：
   - **最省事·网页**：腾讯云控制台 → 对象存储 → 选你的桶 → 新建文件夹 `costflow` → 把 `CostFlow-2.1.0.zip`
     和 `manifest.json` 拖进去 → 选中两个文件设 **“公共读私有写”**（或对象级权限=公有读）。
   - **一条命令**（需先 `pip install coscmd` 并 `coscmd config` 填好密钥/桶/地域，密钥见下方 CAM）：
     `coscmd upload -r release_out/ /costflow/`
3. **让客户端知道地址**（一次）：软件 **工具 → 检查更新…** → 超管首次粘贴 `manifest.json` 的 COS 地址
   （`https://<桶名>-<APPID>.cos.<地域>.myqcloud.com/costflow/manifest.json`）→ 存下后永久生效；
   或给所有人预设环境变量 `COSTFLOW_MANIFEST_URL`。之后用户开软件即后台检查、有新版弹「是否立即更新」。

**只给“传更新包”的受限密钥（CAM，不碰代码、几步点选）**：腾讯云控制台 → 访问管理 CAM → 用户 → 新建
**子用户**（编程访问，得到 SecretId/SecretKey）→ 给它**单独授权**一个自定义策略：只允许对**这一个桶的
`costflow/*` 路径** `cos:PutObject`/`cos:GetObject`（别给账号全权限）。把这对密钥填进 `coscmd config`。
> 桶可设“静态网站/公有读”让用户能下载更新包；写入只走这把受限子密钥。

**★ 一条命令发布（推荐）`scripts/release_to_cos.py`**：一次性 `pip install coscmd` +
`coscmd config -a <SecretId> -s <SecretKey> -b <桶名-APPID> -r <地域>`（密钥只存本机 `~/.cos.conf`，
不进库）。之后每次发版：
```powershell
python scripts/release_to_cos.py 2.1.0 --notes "修了X" --rebuild      # 重建+打包+上传 COS
# 想顺带传安装程序给新用户下载: 加 --with-installer ; 想先本地看不上传: 加 --dry-run
```
脚本自动: 重建 EXE+模型+引擎 → 打更新包(只含代码) → coscmd 传 COS → 打印 manifest 地址。
**更新包大小 ≈ 240MB**（含打包的 Python 运行时 + PyQt6/pandas 等第三方库；这些很少变，每次仍全量重传——
真正“按文件差量只传变动”是更深一层优化，暂未做）；但**不含 1GB 模型 / 不碰用户数据**，比整包/重装小得多。

> 可选：在 manifest 里设 `min_supported_version`，低于它的旧版自动进只读（只能看不能改）。

## 4. 打成安装程序（一个 setup.exe）—— ✅ 已就绪（Inno Setup）
`CostFlow.iss` 已写好。装好 Inno Setup 6 后构建：
```powershell
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" CostFlow.iss
# 产物: release_out\CostFlow_X-Setup-2.0.0.exe（含整个 dist\CostFlow: exe + _internal + 翻译模型）
```
特性：**每用户安装**到 `%LOCALAPPDATA%\Programs\CostFlow`（无需管理员；自动更新换码也不需要管理员）、
建开始菜单/桌面快捷方式、带卸载、安装器图标=绿色徽标、用户数据（`%APPDATA%\CostFlow`）卸载不删。
**对外发布发这个 setup.exe 即可**（一个文件，双击安装），不必再让对方收整个文件夹。
> 向导文案目前是英文（Inno 默认未带简体中文语言包）；要中文向导可后续加 `ChineseSimplified.isl`。

---

## 7. ★Velopack 自动更新流程 (2026-06-24 起新方案, M5 完成)

owner 决策 2026-06-24: 老 Inno Setup + 手糊 cmd helper 流程经历 4 轮翻车,
迁移到 Velopack 框架. 详见 `docs/MIGRATION_TO_VELOPACK.md`.

### 7.1 一次性准备 (owner 跑一次)

```powershell
# 装 Velopack CLI (需 .NET 8 SDK)
winget install Microsoft.DotNet.SDK.8
dotnet tool install -g vpk

# 生成自签 CA + code-signing.pfx
.\scripts\gen_signing_cert.ps1 -OutputDir C:\CostFlowSigningCerts
# 产物:
#   costflow_ca.cer       (公钥, 进 Full Setup)
#   code-signing.pfx      (子证书+私钥, vpk pack 用)
#   costflow_ca.pfx       (CA 完整备份, 安全保管)
```

### 7.2 发普通新版 (差量更新, 老用户用)

```powershell
# 1. 改 costflow/__init__.py 的 __version__
# 2. PyInstaller (复用现有 spec)
python -m PyInstaller CostFlow.spec --noconfirm
The spec runs `runtime_hooks/pyi_rth_numpy_dll.py` before application imports so the frozen Python 3.14 NumPy runtime can load DLLs from `_internal\numpy.libs`. Package acceptance must require a visible `CostFlow_X` main window and reject an unhandled-exception or NumPy import dialog; a surviving process alone is not a startup-health signal.

# 3. vpk pack 签名打包
vpk pack `
    --packId CostFlow `
    --packVersion <新版本号> `
    --packDir dist\CostFlow `
    --mainExe CostFlow.exe `
    --outputDir release_out `
    --packTitle "CostFlow" `
    --packAuthors "CostFlow Internal" `
    --signParams "/f C:\CostFlowSigningCerts\code-signing.pfx /p <密码> /td sha256 /fd sha256 /tr http://timestamp.digicert.com"

# 4. 上传整个 release_out\ 到 COS (RELEASES + releases.win.json + *.nupkg + Setup.exe)
coscmd upload --recursive release_out costflow/velopack/
```

老 Velopack 客户端开 app → 自动检测 → 弹"发现新版" → 升级走 5-20 MB 差量包.

### 7.3 发 Full Setup (含 bundles, 新用户用)

仅在 bundles 内容变 (新翻译模型 / Ollama 升级) 或自签 CA 重生成时需要重打:

```powershell
# 1. 重新 bundle 大文件 (一次, 后续复用)
python scripts/bundle_translation_model.py dist\CostFlow_bundles\translation_model
python scripts/bundle_ollama.py dist\CostFlow_bundles\ollama_runtime

# 2. 一键构建 Full Setup (Inno Setup + Velopack Setup + bundles + CA)
python scripts/build_full_setup.py <新版本号> `
    --velopack-setup release_out\CostFlow-win-Setup.exe `
    --ca-cer C:\CostFlowSigningCerts\costflow_ca.cer `
    --bundle-dir dist\CostFlow_bundles `
    --pfx C:\CostFlowSigningCerts\code-signing.pfx `
    --pfx-password <密码>

# 3. 上传 Full Setup 到 COS
coscmd upload release_out\CostFlow-Full-Setup-<新版本>.exe costflow/
```

新用户拿 Full Setup 双击, 5 分钟离线装好 (含 CA / bundles / 代码).

### 7.4 老用户 Inno Setup 路径 (过渡期保留)

迁移期内老 Inno Setup 装的用户继续用老的 `CostFlow.iss + setup.exe + fix_update.cmd` 路径,
所有手糊代码保留不删. 6 个月后全员迁移到 Velopack 再删 (M7 收尾).
