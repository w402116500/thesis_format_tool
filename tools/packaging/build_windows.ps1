<#
Build the Windows desktop distribution with PyInstaller.

Usage:
  powershell -ExecutionPolicy Bypass -File tools/packaging/build_windows.ps1

Options:
  -CleanVenv    Recreate .venv-package before installing dependencies
  -SkipTests    Skip compileall/pytest checks before building
  -SkipSmoke    Skip packaged EXE smoke validation
  -SkipReleaseQA
                Skip clean-directory release QA after manifest generation
  -SkipPhase110ReleaseSample
                Skip the real Phase110 latest-output sample run after release QA
  -SkipPhase111ReleaseSample
                Skip the real Phase111 latest-output sample run after release QA
  -Phase110TemplatePath
                Optional explicit template DOCX path for the Phase110 release sample
  -Phase110InputPath
                Optional explicit thesis DOCX path for the Phase110 release sample
  -Phase111TemplatePath
                Optional explicit template DOCX path for the Phase111 release sample
  -Phase111InputPath
                Optional explicit thesis DOCX path for the Phase111 release sample
#>

[CmdletBinding()]
param(
    [switch]$CleanVenv,
    [switch]$SkipTests,
    [switch]$SkipSmoke,
    [switch]$SkipReleaseQA,
    [switch]$SkipPhase110ReleaseSample,
    [switch]$SkipPhase111ReleaseSample,
    [string]$Phase110TemplatePath = "",
    [string]$Phase110InputPath = "",
    [string]$Phase111TemplatePath = "",
    [string]$Phase111InputPath = ""
)

$ErrorActionPreference = "Stop"
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
chcp 65001 | Out-Null
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root
$Venv = Join-Path $Root ".venv-package"
$Python = Join-Path $Venv "Scripts\python.exe"
$PyInstaller = Join-Path $Venv "Scripts\pyinstaller.exe"

if ($CleanVenv -and (Test-Path $Venv)) {
    Remove-Item -LiteralPath $Venv -Recurse -Force
}

if (-not (Test-Path $Python)) {
    py -3 -m venv $Venv
}

& $Python -m pip install --upgrade pip
& $Python -m pip install -r requirements.txt pyinstaller

if (-not $SkipTests) {
    & $Python -m compileall -q tools client tests
    & $Python -m pytest -q
}

& $PyInstaller tools/packaging/thesis_format_tool.spec --clean --noconfirm

$Dist = Join-Path $Root "dist\ThesisFormatTool"
if (-not (Test-Path $Dist)) {
    throw "Build failed: $Dist was not created."
}

$Exe = Join-Path $Dist "ThesisFormatTool.exe"
$SmokeLog = Join-Path $Root "build\packaged-smoke-output.txt"
$SmokeExitCode = $null

Write-Host "Build complete: $Dist"
Write-Host "Run: $Exe"

