<#
Sign a Windows release artifact with signtool.

This script never prints certificate passwords. For PFX signing, place the
password in an environment variable and pass its name via -CertificatePasswordEnv.

Examples:
  powershell -ExecutionPolicy Bypass -File tools/packaging/sign_windows.ps1 `
    -TargetPath dist/installer/ThesisFormatTool-Setup-0.1.0.exe `
    -CertificateThumbprint ABCDEF123456...

  $env:SIGNTOOL_CERT_PASSWORD = "..."
  powershell -ExecutionPolicy Bypass -File tools/packaging/sign_windows.ps1 `
    -TargetPath dist/installer/ThesisFormatTool-Setup-0.1.0.exe `
    -CertificatePath C:\secure\code-signing.pfx `
    -CertificatePasswordEnv SIGNTOOL_CERT_PASSWORD
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$TargetPath,

    [string]$CertificateThumbprint,
    [string]$CertificatePath,
    [string]$CertificatePasswordEnv = "SIGNTOOL_CERT_PASSWORD",
    [string]$TimestampUrl = "http://timestamp.digicert.com",
    [string]$SignToolPath,
    [switch]$SkipIfNoCertificate
)

$ErrorActionPreference = "Stop"
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
chcp 65001 | Out-Null
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

function Find-SignTool {
    param([string]$RequestedPath)
    if ($RequestedPath) {
        if (-not (Test-Path -LiteralPath $RequestedPath)) {
            throw "signtool not found at requested path: $RequestedPath"
        }
        return (Resolve-Path -LiteralPath $RequestedPath).Path
    }

    $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }

    $windowsKits = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
    if (Test-Path -LiteralPath $windowsKits) {
        $candidate = Get-ChildItem -LiteralPath $windowsKits -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match "\\x64\\signtool\.exe$" } |
            Sort-Object FullName -Descending |
            Select-Object -First 1
        if ($candidate) {
            return $candidate.FullName
        }
    }
    return $null
}

$Target = Resolve-Path -LiteralPath $TargetPath -ErrorAction Stop
$SignTool = Find-SignTool -RequestedPath $SignToolPath
if (-not $SignTool) {
    if ($SkipIfNoCertificate) {
        Write-Warning "signtool.exe was not found; skipping signing because -SkipIfNoCertificate was provided."
        exit 0
    }
    throw "signtool.exe was not found. Install Windows SDK or pass -SignToolPath."
}

$Args = @("sign", "/fd", "SHA256", "/tr", $TimestampUrl, "/td", "SHA256")
if ($CertificateThumbprint) {
    $Args += @("/sha", $CertificateThumbprint)
}
elseif ($CertificatePath) {
    $Cert = Resolve-Path -LiteralPath $CertificatePath -ErrorAction Stop
    $Password = [Environment]::GetEnvironmentVariable($CertificatePasswordEnv)
    if (-not $Password) {
        if ($SkipIfNoCertificate) {
            Write-Warning "Certificate password env var '$CertificatePasswordEnv' is missing; skipping signing because -SkipIfNoCertificate was provided."
            exit 0
        }
        throw "Certificate password env var '$CertificatePasswordEnv' is missing."
    }
    $Args += @("/f", $Cert.Path, "/p", $Password)
}
else {
    if ($SkipIfNoCertificate) {
        Write-Warning "No certificate was provided; skipping signing because -SkipIfNoCertificate was provided."
        exit 0
    }
    throw "Provide -CertificateThumbprint or -CertificatePath."
}

$Args += $Target.Path
Write-Host "Signing artifact: $($Target.Path)"
& $SignTool @Args
if ($LASTEXITCODE -ne 0) {
    throw "signtool failed with exit code $LASTEXITCODE."
}

& $SignTool verify /pa /v $Target.Path
if ($LASTEXITCODE -ne 0) {
    throw "signtool verify failed with exit code $LASTEXITCODE."
}

Write-Host "SIGN_WINDOWS_OK $($Target.Path)"
