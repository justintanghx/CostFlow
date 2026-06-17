# -*- mode: python ; coding: utf-8 -*-
# CostFlow 打包配置(PyInstaller, one-folder)。详见 docs/BUILD_EXE.md。
#
# 设计要点(为「增量自动更新」铺路):
#   * one-folder(非 one-file): dist/CostFlow/ 里 _internal 放代码, 升级只替换代码不碰用户数据。
#   * 用户数据写 %APPDATA%\CostFlow (与安装目录物理分家, 升级换码不丢数据) —— 见 paths.py。
#   * 翻译走本地 Ollama(maternion/hy-mt2:1.8b, 单独装) + 云端 AI 网关兜底, 不打包 GB 模型。
#   * xlwings(Excel COM)/playwright(浏览器内核) 按需: 若发布机不需 Lark 抓取/COM 导出,
#     可在 excludes 里去掉以大幅瘦身; 需要则装好后留着(playwright 内核要单独 playwright install)。
#
# 构建: pip install pyinstaller ; pyinstaller CostFlow.spec --noconfirm

from PyInstaller.utils.hooks import collect_submodules

datas = [
    ("costflow/assets", "costflow/assets"),  # 徽标等资源
]

hiddenimports = []
hiddenimports += collect_submodules("costflow")  # 动态导入的控制器/服务都收进来
hiddenimports += ["httpx", "openpyxl", "keyring", "keyring.backends"]

# 体积优化: 不打包测试 / 开发库 / 已分家的数据库。
excludes = ["pytest", "_pytest", "tests", "ruff", "pandas.tests"]

a = Analysis(
    ["CostFlow.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CostFlow",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # GUI 程序, 不弹黑窗
    icon="costflow/assets/logo.png",
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="CostFlow",
)
