[CmdletBinding()]
param(
    [switch]$SkipShortcuts,
    [switch]$SkipLaunch,
    [switch]$NoPause
)

# Keep Continue so native tools writing warnings to stderr (pip, winget, agy)
# never trigger false terminating errors in Windows PowerShell 5.1.
$ErrorActionPreference = "Continue"

try {
    [Console]::Title = "Path of Assistant - Setup"
} catch {}

# Ensure TLS 1.2 for PowerShell 5.1 downloads (Python fallback installer)
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
} catch {}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $ScriptDir
$BackendDir = Join-Path $RootDir "backend"
$DataDir = Join-Path $BackendDir "data"
$VenvDir = Join-Path $BackendDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$RequirementsFile = Join-Path $BackendDir "requirements.txt"
$EnvExampleFile = Join-Path $BackendDir ".env.example"
$EnvFile = Join-Path $BackendDir ".env"

if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}
$LogFile = Join-Path $DataDir "setup.log"

function Write-Log {
    param([string]$Message)
    $stamp = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    try {
        Add-Content -Path $LogFile -Value "[$stamp] $Message" -Encoding UTF8
    } catch {}
}

function Write-Step {
    param([string]$Number, [string]$Title)
    Write-Host ""
    Write-Host "[$Number] $Title" -ForegroundColor Yellow
    Write-Log "STEP [$Number] $Title"
}

function Write-Ok {
    param([string]$Message)
    Write-Host "  OK: $Message" -ForegroundColor Green
    Write-Log "OK: $Message"
}

function Write-Info {
    param([string]$Message)
    Write-Host "  $Message" -ForegroundColor Gray
    Write-Log "INFO: $Message"
}

function Write-WarnLine {
    param([string]$Message)
    Write-Host "  Note: $Message" -ForegroundColor DarkYellow
    Write-Log "WARN: $Message"
}

function Stop-WithError {
    param([string]$Headline, [string]$Details)
    Write-Host ""
    Write-Host "Setup could not finish: $Headline" -ForegroundColor Red
    if ($Details) {
        Write-Host ""
        Write-Host $Details -ForegroundColor White
    }
    Write-Host ""
    Write-Host "Setup log saved at: $LogFile" -ForegroundColor DarkGray
    Write-Log "ERROR: $Headline | $Details"
    if (-not $NoPause) {
        Write-Host ""
        Read-Host "Press Enter to close" | Out-Null
    }
    exit 1
}

function Update-SessionPath {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $extra = @(
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\Scripts"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\Scripts")
    )
    $wgPkgs = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    if (Test-Path $wgPkgs) {
        $agyDirs = Get-ChildItem -Path $wgPkgs -Directory -Filter "Google.AntigravityCLI*" -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending |
            Select-Object -ExpandProperty FullName
        if ($agyDirs) { $extra += $agyDirs }
    }
    $parts = @($userPath, $machinePath) + $extra + @($env:PATH) |
        Where-Object { $_ } |
        ForEach-Object { $_ -split ';' } |
        Where-Object { $_ -and (Test-Path $_) } |
        Select-Object -Unique
    if ($parts) {
        $env:PATH = ($parts -join ';')
    }
}

function Test-PythonCandidate {
    param([string]$ExePath)
    if (-not $ExePath -or -not (Test-Path $ExePath -PathType Leaf)) {
        return $null
    }
    if ($ExePath -like "*\Microsoft\WindowsApps\*") {
        return $null
    }
    try {
        $ver = & $ExePath -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $ver) { return $null }
        $ver = ($ver | Select-Object -First 1).Trim()
        if ($ver -match '^3\.(\d+)\.(\d+)$') {
            $minor = [int]$Matches[1]
            if ($minor -ge 11 -and $minor -le 13) {
                return @{ Path = $ExePath; Version = $ver }
            }
        }
    } catch {}
    return $null
}

