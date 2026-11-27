"""Signed one-time Windows recovery for a 2.4.30 incremental update that timed out."""
from __future__ import annotations

import hashlib
import json
import msvcrt
import os
import queue
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import winreg
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import psutil

from costflow.services.package_content import package_content_digest

BASE = "2.4.30"
TARGET = "2.4.31"
ORIGIN = "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/velopack/"
PATCH = "CostFlow-2.4.31-78a6a32186a0-delta.nupkg"
PATCH_BYTES = 138395779
PATCH_SHA = "78a6a32186a027501de4c68e85d1557abd4a8e0d32416e11f329bbe98a8db4a5"
UPDATER_SHA = "9a5216fd08c5a64622250e82d695409c21a41cc9f5403225faa9fd25e2389c36"
BASE_SHA = "ff19ed966e4194c95e5ca37b5913dadf346f2dc72b876c603bc82cd65bf90650"
BASE_CONTENT = "cc04182275e265638cf3334e51e64af177f9d69c9ace33641c79c847c7ebb513"
TARGET_CONTENT = "d0950d9f2a28b72d2bca89062ceeb455fd51c16a5308c5d69ed97f11c9eca2ff"
TARGET_EXE = "4aa6d00c5ca638c124ccccc0f913c3e5c71f132ab750951ed97e12bbfc5d6f0d"
PACKAGE = f"CostFlow-{TARGET}-full.nupkg"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def version(root):
    metadata = ET.parse(root / "current/sq.version").find("{*}metadata")
    if metadata is None or metadata.findtext("{*}id") != "CostFlow":
        raise ValueError("所选目录没有 CostFlow 安装记录。")
    return metadata.findtext("{*}version")


def installed_root():
    locations = set()
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                                    access=winreg.KEY_READ | view) as entries:
                    for index in range(winreg.QueryInfoKey(entries)[0]):
                        try:
                            with winreg.OpenKey(entries, winreg.EnumKey(entries, index)) as entry:
                                if winreg.QueryValueEx(entry, "DisplayName")[0] != "CostFlow":
                                    continue
                                root = Path(winreg.QueryValueEx(entry, "InstallLocation")[0]).resolve()
                                if (root / "current/sq.version").is_file():
                                    locations.add(root)
                        except OSError:
                            continue
            except OSError:
                continue
    return locations.pop() if len(locations) == 1 else None


@contextmanager
def exclusive_recovery(packages):
    lock = (packages / ".costflow-recovery.lock").open("a+b")
    try:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError("这份安装已有升级程序在运行。") from error
        yield
    finally:
        lock.close()


class RecoveryCancelled(Exception):
    pass


def check_cancel(event):
    if event.is_set():
        raise RecoveryCancelled


def download_patch(path, status, cancel):
    request = urllib.request.Request(ORIGIN + PATCH, headers={"Accept-Encoding": "identity"})
    digest = hashlib.sha256()
    count = 0
    with urllib.request.urlopen(request, timeout=60) as response, path.open("xb") as dest:
        if response.geturl() != ORIGIN + PATCH:
            raise ValueError("差异包下载地址发生变化。")
        while chunk := response.read(1024 * 1024):
            check_cancel(cancel)
            count += len(chunk)
            if count > PATCH_BYTES:
                raise ValueError("差异包长度不符。")
            dest.write(chunk)
            digest.update(chunk)
            status(f"正在下载差异数据  {count * 100 // PATCH_BYTES}%")
    if count != PATCH_BYTES or digest.hexdigest() != PATCH_SHA:
        raise ValueError("差异包校验失败，请稍后重试。")


def old_client_running(root):
    images = {root / "current/CostFlow.exe", root / "CostFlow.exe", root / "Update.exe"}
    return any(Path(p.info["exe"]) in images for p in psutil.process_iter(["name", "exe"])
               if p.info["name"] and p.info["name"].casefold() in {"costflow.exe", "update.exe"} and p.info["exe"])


