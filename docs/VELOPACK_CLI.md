# Velopack CLI 实测笔记 (M1 POC 产出)

owner 一台机 (Win 11 Enterprise) 2026-06-24 实测 Velopack 1.2.0, 把 CLI 真实行为钉死, 给 M2/M3/M4
集成提供基础事实。

## 重建包内容验证（2026-09-10）

下载的 delta/full 包仍必须匹配受信 feed 的 Size 和 SHA256。`Update.exe patch`
重建出的 ZIP 可能只因排序、压缩或时间戳不同而字节哈希不同；新 feed 为 Full
资产携带 `ContentDigest`，schema 为 `costflow.package_content.v1`，绑定所有包内
文件的路径、长度和 SHA256。客户端仅对重建包使用这个额外验证入口，文件内容
有任何变化均拒绝；无摘要、未知版本或损坏内容仍安全回退全量。非法路径、Windows
大小写冲突、特殊文件和超限 ZIP 也拒绝。签名文件的字节包含在摘要内，签名步骤保留。

发布构建在签名后的 full 包上生成摘要，不重打包；新 feed 与包字节身份同时核对，
历史 feed 行保持不变。旧客户端更新到支持此协议的版本仍可能需要一次全量。
本机隔离演练已用正式 2.3.2 基线及 2.3.3 delta，通过真实 HTTP 和 Update.exe
完成重建：仅下载 1,734,762 字节 delta，未请求 full，2,609 个文件内容一致。
这项演练不等同于新版本的安装、发布或线上升级验收。

随包业务库已安装时，客户端只下载差异包。HTTP 超时适用于网络传输。下载完成后，后台调用本机 Update.exe 合成目标包，等它结束并核对包内文件后才允许安装。已签发的 2.4.30 和 2.4.31 仍对合成步骤设有五分钟时限。

## 工具版本

```
.NET SDK: 8.0.422
vpk CLI:  1.2.0  (dotnet tool install -g vpk → ~/.dotnet/tools/vpk.exe)
Inno Setup: 6.7.3 (winget install JRSoftware.InnoSetup, %LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe)
```

## ⚠️ 重大架构发现: Update.exe 没有 check/download 命令

`Update.exe --help` 实测只有四个 subcommand:
```
apply        应用已下好的 nupkg, 自动切换 current, 更新 shortcuts
start        启动当前装好的版本
patch        合并 delta 包到 full (低级 API)
uninstall    卸载
```

