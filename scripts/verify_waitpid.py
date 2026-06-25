"""确定性验证 Velopack `Update.exe apply --waitPid <pid>` 的关键行为 — 不重建 CostFlow, 不截图。

证明我升级"全程可见"修复所依赖的机制:
  ① apply 启动后**不立刻换 current/**, 而是等指定 PID 退出 (→ 我们的"正在安装更新"框能一直盖到 os._exit)
  ② 指定 PID 退出后**才换码** (→ 退出瞬间 Velopack 窗接管, 无空窗)

手法: 起一个 dummy 进程当"我们这个老版进程", 让 apply --waitPid 指向它, 观察 current\\sq.version
在 dummy 活着时是否纹丝不动, dummy 死后是否才变。全靠文件状态 + velopack 日志 + 时间戳。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

INSTALL = r"C:\Users\thuai\AppData\Local\CostFlow"
UPDATE_EXE = os.path.join(INSTALL, "Update.exe")
SQ = os.path.join(INSTALL, "current", "sq.version")
TARGET_NUPKG = os.path.join(INSTALL, "packages", "CostFlow-2.1.13-full.nupkg")
TEST_LOG = os.path.join(os.environ.get("TEMP", "."), "waitpid_test_velopack.log")


def read_version() -> str:
    try:
        with open(SQ, encoding="utf-8", errors="replace") as fh:
            txt = fh.read()
        import re

        m = re.search(r"<version>([^<]+)</version>", txt)
        return m.group(1) if m else "?"
    except Exception as e:  # noqa: BLE001
        return f"(err {e})"


def stamp(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main() -> int:
    if not os.path.isfile(TARGET_NUPKG):
        stamp(f"FAIL: 目标 nupkg 不在 {TARGET_NUPKG}")
        return 1
    for p in (TEST_LOG,):
        try:
            os.remove(p)
        except OSError:
            pass

    v0 = read_version()
    stamp(f"换码前 current\\sq.version = {v0}  (目标包=2.1.13)")
    if v0 == "2.1.13":
        stamp("提示: 当前已是 2.1.13, 换码无版本变化不便观测; 仍继续 (看 mtime/日志)。")

    # 1) 起 dummy 进程当"我们老版进程"
    dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    stamp(f"起 dummy 进程 PID={dummy.pid} (模拟老版 CostFlow 进程)")

    # 2) 起 apply --waitPid <dummy>  (非 silent; --norestart 让测试干净不拉起 app)
    args = [
        UPDATE_EXE, "apply",
        "--package", TARGET_NUPKG,
        "--waitPid", str(dummy.pid),
        "--norestart",
        "--verbose",
        "--log", TEST_LOG,
    ]
    creation = subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000 if sys.platform == "win32" else 0
    apply_proc = subprocess.Popen(
        args, creationflags=creation,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    stamp(f"起 Update.exe apply --waitPid {dummy.pid} PID={apply_proc.pid}")

    # 3) dummy 还活着, 观察 6 秒内 current/ 是否被换 (应: 纹丝不动)
    stamp("--- 阶段A: dummy 存活, 预期 apply 在等待, current/ 不动 ---")
    changed_while_alive = False
    for _ in range(6):
        time.sleep(1)
        v = read_version()
        if v != v0:
            changed_while_alive = True
            stamp(f"  ⚠ sq.version 在 dummy 存活时就变了 = {v} (不该发生!)")
            break
    if not changed_while_alive:
        stamp(f"  ✓ dummy 存活 6 秒内 sq.version 始终 = {read_version()} (apply 在等我们退出)")

    # 4) 杀 dummy → 模拟我们 os._exit
    stamp(f"--- 阶段B: kill dummy PID={dummy.pid} (模拟老版 os._exit) ---")
    dummy.kill()
    dummy.wait(timeout=10)
    stamp("  dummy 已退出, 计时观察 apply 何时换码…")

    # 5) 轮询 sq.version 直到变化或超时
    t_kill = time.time()
    swapped_at = None
    for _ in range(60):
        time.sleep(0.5)
        v = read_version()
        if v != v0:
            swapped_at = time.time() - t_kill
            stamp(f"  ✓ 换码完成! sq.version {v0} → {v}  (dummy 退出后 {swapped_at:.1f} 秒)")
            break
    if swapped_at is None:
        stamp(f"  当前 sq.version = {read_version()} (60 秒内未观测到版本字符串变化)")

    # 6) 等 apply 进程结束, 打印 velopack 日志尾
    try:
        apply_proc.wait(timeout=60)
        stamp(f"apply 进程结束 rc={apply_proc.returncode}")
    except subprocess.TimeoutExpired:
        stamp("apply 进程 60 秒未结束 (可能仍在收尾)")

    stamp("--- velopack apply 日志 (含时间戳, 证明先等PID再换码) ---")
    try:
        with open(TEST_LOG, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        for ln in lines[-40:]:
            print("   " + ln, flush=True)
    except Exception as e:  # noqa: BLE001
        stamp(f"读 velopack 日志失败: {e}")

    # 结论
    print("", flush=True)
    if not changed_while_alive and swapped_at is not None:
        stamp("结论: ✅ --waitPid 行为确认 — apply 等我们退出才换码, 退出后立刻换。")
        stamp("      → 我们的'正在安装更新'框可一直盖到 os._exit, 退出瞬间 Velopack 接管 = 零空窗。")
        return 0
    stamp("结论: ⚠ 行为与预期不完全一致, 看上面日志判读。")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
