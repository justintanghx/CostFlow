"""Build the signed CostFlow installer and CA bootstrap without model bundles."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ISCC_CANDIDATES = [
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"),
    os.path.expandvars(r"%ProgramFiles%\Inno Setup 6\ISCC.exe"),
    r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
]
def find_iscc() -> str | None:
    for p in ISCC_CANDIDATES:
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


def stage_public_inputs(staging: Path, installer: Path, setup: Path, ca: Path,
                        install_script: Path | None) -> Path:
    """Shared three-file layout; the controlled caller supplies a fresh root."""
    installer_dir, dist = staging / "installer", staging / "dist_full"
    installer_dir.mkdir(exist_ok=True)
    dist.mkdir(exist_ok=True)
    staged = installer_dir / installer.name
    shutil.copy2(installer, staged)
    for source, name in ((setup, "CostFlow-Setup.exe"), (ca, "costflow_ca.cer"),
                         (install_script, "InstallCert.ps1")):
        if source is not None:
            shutil.copy2(source, dist / name)
    return staged


def compiler_arguments(iscc, version, output, installer):
    """One version mapping for the legacy builder and disabled cloud import."""
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[1-9][0-9]*)?", version) is None:
        raise ValueError("Explicit numeric release or rc candidate version required")
    return [str(iscc), f"/dMyAppVersion={version}",
            f"/dMyAppNumericVersion={version.split('-')[0]}",
            f"/dOutputDir={Path(output).absolute()}", str(installer)]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="构建 CostFlow Full Setup 引导器")
    ap.add_argument("version", help="发布版本号 (e.g., 2.1.12)")
    ap.add_argument("--velopack-setup", required=True, help="Velopack 产物 Setup.exe 路径")
    ap.add_argument("--ca-cer", required=True, help="自签 CA 公钥 costflow_ca.cer 路径")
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
    args = ap.parse_args(argv[1:])
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[1-9][0-9]*)?", args.version) is None:
        print("[ERROR] Explicit numeric release or rc candidate version required")
        return 2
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
        print("        Obtain the approved existing public CA certificate; do not generate a replacement.")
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

    installer_iss = os.path.abspath(args.installer_iss)
    if not os.path.isfile(installer_iss):
        print(f"[ERROR] Inno Setup 配置找不到: {installer_iss}")
        return 2
    # ============================================================================
    # Step 2: 拷其它素材到 dist_full/
    # ============================================================================
    print("[2/3] 拷素材到 dist_full/")
    install_cert_src = os.path.join(
        os.path.dirname(__file__), "..", "velopack_poc", "InstallCert.ps1"
    )
    install_cert = Path(install_cert_src) if os.path.isfile(install_cert_src) else None
    if args.staging_dir:
        staging_root = Path(args.staging_dir).absolute()
        staging_root.mkdir(parents=True, exist_ok=True)
        installer_iss = str(stage_public_inputs(staging_root, Path(installer_iss),
                            Path(args.velopack_setup), Path(args.ca_cer), install_cert))
    else:
        dist_full = Path("dist_full").absolute()
        dist_full.mkdir(exist_ok=True)
        shutil.copy2(args.velopack_setup, dist_full / "CostFlow-Setup.exe")
        shutil.copy2(args.ca_cer, dist_full / "costflow_ca.cer")
        if install_cert is not None:
            shutil.copy2(install_cert, dist_full / "InstallCert.ps1")
    if install_cert is None:
        print(f"[WARN] InstallCert.ps1 没找到: {install_cert_src}")

    # ============================================================================
    # Step 3: ISCC 编译 Full Setup
    # ============================================================================
    print(f"[3/3] ISCC 编译 {installer_iss}")
    output_dir = os.path.abspath(args.output_dir)
    os.makedirs(output_dir, exist_ok=True)
    iscc_args = compiler_arguments(iscc_path, args.version, output_dir, installer_iss)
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
        print(f"[ERROR] ISCC 完成但产物找不到: {setup_exe}")
        return 5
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
        verify_cmd = [signtool, "verify", "/pa", "/all", "/tw", setup_exe]
        print(f"  $ {signtool} verify /pa /all /tw {setup_exe}")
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
