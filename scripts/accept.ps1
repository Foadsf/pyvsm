# Windows PowerShell: strict native-backend acceptance, no runtime fallback.
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$previousLocation = Get-Location
$previousTemp = $env:TEMP
$previousTmp = $env:TMP
$previousEncoding = $env:PYTHONIOENCODING
$previousOptional = $env:NGSPICE_OPTIONAL
$previousMcu = $env:RUN_MCU_INTEGRATION
try {
    Set-Location -LiteralPath $projectRoot
    $env:TEMP = Join-Path $projectRoot '.tmp'
    $env:TMP = $env:TEMP
    $env:PYTHONIOENCODING = 'utf-8'
    $env:NGSPICE_OPTIONAL = $null
    $env:RUN_MCU_INTEGRATION = '1'
    New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
    python -m pytest -q -s
    $acceptanceExit = $LASTEXITCODE
} finally {
    Set-Location -LiteralPath $previousLocation.Path
    $env:TEMP = $previousTemp
    $env:TMP = $previousTmp
    $env:PYTHONIOENCODING = $previousEncoding
    $env:NGSPICE_OPTIONAL = $previousOptional
    $env:RUN_MCU_INTEGRATION = $previousMcu
}
exit $acceptanceExit
