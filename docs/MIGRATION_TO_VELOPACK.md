# CostFlow 迁移到 Velopack 自动更新框架

owner 决策日期: 2026-06-24. 起因: 手糊的 cmd 批处理 update helper 经历 4 轮翻车
(2.1.7 → 2.1.8 → 2.1.9 → 2.1.10-test1 → 2.1.10-test2 → 2.1.11), 每次都对各种用户机环境敏感.
最终 2.1.11 在 owner 这台机上跑通, 但架构层面比正经框架脆弱.

## 完整背景

详见 `~/.claude/plans/velopack-linked-pine.md` (完整 plan), 这里只总结实施.

## 7 个 Milestone 状态

| M | 标题 | 状态 | 关键产出 |
|---|------|------|---------|
| **M1** | Velopack POC + 自签 CA + Full Setup 概念验证 | ✅ | `docs/VELOPACK_CLI.md` + `velopack_poc/` |
| **M2** | velopack_bridge + CostFlow.spec 改造 | ✅ | `costflow/services/velopack_bridge.py` (22 测试) |
| **M3** | 大文件搬到 %APPDATA%\CostFlow\bundles\ | ✅ | `model_provision.bundle_dir()` + `ollama_runtime.bundled_*` 优先 APPDATA |
| **M4** | 业务套件接入 Velopack | ✅ | `update_checker.py` + `main_window.on_finished` 双轨发射 |
| **M5** | Full Setup 包装器 | ✅ | `cert_installer.py` (14 测试) + `build_full_setup.py` + `installer/CostFlow-Full-Setup.iss` |
| **M6** | 真包测试 + 灰度发版 | ⏳ | 需 owner 配合: 生成 CA + 构建 Full Setup + 干净 Win 机装 |
| **M7** | 删旧代码 + 文档 | ⏳ (部分) | 文档完成. 旧代码 (update_apply.py / fix_update.cmd 等) 保留过渡期 |

## 架构总览

```
旧架构 (Inno Setup + 手糊 cmd helper):
  User → Inno Setup .exe → install %LOCALAPPDATA%\Programs\CostFlow\
  Update flow:
    App 内 manifest.json check
    → download 252 MB zip
    → cmd batch helper (build_swap_script)
    → taskkill + ping + robocopy + copy /y + start
    → 各种翻车场景 (黑窗 / 文件锁 / Defender / encoding / Popen race)

新架构 (Velopack + 自签 CA):
  New User → CostFlow-Full-Setup-x.y.z.exe (1.4 GB, 一次性)
            → UAC + 装 CA + 解 bundles + 调 Velopack Setup
            → install %LOCALAPPDATA%\CostFlow\app-x.y.z\
  Old User → Velopack 增量更新 (5-20 MB delta)
            → vpk download → Update.exe apply → 自动重启
            → Velopack 框架处理所有边界情况
```

## 双轨设计 (过渡期)

迁移期 (~3-6 个月) 同时支持两种安装路径:

| 用户类型 | 安装路径 | 更新流程 |
|---------|---------|---------|
| **新用户** | `%LOCALAPPDATA%\CostFlow\app-x.y.z\` (Velopack) | vp_check + vp_download + vp_apply_and_restart |
| **老用户 (Inno Setup)** | `%LOCALAPPDATA%\Programs\CostFlow\` 或自定义 | 老路径: fetch_manifest + stage_and_relaunch (回退到 cmd batch helper) |

`is_velopack_installed()` 检测当前进程类型, 分发到对应路径. `worker.is_velopack` 标志让 UI 决定 finished payload 类型.

## 业务规则保留 (零妥协)

| 业务规则 | Velopack 接管前 | Velopack 接管后 |
|---------|-------|-------|
| 7 天离线宽限期 | `update_checker.OFFLINE_GRACE_SECONDS` | 不变 |
| 4h 周期复检 | `main_window` QTimer | 不变 |
| 版本闸 (低于 latest 即只读) | `updater.check_for_update` | 不变 |
| 强制更新 + 只读兜底 | `_v2_force_update_or_readonly` | 不变 |
| 版本变化重算 | `workbook.py force_resplit` | 不变 |
| 单实例锁 + 拉前台 | `single_instance.py` | 不变 (mutex 名跟用户名, 与路径无关) |
| boot.log 留痕 | `main_window._write_boot_log` | 加 `vp=` 字段 |

## 大文件搬家

`translation_model` (1.1 GB) + `ollama_runtime` (70 MB) 搬到 `%APPDATA%\CostFlow\bundles\`:
- **跨版本共享** — 磁盘永远 1× 不重复
- **Velopack 不动它们** — 升级只动 install 目录, bundles 完全保留
- **Full Setup 一次性解压** — 老 Inno Setup 还能在 install 找到 (兼容)

## 自签代码签名方案

owner 选自签 + 自动推送, 替代 ~$300/年 EV 商业证书:

```
scripts/gen_signing_cert.ps1 (owner 跑一次, 10 年有效)
  ↓
