param([ValidateSet('keep', 'remove')][string]$DataAction = 'keep')
$ErrorActionPreference = 'Continue'
$appRoot = Split-Path -Parent $PSScriptRoot
$programDataRoot = Join-Path $env:ProgramData 'AdvancedBusinessPOS'
$mariaBin = Join-Path $appRoot 'mariadb\bin'

& sc.exe stop AdvancedBusinessPOS | Out-Null
& sc.exe stop AdvancedBusinessPOSUpdater | Out-Null
& sc.exe stop AdvancedBusinessPOSMariaDB | Out-Null
Start-Sleep -Seconds 3

$serviceExe = Join-Path $appRoot 'POSService.exe'
if (Test-Path -LiteralPath $serviceExe) { & $serviceExe uninstall | Out-Null }
$updaterExe = Join-Path $appRoot 'UpdaterService.exe'
if (Test-Path -LiteralPath $updaterExe) { & $updaterExe uninstall | Out-Null }
& sc.exe delete AdvancedBusinessPOSMariaDB | Out-Null
Remove-NetFirewallRule -DisplayName 'Advanced Business POS (Private network)' -ErrorAction SilentlyContinue

if ($DataAction -eq 'remove' -and (Test-Path -LiteralPath $programDataRoot)) {
    Remove-Item -LiteralPath $programDataRoot -Recurse -Force
}
exit 0
