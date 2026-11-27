"""Signed one-time Windows recovery for a 2.4.30 incremental update that timed out."""
from __future__ import annotations

import hashlib
import json
import msvcrt
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import winreg
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import psutil

from costflow.services.package_content import package_content_digest

BASE = "2.4.30"
TARGET = "2.4.32"
BASE_EXE = "346552289a2a403305444bc3f741704f5935c2052546bc213dda82308f27ebf0"
PREVIOUS_UPDATER_SHA = "f34ae3cccdc6e15efe73bd749a1493bbc9d6cc3d6738010442fb32335e8e61f7"
UPDATER_SHA = "9a5216fd08c5a64622250e82d695409c21a41cc9f5403225faa9fd25e2389c36"
BASE_SHA = "ff19ed966e4194c95e5ca37b5913dadf346f2dc72b876c603bc82cd65bf90650"
BASE_CONTENT = "cc04182275e265638cf3334e51e64af177f9d69c9ace33641c79c847c7ebb513"
PACKAGE = f"CostFlow-{TARGET}-full.nupkg"


@dataclass(frozen=True)
class Release:
    delta_sha256: str
    delta_bytes: int
    content_sha256: str
    image_sha256: str

    @property
    def filename(self):
        return f"CostFlow-{TARGET}-{self.delta_sha256[:12]}-delta.nupkg"

    @classmethod
    def bundled(cls):
        data = json.loads(Path(__file__).with_name("recovery-release.json").read_bytes())
        if data.pop("base") != BASE or data.pop("target") != TARGET:
            raise ValueError("升级程序内的发布版本不匹配。")
        release = cls(**data)
        for digest in (release.delta_sha256, release.content_sha256, release.image_sha256):
            if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise ValueError("升级程序内的文件指纹无效。")
        if type(release.delta_bytes) is not int or release.delta_bytes <= 0:
            raise ValueError("升级程序内的差异数据长度无效。")
        return release


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def version(root):
    metadata = ET.parse(root / "current/sq.version").find("{*}metadata")
    if metadata is None or metadata.findtext("{*}id") != "CostFlow":
        raise ValueError("所选目录没有 CostFlow 安装记录。")
    return metadata.findtext("{*}version")


def registered_roots():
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
    return locations


def installed_root():
    running = set()
    for process in psutil.process_iter(["name", "exe"]):
        if (process.info["name"] or "").lower() != "costflow.exe" or not process.info["exe"]:
            continue
        image = Path(process.info["exe"]).resolve()
        if image.parent.name.lower() == "current" and (image.parent / "sq.version").is_file():
            running.add(image.parent.parent)
    if running:
        return next(iter(running)) if len(running) == 1 else None
    locations = set()
    for root in registered_roots():
        try:
            if version(root) == BASE and sha(root / "current/CostFlow.exe") == BASE_EXE:
                locations.add(root)
        except (OSError, ValueError, ET.ParseError):
            continue
    return next(iter(locations)) if len(locations) == 1 else None


def verified_base_updater(root):
    installed = version(root)
    if installed != BASE:
        raise ValueError(f"所选安装目录 {root} 的版本为 {installed}，需要 {BASE}。")
    image = sha(root / "current/CostFlow.exe")
    if image != BASE_EXE:
        raise ValueError(f"{root} 的 {BASE} 主程序与正式版不匹配（{image[:12]}）。")
    launcher = sha(root / "Update.exe")
    if launcher not in {UPDATER_SHA, PREVIOUS_UPDATER_SHA}:
        raise ValueError(f"{root} 的更新器指纹未识别（{launcher[:12]}）。")
    return launcher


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


def verified_bundled_delta(release):
    path = Path(__file__).resolve().with_name(release.filename)
    if not path.is_file() or path.stat().st_size != release.delta_bytes or sha(path) != release.delta_sha256:
        raise ValueError("升级程序内的差异数据不完整，请重新获取官方签名程序。")
    return path


def old_client_running(root):
    images = {root / "current/CostFlow.exe", root / "CostFlow.exe", root / "Update.exe"}
    return any(Path(p.info["exe"]) in images for p in psutil.process_iter(["name", "exe"])
               if p.info["name"] and p.info["name"].casefold() in {"costflow.exe", "update.exe"} and p.info["exe"])


def upgrade(root, status, audit, cancel, release):
    updater = root / "Update.exe"
    installed = version(root)
    if installed == TARGET and sha(root / "current/CostFlow.exe") == release.image_sha256:
        return f"已安装 {TARGET}，可以直接打开 CostFlow。"
    launcher = verified_base_updater(root)
    audit("installation_verified", version=installed, updater=launcher)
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
                status("正在核对程序自带的差异数据…")
                patch = verified_bundled_delta(release)
                check_cancel(cancel)
                audit("delta_verified", bytes=release.delta_bytes, sha256=release.delta_sha256)
                status(f"正在使用本机数据库合成 {TARGET}。磁盘较慢时可能需要数分钟。")
                built = stage / PACKAGE
                patcher = updater
                if launcher == PREVIOUS_UPDATER_SHA:
                    patcher = stage / "Update.exe"
                    with zipfile.ZipFile(baseline) as archive:
                        with archive.open("lib/app/Squirrel.exe") as source, patcher.open("xb") as out:
                            shutil.copyfileobj(source, out)
                    if sha(patcher) != UPDATER_SHA:
                        raise ValueError("本机正式软件包的更新器校验失败。")
                subprocess.run([str(patcher), "patch", "--old", str(baseline), "--delta", str(patch),
                                "--output", str(built)], check=True, creationflags=subprocess.CREATE_NO_WINDOW)
                check_cancel(cancel)
                status("正在逐个校验升级后的文件…")
                if package_content_digest(built)["sha256"] != release.content_sha256:
                    raise ValueError("重建的软件包内容校验失败。")
                built.rename(target)
        elif package_content_digest(target)["sha256"] != release.content_sha256:
            raise ValueError("本机已有的目标包校验失败，请保留现场并联系发布方。")
        audit("package_verified", sha256=release.content_sha256)
        status("请保存工作并正常退出旧版 CostFlow。关闭后将自动安装。")
        while old_client_running(root):
            cancel.wait(1)
            check_cancel(cancel)
        check_cancel(cancel)
        if verified_base_updater(root) != launcher:
            raise ValueError("准备期间安装发生变化，请重新打开升级程序。")
        status("正在安装并重新打开 CostFlow…")
        subprocess.run([str(updater), "apply", "--package", str(target)], cwd=root, check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        if version(root) != TARGET or sha(root / "current/CostFlow.exe") != release.image_sha256:
            raise ValueError("安装后的版本或程序签名文件内容与正式发布不一致。")
        audit("installed", version=TARGET, image=release.image_sha256)
        return f"CostFlow 已升级到 {TARGET}。"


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
            result = upgrade(root, lambda s: events.put(("status", s)), audit, cancel, Release.bundled())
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

