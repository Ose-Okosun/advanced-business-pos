$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

$iconPath = Join-Path $PSScriptRoot 'assets\pos.ico'
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $iconPath) | Out-Null
$bitmap = [System.Drawing.Bitmap]::new(64, 64, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
$graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$graphics.Clear([System.Drawing.Color]::Transparent)
$green = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::FromArgb(46, 125, 99))
$white = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::White)
$font = [System.Drawing.Font]::new('Segoe UI', 38, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
$format = [System.Drawing.StringFormat]::new()
$format.Alignment = [System.Drawing.StringAlignment]::Center
$format.LineAlignment = [System.Drawing.StringAlignment]::Center
$graphics.FillEllipse($green, 2, 2, 60, 60)
$graphics.DrawString('P', $font, $white, [System.Drawing.RectangleF]::new(0, 0, 64, 64), $format)
$handle = $bitmap.GetHicon()
$icon = [System.Drawing.Icon]::FromHandle($handle)
$stream = [IO.File]::Create($iconPath)
try { $icon.Save($stream) } finally { $stream.Dispose() }
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class ABPOSNative { [DllImport("user32.dll")] public static extern bool DestroyIcon(IntPtr handle); }'
[void][ABPOSNative]::DestroyIcon($handle)
$icon.Dispose(); $font.Dispose(); $white.Dispose(); $green.Dispose(); $format.Dispose(); $graphics.Dispose(); $bitmap.Dispose()
Write-Output "Created $iconPath"
