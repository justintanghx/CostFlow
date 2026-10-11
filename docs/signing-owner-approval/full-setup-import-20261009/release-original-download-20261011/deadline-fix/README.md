# HTTP 绝对时限修复（保持关闭）

基于 `aabe6e032a456813a6b1513274e1dc30c9face06` / tree `84bd2f40db98d1337984008d22629f8e8fef55e8`。原先仅在 `opener.open` / `HTTPResponse.read` 前后检查 deadline：慢 headers、chunk/body 的内部循环可持续活动而长期不返回，socket idle timeout 不等于总时限。

修复仅包住原两资产下载：复用现有 stdlib subprocess 的 timeout / kill / wait 和仓库 `cloud_dev.git_preflight` 的普通临时输出文件模式。既有 Windows native launcher 需要下载后才安装的 psutil wheel，不能前移到下载前；`cloud_release_assets._bounded_io` 的 daemon HTTP/close 线程也不能证明退出，故本处不调用它或 Signing/owner 模块。没有新增通用下载框架、轮询服务或控制权限。

父进程先独占创建固定两文件并冻结 identity；固定 Python `-I -B` 子进程复用原 metadata、redirect、流式 size/SHA 和回读逻辑。token 只进入该子进程短暂环境，不在 argv、持久文件或日志中。worker 重验固定 binding、helper SHA 和同一 hosted Windows/source/actor/attempt1/manual branch 限制，默认 null 在读取 bearer 前拒绝。worker 不启动子进程或线程，也不发布/清理文件。

父进程以**原绝对 monotonic deadline**等待，超时 kill，按既有 cleanup 截止 wait 确认退出；此后才按父进程冻结的两文件 identity 清理。worker 退出确认失败则保留文件、阻断 native，不能伪报清理完成。普通临时输出文件避免 `communicate` / pipe reader 线程；固定 worker 的唯一文件写入线程随进程退出而停止。只有按时退出、返回已验证摘要并再次通过父进程的两文件 identity/size/SHA 检查，才原子 rename 整个目录。120秒上限、全局90秒下载余量/60秒cleanup余量及无重试约束不变。

新增7项确定性离线检查通过：慢 headers、慢 body 故意永久不返回仍被2秒 fixture deadline终止；清理钩子要求进程已退出；成功及哈希失败；停止无法确认时保留两文件；新入口 null 拒绝；worker 成功只返回 verified，发布和清理由父进程完成。两次命令分别6项/1项，原27项及既有 native 测试没有重跑。全部 HTTP/字节使用既有假 Opener/Response 和小型惰性 fixtures；只启动本地离线 Python 测试子进程，没有真实网络、Actions、wheel 安装、native 构造或签名。Linux kill/wait 合同不能替代真实 hosted Windows qualification。

workflow 仅更新 helper SHA。事件类型、`false &&`、driver/adapter 的 False 开关、contents:read、正式 profile、19项控制源锁、原两资产 pins 和所有 null release/tag/target/asset IDs 保持。无 release/tag/PR/上传/Library写入/凭据扩展。真实资源仍待协调方获得用户发布确认；Windows网络、下载预算及后续 native 验收继续 pending。

`sourcehash.json` 是当前增量的 before/candidate 及不变控制哈希；`implementation.disabled.patch` 基于上述固定提交，排除 patch 自身，按 `--whitespace=error` 复应用并核对 tree。前次目录里的27项测试/patch/sourcehash 保留为历史证据，不冒充本次验收。
