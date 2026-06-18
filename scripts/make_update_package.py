"""发布一个自动更新包: 从 dist 打出「只含代码(exe + _internal)」的 zip + manifest.json。

owner 把这两个产物放到**你现有的服务器**(腾讯云轻量, 静态目录或 admin_service 暴露即可), 再把软件
里 ``update.manifest_url`` 指向 manifest.json 的地址 → 用户开软件就会收到「发现新版, 是否更新」,
一键下载**只换代码**(几十 MB), **不重下 1GB 翻译模型、不动用户数据**。

用法:
  python scripts/make_update_package.py <version> [dist_dir] [out_dir] \
      --url https://你的服务器/costflow/CostFlow-<version>.zip [--min 2.0.0] [--notes "修了X"]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import zipfile

#: 更新包**只**含这些代码件; 显式排除模型/自检产物/用户数据。
PACKAGE_EXCLUDE_TOP = {"translation_model", "_selftest.txt"}
INTERNAL = "_internal"


def _sha256(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def build_package(
    version: str,
    dist_dir: str = os.path.join("dist", "CostFlow"),
    out_dir: str = "release_out",
    *,
    url: str = "",
    min_supported: str = "",
    notes: str = "",
    exe_name: str = "CostFlow.exe",
) -> dict:
    """打更新包 zip + 写 manifest.json。返回 manifest dict。

    zip 内放 ``<exe>`` 与 ``_internal/``(代码), **不放** translation_model / 用户数据。
    """
    if not os.path.isdir(dist_dir):
        raise FileNotFoundError(f"dist 目录不存在: {dist_dir}")
    internal = os.path.join(dist_dir, INTERNAL)
    exe_path = os.path.join(dist_dir, exe_name)
    if not os.path.isdir(internal):
        raise FileNotFoundError(f"缺 {INTERNAL}: {internal}")
    if not os.path.isfile(exe_path):
        raise FileNotFoundError(f"缺 exe: {exe_path}")

    os.makedirs(out_dir, exist_ok=True)
    zip_name = f"CostFlow-{version}.zip"
    zip_path = os.path.join(out_dir, zip_name)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(exe_path, exe_name)
        for root, _dirs, files in os.walk(internal):
            for fn in files:
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, dist_dir)  # 保留 _internal/ 前缀
                z.write(full, rel)

    sha = _sha256(zip_path)
    manifest = {
        "latest_version": version,
        "url": url or f"REPLACE_WITH_DOWNLOAD_URL/{zip_name}",
        "sha256": sha,
        "min_supported_version": min_supported,
        "notes": notes,
    }
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="打 CostFlow 自动更新包(代码 zip + manifest.json)")
    ap.add_argument("version")
    ap.add_argument("dist_dir", nargs="?", default=os.path.join("dist", "CostFlow"))
    ap.add_argument("out_dir", nargs="?", default="release_out")
    ap.add_argument("--url", default="", help="manifest 里的 zip 下载地址(放服务器后的真实 URL)")
    ap.add_argument("--min", dest="min_supported", default="", help="最低可编辑版本(低于则只读)")
    ap.add_argument("--notes", default="", help="更新说明(用户会看到)")
    a = ap.parse_args()
    m = build_package(
        a.version,
        a.dist_dir,
        a.out_dir,
        url=a.url,
        min_supported=a.min_supported,
        notes=a.notes,
    )
    zip_path = os.path.join(a.out_dir, f"CostFlow-{a.version}.zip")
    size = os.path.getsize(zip_path)
    print(f"[ok] 更新包: {zip_path}  ({size:,} B  sha256={m['sha256'][:16]}…)")
    print(f"[ok] 清单:   {os.path.join(a.out_dir, 'manifest.json')}")
    print("下一步(owner):")
    print(f"  1) 把 {os.path.basename(zip_path)} 和 manifest.json 上传到你的服务器静态目录;")
    print("  2) 把 manifest.json 里的 url 改成 zip 的真实下载地址(若没用 --url 指定);")
    print("  3) 在软件「检查更新…」里把 update.manifest_url 设成 manifest.json 的地址。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
