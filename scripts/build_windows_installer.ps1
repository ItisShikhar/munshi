[CmdletBinding()]
param(
    [string]$Python = '.venv\Scripts\python.exe',
    [string]$Iscc,
    [string]$OutputDirectory = 'dist\windows-installer',
    [switch]$PayloadOnly,
    [string]$SigningCertificateThumbprint,
    [string]$ReleaseKeyFile,
    [string]$SignTool = 'signtool.exe',
    [switch]$ModelOnly,
    [int]$ModelSequence = 0,
    [string[]]$RetireModel = @()
)

$ErrorActionPreference = 'Stop'

function Invoke-BuildTool {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program exited with code $LASTEXITCODE."
    }
}

function Publish-ModelManifest {
    param([string]$Python, [string]$WorkDirectory, [string]$Output, [string]$Tag, [switch]$ModelOnly)
    $manifestArgs = @('scripts/build_model_packs.py', 'manifest', $WorkDirectory, '--output', $Output, '--tag', $Tag)
    if ($ModelOnly) { $manifestArgs += '--model-only' }
    if ($ReleaseKeyFile) {
        Invoke-BuildTool $Python ($manifestArgs + @('--release-key', $ReleaseKeyFile))
        Write-Output (Join-Path $Output 'munshi_release_manifest.json')
        return
    }
    Invoke-BuildTool $Python $manifestArgs
    $manifest = Join-Path $Output 'munshi_release_manifest.ps1'
    Set-AuthenticodeSignature -FilePath $manifest -Certificate $certificate -HashAlgorithm SHA256 -TimestampServer 'http://timestamp.digicert.com' | Out-Null
    if ((Get-AuthenticodeSignature -FilePath $manifest).Status -ne 'Valid') {
        throw 'The release manifest signature failed verification.'
    }
    Write-Output $manifest
}

