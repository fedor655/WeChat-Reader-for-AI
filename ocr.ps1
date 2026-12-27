# Распознаёт текст на картинках средствами Windows, без интернета.  Печатает слова: файл, язык, угол, x0, y0, x1, y1, слово.
# Угол — на сколько градусов распознаватель счёл картинку повёрнутой: рамки слов он отдаёт уже после поворота.
param([Parameter(Mandatory)][string]$Folder)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-Op($op, $type) { $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $task.Wait(); $task.Result }

$engines = [ordered]@{}
foreach ($tag in 'ru', 'en-US') {
    $engines[$tag.Substring(0, 2)] = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($tag))
    if (-not $engines[$tag.Substring(0, 2)]) { throw "в Windows нет распознавания для языка $tag, добавь этот язык в Параметрах" }
}
$out = New-Object Text.StringBuilder
foreach ($f in Get-ChildItem -LiteralPath $Folder -Filter *.png | Sort-Object Name) {
    $file = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($f.FullName)) ([Windows.Storage.StorageFile])
    $stream = Wait-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Wait-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    foreach ($lang in $engines.Keys) {
        $found = Wait-Op ($engines[$lang].RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $angle = ([double]$found.TextAngle).ToString([Globalization.CultureInfo]::InvariantCulture)
        foreach ($line in $found.Lines) {
            foreach ($w in $line.Words) {
                $r = $w.BoundingRect
                $null = $out.Append(($f.BaseName, $lang, $angle, [int]$r.X, [int]$r.Y, [int]($r.X + $r.Width), [int]($r.Y + $r.Height), $w.Text) -join "`t").Append("`n")
            }
        }
    }
    $stream.Dispose()
}
[Console]::Out.Write($out.ToString())
