# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：目录模式（onedir）exe。

用法：
    pyinstaller build.spec --noconfirm

输出：
    dist/pub/pub.exe      ← 目录模式，运行时不往 C 盘 Temp 解包

为什么用 onedir 而不是 onefile？
    onefile 每次运行都会把整个程序解包到 %TEMP%\_MEIxxxx（数百 MB/次），
    会撑爆 C 盘。onedir 直接运行，零解包。

说明：
  - 不打包浏览器内核：扫码登录复用用户系统的 Chrome/Edge
  - UI 用 PySide6（Qt），PyInstaller 自动收集
"""
from pathlib import Path

ROOT = Path(SPECPATH)  # SPECPATH 就是 build.spec 所在目录（项目根）

block_cipher = None

datas = []

hiddenimports = [
    # httpx 及其依赖
    "httpx", "httpcore", "h11", "certifi", "anyio", "sniffio", "idna",
    # Playwright（仅扫码登录用，driver 由用户机器的 playwright install 提供）
    "playwright",
    # 平台模块（动态导入的兜底）
    "publisher.platforms.douyin", "publisher.platforms.kuaishou",
    "publisher.platforms.xiaohongshu", "publisher.platforms.shipinhao",
    "publisher.platforms.bilibili", "publisher.platforms.zhihu",
    "publisher.platforms.baijiahao", "publisher.platforms.toutiao",
    "publisher.platforms.youtube", "publisher.platforms.facebook",
]

a = Analysis(
    [str(ROOT / "publisher" / "ui" / "qt_app.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "unittest"],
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
    exclude_binaries=True,   # onedir：exe 本体不含二进制，走 COLLECT
    name="pub",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,           # 图形界面程序，不显示控制台
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="pub",
)
