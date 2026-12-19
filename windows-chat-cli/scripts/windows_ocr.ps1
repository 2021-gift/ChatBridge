$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Foundation, ContentType=WindowsRuntime]
$language = [Windows.Globalization.Language]::new('zh-Hans')
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
if ($null -eq $engine) { throw 'Chinese OCR unavailable' }
$reader = [IO.BinaryReader]::new([Console]::OpenStandardInput())
$width = $reader.ReadInt32()
$height = $reader.ReadInt32()
if ($width -lt 1 -or $height -lt 1 -or $width -gt 3000 -or $height -gt 1800) { throw 'Invalid dimensions' }
$bytes = $reader.ReadBytes($width * $height * 4)
if ($bytes.Length -ne $width * $height * 4) { throw 'Incomplete image' }
$buffer = [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer($bytes)
$bitmap = [Windows.Graphics.Imaging.SoftwareBitmap]::CreateCopyFromBuffer(
    $buffer, [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, $width, $height,
    [Windows.Graphics.Imaging.BitmapAlphaMode]::Ignore)
try {
    $action = $engine.RecognizeAsync($bitmap)
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Length -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
    } | Select-Object -First 1
    $job = $method.MakeGenericMethod([Windows.Media.Ocr.OcrResult]).Invoke($null, @($action))
    $result = $job.GetAwaiter().GetResult()
    $items = foreach ($line in $result.Lines) {
        $x = $width
        $y = $height
        $right = 0
        $bottom = 0
        foreach ($word in $line.Words) {
            $r = $word.BoundingRect
            $x = [Math]::Min([double]$x, [double]$r.X)
            $y = [Math]::Min([double]$y, [double]$r.Y)
            $right = [Math]::Max([double]$right, [double]($r.X + $r.Width))
            $bottom = [Math]::Max([double]$bottom, [double]($r.Y + $r.Height))
        }
        [PSCustomObject]@{x=[int]$x; y=[int]$y; width=[int]($right-$x); height=[int]($bottom-$y); text=$line.Text}
    }
    [Console]::Write((ConvertTo-Json -InputObject @($items) -Compress -Depth 4))
} finally {
    $bitmap.Dispose()
}