if (-not $SkipSmoke) {
    $env:THESIS_FORMAT_TOOL_SMOKE = "1"
    $env:QT_QPA_PLATFORM = "offscreen"
    $env:THESIS_FORMAT_TOOL_SMOKE_OUTPUT = $SmokeLog
    try {
        New-Item -ItemType Directory -Force -Path (Split-Path $SmokeLog) | Out-Null
        Remove-Item -LiteralPath $SmokeLog -ErrorAction SilentlyContinue
        $SmokeRawLog = Join-Path $Root "build\packaged-smoke-raw.txt"
        $SmokeErrLog = Join-Path $Root "build\packaged-smoke-error.txt"
        Remove-Item -LiteralPath $SmokeRawLog -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $SmokeErrLog -ErrorAction SilentlyContinue
        $Process = Start-Process `
            -FilePath $Exe `
            -ArgumentList "--smoke" `
            -NoNewWindow `
            -Wait `
            -PassThru `
            -RedirectStandardOutput $SmokeRawLog `
            -RedirectStandardError $SmokeErrLog
        $SmokeExitCode = $LASTEXITCODE
        $SmokeExitCode = $Process.ExitCode
        $CapturedLines = @()
        if (Test-Path $SmokeRawLog) {
            $CapturedLines += Get-Content -LiteralPath $SmokeRawLog -Encoding UTF8
        }
        if (Test-Path $SmokeErrLog) {
            $CapturedLines += Get-Content -LiteralPath $SmokeErrLog -Encoding UTF8
        }
        $ExtraLines = @($CapturedLines | Where-Object { $_ -notmatch "^THESIS_FORMAT_TOOL_SMOKE_OK\s+" })
        if ($ExtraLines.Count -gt 0) {
            if (Test-Path $SmokeLog) {
                Add-Content -LiteralPath $SmokeLog -Value $ExtraLines -Encoding UTF8
            }
            else {
                [System.IO.File]::WriteAllLines($SmokeLog, [string[]]$ExtraLines, $utf8NoBom)
            }
        }
        if (-not (Test-Path $SmokeLog)) {
            [System.IO.File]::WriteAllLines($SmokeLog, [string[]]$CapturedLines, $utf8NoBom)
        }
        Get-Content -LiteralPath $SmokeLog -Encoding UTF8 | ForEach-Object { Write-Host $_ }
        if ($SmokeExitCode -ne 0) {
            throw "Packaged smoke failed with exit code $SmokeExitCode."
        }
    }
    finally {
        Remove-Item Env:\THESIS_FORMAT_TOOL_SMOKE -ErrorAction SilentlyContinue
        Remove-Item Env:\QT_QPA_PLATFORM -ErrorAction SilentlyContinue
        Remove-Item Env:\THESIS_FORMAT_TOOL_SMOKE_OUTPUT -ErrorAction SilentlyContinue
    }
}

$ManifestScript = Join-Path $Root "tools\packaging\release_manifest.py"
$ManifestArgs = @(
    $ManifestScript,
    "--dist-dir", $Dist,
    "--exe-name", "ThesisFormatTool.exe",
    "--manifest-name", "release-manifest.json",
    "--checksums-name", "SHA256SUMS.txt"
)
if ($SkipSmoke) {
    $ManifestArgs += "--smoke-skipped"
}
else {
    $ManifestArgs += @("--smoke-exit-code", "$SmokeExitCode")
    if (Test-Path $SmokeLog) {
        $ManifestArgs += @("--smoke-output", $SmokeLog)
    }
}

& $Python @ManifestArgs
if ($LASTEXITCODE -ne 0) {
    throw "Release manifest generation failed with exit code $LASTEXITCODE."
}

Write-Host "Release manifest: $(Join-Path $Dist 'release-manifest.json')"
Write-Host "Checksums: $(Join-Path $Dist 'SHA256SUMS.txt')"

if (-not $SkipReleaseQA) {
    $ReleaseQaScript = Join-Path $Root "tools\packaging\release_qa.py"
    $ReleaseQaOutput = Join-Path $Root "build\release-qa-report.json"
    $ReleaseQaArgs = @(
        $ReleaseQaScript,
        "--source-dist", $Dist,
        "--work-dir", (Join-Path $Root "build\release-qa"),
        "--output", $ReleaseQaOutput
    )
    if ($SkipSmoke) {
        $ReleaseQaArgs += @("--skip-clean-smoke", "--allow-skipped-build-smoke")
    }
    & $Python @ReleaseQaArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Release QA failed with exit code $LASTEXITCODE."
    }
    Write-Host "Release QA report: $ReleaseQaOutput"
}

if (-not $SkipPhase110ReleaseSample) {
    # Keep the default real-sample file names ASCII-safe in this PS1 source.
    # Windows PowerShell 5.1 can parse UTF-8-without-BOM scripts as ANSI before
    # the runtime UTF-8 console setup executes, which corrupts literal Chinese
    # path strings and makes Test-Path fail.  Build the names from code points
    # instead, while still allowing explicit override paths for other corpora.
    $DefaultTemplateName = (-join ([char[]](0x683C, 0x5F0F, 0x53C2, 0x8003, 0x8BBA, 0x6587))) + ".docx"
    $DefaultThesisName = (-join ([char[]](0x5B66, 0x5206, 0x8BA4, 0x8BC1))) + "(1).docx"
    $TemplateDocx = if ([string]::IsNullOrWhiteSpace($Phase110TemplatePath)) {
        Join-Path (Join-Path $Root "test_thesis") $DefaultTemplateName
    }
    else {
        $Phase110TemplatePath
    }
    $ThesisDocx = if ([string]::IsNullOrWhiteSpace($Phase110InputPath)) {
        Join-Path (Join-Path $Root "test_thesis") $DefaultThesisName
    }
    else {
        $Phase110InputPath
    }
    if ((Test-Path $TemplateDocx) -and (Test-Path $ThesisDocx)) {
        $Phase110Output = Join-Path $Root "build\phase110-release-real"
        $Phase110Db = Join-Path $Root "build\phase110-release-real.sqlite"
        $Phase110Args = @(
            "-m", "tools.cli", "workflow-check",
            "--phase110",
            "--template", $TemplateDocx,
            "--input", $ThesisDocx,
            "--output-dir", $Phase110Output,
            "--db", $Phase110Db
        )
        & $Python @Phase110Args
        if ($LASTEXITCODE -ne 0) {
            throw "Phase110 release sample failed with exit code $LASTEXITCODE."
        }
        Write-Host "Phase110 latest-output: $(Join-Path $Phase110Output 'latest-output.json')"
    }
    else {
        Write-Warning "Skipping Phase110 release sample because test_thesis real DOCX files are not available."
    }
}

if (-not $SkipPhase111ReleaseSample) {
    # Keep default real-sample file names ASCII-safe for Windows PowerShell 5.1.
    $DefaultTemplateName = (-join ([char[]](0x683C, 0x5F0F, 0x53C2, 0x8003, 0x8BBA, 0x6587))) + ".docx"
    $DefaultThesisName = (-join ([char[]](0x5B66, 0x5206, 0x8BA4, 0x8BC1))) + "(1).docx"
    $TemplateDocx = if ([string]::IsNullOrWhiteSpace($Phase111TemplatePath)) {
        Join-Path (Join-Path $Root "test_thesis") $DefaultTemplateName
    }
    else {
        $Phase111TemplatePath
    }
    $ThesisDocx = if ([string]::IsNullOrWhiteSpace($Phase111InputPath)) {
        Join-Path (Join-Path $Root "test_thesis") $DefaultThesisName
    }
    else {
        $Phase111InputPath
    }
    if ((Test-Path $TemplateDocx) -and (Test-Path $ThesisDocx)) {
        $Phase111Output = Join-Path $Root "build\phase111-workflow-check-real"
        $Phase111Db = Join-Path $Root "build\phase111-workflow-check-real.sqlite"
        $Phase111Args = @(
            "-m", "tools.cli", "workflow-check",
            "--phase111",
            "--template", $TemplateDocx,
            "--input", $ThesisDocx,
            "--output-dir", $Phase111Output,
            "--db", $Phase111Db
        )
        & $Python @Phase111Args
        if ($LASTEXITCODE -ne 0) {
            throw "Phase111 release sample failed with exit code $LASTEXITCODE."
        }
        Write-Host "Phase111 latest-output: $(Join-Path $Phase111Output 'latest-output.json')"
    }
    else {
        Write-Warning "Skipping Phase111 release sample because test_thesis real DOCX files are not available."
    }
}
