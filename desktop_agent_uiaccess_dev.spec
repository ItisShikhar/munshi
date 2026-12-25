# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_submodules
import os
import sysconfig

use_uiaccess = os.environ.get("MUNSHI_BUILD_STANDARD") != "1"
app_name = "Munshi-uiaccess-dev" if use_uiaccess else "Munshi"

hiddenimports = []
hiddenimports += collect_submodules('langchain_openai')
hiddenimports += collect_submodules('langchain_core')
hiddenimports += collect_submodules('langgraph')
if sysconfig.get_platform() == 'win-amd64':
    capture_modules = collect_submodules('windows_capture')
    if not capture_modules:
        raise RuntimeError('Missing windows-capture; install the project dependencies before building')
    hiddenimports += capture_modules

# Python/WinRT loads projection tables at runtime, so PyInstaller cannot infer
# these data files from the Python imports alone.
winrt_packages = (
    'winrt.windows.media.control',
    'winrt.windows.foundation',
    'winrt.windows.foundation.collections',
    'winrt.windows.storage.streams',
)
winrt_data = []
for package in winrt_packages:
    modules = collect_submodules(package)
    tables = collect_data_files(package, includes=['_table.pywinrt'])
    if not modules or not tables:
        raise RuntimeError(f'Missing {package}; install the project dependencies before building')
    hiddenimports += modules
    winrt_data += tables
hiddenimports += collect_submodules('winrt.system')
hiddenimports += ['winrt._winrt', 'winrt.runtime._internals']

a = Analysis(
    ['src/desktop_agent/__main__.py'],
    pathex=['src'],
    binaries=[],
    datas=[
        ('src/desktop_agent/assets', 'desktop_agent/assets'),
        ('src/desktop_agent/domain/default_settings.json', 'desktop_agent/domain'),
        ('src/desktop_agent/domain/model_catalog.json', 'desktop_agent/domain'),
        ('src/desktop_agent/locales', 'desktop_agent/locales'),
        ('src/desktop_agent/infrastructure/prompts', 'desktop_agent/infrastructure/prompts'),
    ] + winrt_data,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='src/desktop_agent/assets/branding/munshi-listening-icon.ico',
    uac_uiaccess=use_uiaccess,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name=app_name,
)
