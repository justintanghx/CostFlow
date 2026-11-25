# -*- mode: python ; coding: utf-8 -*-
# CostFlow 打包配置(PyInstaller, one-folder)。详见 docs/BUILD_EXE.md。
#
# 设计要点(为「增量自动更新」铺路):
#   * one-folder(非 one-file): dist/CostFlow/ 里 _internal 放代码, 升级只替换代码不碰用户数据。
#   * 用户数据写 %APPDATA%\CostFlow (与安装目录物理分家, 升级换码不丢数据) —— 见 paths.py。
#   * 翻译走本地 Ollama(maternion/hy-mt2:1.8b, 单独装) + 云端 AI 网关兜底, 不打包 GB 模型。
#   * xlwings(Excel COM)/playwright(浏览器内核) 按需: 若发布机不需 Lark 抓取/COM 导出,
#     可在 excludes 里去掉以大幅瘦身。
#   * ★Playwright 浏览器内核**不打包**(2026-06-23 owner 报障: 打包件缺 chromium → 点更新秒报
#     "Executable doesn't exist"): 改为运行期回退**系统 Edge**(Windows 必装, 同 Chromium 内核),
#     见 costflow/services/browser_runtime.py。用户「啥都不用装」, 安装包也不必塞 ~150MB chromium。
#
# 构建: pip install pyinstaller ; pyinstaller CostFlow.spec --noconfirm

import os as _os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# ★版本指纹(2026-06-23 对抗审查): 构建时把 costflow.__version__ 写进 dist, 让 make_update_package
# 读「dist 里实际烤进的版本」而非源码树——避免「改了源码 __version__ 但忘了重建 dist → manifest 版本
# 与包内二进制版本脱钩 → 用户更新后版本永远追不上 → 无限弹更新」。stamp 随构建生成 + 收进 _internal。
try:
    from costflow import __version__ as _cf_ver
except Exception:
    _cf_ver = "0"
_os.makedirs("build", exist_ok=True)
_stamp_path = _os.path.abspath(_os.path.join("build", "_baked_version.txt"))
with open(_stamp_path, "w", encoding="utf-8") as _fh:
    _fh.write(str(_cf_ver))

# ★署名(owner 2026-06-25 汤怀鑫·Cost工作室): 给 CostFlow.exe 写版本信息资源(公司/版权/版本),
# 让文件属性「详细信息」页显示创作者与版权。从 __version__ 动态生成避免版本漂移。
_COMPANY = "汤怀鑫·Cost工作室"
_COPYRIGHT = "Copyright (C) 2026 汤怀鑫·Cost工作室. 保留所有权利。"
try:
    _vp = [int(x) for x in str(_cf_ver).split("-")[0].split(".")][:4]
except Exception:
    _vp = [0]
while len(_vp) < 4:
    _vp.append(0)
_vt = tuple(_vp)
_version_path = _os.path.abspath(_os.path.join("build", "_version_info.txt"))
with open(_version_path, "w", encoding="utf-8") as _fh:
    _fh.write(
        "# UTF-8\n"
        "VSVersionInfo(\n"
        f"  ffi=FixedFileInfo(filevers={_vt}, prodvers={_vt}, mask=0x3f, flags=0x0,\n"
        "    OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),\n"
        "  kids=[\n"
        "    StringFileInfo([StringTable('080404B0', [\n"
        f"      StringStruct('CompanyName', '{_COMPANY}'),\n"
        "      StringStruct('FileDescription', 'CostFlow'),\n"
        f"      StringStruct('FileVersion', '{_cf_ver}'),\n"
        "      StringStruct('InternalName', 'CostFlow'),\n"
        f"      StringStruct('LegalCopyright', '{_COPYRIGHT}'),\n"
        "      StringStruct('OriginalFilename', 'CostFlow.exe'),\n"
        "      StringStruct('ProductName', 'CostFlow'),\n"
        f"      StringStruct('ProductVersion', '{_cf_ver}'),\n"
        "    ])]),\n"
        "    VarFileInfo([VarStruct('Translation', [0x0804, 1200])])\n"
        "  ]\n"
        ")\n"
    )