def upgrade(root, status, audit, cancel):
    updater = root / "Update.exe"
    installed = version(root)
    if installed == TARGET and sha(root / "current/CostFlow.exe") == TARGET_EXE:
        return "已安装 2.4.31，可以直接打开 CostFlow。"
    if installed != BASE or sha(updater) != UPDATER_SHA:
        raise ValueError("此程序仅适用于使用原版更新器的 CostFlow 2.4.30。")
    packages = root / "packages"
    available = [p for p in (packages / f"CostFlow-{BASE}-full.nupkg",
                             packages / "CostFlow-2.4.30-ff19ed966e41-full.nupkg") if p.is_file()]
    with exclusive_recovery(packages):
        status("正在核对本机 2.4.30 软件包…")
        baseline = next((p for p in available if sha(p) == BASE_SHA
                         or package_content_digest(p)["sha256"] == BASE_CONTENT), None)
        check_cancel(cancel)
        if baseline is None:
            raise ValueError("未找到可验证的 2.4.30 本机软件包。")
        target = packages / PACKAGE
        if not target.is_file():
            with tempfile.TemporaryDirectory(prefix="CostFlow-Recovery-", dir=packages) as work:
                stage = Path(work)
                patch = stage / PATCH
                download_patch(patch, status, cancel)
                audit("delta_verified", bytes=PATCH_BYTES, sha256=PATCH_SHA)
                status("正在使用本机数据库合成 2.4.31。磁盘较慢时可能需要数分钟。")
                built = stage / PACKAGE
                subprocess.run([str(updater), "patch", "--old", str(baseline), "--delta", str(patch),
                                "--output", str(built)], check=True, creationflags=subprocess.CREATE_NO_WINDOW)
                check_cancel(cancel)
                status("正在逐个校验升级后的文件…")
                if package_content_digest(built)["sha256"] != TARGET_CONTENT:
                    raise ValueError("重建的软件包内容校验失败。")
                built.rename(target)
        elif package_content_digest(target)["sha256"] != TARGET_CONTENT:
            raise ValueError("本机已有的目标包校验失败，请保留现场并联系发布方。")
        audit("package_verified", sha256=TARGET_CONTENT)
        status("请保存工作并正常退出旧版 CostFlow。关闭后将自动安装。")
        while old_client_running(root):
            cancel.wait(1)
            check_cancel(cancel)
        check_cancel(cancel)
        if version(root) != BASE or sha(updater) != UPDATER_SHA:
            raise ValueError("准备期间安装发生变化，请重新打开升级程序。")
        status("正在安装并重新打开 CostFlow…")
        subprocess.run([str(updater), "apply", "--package", str(target)], cwd=root, check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        if version(root) != TARGET or sha(root / "current/CostFlow.exe") != TARGET_EXE:
            raise ValueError("安装后的版本或程序签名文件内容与正式发布不一致。")
        audit("installed", version=TARGET, image=TARGET_EXE)
        return "CostFlow 已升级到 2.4.31。"


def main():
    window = tk.Tk()
    window.title("CostFlow 2.4.30 增量升级")
    window.geometry("510x150")
    label = tk.StringVar(value="正在查找已安装的 CostFlow…")
    ttk.Label(window, textvariable=label, wraplength=465, justify="left").pack(padx=20, pady=24)
    bar = ttk.Progressbar(window, mode="indeterminate", length=455)
    bar.pack()
    bar.start()
    events = queue.Queue()
    running = True
    cancel = threading.Event()

    def audit(event, **details):
        folder = Path(os.environ["LOCALAPPDATA"]) / "CostFlowUpdateRecovery"
        folder.mkdir(exist_ok=True)
        with (folder / "recovery.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(dict(utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                      event=event, **details)) + "\n")

    def worker(root):
        try:
            result = upgrade(root, lambda s: events.put(("status", s)), audit, cancel)
            events.put(("done", result))
        except RecoveryCancelled:
            events.put(("done", "已取消升级，原安装仍可使用。"))
        except Exception as error:
            try:
                audit("failed", exception=type(error).__name__)
            except OSError:
                pass
            events.put(("failed", f"升级未完成。\n{error}"))

    def poll():
        nonlocal running
        try:
            while True:
                kind, text = events.get_nowait()
                label.set(text)
                if kind != "status":
                    running = False
                    bar.stop()
                    bar.pack_forget()
                    ttk.Button(window, text="关闭", command=window.destroy).pack()
                    return
        except queue.Empty:
            pass
        window.after(180, poll)

    def begin():
        root = installed_root()
        if root is None:
            choice = filedialog.askdirectory(parent=window, title="选择已安装的 CostFlow 文件夹（含 Update.exe）")
            if not choice:
                window.destroy()
                return
            root = Path(choice).resolve()
        threading.Thread(target=worker, args=(root,), daemon=True).start()
        poll()

    def close():
        if running:
            if messagebox.askyesno("CostFlow", "停止准备升级？如已开始安装，将等待安装完成。", parent=window):
                cancel.set()
                label.set("正在等待当前文件操作结束…")
        else:
            window.destroy()

    window.protocol("WM_DELETE_WINDOW", close)
    window.after(100, begin)
    window.mainloop()


if __name__ == "__main__":
    main()