function Find-PythonExe {
    $candidates = New-Object System.Collections.Generic.List[string]

    # 1. Windows py launcher (prefer 3.12, then 3.11, then 3.13)
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        foreach ($tag in @("-3.12", "-3.11", "-3.13")) {
            try {
                $found = & $pyCmd.Source $tag -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $found) {
                    $candidates.Add(($found | Select-Object -First 1).Trim())
                }
            } catch {}
        }
    }

    # 2. python on PATH
    foreach ($cmd in (Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($cmd.Source) { $candidates.Add($cmd.Source) }
    }

    # 3. Standard user & system install locations
    foreach ($base in @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python"),
        $env:ProgramFiles,
        "C:\"
    )) {
        foreach ($folder in @("Python312", "Python311", "Python313")) {
            $candidates.Add((Join-Path (Join-Path $base $folder) "python.exe"))
        }
    }

    $seen = @{}
    foreach ($cand in $candidates) {
        if (-not $cand) { continue }
        $key = $cand.ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $hit = Test-PythonCandidate $cand
        if ($hit) { return $hit }
    }
    return $null
}

function Install-Python312 {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Info "Installing Python 3.12 via Windows Package Manager (winget)..."
        Write-Log "Running winget install Python.Python.3.12"
        # Out-Host keeps winget text on screen and out of the return value
        & $winget.Source install --id Python.Python.3.12 -e --source winget --scope user --accept-package-agreements --accept-source-agreements --disable-interactivity | Out-Host
        Update-SessionPath
        $found = Find-PythonExe
        if ($found) { return $found }
        Write-WarnLine "winget did not finish Python 3.12 setup; trying the official python.org installer..."
    }

    $pyUrl = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
    $pyInstaller = Join-Path $env:TEMP "poa-python-3.12.10-amd64.exe"
    Write-Info "Downloading Python 3.12 from python.org..."
    Write-Log "Downloading $pyUrl"
    try {
        Invoke-WebRequest -Uri $pyUrl -OutFile $pyInstaller -UseBasicParsing -TimeoutSec 180 -ErrorAction Stop
        Write-Info "Installing Python 3.12 for your user account (no admin needed)..."
        $proc = Start-Process -FilePath $pyInstaller `
            -ArgumentList "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_test=0", "Include_launcher=0" `
            -Wait -PassThru -ErrorAction Stop
        Write-Log "python.org installer exit code: $($proc.ExitCode)"
    } catch {
        Write-Log "Direct Python install failed: $($_.Exception.Message)"
    } finally {
        Remove-Item -Path $pyInstaller -Force -ErrorAction SilentlyContinue
    }

    Update-SessionPath
    return Find-PythonExe
}

function Find-AgyExe {
    $cmd = Get-Command agy -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source -PathType Leaf)) {
        return $cmd.Source
    }

    $linkPath = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\agy.exe"
    if (Test-Path $linkPath -PathType Leaf) {
        return $linkPath
    }

    $wgPkgs = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    if (Test-Path $wgPkgs) {
        $found = Get-ChildItem -Path $wgPkgs -Directory -Filter "Google.AntigravityCLI*" -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending |
            ForEach-Object { Join-Path $_.FullName "agy.exe" } |
            Where-Object { Test-Path $_ -PathType Leaf } |
            Select-Object -First 1
        if ($found) { return $found }
    }

    $userBin = Join-Path $env:USERPROFILE ".antigravity\bin\agy.exe"
    if (Test-Path $userBin -PathType Leaf) {
        return $userBin
    }

    return $null
}

function Install-AgyCli {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) {
        return $null
    }
    Write-Info "Installing Antigravity CLI (free Google AI engine)..."
    Write-Log "Running winget install Google.AntigravityCLI"
    # Out-Host keeps winget text on screen and out of the return value
    & $winget.Source install --id Google.AntigravityCLI -e --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity | Out-Host
    Update-SessionPath
    return Find-AgyExe
}

