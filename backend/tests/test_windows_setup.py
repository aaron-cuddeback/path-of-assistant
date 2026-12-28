"""Regression tests for installer/setup.ps1 (Windows PowerShell 5.1)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SETUP_PS1 = Path(__file__).resolve().parents[2] / "installer" / "setup.ps1"

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not shutil.which("powershell"),
    reason="needs Windows PowerShell",
)

# Loads one function out of setup.ps1 without running the setup itself, and
# stubs everything around it except the winget call.
HARNESS = r"""
$ErrorActionPreference = "Continue"
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:POA_SETUP, [ref]$null, [ref]$null)
$fn = $ast.Find({
    param($n)
    $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $env:POA_FUNCTION
}, $true)
. ([scriptblock]::Create($fn.Extent.Text))
function Write-Info {}
function Write-Log {}
function Write-WarnLine {}
function Update-SessionPath {}
function Invoke-WebRequest { throw "no network in tests" }
function Find-PythonExe { if ($env:POA_FOUND) { return @{ Path = "C:\fake\python.exe"; Version = "3.12.10" } }; return $null }
$result = & $env:POA_FUNCTION
$type = if ($null -eq $result) { "null" } else { $result.GetType().Name }
$json = @{ type = $type; text = "$result" } | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText($env:POA_RESULT, $json)
"""


def run_install(tmp_path, function, found):
    (tmp_path / "winget.cmd").write_text("@echo Instalado correctamente\r\n@echo Listo\r\n")
    script = tmp_path / "harness.ps1"
    script.write_text(HARNESS)
    result = tmp_path / "result.json"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "TEMP": str(tmp_path),
        "POA_SETUP": str(SETUP_PS1),
        "POA_FUNCTION": function,
        "POA_FOUND": "1" if found else "",
        "POA_RESULT": str(result),
    }
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
    )
    assert result.exists(), proc.stderr
    # winget's progress must stay visible to the user
    assert "Instalado correctamente" in proc.stdout
    return json.loads(result.read_text())


def test_python_install_returns_only_the_python_info(tmp_path):
    assert run_install(tmp_path, "Install-Python312", found=True)["type"] == "Hashtable"


def test_failed_install_returns_null(tmp_path):
    assert run_install(tmp_path, "Install-Python312", found=False)["type"] == "null"


def test_setup_ps1_parses_cleanly_in_powershell():
    cmd = (
        "$errs = $null; "
        "[System.Management.Automation.Language.Parser]::ParseFile($env:POA_SETUP, [ref]$null, [ref]$errs) | Out-Null; "
        "if ($errs -and $errs.Count -gt 0) { $errs | ForEach-Object { Write-Error $_.Message }; exit 1 }"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        env={**os.environ, "POA_SETUP": str(SETUP_PS1)},
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
