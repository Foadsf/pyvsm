# Windows PowerShell: stage official Ubuntu packages locally, without sudo.
param([string]$Distro = 'Ubuntu')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$downloadRoot = Join-Path $projectRoot '_local\backends'
New-Item -ItemType Directory -Force -Path $downloadRoot | Out-Null
if ($downloadRoot -notmatch '^([A-Za-z]):\\(.*)$') {
    throw 'Backend staging requires a local Windows drive path.'
}
$wslDownload = '/mnt/' + $Matches[1].ToLower() + '/' + $Matches[2].Replace('\', '/')
$env:WSL_UTF8 = '1'
wsl.exe -d $Distro --cd $wslDownload -- apt-get download gpsim libpopt0 simavr libsimavr2 libsimavr-dev libsimavr-examples
if ($LASTEXITCODE -ne 0) { throw 'Official package download failed.' }
foreach ($package in Get-ChildItem -LiteralPath $downloadRoot -Filter '*.deb') {
    wsl.exe -d $Distro -- dpkg-deb -x "$wslDownload/$($package.Name)" "$wslDownload/root"
    if ($LASTEXITCODE -ne 0) { throw "Package extraction failed: $($package.Name)" }
}
Write-Output 'Staged gpsim and simavr under _local/backends/root; no system packages changed.'
Write-Output 'AVR debugging also needs the avr-gcc toolchain (including avr-gdb) on Windows.'
Write-Output 'PIC12F629 circuit co-simulation separately needs PIC14_COSIM_DLL and PIC14_PIN_MODEL.'
