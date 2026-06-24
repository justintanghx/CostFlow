"""一键构建 CostFlow Full Setup (Inno Setup 包装 Velopack Setup + bundles + 自签 CA + InstallCert).

# 大白话
新用户拿这个 ~1.4GB 的 Full Setup .exe, 双击就能离线装好 CostFlow:
1. UAC 弹一次 (admin 装 CA 需要)
2. PowerShell 跑 InstallCert.ps1, 装 CostFlow Internal CA 到 LocalMachine\\TrustedPublisher + Root
3. 解压 bundles.7z 到 %APPDATA%\\CostFlow\\bundles\\ (translation_model + ollama_runtime)
4. 调内嵌的 Velopack Setup.exe 静默装代码到 %LOCALAPPDATA%\\CostFlow\\app-x.y.z\\
5. 启动 CostFlow

老用户照常用 Velopack 增量更新 (~5-20MB delta), 不需要重下 Full Setup.
Full Setup 只在 bundles 或 CA 更新时才需要重建.

用法:
    python scripts/build_full_setup.py 2.1.12 \\
        --pfx C:\\CostFlowSigningCerts\\code-signing.pfx \\
        --pfx-password <password> \\
        --ca-cer C:\\CostFlowSigningCerts\\costflow_ca.cer \\
        --bundle-dir dist/CostFlow_bundles  # 已含 translation_model + ollama_runtime

产物:
    release_out/CostFlow-Full-Setup-x.y.z.exe (~1.4GB)
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

ISCC_CANDIDATES = [
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"),
    os.path.expandvars(r"%ProgramFiles%\Inno Setup 6\ISCC.exe"),
    r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
]
SEVENZIP_CANDIDATES = [
    os.path.expandvars(r"%ProgramFiles%\7-Zip\7z.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\7-Zip\7z.exe"),
]


def find_iscc() -> str | None:
    for p in ISCC_CANDIDATES:
        if os.path.isfile(p):
            return p
    return None


def find_7z() -> str | None:
    for p in SEVENZIP_CANDIDATES:
        if os.path.isfile(p):
            return p
    return None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="构建 CostFlow Full Setup 引导器")
    ap.add_argument("version", help="发布版本号 (e.g., 2.1.12)")
    ap.add_argument("--velopack-setup", required=True, help="Velopack 产物 Setup.exe 路径")
    ap.add_argument("--ca-cer", required=True, help="自签 CA 公钥 costflow_ca.cer 路径")
    ap.add_argument(
        "--bundle-dir", required=True, help="含 translation_model + ollama_runtime 的目录"
    )
    ap.add_argument(
        "--installer-iss", default="installer/CostFlow-Full-Setup.iss", help="Inno Setup 配置"
    )
    ap.add_argument("--output-dir", default="release_out", help="产物输出目录")
    ap.add_argument("--pfx", default="", help="可选: 签产物 .exe 的 pfx 路径")
    ap.add_argument("--pfx-password", default="", help="可选: pfx 密码")
    ap.add_argument("--skip-bundle", action="store_true", help="跳过打 bundles.7z (复用上次的)")
    args = ap.parse_args(argv[1:])

    iscc_path = find_iscc()
    if not iscc_path:
        print("[ERROR] ISCC.exe 找不到. 已查这些路径:")
        for p in ISCC_CANDIDATES:
            print(f"        {p}")
        print("        winget install JRSoftware.InnoSetup")
        return 2

    if not os.path.isfile(args.velopack_setup):
        print(f"[ERROR] Velopack Setup.exe 找不到: {args.velopack_setup}")
        return 2

    if not os.path.isfile(args.ca_cer):
        print(f"[ERROR] CA cer 找不到: {args.ca_cer}")
        print("        先跑 scripts/gen_signing_cert.ps1 生成")
        return 2

    if not os.path.isdir(args.bundle_dir):
        print(f"[ERROR] bundle dir 找不到: {args.bundle_dir}")
        return 2

    # ============================================================================
    # Step 1: 把 bundles 打包成 bundles.7z (compressed ~1.1GB)
    # ============================================================================
    dist_full = os.path.abspath("dist_full")
    os.makedirs(dist_full, exist_ok=True)
    bundles_7z = os.path.join(dist_full, "bundles.7z")

    if not args.skip_bundle:
        sz = find_7z()
        if sz:
            print(f"[1/3] 7z packing bundles: {args.bundle_dir} → bundles.7z (~1.1GB, 5-15 min)")
            if os.path.isfile(bundles_7z):
                os.remove(bundles_7z)
            rc = subprocess.call([sz, "a", "-t7z", "-mx=5", bundles_7z, "*"], cwd=args.bundle_dir)
            if rc != 0:
                print(f"[ERROR] 7z 打包失败 rc={rc}")
                return 3
        else:
            print("[1/3] 7z 没装, 退而求 tar (产物会大一些)")
            # 用 Win 自带 tar (不带压缩)
            tar_path = os.path.join(dist_full, "bundles.tar")
            if os.path.isfile(tar_path):
                os.remove(tar_path)
            rc = subprocess.call(["tar", "-cf", tar_path, "."], cwd=args.bundle_dir)
            if rc != 0:
                print(f"[ERROR] tar 打包失败 rc={rc}")
                return 3
            # 重命名让 ISS 找得到
            shutil.move(tar_path, bundles_7z)
    else:
        if not os.path.isfile(bundles_7z):
            print(f"[ERROR] --skip-bundle 但 {bundles_7z} 不存在")
            return 2
        print(
            f"[1/3] SKIP bundles (复用 {bundles_7z}, {os.path.getsize(bundles_7z) // (1 << 20)} MB)"
        )

    # ============================================================================
    # Step 2: 拷其它素材到 dist_full/
    # ============================================================================
    print("[2/3] 拷素材到 dist_full/")
    shutil.copy2(args.velopack_setup, os.path.join(dist_full, "CostFlow-Setup.exe"))
    shutil.copy2(args.ca_cer, os.path.join(dist_full, "costflow_ca.cer"))
    install_cert_src = os.path.join(
        os.path.dirname(__file__), "..", "velopack_poc", "InstallCert.ps1"
    )
    if os.path.isfile(install_cert_src):
        shutil.copy2(install_cert_src, os.path.join(dist_full, "InstallCert.ps1"))
    else:
        print(f"[WARN] InstallCert.ps1 没找到: {install_cert_src}")

    # ============================================================================
    # Step 3: ISCC 编译 Full Setup
    # ============================================================================
    print(f"[3/3] ISCC 编译 {args.installer_iss}")
    output_dir = os.path.abspath(args.output_dir)
    os.makedirs(output_dir, exist_ok=True)
    iscc_args = [
        iscc_path,
        f"/dMyAppVersion={args.version}",
        f"/dOutputDir={output_dir}",
        os.path.abspath(args.installer_iss),
    ]
    if args.pfx and args.pfx_password:
        iscc_args.append(
            f'/Ssigntool=signtool.exe sign /f "{args.pfx}" /p "{args.pfx_password}" /td sha256 /fd sha256 /tr http://timestamp.digicert.com $f'
        )
    print("  $", " ".join(iscc_args))
    rc = subprocess.call(iscc_args)
    if rc != 0:
        print(f"[ERROR] ISCC 失败 rc={rc}")
        return 4

    setup_exe = os.path.join(output_dir, f"CostFlow-Full-Setup-{args.version}.exe")
    if os.path.isfile(setup_exe):
        size_mb = os.path.getsize(setup_exe) // (1 << 20)
        print(f"[ok] Full Setup → {setup_exe} ({size_mb} MB)")
    else:
        print(f"[WARN] ISCC 完成但 {setup_exe} 找不到 (检查 OutputBaseFilename)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
