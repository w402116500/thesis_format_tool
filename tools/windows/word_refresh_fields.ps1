param(
    [Parameter(Mandatory = $true)]
    [string]$DocxPath
)

$ErrorActionPreference = "Stop"
$resultMarker = "WORD_REFRESH_FIELDS_RESULT "
$word = $null
$document = $null

function Emit-RefreshResult {
    param(
        [bool]$Ok,
        [bool]$Skipped,
        [string]$Message,
        [string]$ErrorType = "",
        [int]$UpdatedFields = 0
    )
    $payload = [ordered]@{
        ok = $Ok
        skipped = $Skipped
        message = $Message
        error_type = $ErrorType
        updated_fields = $UpdatedFields
        target_name = [System.IO.Path]::GetFileName($DocxPath)
    } | ConvertTo-Json -Compress
    Write-Output "$resultMarker$payload"
}

try {
    $resolved = Resolve-Path -LiteralPath $DocxPath -ErrorAction Stop
    $target = Get-Item -LiteralPath $resolved.Path -ErrorAction Stop
    if ($target.Extension.ToLowerInvariant() -ne ".docx") {
        Emit-RefreshResult -Ok $false -Skipped $true -Message "目标文件不是 DOCX，已跳过 Word 目录/域刷新" -ErrorType "UNSUPPORTED_FILE"
        exit 2
    }

    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0

    $document = $word.Documents.Open($target.FullName, $false, $false)
    $updated = 0

    foreach ($field in $document.Fields) {
        try {
            [void]$field.Update()
            $updated += 1
        } catch {
            # Continue refreshing the remaining fields; the final result is best-effort.
        }
    }

    foreach ($toc in $document.TablesOfContents) {
        try {
            [void]$toc.Update()
            $updated += 1
        } catch {
        }
    }

    foreach ($storyRange in $document.StoryRanges) {
        $current = $storyRange
        while ($null -ne $current) {
            foreach ($field in $current.Fields) {
                try {
                    [void]$field.Update()
                    $updated += 1
                } catch {
                }
            }
            $current = $current.NextStoryRange
        }
    }

    $document.Save()
    Emit-RefreshResult -Ok $true -Skipped $false -Message "Word 目录/域刷新完成" -UpdatedFields $updated
    exit 0
} catch {
    Emit-RefreshResult -Ok $false -Skipped $true -Message "Word 不可用或域刷新失败，已跳过" -ErrorType "WORD_UNAVAILABLE"
    exit 3
} finally {
    if ($null -ne $document) {
        try {
            $document.Close($false)
        } catch {
        }
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($document)
    }
    if ($null -ne $word) {
        try {
            $word.Quit()
        } catch {
        }
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($word)
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
}
