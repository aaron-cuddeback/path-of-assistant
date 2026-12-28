[CmdletBinding()]
param(
    [switch]$SkipShortcuts,
    [switch]$SkipLaunch,
    [switch]$NoPause
)

# Keep Continue so native tools writing warnings to stderr (pip, winget)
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
$RequirementsLockFile = Join-Path $BackendDir "requirements.lock.txt"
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

function Write-DefaultEnvFile {
    if (Test-Path $EnvFile) {
        Write-Ok "Keeping your existing backend/.env settings."
        return
    }
    if (-not (Test-Path $EnvExampleFile)) {
        Stop-WithError "Missing backend/.env.example." "Re-run the Path of Assistant installer to restore the app files."
    }
    $content = [System.IO.File]::ReadAllText($EnvExampleFile, [System.Text.Encoding]::UTF8)
    $utf8NoBom = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($EnvFile, $content, $utf8NoBom)
    Write-Ok "Created backend/.env (configure GEMINI_API_KEY here or in the in-app Settings dialog)."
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

# [1/3] Python 3.11+
Write-Step "1/3" "Checking Python..."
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

# [2/3] Python venv, packages & .env
Write-Step "2/3" "Setting up app environment..."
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
if (-not (Test-Path $RequirementsLockFile)) {
    Stop-WithError "Missing backend/requirements.lock.txt." `
        "Re-run the Path of Assistant installer to restore hash-locked dependencies."
}
& $VenvPython -m pip install --disable-pip-version-check --require-hashes -r $RequirementsLockFile
if ($LASTEXITCODE -ne 0) {
    Stop-WithError "Could not install Python packages." `
        "Check your internet connection and run Path of Assistant Setup again."
}
Write-Ok "App packages installed."

Write-DefaultEnvFile

# [3/3] Shortcuts & Launch
Write-Step "3/3" "Finishing up..."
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
        Write-Host "Configure GEMINI_API_KEY in the in-app Settings dialog or backend/.env to enable AI chat." -ForegroundColor White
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
