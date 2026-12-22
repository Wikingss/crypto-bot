# Prints a picture of the desktop into the log, as JPEG in base64.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing, System.Windows.Forms
$area = [Windows.Forms.SystemInformation]::VirtualScreen
$picture = New-Object Drawing.Bitmap $area.Width, $area.Height
$pen = [Drawing.Graphics]::FromImage($picture)
$pen.CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size)
$file = Join-Path $env:RUNNER_TEMP 'desktop.jpg'
$picture.Save($file, [Drawing.Imaging.ImageFormat]::Jpeg)
Write-Host "PICTURE $($area.Width)x$($area.Height)"
[Convert]::ToBase64String([IO.File]::ReadAllBytes($file)) -replace '(.{1,2000})', "JPEG `$1`n" | Write-Host
