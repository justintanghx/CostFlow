"""一条命令发布一个版本到 COS —— 打更新包 + (可选)重建 + 上传 COS + 给出 manifest 地址。

owner 2026-06-18: 「以后修复 bug / 更新直接自动上传到云端，或你来上传」。本脚本把发布做成一条命令:
  打更新包(只含代码) → 用 coscmd 传到 COS → 客户端开软件即收到「发现新版, 是否更新」。

**密钥不进本脚本/不进库**: 用 ``coscmd config`` 一次性把 CAM 受限子密钥存到 ``~/.cos.conf``(本机),
本脚本只调用 coscmd 上传, 自己只读 bucket/region(非密钥, 用于拼下载地址)。

一次性准备(owner, 约 3 分钟):
  1. 腾讯云 CAM 建「只能传更新包」的受限子用户, 得到 SecretId/SecretKey(见 docs/BUILD_EXE §3)。
  2. pip install coscmd ; coscmd config -a <SecretId> -s <SecretKey> -b <桶名-APPID> -r <地域>
以后每次发布:
  python scripts/release_to_cos.py 2.1.0 --notes "修了X" [--rebuild] [--with-installer]
"""

from __future__ import annotations

import argparse
import configparser
import os
import subprocess
import sys

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _SCRIPTS_DIR)  # 同目录 import make_update_package
# ★仓库根也要在 path 上, 否则 `from costflow import __version__`(版本锚定)会 ModuleNotFoundError。
sys.path.insert(0, os.path.dirname(_SCRIPTS_DIR))
import make_update_package as mup  # noqa: E402

DIST = os.path.join("dist", "CostFlow")
OUT = "release_out"
PREFIX = "costflow"  # COS 上的目录


def _cos_conf() -> dict:
    """读 coscmd 的 ~/.cos.conf 取 bucket/region(拼下载地址用; 不读密钥)。"""
    path = os.path.join(os.path.expanduser("~"), ".cos.conf")
    if not os.path.isfile(path):
        return {}
    cp = configparser.ConfigParser()
    try:
        cp.read(path, encoding="utf-8")
        sec = cp["common"] if cp.has_section("common") else {}
        return {"bucket": sec.get("bucket", ""), "region": sec.get("region", "")}
    except Exception:
        return {}


def resolve_bucket_region(args) -> tuple[str, str]:
    conf = _cos_conf()
    bucket = args.bucket or os.environ.get("COS_BUCKET") or conf.get("bucket", "")
    region = args.region or os.environ.get("COS_REGION") or conf.get("region", "")
    return bucket, region


def download_url(bucket: str, region: str, name: str) -> str:
    return f"https://{bucket}.cos.{region}.myqcloud.com/{PREFIX}/{name}"


def coscmd_exe() -> str:
    """解析 coscmd 可执行(很多机器它在 Python 的 Scripts 目录、不在 PATH 上)。"""
    import shutil
    import sysconfig

    found = shutil.which("coscmd")
    if found:
        return found
    scripts = sysconfig.get_path("scripts") or ""
    cand = os.path.join(scripts, "coscmd.exe" if os.name == "nt" else "coscmd")
    return cand if os.path.isfile(cand) else "coscmd"