datas = [
    ("components/contract_reader/original-reader.zip", "components/contract_reader"),
    ("components/contract_reader/unpack.py", "components/contract_reader"),
    ("costflow/integrations/original_form_whitelist.json", "costflow/integrations"),
    ("costflow/assets", "costflow/assets"),  # 徽标等资源
    (_stamp_path, "."),  # 版本指纹 → _internal/_baked_version.txt(供 make_update_package 读)
]
# The normal release driver supplies a separately verified, organization-bound
# edition. Only the sealed database belongs in the signed client.
_edition = _os.environ.get("COSTFLOW_BUILD_BUSINESS_EDITION")
if not _edition and _os.environ.get("COSTFLOW_BUILD_PROFILE") not in {"development", "validation"}:
    raise ValueError("normal CostFlow installers require the release business.sqlite")
if _edition:
    import sqlite3 as _sqlite
    from pathlib import Path as _Path
    from contextlib import closing as _closing
    from costflow.services.business_edition_crypto import FORMAT as _edition_format
    _seed = _Path(_edition).resolve(strict=True)
    if _seed.name != "business.sqlite":
        raise ValueError("verified release database must be named business.sqlite")
    with _closing(_sqlite.connect(_seed.as_uri() + "?mode=ro", uri=True)) as _db:
        if _db.execute("SELECT format FROM edition_format").fetchall() != [(_edition_format,)]:
            raise ValueError("invalid release database format")
        if {r[0] for r in _db.execute("SELECT name FROM sqlite_schema WHERE type='table'")} != {"entries", "edition_format"}:
            raise ValueError("release database contains unsealed tables")
    datas.append((str(_seed), "costflow/assets"))
# xlwings 自带 Excel 加载项(.xlam)等数据文件; hook 通常会收, 这里再兜底一次免漏。
try:
    datas += collect_data_files("xlwings")
except Exception:
    pass

_CLOUD_AUTHORITY_SHIPPING_EXCLUDES = (
    "costflow.recovery",
    "costflow.services.cost_code_override_service",
    "costflow.services.local_rescue_service",
    "costflow.services.reconcile",
    "costflow.services.sync_driver",
    "costflow.services.sync_engine",
    "costflow.views.conflict_inbox_dialog",
    "costflow.views.dead_queue_dialog",
    "costflow.views.local_rescue_dialog",
    "costflow.views.reconcile_dialog",
)


def _include_shipping_submodule(name):
    return not any(
        name == prefix or name.startswith(prefix + ".")
        for prefix in _CLOUD_AUTHORITY_SHIPPING_EXCLUDES
    )


hiddenimports = []
hiddenimports += collect_submodules(
    "costflow",
    filter=_include_shipping_submodule,
)  # 动态导入的云端控制器/服务都收进来；本地权威恢复/同步模块不进入发布包
# keyring 在 Windows 上动态选后端(win32 凭据库); 这些子模块/原生依赖 PyInstaller 静态分析常漏。
hiddenimports += collect_submodules("keyring.backends")
hiddenimports += [
    "PyQt6.QtTest",
    "costflow.app.signed_gui_acceptance",
    "httpx",
    "openpyxl",
    "et_xmlfile",
    "keyring",
    "keyring.backends.Windows",
    "win32ctypes.pywin32",
    "win32ctypes.core",
    "win32cred",
    "win32timezone",
    "dateutil",
    "pandas",
    "numpy",
]
# PyQt6 / pandas / numpy / xlwings / playwright 的插件与原生件由各自 PyInstaller hook 自动收;
# 上面只补 hook 容易漏的动态后端(keyring/win32)。

