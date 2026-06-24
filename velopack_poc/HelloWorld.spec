# PyInstaller spec for Velopack POC hello world
# Build:
#   pyinstaller velopack_poc/HelloWorld.spec --noconfirm
# Output: dist/HelloWorld/HelloWorld.exe + _internal/

block_cipher = None

a = Analysis(
    ["hello_world.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 排除常见大型库, 让 POC 包尽量小 (POC 只测 Velopack 流程, 业务无关)
        "numpy", "pandas", "scipy", "matplotlib",
        "tornado", "tkinter", "test", "unittest",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HelloWorld",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # GUI mode (windowed)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="HelloWorld",
)