def run(cmd: list[str]) -> int:
    print("  $", " ".join(cmd))
    return subprocess.call(cmd)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="一条命令发布到 COS")
    ap.add_argument(
        "version",
        nargs="?",
        default=None,
        help="发布版本号; 省略=自动用 costflow.__version__(推荐, 单一版本源)。传了须与之一致, 否则报错。",
    )
    ap.add_argument("--notes", default="")
    ap.add_argument("--min", dest="min_supported", default="")
    ap.add_argument("--bucket", default="", help="桶名-APPID(默认读 ~/.cos.conf 或 COS_BUCKET)")
    ap.add_argument(
        "--region", default="", help="地域如 ap-shanghai(默认读 ~/.cos.conf 或 COS_REGION)"
    )
    # ★对抗审查(2026-06-23): 默认就重建, 避免「改了源码版本号但用陈旧 dist 打包」。dist 现已带版本
    # 指纹(make_update_package 读它对齐 manifest), 即便用陈旧 dist 也不会无限弹更新; 但默认重建确保
    # 发布的是当前源码。明确要用现有 dist(已自己构建好)才传 --no-rebuild。
    ap.add_argument("--rebuild", dest="rebuild", action="store_true", help="(默认即重建, 保留兼容)")
    ap.add_argument(
        "--no-rebuild",
        dest="rebuild",
        action="store_false",
        help="跳过重建, 直接用现有 dist 打包(确保 dist 已是当前源码构建)",
    )
    ap.set_defaults(rebuild=True)
    ap.add_argument(
        "--with-installer", action="store_true", help="同时上传 setup.exe(给新用户下载)"
    )
    ap.add_argument("--dry-run", action="store_true", help="只打包不上传(本地验证)")
    a = ap.parse_args(argv[1:])

    bucket, region = resolve_bucket_region(a)
    if not bucket or not region:
        print(
            "[x] 缺 bucket/region。先 `coscmd config -b <桶名-APPID> -r <地域> ...` 或传 --bucket/--region。"
        )
        return 1

    # ★版本号单一锚定到 costflow.__version__(根治「更新后还弹更新」, 见 docs/BUILD_EXE.md):
    # 不传 version 就自动用它; 传了必须一致, 否则 build_package 会报错中止。下面 zip/url/setup
    # 全用解析后的版本, 保证 manifest.latest_version、下载地址、安装包名三者与二进制内版本一致。
    from costflow import __version__ as _baked

    version = (a.version or "").strip() or _baked
    if version != _baked:
        print(
            f"[x] 版本不一致: 你传的 {version!r} ≠ 代码 costflow.__version__={_baked!r}。\n"
            f"    请先把 costflow/__init__.py 的 __version__ 改成 {version} 再构建, 或不传(自动用 {_baked})。"
        )
        return 1
    a.version = version

    zip_name = f"CostFlow-{version}.zip"
    url = download_url(bucket, region, zip_name)
    print(f"版本 {version} (= costflow.__version__) → 下载地址 {url}")

    if a.rebuild:
        print("== 重建 EXE + 模型 + 引擎 ==")
        if run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "CostFlow.spec",
                "--noconfirm",
                "--log-level",
                "WARN",
            ]
        ):
            return 2
        if run(
            [
                sys.executable,
                "scripts/bundle_translation_model.py",
                os.path.join(DIST, "translation_model"),
            ]
        ):
            return 2
        if run([sys.executable, "scripts/bundle_ollama.py", os.path.join(DIST, "ollama_runtime")]):
            return 2

    print("== 打更新包 + manifest ==")
    mup.build_package(a.version, DIST, OUT, url=url, min_supported=a.min_supported, notes=a.notes)
    zip_path = os.path.join(OUT, zip_name)
    manifest_path = os.path.join(OUT, "manifest.json")

    if a.dry_run:
        print("[dry-run] 已打包, 跳过上传。")
        print(f"[dry-run] manifest 将在: {download_url(bucket, region, 'manifest.json')}")
        return 0

    cos = coscmd_exe()
    print("== 上传 COS ==")
    # manifest 最后传(先有包再有清单, 避免客户端拿到清单却下不到包)。
    if run([cos, "upload", zip_path, f"/{PREFIX}/"]):
        print("[x] 更新包上传失败(确认已 coscmd config)。")
        return 3
    if a.with_installer:
        setup = os.path.join(OUT, f"CostFlow_X-Setup-{a.version}.exe")
        if os.path.isfile(setup):
            run([cos, "upload", setup, f"/{PREFIX}/"])
    # ★每次发版必传 fix_update.cmd 救援工具(2026-06-24 深度研究): 旧客户端(<2.1.8)的更新器有四个
    # 已确认缺陷叠加, 自更新无法可靠完成 → owner 把这个救援 cmd 链接发给用户, 双击即跳过 app 自身更新
    # 路径直接换码到最新版。如果忘了传, 链接 404, 用户没出路。这里钉死自动化, 漏传不可能。
    fix_cmd = os.path.join("scripts", "fix_update.cmd")
    if os.path.isfile(fix_cmd):
        # 加 no-cache 头: 救援脚本会随 fix_update.cmd 升级(新版指向新 ZIP), 别让代理缓存。
        run(
            [
                cos,
                "upload",
                "-H",
                "Cache-Control: no-cache, no-store, max-age=0",
                fix_cmd,
                f"/{PREFIX}/",
            ]
        )
    # ★manifest 必须带 Cache-Control: no-cache(owner 报障 2026-06-23: 旧版机器经缓存代理拿到陈旧
    # manifest → 永远检测不到新版)。manifest 无此头时公司代理会按 Last-Modified 启发式缓存它。-H 让
    # 每次发版的 manifest 对象都带 no-cache, 代理/客户端都不缓存它。(zip 是版本化不变文件, 不加=可缓存, 反而好。)
    if run(
        [
            cos,
            "upload",
            "-H",
            "Cache-Control: no-cache, no-store, max-age=0",
            manifest_path,
            f"/{PREFIX}/",
        ]
    ):
        print("[x] 清单上传失败。")
        return 3

    print(
        f"[ok] 发布完成。清单地址(填进软件「检查更新…」): {download_url(bucket, region, 'manifest.json')}"
    )
    print("     用户开软件即后台检查、有新版弹「是否立即更新」。")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main(sys.argv))