costflow_ca.cer + code-signing.pfx + costflow_ca.pfx (备份)
  ↓
vpk pack --signParams "/f code-signing.pfx /p <密码>" → 签 Velopack 所有产物
  ↓
Full Setup 内嵌 costflow_ca.cer + InstallCert.ps1
  ↓
新用户首装时 InstallCert.ps1 装到 LocalMachine\TrustedPublisher + Root (UAC 一次)
  ↓
未来所有 Velopack 自动更新 → UAC 显 "Verified publisher: CostFlow Internal CA" → 无警告
```

## 怎么发布一个新版本

### 选项 A: 普通升级 (代码改动)
```
1. 改 costflow/__init__.py 的 __version__ 到新版本号
2. 跑 PyInstaller (复用现有 CostFlow.spec)
3. 跑 vpk pack --packId CostFlow --packVersion <新版本> \
       --packDir dist/CostFlow --mainExe CostFlow.exe \
       --outputDir release_out \
       --signParams "/f code-signing.pfx /p <密码>"
   → 生成 nupkg + 自动算 delta
4. 上传整个 release_out/ 到 COS
5. 老用户开 app 自动检查更新 → 提示 → 升级
```

### 选项 B: bundles 也变了 (重打 Full Setup)
```
1. 选项 A 的所有步骤
2. 另外: 重新 bundle_translation_model + bundle_ollama 到 dist/CostFlow_bundles/
3. 跑 python scripts/build_full_setup.py <新版> \
       --velopack-setup release_out/CostFlow-win-Setup.exe \
       --ca-cer C:\CostFlowSigningCerts\costflow_ca.cer \
       --bundle-dir dist/CostFlow_bundles
4. 上传新的 Full Setup .exe 到 COS
5. 通知新用户下载这个新 Full Setup
```

## owner 待办 (M6 真测 + M7 收尾)

M6:
- [ ] 跑 `scripts/gen_signing_cert.ps1 -OutputDir C:\CostFlowSigningCerts` 生成 CA + pfx
- [ ] 用 `vpk pack --signParams` 真签一次, 看产物 .exe 右键属性数字签名能否验通过
- [ ] 跑 `scripts/build_full_setup.py 2.1.12 ...` 打 Full Setup
- [ ] 干净 Win 账户 (虚拟机或第二用户) 装 Full Setup → 看 UAC 显 "Verified publisher: CostFlow Internal CA"
- [ ] 装好后启动 CostFlow → 看 boot.log 含 `vp=velopack ver=2.1.12 packages=1`
- [ ] 中文用户名机重复一遍
- [ ] 升级测试: 改 __version__ 到 2.1.13, vpk pack + 上传 release_out → 老 2.1.12 client 自动检测 → 升级到 2.1.13 → boot.log 留两行

M7:
- [ ] 收 6 个月运行数据, Inno Setup 用户全迁移到 Velopack 后
- [ ] 删 `costflow/services/update_apply.py` (361 行 cmd batch helper)
- [ ] 删 `scripts/fix_update.cmd` + `scripts/diag_update.cmd`
- [ ] 删 `scripts/make_update_package.py`
- [ ] 简化 `update_checker.py` 去掉双轨发射 (只留 Velopack 路径)
- [ ] 简化 `main_window.on_finished` 去掉 `is_velopack` 分发
- [ ] 删老 `CostFlow.iss` (老 Inno Setup, 不是新 `installer/CostFlow-Full-Setup.iss`)

## 风险 + Mitigation

详见 plan 文件. 关键风险:

1. **自签 CA 在严格 SmartScreen 仍触发警告** — 首装必经, 装好后续无警告
2. **vpk Python 集成无官方文档** — `docs/VELOPACK_CLI.md` 已实测产出
3. **中文用户名/非 ASCII 路径** — M6 真包测试必验
4. **Velopack 差量算法对 PyInstaller _internal 效果差** — POC 实测 0.05 MB (148 files, 3 patched) 完美
5. **自签 pfx 泄漏** — pfx 只存 owner 这台机, 不进 git/COS

## 回滚预案

整个迁移在单分支 (`claude/sharp-proskuriakova-5ec875`):
```bash
# 一键 revert 7 个 commit
git revert b419cc2..3ec1bb8

# 或者 hard reset 回退到 2.1.11 状态
git reset --hard 8b80f85
```

COS 上保留 `manifest.json` (v0 schema) + `CostFlow-2.1.11.zip`, 老 2.1.11 客户端如果 in-app update
失败可以走 `fix_update.cmd` 救援 (兼容期保留).
