# 唯一 unsigned Windows 运行与关闭收尾

实际受测来源始终为 **a4200913e02b288c199f1046bbbe8e8affc012f5** / tree **f719b70a09c15ba5fb53ecd6cae09f639274bdcd**；run **38150392508** attempt1，workflow375069873，job114502459145成功。总218秒、job213秒，真实原件下载5秒，unsigned构造/读回/清理78秒；所有runner步骤通过。本目录后继提交只保存证据并关闭入口，绝不替代这组受测source/tree。

实现变更仅在 `native-minimum-diagnostic.yml` 的单job条件前恢复literal `false &&`。driver、controller adapter、19源pins、下载器、正式签名profile、日志、tags/assets和预算不改。关闭源码的YAML其余语义与a420完全相同，静态检查通过；不重跑pytest或workflow。当前是源级防重复入口，不能宣称关闭任意历史ref或取消已存在运行。

运行证据见 `terminal-handoff.json`，真实下载stdout见 `verified-download-report.json` / `actual-log-excerpt.txt`；预算、请求和运行前并发证据一并保存。该终态记录是当时观察：Actions407，唯一新增1，五种活动状态0。本消费者未独立读取运行后账单，父线程正在复核。

artifact11706488872为1777B，API与上传日志均报告zip SHA `a3026febc0e3e816a4fe5af14a54a78bf3049e2bc62634dc92508b5600a5a3c7`。一次标准`gh`下载失败，无重试、凭据替换或绕过。精确脱敏诊断见 `artifact-download-failure-details.json`：目标host是Azure对象存储，HTTP状态码、GitHub302/Location、RequestID和实际拒绝层均unknown。`Forbidden`不是独立HTTP403证据。原私有SAS URL及所有参数均不记录。

已取得的完整job日志有104774字符，只输出完整下载回执JSON；没有native `costflow.retained_unsigned_native_carrier.v1` 摘要正文。日志内的report断言源码和成功步骤不能恢复完整native字段，不能伪称ZIP独验。父线程正在通过既有正常浏览器获取摘要；本消费者不再请求下载网络。

本地关闭commit/tree以及是否已普通推送、官方回读、是否新增Actions由本轮最终交接提供。在最新“只检查已有失败日志，不再请求网络”约束解除前，推送与新的远端状态查询暂停；本地关闭不能冒充远端入口已关闭。

## 摘要审阅后真正剩余的最小依赖（仅定位，未实现或启动）

1. **完成本次独立回执准入。** 先由父读取原summary并核对source/tree、controller19pins、四次工具attempted/completed/unknown、真实清理及原件保留边界；仅接受本source的unsigned诊断范围，不改正式工具锁ready/enabled/windows_qualified或签名权限。
2. **固定正式签名输入与独立权限。** 既有 `cloud_signed_package_intake.py` / `cloud_derived_package_owner.py` 需要真实已签CostFlow.exe根目录、原producer/run/artifact/源码/回执身份及正式profile自己的same-source latest attempt1 CI六job门禁。诊断retained ZIP和已清理unsigned外层不自动满足该正式intake。实际key custody、工具准入、Signing仓库受控入口、临时Root/trust及owner role approvals必须另有明确权限；本次普通测试授权不替代它们。
3. **复用现成三角色链，重绑最小控制源。** 已有 `DerivedNativeOwner` / `PreparedNativeOwner`、`Invoke-DerivedPackageOwner.ps1`、`pack_verified_payload`、`cloud_full_setup.complete_full_setup` 和原签名验证器，执行stub→setup→full_setup且共享live context/request摘要/同一deadline。仅需在选定新不可变controller/workflow及独审runtime profile上绑定当前代码、工具、source和角色依赖；不新建框架、不从JSON恢复live invocation，不把unsigned adapter当signed completion。保留一次pack/compile、签前后hash/AuthentiCode主体/时间/CMS与内容/nested full读回及正常/失败清理；实际签名产物交付与存储需单独评估，不能套用本次32KiB摘要额度。
4. **签名完成后再接现有安装QA。** `cloud_windows_acceptance.completed_package_readback` / `verify_completed_package` 及 `scripts/qa/completed-package/signing-completed-package.disabled.yml` 是既有接入口，仍须绑定新signed completed artifact、QA独立approval、真实baseline/current/rollback和目标Windows入口。当前QA代码保留2.4.4/2.4.5/2.4.6历史freeze，不能直接套用本unsigned包2.4.7-rc.1；具体版本/数据/升级与恢复语义由父确认后做最小重绑。安装、可信根、DPAPI、真实UI/功能、升级/回滚均须独立权限和目标平台证据，本任务未修改或运行它们。

上述只是后续源接线依赖清单，未创建签名/安装任务、未读取PFX/Secret、未调整预算或生产。待父摘要与账单审阅后决定下一步。