Push-Location (Split-Path -Parent $PSScriptRoot)
$previousStandard = $env:MUNSHI_BUILD_STANDARD
$previousUpdateSigner = $env:MUNSHI_UPDATE_SIGNER_FILE
$previousReleasePublicKey = $env:MUNSHI_RELEASE_PUBLIC_KEY_FILE
$previousModelRequirements = $env:MUNSHI_MODEL_REQUIREMENTS
$previousFullSetupScratch = $env:MUNSHI_FULL_SETUP_SCRATCH
$work = $null
try {
    $Python = (Get-Command $Python -ErrorAction Stop).Source
    $version = Invoke-BuildTool $Python @('-c', "import pathlib, sysconfig, tomllib; assert sysconfig.get_platform() == 'win-amd64', 'Build with x64 Windows Python'; print(tomllib.loads(pathlib.Path('pyproject.toml').read_text(encoding='utf-8'))['project']['version'])")
    if ($version -notmatch '^\d+\.\d+\.\d+$') {
        throw 'Windows installer builds require a three-part release version in pyproject.toml.'
    }

    if (-not $PayloadOnly -and -not $ModelOnly) {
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
    Write-Output "Build scratch: $work"
    Remove-Item Env:MUNSHI_UPDATE_SIGNER_FILE -ErrorAction SilentlyContinue
    Remove-Item Env:MUNSHI_RELEASE_PUBLIC_KEY_FILE -ErrorAction SilentlyContinue
    if ($SigningCertificateThumbprint -and $ReleaseKeyFile) {
        throw 'Select either Authenticode or the separate release manifest key.'
    }
    if ($ReleaseKeyFile) {
        $ReleaseKeyFile = (Resolve-Path -LiteralPath $ReleaseKeyFile).Path
        $publicKey = Invoke-BuildTool $Python @('scripts/release_key.py', 'public', $ReleaseKeyFile)
        if ($publicKey -notmatch '^[0-9a-f]{64}$') { throw 'Invalid release public key.' }
        $env:MUNSHI_RELEASE_PUBLIC_KEY_FILE = Join-Path $work 'release_public_key_ed25519.txt'
        Set-Content -LiteralPath $env:MUNSHI_RELEASE_PUBLIC_KEY_FILE -Value $publicKey -Encoding Ascii
        Write-Output 'Installers are unsigned. Updates use the signed release manifest.'
    } elseif ($SigningCertificateThumbprint) {
        if ($SigningCertificateThumbprint -notmatch '^[0-9a-fA-F]{40}$') {
            throw 'Pass the Windows certificate store thumbprint of the code-signing certificate.'
        }
        $SignTool = (Get-Command $SignTool -ErrorAction Stop).Source
        $certificate = Get-Item -LiteralPath "Cert:\CurrentUser\My\$SigningCertificateThumbprint"
        if (-not $certificate.HasPrivateKey) { throw 'The selected code-signing certificate has no private key.' }
        $sha = [Security.Cryptography.SHA256]::Create()
        try {
            $pin = [BitConverter]::ToString($sha.ComputeHash($certificate.RawData)).Replace('-', '')
        } finally {
            $sha.Dispose()
        }
        $env:MUNSHI_UPDATE_SIGNER_FILE = Join-Path $work 'update_signer_sha256.txt'
        Set-Content -LiteralPath $env:MUNSHI_UPDATE_SIGNER_FILE -Value $pin -Encoding Ascii
    } else {
        Write-Warning 'Unsigned build: background updates are disabled for this installer.'
    }
    if (-not $PayloadOnly) {
        if ($ModelOnly -and ((-not $SigningCertificateThumbprint -and -not $ReleaseKeyFile) -or $ModelSequence -lt 1)) {
            throw 'Model-only releases need a release signing key or certificate and a positive model sequence.'
        }
        Invoke-BuildTool $Python (@('scripts/build_model_packs.py', 'packs', $work,
            '--version', $version, '--sequence', $ModelSequence, '--retire') + $RetireModel)
        $env:MUNSHI_MODEL_REQUIREMENTS = Join-Path $work 'model_requirements.json'
    }
    if ($ModelOnly) {
        Copy-Item -Path (Join-Path $work 'model_packs\*.zip') -Destination $output -Force
        Publish-ModelManifest $Python $work $output "v$version-models.$ModelSequence" -ModelOnly
        return
    }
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
    # Inno has the app payload now. Free the onedir build before packaging two wrappers.
    $scratchRoot = (Resolve-Path -LiteralPath $work).Path
    foreach ($scratch in @($bundleRoot, (Join-Path $work 'build-app'))) {
        $resolvedScratch = (Resolve-Path -LiteralPath $scratch).Path
        if ([IO.Path]::GetDirectoryName($resolvedScratch) -ne $scratchRoot) {
            throw 'Unexpected build scratch directory.'
        }
        Remove-Item -LiteralPath $resolvedScratch -Recurse -Force
    }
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

    $source = (Resolve-Path 'src').Path
    $assets = Join-Path $source 'desktop_agent\assets'
    # Setup uses the shared Windows Composition backdrop.
    Remove-Item Env:MUNSHI_FULL_SETUP_SCRATCH -ErrorAction SilentlyContinue
    foreach ($slim in @($true, $false)) {
        $name = "Munshi-Setup-$version-win-x64"
        $packArgs = @()
        if ($slim) {
            $name += '-slim'
        } else {
            $env:MUNSHI_FULL_SETUP_SCRATCH = $work
            $packArgs = @('--add-data', "$work\model_packs;model_packs")
        }
        Invoke-BuildTool $Python (@('scripts/installer/build_setup.py', '--noconfirm', '--onefile', '--windowed', '--noupx',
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
            '--add-data', "$work\model_requirements.json;.",
            'scripts\installer\setup_entry.py') + $packArgs)

        if ($SigningCertificateThumbprint) {
            $setupExe = Join-Path $work "$name.exe"
            Invoke-BuildTool $SignTool @('sign', '/sha1', $SigningCertificateThumbprint, '/fd', 'SHA256',
                '/tr', 'http://timestamp.digicert.com', '/td', 'SHA256', $setupExe)
            Invoke-BuildTool $SignTool @('verify', '/pa', $setupExe)
        }
        $artifact = Join-Path $output "$name.exe"
        Move-Item -LiteralPath (Join-Path $work "$name.exe") -Destination $artifact -Force
        $hash = (Get-FileHash -LiteralPath $artifact -Algorithm SHA256).Hash.ToLowerInvariant()
        Set-Content -LiteralPath "$artifact.sha256" -Value "$hash  $name.exe" -Encoding Ascii
        Write-Output $artifact
        $package = Join-Path $work "build-setup\$name\$name.pkg"
        if (Test-Path -LiteralPath $package -PathType Leaf) {
            Remove-Item -LiteralPath $package -Force
        }
    }
    # Re-create deterministic release archives after packaging. Moving them
    # into place avoids leaving a second copy in the build scratch directory.
    Invoke-BuildTool $Python (@('scripts/build_model_packs.py', 'packs', $work,
        '--version', $version, '--sequence', $ModelSequence, '--retire') + $RetireModel)
    Move-Item -Path (Join-Path $work 'model_packs\*.zip') -Destination $output -Force

    if ($SigningCertificateThumbprint -or $ReleaseKeyFile) {
        Publish-ModelManifest $Python $work $output "v$version"
    }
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
    $env:MUNSHI_UPDATE_SIGNER_FILE = $previousUpdateSigner
    $env:MUNSHI_RELEASE_PUBLIC_KEY_FILE = $previousReleasePublicKey
    $env:MUNSHI_MODEL_REQUIREMENTS = $previousModelRequirements
    $env:MUNSHI_FULL_SETUP_SCRATCH = $previousFullSetupScratch
    Pop-Location
}
