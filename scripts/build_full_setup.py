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
    python scripts/build_full_setup.py 2.2.3 \\
        --cert-thumbprint <Windows CurrentUser\\My certificate thumbprint> \\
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
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\7z.exe"),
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


def find_signtool() -> str | None:
    """找 signtool.exe. 优先 vpk 自带的(无需装 Windows SDK), 再退 Windows Kits。"""
    import glob

    patterns = [
        os.path.expandvars(
            r"%USERPROFILE%\.dotnet\tools\.store\vpk\*\vpk\*\vendor\signing\signtool.exe"
        ),
        r"C:\Program Files (x86)\Windows Kits\10\bin\*\x64\signtool.exe",
        r"C:\Program Files\Windows Kits\10\bin\*\x64\signtool.exe",
    ]
    for pat in patterns:
        hits = sorted(glob.glob(pat), reverse=True)
        if hits:
            return hits[0]
    return None


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="构建 CostFlow Full Setup 引导器")
    ap.add_argument("version", help="发布版本号 (e.g., 2.1.12)")
    ap.add_argument("--velopack-setup", required=True, help="Velopack 产物 Setup.exe 路径")
    ap.add_argument("--ca-cer", required=True, help="自签 CA 公钥 costflow_ca.cer 路径")
    ap.add_argument(
        "--bundle-dir", default="", help="含 translation_model + ollama_runtime 的目录 (--no-bundle 时不需要)"
    )
    ap.add_argument(
        "--installer-iss", default="installer/CostFlow-Full-Setup.iss", help="Inno Setup 配置"
    )
    ap.add_argument("--output-dir", default="release_out", help="产物输出目录")
    ap.add_argument(
        "--staging-dir",
        default="",
        help="可选: 仓库外 Full Setup 中间目录；提供时复制 installer 配置后构建",
    )
    ap.add_argument("--pfx", default="", help="可选: 签产物 .exe 的 pfx 路径")
    ap.add_argument("--pfx-password", default="", help="可选: pfx 密码")
    ap.add_argument(
        "--cert-thumbprint",
        default="",
        help="可选: 用 Windows CurrentUser\\My 证书库中的 SHA1 thumbprint 签名",
    )
    ap.add_argument("--skip-bundle", action="store_true", help="跳过打 bundles.7z (复用上次的)")
    ap.add_argument(
        "--no-bundle", action="store_true",
        help="精简迁移包: 完全不打包/不内嵌大文件 (老用户从本地老 Inno 目录就地复制); 配 installer/CostFlow-Migrate-Setup.iss",
    )
    args = ap.parse_args(argv[1:])
    cert_thumbprint = "".join(str(args.cert_thumbprint or "").split()).upper()
    if cert_thumbprint and (
        len(cert_thumbprint) != 40
        or any(character not in "0123456789ABCDEF" for character in cert_thumbprint)
    ):
        print("[ERROR] --cert-thumbprint 必须是 40 位十六进制 SHA1 thumbprint")
        return 2
    if cert_thumbprint and (args.pfx or args.pfx_password):
        print("[ERROR] 证书库签名与 PFX 签名参数不能同时使用")
        return 2
    if bool(args.pfx) != bool(args.pfx_password):
        print("[ERROR] --pfx 与 --pfx-password 必须同时提供")
        return 2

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

    ca_check = [
        "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", os.path.join(os.path.dirname(__file__), "Test-SigningCa.ps1"),
        "-CaCerPath", os.path.abspath(args.ca_cer),
        "-SignedFilePath", os.path.abspath(args.velopack_setup),
    ]
    if cert_thumbprint:
        ca_check.extend(["-SignerThumbprint", cert_thumbprint])
    if subprocess.call(ca_check) != 0:
        print("[ERROR] Bundled CA must match the signed installer; no packaging started.")
        return 2

    if not args.no_bundle and not os.path.isdir(args.bundle_dir):
        print(f"[ERROR] bundle dir 找不到: {args.bundle_dir}")
        return 2

    # ============================================================================
    # Step 1: 把 bundles 打包成 bundles.7z (compressed ~1.1GB)
    # ============================================================================
    installer_iss = os.path.abspath(args.installer_iss)
    if not os.path.isfile(installer_iss):
        print(f"[ERROR] Inno Setup 配置找不到: {installer_iss}")
        return 2
    if args.staging_dir:
        staging_root = os.path.abspath(args.staging_dir)
        staged_installer_dir = os.path.join(staging_root, "installer")
        os.makedirs(staged_installer_dir, exist_ok=True)
        staged_installer_iss = os.path.join(
            staged_installer_dir,
            os.path.basename(installer_iss),
        )
        shutil.copy2(installer_iss, staged_installer_iss)
        installer_iss = staged_installer_iss
        dist_full = os.path.join(staging_root, "dist_full")
    else:
        dist_full = os.path.abspath("dist_full")
    os.makedirs(dist_full, exist_ok=True)
    bundles_7z = os.path.join(dist_full, "bundles.7z")

    if args.no_bundle:
        # 精简迁移包: 不打包大文件(老用户从老 Inno 目录就地复制)。清掉可能残留的旧 bundles.7z,
        # 免得被上次 Full Setup 留下的 1.1GB 误打进精简包。
        if os.path.isfile(bundles_7z):
            os.remove(bundles_7z)
        print("[1/3] SKIP bundles 完全不打包 (精简迁移包, 大文件从老 Inno 就地复制)")
    elif not args.skip_bundle:
        # ★统一用 tar (不用真 7z 格式): .iss 解压器是 `tar -xf`, Win 自带 tar 解不了 7z 容器 →
        # 若这里产真 7z 而用户机 tar 解 → 静默空解压(翻译模型没装上)。tar 是 Win10 1803+ 内置,
        # 无需装 7-Zip。命名仍叫 bundles.7z 只为对齐 .iss 的 [Files] Source。ISCC lzma2/ultra 会压最终包。
        print(f"[1/3] tar packing bundles: {args.bundle_dir} → bundles.7z (tar 格式, ~1.1GB, 2-3 min)")
        if os.path.isfile(bundles_7z):
            os.remove(bundles_7z)
        rc = subprocess.call(["tar", "-cf", bundles_7z, "."], cwd=args.bundle_dir)
        if rc != 0:
            print(f"[ERROR] tar 打包失败 rc={rc}")
            return 3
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
    print(f"[3/3] ISCC 编译 {installer_iss}")
    output_dir = os.path.abspath(args.output_dir)
    os.makedirs(output_dir, exist_ok=True)
    iscc_args = [
        iscc_path,
        f"/dMyAppVersion={args.version}",
        f"/dOutputDir={output_dir}",
        installer_iss,
    ]
    # ★不再用 ISCC 内联 /Ssigntool(需 .iss SignTool= 指令配合 + 易静默失败), 改为构建后 signtool 直接补签。
    print("  $", " ".join(iscc_args))
    rc = subprocess.call(iscc_args)
    if rc != 0:
        print(f"[ERROR] ISCC 失败 rc={rc}")
        return 4

    # ★产物名按 installer-iss 决定(不能"两个都找取第一个": 构建 Migrate 时 release_out 里 Full
    #   也在 → 会误挑 Full 去重签那 1.2GB 包, 既慢又把 Migrate 漏签 = 真发生过的 bug)。
    if "Migrate" in os.path.basename(installer_iss):
        setup_exe = os.path.join(output_dir, f"CostFlow-Migrate-Setup-{args.version}.exe")
    else:
        setup_exe = os.path.join(output_dir, f"CostFlow-Full-Setup-{args.version}.exe")
    if not os.path.isfile(setup_exe):
        print(f"[WARN] ISCC 完成但产物找不到: {setup_exe}")
        return 0
    print(f"[ok] 安装器 → {setup_exe} ({os.path.getsize(setup_exe) // (1 << 20)} MB)")

    # 构建后签名。2.2.3 正式发布只使用 Windows 证书库 thumbprint；
    # PFX 分支仅保留给历史 2.2.2 回滚构建。
    if cert_thumbprint or (args.pfx and args.pfx_password):
        signtool = find_signtool()
        if not signtool:
            print("[ERROR] signtool.exe 找不到(vpk vendor / Windows SDK 都没有) → 无法签名, 中止。")
            return 5
        # ★时间戳服务器加备用 + 重试: digicert 连签多个文件后会瞬时限流/不可达(真发生过),
        #   轮换备用服务器直到成功, 避免整个 build 因一次时间戳抖动失败。
        timestamp_servers = [
            "http://timestamp.digicert.com",
            "http://timestamp.sectigo.com",
            "http://time.certum.pl",
        ]
        src = 1
        for ts in timestamp_servers:
            if cert_thumbprint:
                sign_cmd = [
                    signtool,
                    "sign",
                    "/sha1",
                    cert_thumbprint,
                    "/fd",
                    "sha256",
                    "/td",
                    "sha256",
                    "/tr",
                    ts,
                    setup_exe,
                ]
                print(
                    f"  $ {signtool} sign /sha1 {cert_thumbprint} "
                    f"/fd sha256 /td sha256 /tr {ts} {setup_exe}"
                )
            else:
                sign_cmd = [
                    signtool,
                    "sign",
                    "/a",
                    "/fd",
                    "sha256",
                    "/td",
                    "sha256",
                    "/tr",
                    ts,
                    "/f",
                    args.pfx,
                    "/p",
                    args.pfx_password,
                    setup_exe,
                ]
                print(
                    f"  $ {signtool} sign /a /fd sha256 /td sha256 "
                    f"/tr {ts} /f <pfx> /p *** {setup_exe}"
                )
            src = subprocess.call(sign_cmd)
            if src == 0:
                break
            print(f"[WARN] 时间戳 {ts} 签名失败 rc={src}, 试下一个服务器")
        if src != 0:
            print(f"[ERROR] signtool 签名失败(所有时间戳服务器都不可达) rc={src}")
            return 6
        # 用完成签名的同一 signtool 验证，避免大文件签名后的 PowerShell
        # certificate provider 瞬时返回空 signer。
        verify_cmd = [signtool, "verify", "/pa", "/all", setup_exe]
        print(f"  $ {signtool} verify /pa /all {setup_exe}")
        verify_result = subprocess.run(
            verify_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if verify_result.returncode != 0:
            detail = (verify_result.stdout + verify_result.stderr).strip()
            print(
                f"[ERROR] 签名后 signtool 校验失败 rc={verify_result.returncode}: {detail!r} → 中止。"
            )
            return 7
        print("[ok] signtool verify /pa /all 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
