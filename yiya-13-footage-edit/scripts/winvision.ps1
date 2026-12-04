# winvision.ps1 - Windows backend for reframe.osa() (yiya-13-footage-edit).
# Uses only what ships with Windows 10/11: Windows PowerShell 5.1, WinRT (FaceDetector, OcrEngine,
# WordsSegmenter) and System.Drawing. Output JSON matches the macOS JXA scripts in reframe.py / hlcaps.py /
# assemble.py, so the Python side does not change.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File winvision.ps1 <kind> <in.json> <out.txt>
#   kind = faces | ocr | textboxes | tokens | draw ; in.json = {"args": [...]} ; result written UTF-8 to out.txt
# Keep this file ASCII-only: Windows PowerShell 5.1 reads BOM-less scripts in the ANSI code page.
param([string]$Kind, [string]$InFile, [string]$OutFile)
$ErrorActionPreference = 'Stop'
$Inv = [Globalization.CultureInfo]::InvariantCulture
$Utf8 = New-Object Text.UTF8Encoding($false)
$Args2 = (ConvertFrom-Json ([IO.File]::ReadAllText($InFile, $Utf8))).args

function Num($x) { ([double]$x).ToString('R', $Inv) }
function JStr([string]$s) {
  $sb = New-Object Text.StringBuilder
  [void]$sb.Append('"')
  foreach ($c in $s.ToCharArray()) {
    $n = [int]$c
    if ($c -eq '"') { [void]$sb.Append('\"') }
    elseif ($c -eq '\') { [void]$sb.Append('\\') }
    elseif ($n -lt 32) { [void]$sb.Append(('\u{0:x4}' -f $n)) }
    else { [void]$sb.Append($c) }
  }
  [void]$sb.Append('"')
  $sb.ToString()
}
function Done([string]$text) { [IO.File]::WriteAllText($OutFile, $text, $Utf8); exit 0 }

function Init-WinRT {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
  $null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
  $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
  $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
  $script:AsTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
      $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
      $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
}
function Await($op, [Type]$t) {
  $task = $script:AsTask.MakeGenericMethod($t).Invoke($null, @($op))
  [void]$task.Wait(-1)
  $task.Result
}
function Load-Bitmap([string]$path) {
  $f = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
  $s = Await ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  $d = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $b = Await ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $s.Dispose()
  $b
}

# faces: per image [[x, y_bottom_origin, w, h, conf], ...] normalised, like Apple Vision
function Do-Faces {
  Init-WinRT
  $null = [Windows.Media.FaceAnalysis.FaceDetector, Windows.Media.FaceAnalysis, ContentType = WindowsRuntime]
  $det = Await ([Windows.Media.FaceAnalysis.FaceDetector]::CreateAsync()) ([Windows.Media.FaceAnalysis.FaceDetector])
  $T = [System.Collections.Generic.IList[Windows.Media.FaceAnalysis.DetectedFace]]
  $all = @()
  foreach ($p in $Args2) {
    $b = Load-Bitmap $p
    $W = [double]$b.PixelWidth; $H = [double]$b.PixelHeight
    $g = [Windows.Graphics.Imaging.SoftwareBitmap]::Convert($b, [Windows.Graphics.Imaging.BitmapPixelFormat]::Gray8)
    $faces = Await ($det.DetectFacesAsync($g)) $T
    $one = @()
    foreach ($f in $faces) {
      $r = $f.FaceBox
      $one += '[' + (Num ($r.X / $W)) + ',' + (Num (1 - ($r.Y + $r.Height) / $H)) + ',' + (Num ($r.Width / $W)) + ',' + (Num ($r.Height / $H)) + ',1]'
    }
    $all += '[' + ($one -join ',') + ']'
  }
  Done ('[' + ($all -join ',') + ']')
}

function Get-Ocr {
  Init-WinRT
  $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
  $null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
  $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('zh-Hans'))
  if ($null -eq $eng) { $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('zh-CN')) }
  if ($null -eq $eng) { [Console]::Error.WriteLine('NO_ZH_OCR'); exit 3 }
  $eng
}
function IsWordChar([string]$c) { $c -match '^[A-Za-z0-9%.]$' }
# ocr: per image [[text, conf, x, y_top, w, h], ...]; textboxes: per image [[x, y_bottom_origin, w, h], ...]
function Do-Ocr([bool]$Full) {
  $eng = Get-Ocr
  $T = [Windows.Media.Ocr.OcrResult]
  $all = @()
  foreach ($p in $Args2) {
    $b = Load-Bitmap $p
    $W = [double]$b.PixelWidth; $H = [double]$b.PixelHeight
    $res = Await ($eng.RecognizeAsync($b)) $T
    $one = @()
    foreach ($ln in $res.Lines) {
      $x0 = 1e9; $y0 = 1e9; $x1 = -1e9; $y1 = -1e9; $txt = ''
      foreach ($wd in $ln.Words) {  # not $w: PowerShell names ignore case, $w would overwrite $W (image width)
        $r = $wd.BoundingRect
        if ($r.X -lt $x0) { $x0 = $r.X }; if ($r.Y -lt $y0) { $y0 = $r.Y }
        if ($r.X + $r.Width -gt $x1) { $x1 = $r.X + $r.Width }; if ($r.Y + $r.Height -gt $y1) { $y1 = $r.Y + $r.Height }
        # Chinese comes back one character per word; only put spaces back between Latin words / numbers
        if ($txt.Length -gt 0 -and (IsWordChar $txt.Substring($txt.Length - 1)) -and (IsWordChar $wd.Text.Substring(0, 1))) { $txt += ' ' }
        $txt += $wd.Text
      }
      if ($x1 -lt $x0) { continue }
      $nx = $x0 / $W; $nw = ($x1 - $x0) / $W; $nh = ($y1 - $y0) / $H
      if ($Full) { $one += '[' + (JStr $txt) + ',1,' + (Num $nx) + ',' + (Num ($y0 / $H)) + ',' + (Num $nw) + ',' + (Num $nh) + ']' }
      else { $one += '[' + (Num $nx) + ',' + (Num (1 - $y1 / $H)) + ',' + (Num $nw) + ',' + (Num $nh) + ']' }
    }
    $all += '[' + ($one -join ',') + ']'
  }
  Done ('[' + ($all -join ',') + ']')
}

