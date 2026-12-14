$ErrorActionPreference = 'Stop'
$buildScript = Join-Path (Split-Path -Parent $PSScriptRoot) 'build\Build-WindowsInstaller.ps1'
& $buildScript
if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
