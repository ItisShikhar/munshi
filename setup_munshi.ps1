param([switch] $SetupOnly)

# First-run bootstrap for the source distribution of Munshi on Windows.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Find-Python {
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) {
        foreach ($version in @('-3.13', '-3.12', '-3.11')) {
            try {
                $candidate = & $py.Source $version -c 'import sys; print(sys.executable)' 2>$null
                if ($LASTEXITCODE -eq 0 -and $candidate -and (Test-Path -LiteralPath $candidate)) {
                    return $candidate
                }
            } catch { continue }
        }
    }
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
        (Join-Path $env:ProgramFiles 'Python313\python.exe')
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) {
        try {
            & $python.Source -c 'import sys; sys.exit(not ((3, 11) <= sys.version_info[:2] <= (3, 13)))' 2>$null
            if ($LASTEXITCODE -eq 0) { return $python.Source }
        } catch { }
    }
    return $null
}

function Install-Prerequisite([string] $PackageId, [string] $Name) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) {
        throw "$Name is missing and Windows Package Manager (winget) is unavailable. Install $Name, then run start_munshi.bat again."
    }
    Write-Host "Installing $Name with Windows Package Manager..."
    & $winget.Source install --id $PackageId --exact --source winget
    if ($LASTEXITCODE -ne 0) {
        throw "$Name installation did not complete. Install it manually, then run start_munshi.bat again."
    }
}

try {
    $venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    $marker = Join-Path $PSScriptRoot '.venv\munshi-setup.sha256'
    $manifestHash = (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot 'pyproject.toml') -Algorithm SHA256).Hash
    $ready = (Test-Path -LiteralPath $venvPython) -and (Test-Path -LiteralPath $marker) -and ((Get-Content -LiteralPath $marker -Raw).Trim() -eq $manifestHash)
    if (-not $ready) {
        Write-Host 'Setting up Munshi for the first time. Internet access is required.'
        $python = Find-Python
        if (-not $python) {
            Install-Prerequisite 'Python.Python.3.13' 'Python 3.13'
            $python = Find-Python
            if (-not $python) { throw 'Python was installed but could not be located. Close this window and run start_munshi.bat again.' }
        }
        if (-not (Test-Path -LiteralPath $venvPython)) {
            Write-Host 'Creating a local Python environment...'
            & $python -m venv (Join-Path $PSScriptRoot '.venv')
            if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
        }
        Write-Host 'Installing Munshi and its CPU dependencies. This can take several minutes...'
        & $venvPython -m pip install --upgrade pip
        if ($LASTEXITCODE -ne 0) { throw 'Could not update pip. Check your internet connection and try again.' }
        & $venvPython -m pip install -e '.[agent,ui-detection-cpu]'
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the message above and run start_munshi.bat again to retry.' }
        & $venvPython -c 'import desktop_agent, PySide6, onnxruntime, sounddevice, langgraph, langchain_openai'
        if ($LASTEXITCODE -ne 0) { throw 'Installed dependencies could not be loaded. Run start_munshi.bat again to retry.' }
        Set-Content -LiteralPath $marker -Value $manifestHash -Encoding ascii
        Write-Host 'Setup complete.'
    }
    if ($SetupOnly) { exit 0 }
    Write-Host 'Starting Munshi.'
    & $venvPython -m desktop_agent
    if ($LASTEXITCODE -ne 0) { throw "Munshi exited with code $LASTEXITCODE." }
    exit 0
} catch {
    Write-Host "`nMunshi could not start: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Press any key to close this window.'
    if (-not $SetupOnly -and [Environment]::UserInteractive) {
        $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
    }
    exit 1
}
