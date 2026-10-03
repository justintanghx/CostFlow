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
from pathlib import Path

#: 更新包**只**含这些代码件; 显式排除模型/自检产物/用户数据。
PACKAGE_EXCLUDE_TOP = {"translation_model", "ollama_runtime", "_selftest.txt"}
INTERNAL = "_internal"


def _sha256(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _source_version() -> str:
    """读源码树的 ``costflow.__version__``。取不到返回空串。"""
    try:
        from costflow import __version__ as v

        return str(v).strip()
    except Exception:
        return ""


def _dist_baked_version(dist_dir: str) -> str:
    """读 dist 里构建时落的版本指纹 = **该 dist 实际烤进的版本**(权威, 见 CostFlow.spec)。

    ★对抗审查(2026-06-23): 只看源码树 __version__ 不够——若 dist 是用别的源码构建的(改了源码版本
    号但忘了重建 dist), 源码版本 ≠ 包内二进制版本, manifest 仍会与包脱钩 → 无限弹更新。改为优先读
    dist 内的 ``_internal/_baked_version.txt``(构建时由 spec 写入), 它才是用户更新后实际运行的版本。
    找不到(老 dist 无指纹)返回空串, 调用方退回源码版本并告警。"""
    stamp = os.path.join(dist_dir, INTERNAL, "_baked_version.txt")
    try:
        with open(stamp, encoding="utf-8") as fh:
            return fh.read().strip()
    except Exception:
        return ""


def build_package(
    version: str | None = None,
    dist_dir: str = os.path.join("dist", "CostFlow"),
    out_dir: str = "release_out",
    *,
    url: str = "",
    min_supported: str = "",
    notes: str = "",
    exe_name: str = "CostFlow.exe",
    exclusive: bool = False,
) -> dict:
    """打更新包 zip + 写 manifest.json。返回 manifest dict。

    zip 内放 ``<exe>`` 与 ``_internal/``(代码), **不放** translation_model / 用户数据。

    ★更新 bug 根治(owner 2026-06-23 报障「点了更新重启后还弹更新」): manifest 的
    ``latest_version`` **必须等于 dist 包内二进制实际烤进的版本**。否则——比如 manifest 写 2.1.3 但
    包里代码其实是 2.1.2——用户更新后装好的版本号永远追不上 manifest → ``is_newer`` 恒真 → **无限弹
    更新**。版本号锚定到 **dist 的版本指纹**(``_internal/_baked_version.txt``, 构建时由 spec 写入)
    = 用户更新后实际运行的版本; 退一步才用源码树 __version__(并告警)。不传 version 就自动用它;
    传了就必须与它一致, 否则**立即报错**, 杜绝人手填错或 dist 陈旧造成的版本脱钩。
    """
    if not os.path.isdir(dist_dir):
        raise FileNotFoundError(f"dist 目录不存在: {dist_dir}")
    # 权威版本 = dist 实际烤进的版本(指纹文件); 没有指纹(老 dist)才退回源码树版本并告警。
    dist_ver = _dist_baked_version(dist_dir)
    src_ver = _source_version()
    authoritative = dist_ver or src_ver
    if not dist_ver:
        print(
            f"[警告] dist 内无版本指纹({INTERNAL}/_baked_version.txt), 退回源码树 __version__"
            f"={src_ver!r}。若这个 dist 不是用当前源码构建的, manifest 版本可能与包内二进制不符"
            " → 仍会无限弹更新。强烈建议先重建 dist 再打包。"
        )
    if version is None or str(version).strip() == "":
        if not authoritative:
            raise SystemExit("[版本] 既无 dist 指纹也读不到源码 __version__, 请显式传 version。")
        version = authoritative
    else:
        version = str(version).strip()
        if authoritative and version != authoritative:
            label = "dist 实际烤进的版本" if dist_ver else "源码树 __version__"
            raise SystemExit(
                f"[版本不一致] 你传的版本 {version!r} ≠ {label}={authoritative!r}。\n"
                "manifest 的 latest_version 必须等于包内二进制实际版本, 否则用户更新后装好的版本号\n"
                "永远追不上 manifest → 无限弹更新。请先把 __version__ 改对并重新构建 dist, 或不传\n"
                f"version(自动用 {authoritative})。"
            )
    internal = os.path.join(dist_dir, INTERNAL)
    exe_path = os.path.join(dist_dir, exe_name)
    if not os.path.isdir(internal):
        raise FileNotFoundError(f"缺 {INTERNAL}: {internal}")
    if not os.path.isfile(exe_path):
        raise FileNotFoundError(f"缺 exe: {exe_path}")

    os.makedirs(out_dir, exist_ok=not exclusive)
    zip_name = f"CostFlow-{version}.zip"
    zip_path = os.path.join(out_dir, zip_name)
    with zipfile.ZipFile(zip_path, "x" if exclusive else "w", zipfile.ZIP_DEFLATED) as z:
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
    with open(os.path.join(out_dir, "manifest.json"), "x" if exclusive else "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    return manifest


def build_prepared_package(handoff: Path, handoff_sha256: str, dist_dir: str, out_dir: str,
                           *, url: str = "", min_supported: str = "", notes: str = "",
                           expected_version: str | None = None) -> dict:
    """Package previously signed bytes after cleanup, without a key or rebuild.

    The team prepares one hash-selected public handoff. Every receipt is checked
    through the retained signing verifier. This creates local code-update assets,
    never grants native or complete Setup/release qualification.
    """
    try:
        from scripts import release_signing_preflight as signing
    except ModuleNotFoundError:
        import release_signing_preflight as signing
    context = signing._json(handoff, handoff_sha256)
    signing._require(set(context) == {"schema", "policy", "unsigned", "readback", "result",
                                     "source_archive", "approval_sha256"}
                     and context["schema"] == "costflow.prepared_package_handoff.v1",
                     "Prepared packaging handoff differs")
    loaded = {}
    for name in ("policy", "unsigned", "readback", "result", "source_archive"):
        item = context[name]
        signing._require(isinstance(item, dict) and set(item) == {"path", "sha256"}
                         and isinstance(item["path"], str) and Path(item["path"]).is_absolute(),
                         "Explicit public packaging input required")
        if name != "source_archive":
            loaded[name] = signing._json(Path(item["path"]), item["sha256"])
    policy, unsigned, readback, result = [loaded[name] for name in
                                        ("policy", "unsigned", "readback", "result")]
    archive = Path(context["source_archive"]["path"])
    signing._ordinary(archive)
    signing._require(0 < archive.stat().st_size <= signing.MAX_BYTES, "Source archive size differs")
    signing._require(signing._hex(context["source_archive"]["sha256"])
                     and signing._same(unsigned["source_archive"], {
                         "bytes": archive.stat().st_size,
                         "sha256": context["source_archive"]["sha256"]})
                     and signing._sha256(archive) == context["source_archive"]["sha256"],
                     "Prepared packaging source archive differs")
    signing.verify_source_archive(policy, archive)
    root = Path(dist_dir)
    def check_signed():
        signing.verify_publication(policy, readback, root, unsigned,
                                   context["unsigned"]["sha256"], result,
                                   context["approval_sha256"], context["readback"]["sha256"])
    check_signed()
    signing._require(all(row["path"] == "CostFlow.exe" or row["path"].startswith("_internal/")
                         for row in readback["files"]), "Code package would omit approved signed files")
    version = policy["source"]["release_version"]
    signing._require(not expected_version or expected_version == version,
                     "Requested prepared version differs")
    signing._require(_dist_baked_version(dist_dir) == version,
                     "Prepared package requires the exact baked version; no source fallback")
    destination = Path(out_dir)
    signing._require(not any(path.is_symlink() or path.is_junction()
                     for path in (destination, *destination.parents))
                     and not destination.exists()
                     and not destination.resolve().is_relative_to(root.resolve()),
                     "New ordinary package output required")
    manifest = build_package(version, dist_dir, out_dir, url=url,
                             min_supported=min_supported, notes=notes, exclusive=True)
    packaged = signing.verify_packaged_tree(readback, destination / f"CostFlow-{version}.zip", "update")
    check_signed()
    proof = {"schema": "costflow.prepared_package_readback.v1", "source": policy["source"],
             "handoff_sha256": handoff_sha256,
             "bindings": {name: context[name]["sha256"] for name in loaded},
             "source_archive_sha256": context["source_archive"]["sha256"],
             "approval_sha256": context["approval_sha256"],
             "manifest_sha256": _sha256(str(destination / "manifest.json")), **packaged}
    with (destination / "package-readback.json").open("x", encoding="utf-8") as stream:
        json.dump(proof, stream, sort_keys=True, indent=2)
    return {**manifest, "prepared_package": proof}


def main() -> int:
    ap = argparse.ArgumentParser(description="打 CostFlow 自动更新包(代码 zip + manifest.json)")
    ap.add_argument(
        "version",
        nargs="?",
        default=None,
        help="发布版本号; 省略=自动用 costflow.__version__(推荐, 防写错)。传了则必须与之一致。",
    )
    ap.add_argument("dist_dir", nargs="?", default=os.path.join("dist", "CostFlow"))
    ap.add_argument("out_dir", nargs="?", default="release_out")
    ap.add_argument("--url", default="", help="manifest 里的 zip 下载地址(放服务器后的真实 URL)")
    ap.add_argument("--min", dest="min_supported", default="", help="最低可编辑版本(低于则只读)")
    ap.add_argument("--notes", default="", help="更新说明(用户会看到)")
    ap.add_argument("--prepared-handoff", type=Path, help="Team-prepared public signed-byte handoff")
    ap.add_argument("--prepared-handoff-sha256", help="Independently approved full handoff hash")
    a = ap.parse_args()
    if a.prepared_handoff or a.prepared_handoff_sha256:
        if not a.prepared_handoff or not a.prepared_handoff_sha256:
            ap.error("Prepared handoff path and SHA-256 are required together")
        try:
            result = build_prepared_package(a.prepared_handoff, a.prepared_handoff_sha256,
                                           a.dist_dir, a.out_dir, url=a.url,
                                           min_supported=a.min_supported, notes=a.notes,
                                           expected_version=a.version)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, zipfile.BadZipFile):
            print('{"error":"Prepared packaging rejected; no upload or release authorized"}')
            return 2
        print(json.dumps(result, sort_keys=True))
        return 0
    m = build_package(
        a.version,
        a.dist_dir,
        a.out_dir,
        url=a.url,
        min_supported=a.min_supported,
        notes=a.notes,
    )
    # ★用 build_package 实际解析出的版本(= __version__)命名/报告, 而非可能为 None 的入参。
    resolved_version = m["latest_version"]
    zip_path = os.path.join(a.out_dir, f"CostFlow-{resolved_version}.zip")
    size = os.path.getsize(zip_path)
    print(f"[ok] 版本:   {resolved_version}  (= costflow.__version__, 已与包内二进制对齐)")
    print(f"[ok] 更新包: {zip_path}  ({size:,} B  sha256={m['sha256'][:16]}…)")
    print(f"[ok] 清单:   {os.path.join(a.out_dir, 'manifest.json')}")
    print("下一步(owner):")
    print(f"  1) 把 {os.path.basename(zip_path)} 和 manifest.json 上传到你的服务器静态目录;")
    print("  2) 把 manifest.json 里的 url 改成 zip 的真实下载地址(若没用 --url 指定);")
    print("  3) 在软件「检查更新…」里把 update.manifest_url 设成 manifest.json 的地址。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