# tokens: args[0] = JSON file with a list of strings; per string [[start, length], ...] in UTF-16 units (same as NSString)
function Do-Tokens {
  $null = [Windows.Data.Text.WordsSegmenter, Windows.Data.Text, ContentType = WindowsRuntime]
  $items = ConvertFrom-Json ([IO.File]::ReadAllText($Args2[0], $Utf8))
  $seg = [Windows.Data.Text.WordsSegmenter]::new('zh-Hans')
  $all = @()
  foreach ($s in @($items)) {
    $one = @()
    if ($s) { foreach ($t in $seg.GetTokens([string]$s)) { $one += '[' + $t.SourceTextSegment.StartPosition + ',' + $t.SourceTextSegment.Length + ']' } }
    $all += '[' + ($one -join ',') + ']'
  }
  Done ('[' + ($all -join ',') + ']')
}

# draw: args[0] = JSON spec list {text,out,size,color[r,g,b 0-1],stroke,box,w,h}; transparent PNGs; prints font used
function Do-Draw {
  Add-Type -AssemblyName System.Drawing
  $spec = ConvertFrom-Json ([IO.File]::ReadAllText($Args2[0], $Utf8))
  $fam = $null
  foreach ($n in @('Microsoft YaHei UI', 'Microsoft YaHei', 'SimHei', 'DengXian', 'Arial')) {
    try { $f = New-Object Drawing.FontFamily($n); if ($f.IsStyleAvailable([Drawing.FontStyle]::Bold)) { $fam = $f; break } } catch { }
  }
  if ($null -eq $fam) { $fam = [Drawing.FontFamily]::GenericSansSerif }
  $bold = [Drawing.FontStyle]::Bold
  $sf = New-Object Drawing.StringFormat
  $sf.Alignment = [Drawing.StringAlignment]::Center; $sf.LineAlignment = [Drawing.StringAlignment]::Center
  foreach ($s in @($spec)) {
    $W = [int]$s.w; $H = [int]$s.h
    $bmp = New-Object Drawing.Bitmap($W, $H, [Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear([Drawing.Color]::Transparent)
    if ($s.text) {
      $size = [double]$s.size
      while ($true) {
        $font = New-Object Drawing.Font($fam, [single]$size, $bold, [Drawing.GraphicsUnit]::Pixel)
        $sz = $g.MeasureString([string]$s.text, $font, (New-Object Drawing.PointF(0, 0)), [Drawing.StringFormat]::GenericTypographic)
        if ($sz.Width -le $W * 0.92 -or $size -le 24) { break }
        $size -= 4
      }
      if ([double]$s.box -gt 0) {
        $bw = [Math]::Min($W, $sz.Width + $size * 0.9); $bh = $sz.Height + $size * 0.4; $rad = $size * 0.25
        $x = ($W - $bw) / 2; $y = ($H - $bh) / 2
        $bp = New-Object Drawing.Drawing2D.GraphicsPath
        $bp.AddArc($x, $y, 2 * $rad, 2 * $rad, 180, 90); $bp.AddArc($x + $bw - 2 * $rad, $y, 2 * $rad, 2 * $rad, 270, 90)
        $bp.AddArc($x + $bw - 2 * $rad, $y + $bh - 2 * $rad, 2 * $rad, 2 * $rad, 0, 90); $bp.AddArc($x, $y + $bh - 2 * $rad, 2 * $rad, 2 * $rad, 90, 90)
        $bp.CloseFigure()
        $g.FillPath((New-Object Drawing.SolidBrush([Drawing.Color]::FromArgb([int](255 * [double]$s.box), 0, 0, 0))), $bp)
      }
      $path = New-Object Drawing.Drawing2D.GraphicsPath
      $path.AddString([string]$s.text, $fam, [int]$bold, [single]$size, (New-Object Drawing.RectangleF(0, 0, $W, $H)), $sf)
      if ([double]$s.stroke -gt 0) {  # same as the Mac version: positive = black outline (percent of font size) under the fill
        $pen = New-Object Drawing.Pen([Drawing.Color]::Black, [single]($size * [double]$s.stroke / 100))
        $pen.LineJoin = [Drawing.Drawing2D.LineJoin]::Round
        $g.DrawPath($pen, $path)
      }
      $c = $s.color
      $g.FillPath((New-Object Drawing.SolidBrush([Drawing.Color]::FromArgb(255, [int](255 * $c[0]), [int](255 * $c[1]), [int](255 * $c[2])))), $path)
    }
    $g.Dispose()
    $bmp.Save([string]$s.out, [Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
  }
  Done $fam.Name
}

switch ($Kind) {
  'faces' { Do-Faces }
  'ocr' { Do-Ocr $true }
  'textboxes' { Do-Ocr $false }
  'tokens' { Do-Tokens }
  'draw' { Do-Draw }
  default { [Console]::Error.WriteLine("unknown kind $Kind"); exit 2 }
}
