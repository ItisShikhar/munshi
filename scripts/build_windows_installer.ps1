[CmdletBinding()]
param(
    [string]$Python = '.venv\Scripts\python.exe',
    [string]$Iscc,
    [string]$OutputDirectory = 'dist\windows-installer',
    [switch]$PayloadOnly
)

$ErrorActionPreference = 'Stop'

function Invoke-BuildTool {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program exited with code $LASTEXITCODE."
    }
}

Push-Location (Split-Path -Parent $PSScriptRoot)
$previousStandard = $env:MUNSHI_BUILD_STANDARD
$work = $null
try {
    $Python = (Get-Command $Python -ErrorAction Stop).Source
    $version = Invoke-BuildTool $Python @('-c', "import pathlib, sysconfig, tomllib; assert sysconfig.get_platform() == 'win-amd64', 'Build with x64 Windows Python'; print(tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))['project']['version'])")
    if ($version -notmatch '^\d+\.\d+\.\d+$') {
        throw 'Windows installer builds require a three-part release version in pyproject.toml.'
    }

    if (-not $PayloadOnly) {
        if (-not $Iscc) {
            $compiler = Get-Command ISCC.exe -ErrorAction SilentlyContinue
            if ($compiler) {
                $Iscc = $compiler.Source
            } else {
                $Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
            }
        }
        if (-not (Test-Path -LiteralPath $Iscc -PathType Leaf)) {
            throw 'Inno Setup compiler not found. Install Inno Setup 6 and pass -Iscc with the path to ISCC.exe.'
        }
        $Iscc = (Resolve-Path -LiteralPath $Iscc).Path
    }

    $output = [System.IO.Path]::GetFullPath($OutputDirectory)
    $drive = [System.IO.DriveInfo]::new([System.IO.Path]::GetPathRoot($output))
    if ($drive.AvailableFreeSpace -lt 2GB) {
        Write-Warning "The build drive has less than 2 GB free. Packaging may run out of disk space."
    }
    New-Item -ItemType Directory -Force -Path $output | Out-Null
    $work = Join-Path ([System.IO.Path]::GetTempPath()) ('munshi-build-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    $bundleRoot = Join-Path $work 'payload'
    $env:MUNSHI_BUILD_STANDARD = '1'
    Invoke-BuildTool $Python @('-m', 'PyInstaller', '--noconfirm', '--clean', '--distpath', $bundleRoot,
        '--workpath', (Join-Path $work 'build-app'), 'desktop_agent_uiaccess_dev.spec')
    $bundle = Join-Path $bundleRoot 'Munshi'
    if ($PayloadOnly) {
        Write-Output $bundle
        return
    }

    $repositoryUrl = Invoke-BuildTool $Python @('-c', "import sys; sys.path.insert(0, 'src'); from desktop_agent.product_metadata import REPOSITORY_URL; print(REPOSITORY_URL)")
    Invoke-BuildTool $Iscc @("/DAppVersion=$version", "/DRepositoryUrl=$repositoryUrl", "/DBundleDir=$bundle", "/O$work", 'scripts\installer\munshi.iss')
    $versionFile = Join-Path $work 'setup-version.txt'
    Set-Content -LiteralPath $versionFile -Value $version -Encoding Ascii
    $versionInfo = Join-Path $work 'setup-version-info.txt'
    $numericVersion = ($version.Split('.') -join ', ') + ', 0'
    @"
VSVersionInfo(
    ffi=FixedFileInfo(filevers=($numericVersion), prodvers=($numericVersion),
                      mask=0x3f, flags=0, OS=0x40004, fileType=0x1, subtype=0, date=(0, 0)),
    kids=[StringFileInfo([StringTable('040904B0', [
        StringStruct('FileDescription', 'Munshi Setup'),
        StringStruct('FileVersion', '$version'),
        StringStruct('ProductName', 'Munshi'),
        StringStruct('ProductVersion', '$version'),
    ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
"@ | Set-Content -LiteralPath $versionInfo -Encoding Ascii

    $name = "Munshi-Setup-$version-win-x64"
    $source = (Resolve-Path 'src').Path
    $assets = Join-Path $source 'desktop_agent\assets'
    # Setup uses the shared Windows Composition backdrop.
    # Onboarding video modules belong only to the installed app.
    Invoke-BuildTool $Python @('-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed', '--noupx',
        '--exclude-module', 'PySide6.QtMultimedia', '--exclude-module', 'PySide6.QtMultimediaWidgets',
        '--exclude-module', 'numpy', '--exclude-module', 'PIL.AvifImagePlugin', '--exclude-module', 'PIL._avif',
        '--name', $name, '--version-file', $versionInfo, '--paths', $source, '--specpath', $work, '--workpath', (Join-Path $work 'build-setup'),
        '--distpath', $work, '--icon', "$assets\branding\munshi_listening_icon.ico",
        '--add-binary', "$source\desktop_agent\platform\windows\host_backdrop.dll;desktop_agent/platform/windows",
        '--add-data', "$work\MunshiInstall.exe;.", '--add-data', "$versionFile;.",
        '--add-data', "$assets\installer\munshi_setup_welcome.png;desktop_agent/assets/installer",
        '--add-data', "$assets\installer\terms_of_service.md;desktop_agent/assets/installer",
        '--add-data', "$assets\installer\hand_wave.svg;desktop_agent/assets/installer",
        '--add-data', "$assets\branding\munshi_listening_icon.svg;desktop_agent/assets/branding",
        '--add-data', "$assets\icons;desktop_agent/assets/icons",
        '--add-data', "$source\desktop_agent\locales;desktop_agent/locales",
        '--add-data', "$source\desktop_agent\domain\model_catalog.json;desktop_agent/domain",
        '--add-data', "$source\desktop_agent\domain\default_settings.json;desktop_agent/domain",
        'scripts\installer\setup_entry.py')

    $artifact = Join-Path $output "$name.exe"
    Move-Item -LiteralPath (Join-Path $work "$name.exe") -Destination $artifact -Force
    $hash = (Get-FileHash -LiteralPath $artifact -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$artifact.sha256" -Value "$hash  $name.exe" -Encoding Ascii
    Get-ChildItem -LiteralPath $output -File -Filter 'Munshi-Setup-*-win-x64.exe*' |
        Where-Object { $_.FullName -ne $artifact -and $_.FullName -ne "$artifact.sha256" } |
        Remove-Item
    Write-Output $artifact
} finally {
    if ($work -and -not $PayloadOnly -and (Test-Path -LiteralPath $work)) {
        $tempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
        $resolvedWork = (Resolve-Path -LiteralPath $work).Path
        if ([System.IO.Path]::GetDirectoryName($resolvedWork).TrimEnd('\') -eq $tempRoot.TrimEnd('\') -and
            [System.IO.Path]::GetFileName($resolvedWork) -match '^munshi-build-[0-9a-f]{32}$') {
            Remove-Item -LiteralPath $resolvedWork -Recurse -Force
        }
    }
    $env:MUNSHI_BUILD_STANDARD = $previousStandard
    Pop-Location
}
