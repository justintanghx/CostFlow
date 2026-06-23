"""自动增量更新(services/update_apply + scripts/make_update_package)单测。

只测**可离线、无副作用**的部分: 助手脚本生成 / zip 解压 / 更新包打包(排除模型) / 缺地址即拒。
真正的下载/换码/重启依赖真实发布包 + owner 服务器, 端到端在发布时验证。
"""

from __future__ import annotations

import importlib.util
import os
import zipfile
from dataclasses import dataclass

import pytest

from costflow.services import update_apply as ua


@dataclass
class _Info:
    url: str = ""
    sha256: str = ""


def test_build_swap_script_has_key_steps():
    # ★换码助手是 cmd 批处理(不是 PowerShell): 不受组策略执行策略限制, 用户机也能跑。
    s = ua.build_swap_script(
        1234, r"C:\tmp\pkg", r"C:\Program Files\CostFlow", "CostFlow.exe", r"C:\tmp\u.log"
    )
    assert "@echo off" in s  # 是批处理
    assert "powershell" not in s.lower()  # 绝不用 PowerShell(执行策略坑)
    assert "Start-Transcript" not in s
    assert "tasklist" in s and "1234" in s  # 等旧进程退出
    assert "taskkill /pid 1234 /f" in s  # 强杀残留释放文件锁
    assert "robocopy" in s and "_internal" in s  # 镜像新代码
    assert "CostFlow.exe" in s
    assert 'start "" ' in s  # 重启
    assert 'del "%~f0"' in s  # 自清理脚本
    # 绝不提及模型/用户数据目录。
    assert "translation_model" not in s


def test_extract_zip_roundtrip(tmp_path):
    src = tmp_path / "src"
    (src / "_internal").mkdir(parents=True)
    (src / "CostFlow.exe").write_bytes(b"EXE")
    (src / "_internal" / "a.pyc").write_bytes(b"CODE")
    zpath = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.write(src / "CostFlow.exe", "CostFlow.exe")
        z.write(src / "_internal" / "a.pyc", "_internal/a.pyc")
    out = tmp_path / "out"
    ua.extract_zip(str(zpath), str(out))
    assert (out / "CostFlow.exe").is_file()
    assert (out / "_internal" / "a.pyc").is_file()


def test_download_and_apply_rejects_missing_url_or_sha():
    with pytest.raises(RuntimeError):
        ua.download_and_apply(_Info(url="", sha256=""))
    with pytest.raises(RuntimeError):
        ua.download_and_apply(_Info(url="http://x/y.zip", sha256=""))


def _load_scripts_module(name: str):
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts", f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_make_update_package():
    return _load_scripts_module("make_update_package")


def test_release_to_cos_download_url_and_resolve(monkeypatch):
    rel = _load_scripts_module("release_to_cos")
    assert (
        rel.download_url("costflow-1300000000", "ap-shanghai", "CostFlow-2.1.0.zip")
        == "https://costflow-1300000000.cos.ap-shanghai.myqcloud.com/costflow/CostFlow-2.1.0.zip"
    )
    # 环境变量回退(无 ~/.cos.conf / 无 --bucket 时)。
    monkeypatch.setenv("COS_BUCKET", "b-123")
    monkeypatch.setenv("COS_REGION", "ap-guangzhou")
    monkeypatch.setattr(rel, "_cos_conf", lambda: {})
    args = type("A", (), {"bucket": "", "region": ""})()
    assert rel.resolve_bucket_region(args) == ("b-123", "ap-guangzhou")


def test_make_update_package_excludes_model(tmp_path):
    mup = _load_make_update_package()
    dist = tmp_path / "CostFlow"
    (dist / "_internal").mkdir(parents=True)
    (dist / "CostFlow.exe").write_bytes(b"EXEBYTES")
    (dist / "_internal" / "base.pyc").write_bytes(b"x" * 100)
    # 这两个必须被排除出更新包(模型不变、自检产物无关)。
    (dist / "translation_model").mkdir()
    (dist / "translation_model" / "blob").write_bytes(b"y" * 5000)
    (dist / "_selftest.txt").write_text("ok")

    out = tmp_path / "rel"
    # ★更新 bug 根治后: build_package 的版本号必须等于 costflow.__version__(否则报错), 故用它而非
    # 硬编码版本, 测试才不随版本号变更而失效。
    from costflow import __version__

    manifest = mup.build_package(
        __version__, str(dist), str(out), url=f"http://srv/CostFlow-{__version__}.zip"
    )
    zip_path = out / f"CostFlow-{__version__}.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
    assert "CostFlow.exe" in names
    assert any(n.replace("\\", "/").startswith("_internal/") for n in names)
    assert not any("translation_model" in n for n in names)  # 模型不进更新包
    assert manifest["latest_version"] == __version__
    assert len(manifest["sha256"]) == 64
    # manifest 的 sha256 必须等于 zip 的真实 sha256(供客户端校验)。
    from costflow.services.updater import sha256_file

    assert manifest["sha256"] == sha256_file(str(zip_path))
