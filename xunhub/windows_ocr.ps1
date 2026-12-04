# Experimental offline bridge. Windows.Media.Ocr desktop support requires package identity.
# Use Windows PowerShell 5.1; this script never discovers windows or downloads language packs.
param([Parameter(Mandatory=$true)][string]$EvidenceRoot)
$ErrorActionPreference = 'Stop'
$taskEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $taskEncoding
[Console]::OutputEncoding = $taskEncoding
$OutputEncoding = $taskEncoding

function Write-Response($Value) {
    [Console]::WriteLine(($Value | ConvertTo-Json -Compress -Depth 4))
    [Console]::Out.Flush()
}

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $taskMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetGenericArguments().Length -eq 1 -and $_.GetParameters().Length -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Wait-Operation($Operation, [Type]$ResultType) {
        $task = $taskMethod.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
        $task.Wait()
        $task.Result
    }
    $taskLanguage = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('zh-Hans-CN')
    $taskEngine = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]::TryCreateFromLanguage($taskLanguage)
    if ($null -eq $taskEngine) { throw 'OCR unavailable' }
    $taskRoot = [IO.Path]::GetFullPath($EvidenceRoot).TrimEnd([char]'\')
} catch {
    Write-Response @{error='ocr_unavailable'}
    exit 1
}

while ($null -ne ($taskLine = [Console]::ReadLine())) {
    $taskStream = $null
    $taskBitmap = $null
    try {
        if ($taskLine.Length -gt 8192) { throw 'Request too large' }
        $taskRequest = $taskLine | ConvertFrom-Json
        if ($taskRequest.path -isnot [string] -or [string]::IsNullOrWhiteSpace($taskRequest.path)) { throw 'Invalid path' }
        $taskPath = [IO.Path]::GetFullPath($taskRequest.path)
        if ($taskPath.StartsWith('\\') -or [IO.Path]::GetDirectoryName($taskPath) -ne $taskRoot -or
            [IO.Path]::GetFileName($taskPath) -notmatch '^[0-9a-f]{64}\.png$') { throw 'Path outside evidence' }
        if ((Get-Item -LiteralPath $taskPath).Length -gt 33554432) { throw 'Image too large' }
        $taskFile = Wait-Operation ([Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]::GetFileFromPathAsync($taskPath)) ([Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime])
        $taskStream = Wait-Operation ($taskFile.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime])
        $taskDecoder = Wait-Operation ([Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]::CreateAsync($taskStream)) ([Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime])
        if ($taskDecoder.PixelWidth -gt [Windows.Media.Ocr.OcrEngine]::MaxImageDimension -or
            $taskDecoder.PixelHeight -gt [Windows.Media.Ocr.OcrEngine]::MaxImageDimension) { throw 'Image dimensions too large' }
        $taskBitmap = Wait-Operation ($taskDecoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap,Windows.Foundation,ContentType=WindowsRuntime])
        $taskResult = Wait-Operation ($taskEngine.RecognizeAsync($taskBitmap)) ([Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime])
        $taskLines = @($taskResult.Lines | ForEach-Object { $_.Text })
        Write-Response @{text=($taskLines -join "`n")}
    } catch {
        Write-Response @{error='ocr_failed'}
    } finally {
        if ($null -ne $taskBitmap) { $taskBitmap.Dispose() }
        if ($null -ne $taskStream) { $taskStream.Dispose() }
    }
}
