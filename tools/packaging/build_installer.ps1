<#
Build the Windows installer from the one-folder PyInstaller distribution.

Prerequisites for full installer build:
  - Inno Setup 6 (ISCC.exe)
  - Optional Windows SDK signtool.exe and code-signing certificate

Usage:
  powershell -ExecutionPolicy Bypass -File tools/packaging/build_installer.ps1

Fast validation without Inno Setup:
  powershell -ExecutionPolicy Bypass -File tools/packaging/build_installer.ps1 -SkipCompile -SkipSigning
#>

[CmdletBinding()]
param(
    [string]$SourceDist,
    [string]$OutputDir,
    [string]$Version = "0.1.0",
    [string]$InnoCompiler,
    [switch]$SkipReleaseQA,
    [switch]$SkipCompile,
    [switch]$SkipSigning,
    [string]$CertificateThumbprint,
    [string]$CertificatePath,
    [string]$CertificatePasswordEnv = "SIGNTOOL_CERT_PASSWORD",
    [string]$SignToolPath
)

$ErrorActionPreference = "Stop"
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
chcp 65001 | Out-Null
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root

if (-not $SourceDist) {
    $SourceDist = Join-Path $Root "dist\ThesisFormatTool"
}
else {
    $SourceDist = (Resolve-Path -LiteralPath $SourceDist).Path
}
if (-not $OutputDir) {
    $OutputDir = Join-Path $Root "dist\installer"
}

$SourceDist = [System.IO.Path]::GetFullPath($SourceDist)
$OutputDir = [System.IO.Path]::GetFullPath($OutputDir)
$InstallerScript = Join-Path $Root "tools\packaging\installer\ThesisFormatTool.iss"
$ReleaseQaScript = Join-Path $Root "tools\packaging\release_qa.py"
$SignScript = Join-Path $Root "tools\packaging\sign_windows.ps1"
$PackagePython = Join-Path $Root ".venv-package\Scripts\python.exe"
$DevPython = Join-Path $Root ".venv\Scripts\python.exe"

function Resolve-Python {
    if (Test-Path -LiteralPath $PackagePython) {
        return $PackagePython
    }
    if (Test-Path -LiteralPath $DevPython) {
        return $DevPython
    }
    $command = Get-Command python -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }
    throw "Python was not found. Build the app first or install Python."
}

function Find-InnoCompiler {
    param([string]$RequestedPath)
    if ($RequestedPath) {
        if (-not (Test-Path -LiteralPath $RequestedPath)) {
            throw "Inno Setup compiler not found at requested path: $RequestedPath"
        }
        return (Resolve-Path -LiteralPath $RequestedPath).Path
    }
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }
    $candidates = @(
        (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
        (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }
    return $null
}

if (-not (Test-Path -LiteralPath $SourceDist)) {
    throw "Source distribution not found: $SourceDist. Run tools\packaging\build_windows.ps1 first."
}
if (-not (Test-Path -LiteralPath (Join-Path $SourceDist "ThesisFormatTool.exe"))) {
    throw "Source distribution does not contain ThesisFormatTool.exe: $SourceDist"
}
if (-not (Test-Path -LiteralPath $InstallerScript)) {
    throw "Installer script not found: $InstallerScript"
}

$Python = Resolve-Python
if (-not $SkipReleaseQA) {
    $QaOutput = Join-Path $Root "build\installer-release-qa-report.json"
    & $Python $ReleaseQaScript --source-dist $SourceDist --work-dir (Join-Path $Root "build\installer-release-qa") --output $QaOutput
    if ($LASTEXITCODE -ne 0) {
        throw "Release QA failed before installer build with exit code $LASTEXITCODE."
    }
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
Write-Host "Installer source: $SourceDist"
Write-Host "Installer output: $OutputDir"
Write-Host "Installer script: $InstallerScript"

if ($SkipCompile) {
    Write-Host "BUILD_INSTALLER_SCRIPT_READY $InstallerScript"
    exit 0
}

$Compiler = Find-InnoCompiler -RequestedPath $InnoCompiler
if (-not $Compiler) {
    throw "Inno Setup compiler (ISCC.exe) was not found. Install Inno Setup 6, pass -InnoCompiler, or use -SkipCompile."
}

$InnoArgs = @(
    "/DMyAppVersion=$Version",
    "/DSourceDir=$SourceDist",
    "/DOutputDir=$OutputDir",
    $InstallerScript
)

& $Compiler @InnoArgs
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup failed with exit code $LASTEXITCODE."
}

$InstallerPath = Join-Path $OutputDir "ThesisFormatTool-Setup-$Version.exe"
if (-not (Test-Path -LiteralPath $InstallerPath)) {
    $InstallerPath = Get-ChildItem -LiteralPath $OutputDir -Filter "ThesisFormatTool-Setup-*.exe" |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1 |
        ForEach-Object { $_.FullName }
}
if (-not $InstallerPath -or -not (Test-Path -LiteralPath $InstallerPath)) {
    throw "Installer build completed but no installer EXE was found in $OutputDir."
}

if (-not $SkipSigning) {
    $SignArgs = @("-TargetPath", $InstallerPath)
    if ($CertificateThumbprint) {
        $SignArgs += @("-CertificateThumbprint", $CertificateThumbprint)
    }
    if ($CertificatePath) {
        $SignArgs += @("-CertificatePath", $CertificatePath, "-CertificatePasswordEnv", $CertificatePasswordEnv)
    }
    if ($SignToolPath) {
        $SignArgs += @("-SignToolPath", $SignToolPath)
    }
    & powershell -NoProfile -ExecutionPolicy Bypass -File $SignScript @SignArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Installer signing failed with exit code $LASTEXITCODE."
    }
}

Write-Host "BUILD_INSTALLER_OK $InstallerPath"
