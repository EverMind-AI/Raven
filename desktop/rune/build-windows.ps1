# Build and stage the Rune desktop executable on Windows.

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

$arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "x64" }
$triple = if ($arch -eq "arm64") { "aarch64-pc-windows-msvc" } else { "x86_64-pc-windows-msvc" }

cargo build --locked --release --target $triple
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$out = Join-Path $here "build\raven-rune-windows-$arch"
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force -Path $out | Out-Null
$binary = Join-Path $out "raven-rune.exe"
Copy-Item (Join-Path $here "target\$triple\release\raven-rune.exe") $binary
Write-Output $binary
