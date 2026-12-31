# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_submodules
import os
from pathlib import Path
import subprocess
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

assets = [('src/desktop_agent/assets', 'desktop_agent/assets')]
entry = 'src/desktop_agent/__main__.py'
model_requirements = os.environ.get('MUNSHI_MODEL_REQUIREMENTS')
if not use_uiaccess:
    entry = 'scripts/installer/app_entry.py'
    # Include source assets before their renames are staged. Ignore local model
    # downloads, animation exports and setup-only artwork.
    asset_root = 'src/desktop_agent/assets'
    candidates = subprocess.check_output(
        ['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', asset_root], text=True, encoding='utf-8'
    ).split('\0')
    assets = [
        (path, Path(path).parent.relative_to('src').as_posix())
        for path in sorted(set(candidates) - {''})
        if Path(path).is_file() and '/mascot_exports/' not in path and '/installer/' not in path
        and (not model_requirements or '/models/' not in path)
    ]
    # The installed app shares this artwork with the standalone updater.
    assets.append((f"{asset_root}/installer/munshi_setup_welcome.png", "desktop_agent/assets/installer"))

# The release build supplies the SHA-256 fingerprint of the selected code-signing certificate.
update_pin = os.environ.get("MUNSHI_UPDATE_SIGNER_FILE")
if not use_uiaccess and update_pin:
    assets.append((update_pin, "desktop_agent"))

manifest_public_key = os.environ.get("MUNSHI_RELEASE_PUBLIC_KEY_FILE")
if not use_uiaccess and manifest_public_key:
    assets.append((manifest_public_key, "desktop_agent"))

if not use_uiaccess:
    if model_requirements:
        assets.append((model_requirements, "desktop_agent"))
    else:
        intent_assets = Path("src/desktop_agent/assets/models/local_intent")
        for asset in ("encoder.onnx", "tokenizer.json", "intent_head.npz", "benchmark.json"):
            source = intent_assets / asset
            if not source.is_file():
                raise RuntimeError(f"Missing local intent asset: {source}")
            assets.append((str(source), "desktop_agent/assets/models/local_intent"))

a = Analysis(
    [entry],
    pathex=['src'],
    binaries=[('src/desktop_agent/platform/windows/host_backdrop.dll', 'desktop_agent/platform/windows')],
    datas=[
        ('src/desktop_agent/THIRD_PARTY_NOTICES.md', 'desktop_agent'),
        ('src/desktop_agent/domain/default_settings.json', 'desktop_agent/domain'),
        ('src/desktop_agent/domain/model_catalog.json', 'desktop_agent/domain'),
        ('src/desktop_agent/locales', 'desktop_agent/locales'),
        ('src/desktop_agent/infrastructure/prompts', 'desktop_agent/infrastructure/prompts'),
    ] + assets + winrt_data,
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
    icon='src/desktop_agent/assets/branding/munshi_listening_icon.ico',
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