# 体积优化: 不打包测试 / 开发库 / 已分家的数据库。playwright / xlwings 是 owner 要用的
# (Lark/Ramp 抓取 + Excel COM 导出), 浏览器内核留在本机不打进包, 故不 exclude。
excludes = [
    "pytest",
    "_pytest",
    "tests",
    "ruff",
    "pandas.tests",
    "numpy.tests",
    *_CLOUD_AUTHORITY_SHIPPING_EXCLUDES,
]

a = Analysis(
    ["CostFlow.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    # NumPy 2.x stores native dependencies beside the frozen app in numpy.libs.
    # Register that directory before CostFlow.py imports pandas/numpy.
    runtime_hooks=(["runtime_hooks/pyi_rth_validation_profile.py"]
                   if _os.environ.get("COSTFLOW_BUILD_PROFILE") == "validation" else [])
                  + ["runtime_hooks/pyi_rth_numpy_dll.py"],
    excludes=excludes,
    noarchive=False,
)

# Qt6Core intentionally resolves Windows' system ICU compatibility DLL.  A build
# host can also expose an unrelated Poppler ICU through PATH (the Codex desktop
# runtime does this).  PyInstaller then mistakes that DLL for Qt's dependency and
# places it at ``_internal/icuuc.dll``, where it shadows the Windows DLL and makes
# the frozen ``PyQt6.QtWidgets`` import fail.  Remove only that environment leak
# and its matching data DLL; application-owned binaries remain untouched.
_poppler_icu_names = {"icuuc.dll", "icudt78.dll"}
a.binaries = [
    entry
    for entry in a.binaries
    if not (
        _os.path.basename(entry[0]).lower() in _poppler_icu_names
        and "poppler" in _os.path.normcase(entry[1]).lower()
    )
]

# 2.3.3 shipped this PyWin32 directory as Pythonwin. Velopack 1.2 tracks
# patched paths case-sensitively: on Windows a pythonwin replacement keeps
# the old directory spelling, then is deleted as an unvisited old file.
# Stabilize only this dependency's destination; source bytes stay unchanged.
_pythonwin_destinations = set()
for _toc in (a.binaries, a.datas):
    for _index, _entry in enumerate(_toc):
        _directory, _separator, _relative = _entry[0].replace("\\", "/").partition("/")
        if _separator and _directory.casefold() == "pythonwin":
            _destination = _os.path.join("Pythonwin", *_relative.split("/"))
            if _destination.casefold() in _pythonwin_destinations:
                raise ValueError(f"colliding Pythonwin package destination: {_destination}")
            _pythonwin_destinations.add(_destination.casefold())
            _toc[_index] = (_destination, *_entry[1:])
pyz = PYZ(a.pure)

# ★2026-06-25 启动闪屏(owner 报障"升级后空白几秒像没重启"): PyInstaller 原生 Splash 在
# bootloader 阶段就显示, 是进程启动后最早能出现的视觉反馈(< 0.5 秒)。盖住"升级后首次启动
# 新文件未缓存"的几秒空白。配合 vp_apply_and_restart 去掉 --silent(Velopack 显示 apply 进度窗口
# 盖住 13 秒解压), 整个升级链全程有视觉反馈, 无空白。app 代码在主窗口 show 后调 pyi_splash.close()。
splash = Splash(
    "costflow/assets/splash.png",
    binaries=a.binaries,
    datas=a.datas,
    text_pos=None,  # 文字已 PIL 内嵌进图(避免 Tk 中文乱码), 不用动态文字
    always_on_top=True,
)

exe = EXE(
    pyz,
    a.scripts,
    splash,  # 闪屏入口
    [],
    exclude_binaries=True,
    name="CostFlow",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # GUI 程序, 不弹黑窗
    icon="costflow/assets/logo.ico",  # 绿色「流」徽标(多尺寸 ICO; 由 scripts/make_logo.py 生成)
    version=_version_path,  # ★署名: 公司/版权/版本写进 exe 文件属性(汤怀鑫·Cost工作室)
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    splash.binaries,  # 闪屏运行期二进制
    strip=False,
    upx=True,
    upx_exclude=[],
    name="CostFlow",
)
