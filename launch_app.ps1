param([switch]$NoBrowser)
$ErrorActionPreference = "SilentlyContinue"
$DefaultPort = 8765
$MaxPort = 8775
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RootDir "backend"
$DataDir = Join-Path $BackendDir "data"
$PortFile = Join-Path $DataDir "server_port.txt"
$PythonExe = Join-Path $BackendDir ".venv\Scripts\python.exe"

# Refresh PATH from the registry so tools installed by winget (e.g. agy) are found
# immediately without signing out of Windows.
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
$MachinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
$ExtraPaths = @(
    (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links")
)
$WinGetPackages = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
if (Test-Path $WinGetPackages) {
    $AgyPkgDirs = Get-ChildItem -Path $WinGetPackages -Directory -Filter "Google.AntigravityCLI*" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -ExpandProperty FullName
    if ($AgyPkgDirs) { $ExtraPaths += $AgyPkgDirs }
}
$CombinedPaths = @($UserPath, $MachinePath) + $ExtraPaths + @($env:PATH) |
    Where-Object { $_ } |
    ForEach-Object { $_ -split ';' } |
    Where-Object { $_ -and (Test-Path $_) } |
    Select-Object -Unique
if ($CombinedPaths) {
    $env:PATH = ($CombinedPaths -join ';')
}

function Test-ServerReady {
    param([int]$CheckPort)
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$CheckPort/api/health" -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -ne 200) { return $false }
        $json = $r.Content | ConvertFrom-Json
        return ($json.status -eq "ok")
    } catch {
        return $false
    }
}

function Test-PortFree {
    param([int]$CheckPort)
    $listener = $null
    try {
        $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $CheckPort)
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($listener) { $listener.Stop() }
    }
}

function Find-RunningPort {
    $candidates = @()
    if (Test-Path $PortFile) {
        $saved = (Get-Content -Path $PortFile -Raw -ErrorAction SilentlyContinue).Trim()
        if ($saved -match '^\d+$') { $candidates += [int]$saved }
    }
    $candidates += ($DefaultPort..$MaxPort)
    foreach ($p in ($candidates | Select-Object -Unique)) {
        $listening = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue
        if ($listening -and (Test-ServerReady -CheckPort $p)) { return $p }
    }
    return $null
}

function Find-FreePort {
    foreach ($p in ($DefaultPort..$MaxPort)) {
        if (Test-PortFree -CheckPort $p) { return $p }
    }
    return $DefaultPort
}

# Give the server a moment to finish sending the restart response before stopping it.
if ($NoBrowser) { Start-Sleep -Milliseconds 800 }

$RunningPort = Find-RunningPort

# Auto-updates are disabled on this hardened fork; remove any stale flag without running pip.
$UpdateFlag = Join-Path $DataDir "update_pending.txt"
if (Test-Path $UpdateFlag) {
    Remove-Item -Path $UpdateFlag -Force
}

if ($RunningPort) {
    $Port = $RunningPort
} else {
    $Port = Find-FreePort
    if (-not (Test-Path $DataDir)) { New-Item -ItemType Directory -Path $DataDir -Force | Out-Null }
    Set-Content -Path $PortFile -Value "$Port" -NoNewline

    Start-Process -FilePath $PythonExe `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$Port" `
        -WorkingDirectory $BackendDir `
        -WindowStyle Hidden

    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 400
        if (Test-ServerReady -CheckPort $Port) { break }
    }
}

$Url = "http://127.0.0.1:$Port"
$TokenFile = Join-Path $DataDir "server_token"
if (Test-Path $TokenFile) {
    $ServerToken = (Get-Content -Path $TokenFile -Raw).Trim()
    if ($ServerToken) {
        $Url = "$Url/#token=$ServerToken"
    }
}

if (-not $NoBrowser) {
    # Respect the "Open in standalone window" choice from backend/data/app_settings.json (default on)
    $OpenInAppWindow = $true
    $AppSettingsPath = Join-Path $BackendDir "data\app_settings.json"
    if (Test-Path $AppSettingsPath) {
        try {
            $AppSettings = Get-Content -Path $AppSettingsPath -Raw | ConvertFrom-Json
            if ($AppSettings.open_in_app_window -eq $false) {
                $OpenInAppWindow = $false
            }
        } catch {}
    }

    if ($OpenInAppWindow) {
        # Launch in standalone desktop app mode (no address bar, no tabs)
        $BrowserPaths = @(
            "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
            "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
            "$env:LocalAppData\Google\Chrome\Application\chrome.exe",
            "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
            "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
        )
        $Browser = $BrowserPaths | Where-Object { Test-Path $_ } | Select-Object -First 1
    } else {
        $Browser = $null
    }

    if ($Browser) {
        Start-Process -FilePath $Browser -ArgumentList "--app=$Url", "--window-size=1180,820"
    } else {
        Start-Process $Url
    }
}
