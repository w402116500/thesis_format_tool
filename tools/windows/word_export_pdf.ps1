param(
    [Parameter(Mandatory = $true)]
    [string]$DocxPath,

    [Parameter(Mandatory = $true)]
    [string]$PdfPath
)

$ErrorActionPreference = "Stop"
$marker = "WORD_EXPORT_PDF_RESULT "

function Write-Result {
    param(
        [bool]$Ok,
        [bool]$Skipped,
        [string]$Message,
        [string]$ErrorType = $null,
        [string]$Pdf = $null
    )
    $payload = @{
        ok = $Ok
        skipped = $Skipped
        message = $Message
        pdf_path = $Pdf
        error_type = $ErrorType
    }
    $payload.GetEnumerator() | Where-Object { $null -eq $_.Value } | ForEach-Object { $payload.Remove($_.Key) }
    Write-Output ($marker + ($payload | ConvertTo-Json -Compress))
}

$word = $null
$document = $null
try {
    if (-not (Test-Path -LiteralPath $DocxPath)) {
        Write-Result -Ok:$false -Skipped:$true -Message "DOCX not found; Word COM PDF export skipped" -ErrorType "DOCX_MISSING"
        exit 0
    }

    $docxFullPath = (Resolve-Path -LiteralPath $DocxPath).Path
    $pdfFullPath = [System.IO.Path]::GetFullPath($PdfPath)
    $pdfDir = Split-Path -Parent $pdfFullPath
    if ($pdfDir) {
        New-Item -ItemType Directory -Force -Path $pdfDir | Out-Null
    }
    if (Test-Path -LiteralPath $pdfFullPath) {
        Remove-Item -LiteralPath $pdfFullPath -Force
    }

    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $document = $word.Documents.Open($docxFullPath, $false, $true)
    # wdExportFormatPDF = 17
    $document.ExportAsFixedFormat($pdfFullPath, 17)
    $document.Close($false)
    $document = $null
    $word.Quit()
    $word = $null

    if (Test-Path -LiteralPath $pdfFullPath) {
        Write-Result -Ok:$true -Skipped:$false -Message "Word COM PDF export completed" -Pdf $pdfFullPath
        exit 0
    }
    Write-Result -Ok:$false -Skipped:$true -Message "Word COM PDF export did not create a PDF; fallback attempted" -ErrorType "PDF_MISSING"
    exit 0
}
catch {
    Write-Result -Ok:$false -Skipped:$true -Message ("Word COM PDF export unavailable: " + $_.Exception.Message) -ErrorType "WORD_COM_UNAVAILABLE"
    exit 0
}
finally {
    if ($null -ne $document) {
        try { $document.Close($false) | Out-Null } catch {}
    }
    if ($null -ne $word) {
        try { $word.Quit() | Out-Null } catch {}
    }
}
