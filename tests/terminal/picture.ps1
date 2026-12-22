# Prints a picture of the desktop into the log, as JPEG in base64.
param([string] $Name = 'desktop')
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing, System.Windows.Forms
$area = [Windows.Forms.SystemInformation]::VirtualScreen
$picture = New-Object Drawing.Bitmap $area.Width, $area.Height
$pen = [Drawing.Graphics]::FromImage($picture)
$pen.CopyFromScreen($area.Location, [Drawing.Point]::Empty, $area.Size)
$file = Join-Path $env:RUNNER_TEMP "$Name.jpg"
$picture.Save($file, [Drawing.Imaging.ImageFormat]::Jpeg)
[Convert]::ToBase64String([IO.File]::ReadAllBytes($file)) -replace '(.{1,2000})', "JPEG $Name `$1`n" | Write-Host