function Write-DefaultEnvFile {
    if (Test-Path $EnvFile) {
        Write-Ok "Keeping your existing backend/.env settings."
        return
    }
    if (-not (Test-Path $EnvExampleFile)) {
        Stop-WithError "Missing backend/.env.example." "Re-run the Path of Assistant installer to restore the app files."
    }
    $content = [System.IO.File]::ReadAllText($EnvExampleFile, [System.Text.Encoding]::UTF8)
    $content = $content -replace '(?m)^CLI_PROVIDER=.*$', 'CLI_PROVIDER=agy'
    $content = $content -replace '(?m)^AGY_FAST_MODEL=.*$', 'AGY_FAST_MODEL=gemini-4-hydrogen-low'
    $content = $content -replace '(?m)^AGY_AUTO_MODEL=.*$', 'AGY_AUTO_MODEL=gemini-4-hydrogen-medium'
    $content = $content -replace '(?m)^AGY_DEEP_MODEL=.*$', 'AGY_DEEP_MODEL=gemini-4-hydrogen-high'
    $utf8NoBom = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($EnvFile, $content, $utf8NoBom)
    Write-Ok "Created backend/.env with free Google (Antigravity) defaults."
}

function New-AppShortcuts {
    $wsh = New-Object -ComObject WScript.Shell
    $vbsPath = Join-Path $RootDir "launch_app.vbs"
    $iconPath = Join-Path $RootDir "assets\poe2-oracle.ico"
    $targets = @(
        [Environment]::GetFolderPath("Desktop"),
        (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs")
    )
    foreach ($dir in $targets) {
        if (-not $dir -or -not (Test-Path $dir)) { continue }
        $lnk = $wsh.CreateShortcut((Join-Path $dir "Path of Assistant.lnk"))
        $lnk.TargetPath = "wscript.exe"
        $lnk.Arguments = "`"$vbsPath`""
        $lnk.WorkingDirectory = $RootDir
        if (Test-Path $iconPath) {
            $lnk.IconLocation = "$iconPath,0"
        }
        $lnk.Description = "Path of Assistant - Path of Exile 2 Build & Mechanics Companion"
        $lnk.Save()
    }
    Write-Ok "Created Desktop and Start Menu shortcuts."
}

# --- Main Setup Flow ---

Write-Host "==================================================" -ForegroundColor DarkYellow
Write-Host "  Path of Assistant - Windows Setup" -ForegroundColor Yellow
Write-Host "==================================================" -ForegroundColor DarkYellow
Write-Info "Install folder: $RootDir"
Write-Log "Starting setup in $RootDir"

Update-SessionPath

# [1/5] Python 3.11+
Write-Step "1/5" "Checking Python..."
$venvHealthy = $false
if (Test-Path $VenvPython) {
    $venvCheck = Test-PythonCandidate $VenvPython
    if ($venvCheck) {
        $venvHealthy = $true
        Write-Ok "Using existing app environment (Python $($venvCheck.Version))."
    }
}

$pythonInfo = $null
if (-not $venvHealthy) {
    $pythonInfo = Find-PythonExe
    if (-not $pythonInfo) {
        Write-Info "Python 3.11-3.13 was not found. Installing Python 3.12 (takes about 1 minute)..."
        $pythonInfo = Install-Python312
    }
    if (-not $pythonInfo) {
        Stop-WithError "Python 3.12 could not be installed automatically." `
            "Please download Python 3.12 from https://www.python.org/downloads/ (check 'Add python.exe to PATH'), then run Path of Assistant Setup again."
    }
    Write-Ok "Python $($pythonInfo.Version) found."
}

# [2/5] Antigravity CLI (agy)
Write-Step "2/5" "Checking Antigravity CLI (AI engine)..."
$agyExe = Find-AgyExe
if (-not $agyExe) {
    $agyExe = Install-AgyCli
}
if (-not $agyExe) {
    Stop-WithError "Antigravity CLI (agy) could not be installed automatically." `
        "Please install 'App Installer' from the Microsoft Store (or download Antigravity CLI from https://antigravity.google/), then run Path of Assistant Setup again."
}
Write-Ok "Antigravity CLI found."

# [3/5] Python venv, packages & .env
Write-Step "3/5" "Setting up app environment..."
if (-not $venvHealthy) {
    if (Test-Path $VenvDir) {
        Write-Info "Recreating virtual environment..."
        Remove-Item -Path $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    Write-Info "Creating Python environment..."
    & $pythonInfo.Path -m venv $VenvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPython)) {
        Stop-WithError "Could not create the Python virtual environment." `
            "Try closing any running Path of Assistant windows and running Setup again."
    }
}

