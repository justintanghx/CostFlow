"""Hello World Velopack POC (M1).

最简 PyQt6 应用, 用来真验 Velopack 流程:
- PyInstaller 能打包它出来
- vpk pack 能签名并打 nupkg
- Update.exe 能查到 manifest / 下载差量 / 应用更新 / 重启
- 自签 CA 装到 TrustedPublisher 后 UAC 显 "Verified publisher"
- Full Setup (内嵌 Velopack Setup + CA + dummy bundle) 在干净机上能完整装

每次构建后 bump VERSION, 重新 vpk pack, 放到模拟 COS,
跑一次 app 内 "检查更新" 看是否真升到新版.

构建:
    pyinstaller --onefile --name HelloWorld --windowed velopack_poc/hello_world.py

vpk 打包 (M1 后半段):
    vpk pack --packId HelloWorld --packVersion 0.0.1 --packDir dist/HelloWorld --mainExe HelloWorld.exe \
             --signParams "/f C:\\CostFlowSigningCerts\\code-signing.pfx /p <password>"
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

# ★ 改版本号触发 vpk pack 出新版, 然后真验 in-app update
VERSION = "0.0.1"


def _write_boot_log() -> None:
    """每次启动留痕到 %APPDATA%\\HelloWorld\\boot.log, 不依赖 update markers."""
    try:
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        log_dir = os.path.join(appdata, "HelloWorld")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "boot.log"), "a", encoding="utf-8") as fh:
            fh.write(
                f"{datetime.now().isoformat(timespec='seconds')} "
                f"ver={VERSION} frozen={getattr(sys, 'frozen', False)} "
                f"pid={os.getpid()} exe={sys.executable}\n"
            )
    except Exception:
        pass


def _find_update_exe() -> str | None:
    """Velopack 装的 app 旁边有 Update.exe (../Update.exe 相对 mainExe)."""
    if not getattr(sys, "frozen", False):
        return None
    here = os.path.dirname(os.path.abspath(sys.executable))
    candidate = os.path.normpath(os.path.join(here, "..", "Update.exe"))
    return candidate if os.path.isfile(candidate) else None


class HelloWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"Hello Velopack — v{VERSION}")
        self.resize(420, 280)

        central = QWidget()
        layout = QVBoxLayout()

        label = QLabel(f"<h2>Hello Velopack POC</h2><p>当前版本: <b>{VERSION}</b></p>")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(label)

        info = QLabel(
            f"<small>exe: {sys.executable}<br>"
            f"frozen: {getattr(sys, 'frozen', False)}<br>"
            f"Update.exe: {_find_update_exe() or '(not Velopack-installed)'}</small>"
        )
        info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        info.setWordWrap(True)
        layout.addWidget(info)

        btn_check = QPushButton("检查更新 (调 Update.exe --check)")
        btn_check.clicked.connect(self.on_check_update)
        layout.addWidget(btn_check)

        btn_apply = QPushButton("下载 + 应用更新 (调 Update.exe --update)")
        btn_apply.clicked.connect(self.on_apply_update)
        layout.addWidget(btn_apply)

        btn_logs = QPushButton("看 boot.log")
        btn_logs.clicked.connect(self.on_view_log)
        layout.addWidget(btn_logs)

        central.setLayout(layout)
        self.setCentralWidget(central)

    def on_check_update(self) -> None:
        upd = _find_update_exe()
        if not upd:
            QMessageBox.warning(
                self, "无 Update.exe", "当前不是 Velopack 安装的版本 (或源码运行)."
            )
            return
        try:
            # Velopack 文档: Update.exe --check <RELEASES URL>
            # 这里 URL 应该指向 manifest 服务器
            url = "http://localhost:8000"  # M1 POC: 本地 IIS / nginx / Python http.server
            result = subprocess.run(
                [upd, "--check", url],
                capture_output=True,
                text=True,
                timeout=30,
                encoding="utf-8",
                errors="replace",
            )
            QMessageBox.information(
                self,
                "Update.exe --check 结果",
                f"exit code: {result.returncode}\n\n"
                f"stdout:\n{result.stdout[:1000]}\n\n"
                f"stderr:\n{result.stderr[:500]}",
            )
        except Exception as e:
            QMessageBox.critical(self, "调用失败", str(e))

    def on_apply_update(self) -> None:
        upd = _find_update_exe()
        if not upd:
            return
        try:
            # Velopack 文档: Update.exe --update <URL>  下载 + 重启 + 应用
            url = "http://localhost:8000"
            QMessageBox.information(
                self,
                "即将关闭并应用更新",
                f"调用: {upd} --update {url}\n\nUpdate.exe 会接管: 下载 → 解压 → 切换 → 重启.",
            )
            subprocess.Popen([upd, "--update", url])
            QApplication.quit()
        except Exception as e:
            QMessageBox.critical(self, "调用失败", str(e))

    def on_view_log(self) -> None:
        log_path = os.path.join(
            os.environ.get("APPDATA", ""), "HelloWorld", "boot.log"
        )
        if not os.path.isfile(log_path):
            QMessageBox.information(self, "boot.log", "(不存在)")
            return
        try:
            with open(log_path, encoding="utf-8") as fh:
                content = fh.read()
            QMessageBox.information(self, "boot.log", content[-3000:])
        except Exception as e:
            QMessageBox.critical(self, "读取失败", str(e))


def main() -> int:
    _write_boot_log()
    app = QApplication(sys.argv)
    win = HelloWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