**没有 check 也没有 download**。Velopack 的设计意图: **应用程序内部** (C# SDK 用 `UpdateManager`)
检查 + 下载更新, 然后调 `Update.exe apply` 应用。

### 对 Python (CostFlow) 的含义

不能用 SDK (是 C# .NET 库). `vpk download http` 可用于开发期 POC，但生产桌面不依赖用户
安装全局 `vpk`。桌面读取 `releases.win.json` 后，只下载已经验证的精确 asset。

```bash
vpk download http --url <COS_URL> --outputDir <local_packages_dir>
# → 下载 latest 的 full 或 delta nupkg 到 outputDir
```

完整 Python 集成模式:
```python
# costflow/services/velopack_bridge.py
def vp_check(url) -> UpdateInfo:
    """轻量调 releases.win.json HEAD 查最新版."""
    json_url = f"{url.rstrip('/')}/releases.win.json"
    resp = httpx.get(json_url, timeout=15)
    return parse_assets(resp.json()["Assets"])

def vp_download(url, output_dir) -> str:
    """下载已验证的 delta/full；FileName 只能是平面 nupkg basename。"""
    checked = vp_check(url)  # 每项均为 object，并强制 SemVer / integer Size / 64-hex SHA256
    asset = choose_delta_or_full(checked)
    return download_and_verify_exact_asset(url, asset, output_dir)

def vp_apply_and_restart(nupkg_path) -> None:
    """copy 到 install/packages/, spawn Update.exe apply, 然后 os._exit."""
    install_dir = os.path.dirname(os.path.dirname(sys.executable))  # current/.. = install root
    packages = os.path.join(install_dir, "packages")
    shutil.copy(nupkg_path, packages)
    subprocess.Popen([
        os.path.join(install_dir, "Update.exe"),
        "apply", "--silent", "--package", os.path.join(packages, os.path.basename(nupkg_path))
    ])
    os._exit(0)
```

**好处**: 不需要任何 .NET 运行时绑定；远端文件名和版本不能逃逸本地下载目录，下载字节
必须同时匹配 feed 中的大小和 SHA-256。

## vpk pack 关键参数

```
vpk pack \
    --packId HelloWorld           # 必填, 应用唯一 ID, packages 目录基于此命名
    --packVersion 0.0.1           # 必填, SemVer
    --packDir dist/HelloWorld     # 必填, PyInstaller 产物根
    --mainExe HelloWorld.exe      # 必填, 文件名 (不带路径)
    --outputDir release_out       # 默认 Releases, 改 release_out 不冲突
    --packTitle "POC HelloWorld"  # 友好显示名 (Inno Setup AppName)
    --packAuthors "CostFlow"      # 作者 (Inno Setup AppPublisher)
    --channel win                 # 默认 win, 多 RID 可分开
    --signParams "/f <pfx> /p <pwd> /td sha256 /fd sha256 /tr <ts_url>"  # 签名用
```

打包产物 (release_out/):
- `HelloWorld-<ver>-full.nupkg` (~37MB on POC) — 全量包
- `HelloWorld-<ver>-delta.nupkg` (~0.05MB on POC, 当 outputDir 有上版 full 时)
- `HelloWorld-win-Setup.exe` (~42MB) — 给新用户的安装器
- `HelloWorld-win-Portable.zip` — portable 版
- `RELEASES` (SHA1 + filename + size 一行一版本)
- `releases.win.json` (JSON metadata: 含 SHA256, 用于 download/verify)
- `assets.win.json` (元数据)

**关键**: 每次 vpk pack **会覆盖**该 `outputDir` 的 Setup.exe。要保留某个版本的 Setup.exe 需手动备份。

## Delta 表现

POC 测得 0.0.1 → 0.0.2 (源码只改 `VERSION` 常量):
```
Delta processed 0148 files. 0003 patched, 0145 unchanged, 0000 new, 0000 removed
HelloWorld-0.0.2-delta.nupkg: 0.05 MB
HelloWorld-0.0.2-full.nupkg: 37.43 MB
```

PyInstaller _internal 大量 .pyd/.dll 差量算法 zstd 表现极好 — 一个常量改动只产生 50KB delta。
**预估 CostFlow 实测**: 单次代码改动差量 5-20MB (vs 现在 252MB 全量), **30-50× 体验提升**。

## 安装器行为

`HelloWorld-win-Setup.exe` (Velopack 标准产物) CLI:
```
Options:
  -s, --silent           Hides all dialogs and answers 'yes' to all prompts
```

实测:
- 默认装到 `%LOCALAPPDATA%\HelloWorld\`, **per-user, 不需要 admin**
- 自动建 desktop + start menu 快捷方式 (走 `velopack.HelloWorld` AUMID)
- 自动写 Uninstall 注册表项 (HKCU)
- 装好后自动启动 `HelloWorld.exe --veloapp-install <version>` 一次 (hook)
- ⚠️ 如果 hook 启的 GUI 不自动退出, Velopack 等 30s 兜底超时

## 安装结构

```
%LOCALAPPDATA%\HelloWorld\
├── HelloWorld.exe          ← stub exe, 用户点这个启动
├── Update.exe              ← Velopack updater
├── packages/               ← nupkg 历史归档
│   ├── HelloWorld-0.0.1-full.nupkg
│   └── HelloWorld-0.0.2-full.nupkg
└── current/                ← 实际可执行目录, 内含 PyInstaller dist
    ├── HelloWorld.exe       ← 真 exe
    ├── _internal/           ← PyInstaller _internal
    └── sq.version           ← <version>0.0.2</version> 之类的 XML
```

**对照 CostFlow 现在**:
- Inno Setup 装到 `%LOCALAPPDATA%\Programs\CostFlow\` (扁平结构, 直接放 exe + _internal)
- 改 Velopack 后装到 `%LOCALAPPDATA%\CostFlow\app-x.y.z\` (Velopack 风格, 多版本并存)

## 端到端 in-app update 实测时序

```
0:00  装 0.0.1 (silent install)
0:01  Velopack 装好, 拉一次 hook 启动 GUI
0:31  hook 兜底 timeout, 安装完成
~     (HTTP server 在 release_out/, port 8765)
~     vpk download http --url http://localhost:8765 → 下到 fake_downloads/
~     copy fake_downloads/HelloWorld-0.0.2-full.nupkg → install/packages/
0:00  Update.exe apply --silent --package packages/HelloWorld-0.0.2-full.nupkg
0:01  shortcut 自动更新, current/ 切换, stub exe 重生成
0:01  "Package version 0.0.2 applied successfully"
~     启动 → boot.log 写 ver=0.0.2 ✅
```

**总耗时**: 升级 1-2 秒 (apply 阶段), 下载几秒 (~37MB / 本地速度)。

## 已知 caveat

1. **GUI hook 卡 30s**: Velopack veloapp-install hook 等 GUI 退出, 超时 30s。CostFlow 启动后不会
   自动退, 装完后体验 = "等 30s 才出现 desktop 图标"。
   **mitigation**: app 启动时检测 `--veloapp-install` 参数, 写完 boot.log 立刻 sys.exit(0)。

2. **vpk download CLI 不算 delta且会重新解释远端 FileName**: 生产桌面不把 feed 再交给
   `vpk download`。当前实现只接受对象形式的资产、平面的 `*.nupkg` 文件名、SemVer、正整数
   Size 和完整 SHA-256，按本地 `sq.version` 选择 delta；无法安全重建 delta 时直接下载同一份
   已验证 feed 中的 full。

3. **uninstall 卡死**: `Update.exe uninstall --silent` 实测卡 > 30s 不退, 强制 kill 也清不干净。
   POC 阶段绕开走 `Remove-Item -Recurse -Force $env:LOCALAPPDATA\HelloWorld`。
   **生产**: 需要继续调研, 或在 Inno Setup wrapper 里加显式卸载流程。

4. **目录结构变化**: `current/` 是符号链接 (junction) 切换, Python `__file__` 解析时
   `sys.executable` 仍指 `current\HelloWorld.exe`, 不解析 junction。**测过**: PyInstaller 在
   junction 路径下能正常加载 _internal, 无问题。

## 自签 CA + 签名 (M1 后段未做)

POC 跑了无签名版本验证 Velopack 核心流程。签名 + UAC "Verified publisher" 验证在 M5 拆做:
1. 跑 `scripts/gen_signing_cert.ps1` 生成 CA + pfx
2. 再 vpk pack 加 `--signParams`
3. Full Setup 包内嵌 CA + InstallCert.ps1
4. 干净 Win 机装 Full Setup → UAC 应显 "Verified publisher: CostFlow Internal CA"

## M1 退出标准状态

| 项 | 状态 | 备注 |
|----|------|------|
| Velopack vpk + Update.exe 流程 | ✅ | 全套 work |
| 0.0.1 → 0.0.2 in-app update | ✅ | apply 1-2 秒, boot.log 证据链全 |
| Delta 算法 | ✅ | 0.05MB (148 files, 3 patched) |
| per-user 安装无 admin | ✅ | 装 %LOCALAPPDATA%, 不弹 UAC |
| 自签 CA "Verified publisher" | ⏳ | M5 真验 (脚本就绪) |
| Full Setup 干净机装 | ⏳ | M5 (scripts/build_full_setup.py 等编) |
| 中文用户名机 | ⏳ | M5 必验 |

**结论**: Velopack 1.2.0 + vpk CLI **完全满足** CostFlow 迁移需求。可进 M2。