Write-Info "Installing app packages (first time takes 1-2 minutes)..."
& $VenvPython -m pip install --upgrade pip --disable-pip-version-check --quiet 2>&1 | Out-Null
& $VenvPython -m pip install --disable-pip-version-check -r $RequirementsFile
if ($LASTEXITCODE -ne 0) {
    Stop-WithError "Could not install Python packages." `
        "Check your internet connection and run Path of Assistant Setup again."
}
Write-Ok "App packages installed."

Write-DefaultEnvFile

# [4/5] Google Sign-In
Write-Step "4/5" "Sign in with Google..."
$signedIn = $false
try {
    & $agyExe login --status 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) { $signedIn = $true }
} catch {}

if ($signedIn) {
    Write-Ok "Already signed in to Google."
} else {
    Write-Host ""
    Write-Host "  A browser window will open so you can sign in with your free Google account." -ForegroundColor Cyan
    Write-Host "  No paid AI subscription or API key is needed." -ForegroundColor Gray
    Write-Host ""
    $loginArgs = @("login")
    while (-not $signedIn) {
        & $agyExe @loginArgs
        try {
            & $agyExe login --status 2>&1 | Out-Null
            if ($LASTEXITCODE -eq 0) { $signedIn = $true }
        } catch {}
        if ($signedIn) {
            Write-Ok "Signed in to Google."
            break
        }
        if ($NoPause) {
            Write-WarnLine "Google sign-in was not completed. You can sign in later by running 'agy login'."
            break
        }
        Write-Host ""
        Write-Host "  Sign-in did not finish. What would you like to do?" -ForegroundColor Yellow
        Write-Host "    [Enter] Try again in the browser"
        Write-Host "    [C]     Sign in with a code (open a link yourself, then paste the code here)"
        Write-Host "    [N]     Skip for now"
        $answer = Read-Host "  Your choice"
        if ($answer -match '^[nN]') {
            Write-WarnLine "Skipped sign-in for now. The overlay still works, and you can sign in later by running 'agy login' (or 'agy login --no-browser')."
            break
        }
        # Re-chosen on every failure, so Enter goes back to the browser after a code attempt
        $loginArgs = @("login")
        if ($answer -match '^\s*[cC]') { $loginArgs += "--no-browser" }
    }
}

# Verify agy models quietly so any first-run issue is logged
if ($signedIn) {
    try {
        $modelsOut = & $agyExe models 2>&1
        if ($LASTEXITCODE -eq 0) {
            Write-Log "agy models check succeeded."
        } else {
            Write-Log "agy models returned exit code ${LASTEXITCODE}: $modelsOut"
        }
    } catch {
        Write-Log "agy models check error: $($_.Exception.Message)"
    }
}

# [5/5] Shortcuts & Launch
Write-Step "5/5" "Finishing up..."
if (-not $SkipShortcuts) {
    New-AppShortcuts
}

if (-not $SkipLaunch) {
    Write-Info "Starting Path of Assistant..."
    $launchScript = Join-Path $RootDir "launch_app.ps1"
    & $launchScript

    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8765/api/health" -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) {
                $ready = $true
                break
            }
        } catch {}
        Start-Sleep -Milliseconds 500
    }

    Write-Host ""
    if ($ready) {
        Write-Host "All done! Path of Assistant is open." -ForegroundColor Green
        Write-Host "You can open it anytime from the Path of Assistant icon on your Desktop." -ForegroundColor White
    } else {
        Write-Host "Setup finished! Open Path of Assistant from your Desktop icon." -ForegroundColor Green
    }
    Write-Log "Setup finished (server_ready=$ready)."
    if (-not $NoPause) {
        Start-Sleep -Seconds 3
    }
} else {
    Write-Ok "Setup complete."
    Write-Log "Setup finished (SkipLaunch)."
}
