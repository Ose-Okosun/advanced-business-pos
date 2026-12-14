$ErrorActionPreference = 'Stop'

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$installerRoot = Join-Path $projectRoot 'installer'
$updaterRoot = Join-Path $projectRoot 'updater'
$applicationRoot = Join-Path $projectRoot 'application'
$vendorRoot = Join-Path $PSScriptRoot '.cache\vendor'
$stageRoot = Join-Path $installerRoot 'stage'
$workRoot = Join-Path $PSScriptRoot '.generated'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$checksumFile = Join-Path $PSScriptRoot 'third-party-checksums.json'
$manifest = Get-Content -LiteralPath $checksumFile -Raw | ConvertFrom-Json
$versionFile = Join-Path $applicationRoot 'VERSION'
$version = (Get-Content -LiteralPath $versionFile -Raw -Encoding ASCII).Trim()
$outputRoot = if ($env:POS_OUTPUT_DIR) { $env:POS_OUTPUT_DIR } else { Split-Path -Parent $projectRoot }
$installer = Join-Path $outputRoot 'AdvancedBusinessPOS-Setup.exe'

if ($version -notmatch '^\d+\.\d+\.\d+$') { throw "VERSION must contain a three-part version, found '$version'." }
$versionParts = $version.Split('.')
$fourPartVersion = "$version.0"
New-Item -ItemType Directory -Force -Path $vendorRoot, $outputRoot | Out-Null

function Get-VerifiedDownload($item) {
    $destination = Join-Path $vendorRoot $item.file
    if (-not (Test-Path -LiteralPath $destination)) {
        Write-Host "Downloading $($item.file) from its pinned official URL..."
        Invoke-WebRequest -Uri $item.url -OutFile $destination -UseBasicParsing
    }
    $actual = (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash
    if ($actual -ne $item.sha256.ToUpperInvariant()) {
        throw "SHA-256 verification failed for $destination. Expected $($item.sha256), got $actual."
    }
    return $destination
}

$mariaZip = Get-VerifiedDownload $manifest.mariadb
$winSw = Get-VerifiedDownload $manifest.winsw
$vcRedist = Get-VerifiedDownload $manifest.vc_redist_x64
$compiler = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
    (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe')
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1

foreach ($required in @($python, $compiler, $mariaZip, $winSw, $vcRedist)) {
    if (-not $required -or -not (Test-Path -LiteralPath $required)) { throw "Build requirement is missing: $required. See docs/BUILD.md." }
}
if (-not (Test-Path -LiteralPath (Join-Path $installerRoot 'licenses\WinSW-LICENSE.txt'))) {
    throw 'The WinSW license text is missing from installer/licenses/WinSW-LICENSE.txt.'
}

function Assert-ContainedPath([string]$candidate, [string]$parent) {
    $full = [IO.Path]::GetFullPath($candidate).TrimEnd('\') + '\'
    $root = [IO.Path]::GetFullPath($parent).TrimEnd('\') + '\'
    if (-not $full.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to modify a path outside the project: $candidate"
    }
}
Assert-ContainedPath $stageRoot $installerRoot
Assert-ContainedPath $workRoot $PSScriptRoot

Add-Type -AssemblyName System.IO.Compression.FileSystem
if (Test-Path -LiteralPath $stageRoot) { Remove-Item -LiteralPath $stageRoot -Recurse -Force }
if (Test-Path -LiteralPath $workRoot) { Remove-Item -LiteralPath $workRoot -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stageRoot, $workRoot, (Join-Path $stageRoot 'mariadb') | Out-Null

& "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File (Join-Path $installerRoot 'make-icon.ps1')
if ($LASTEXITCODE -ne 0) { throw 'The POS desktop icon could not be generated.' }

$archive = [IO.Compression.ZipFile]::OpenRead($mariaZip)
try {
    $prefix = "mariadb-$($manifest.mariadb.version)-winx64/"
    $requiredExecutables = @('mariadbd.exe', 'mariadb-install-db.exe', 'mariadb.exe', 'mariadb-dump.exe')
    foreach ($entry in $archive.Entries) {
        if (-not $entry.FullName.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { continue }
        $relative = $entry.FullName.Substring($prefix.Length)
        if (-not $relative) { continue }
        $keep = $false
        if ($relative.StartsWith('share/', [StringComparison]::OrdinalIgnoreCase) -or
            $relative.StartsWith('lib/', [StringComparison]::OrdinalIgnoreCase)) {
            $keep = $true
        } elseif ($relative.StartsWith('bin/', [StringComparison]::OrdinalIgnoreCase)) {
            $leaf = [IO.Path]::GetFileName($relative)
            $extension = [IO.Path]::GetExtension($relative)
            $keep = $extension -ieq '.dll' -or $requiredExecutables -contains $leaf
        } elseif ($relative -notmatch '/') {
            $keep = $relative -in @('COPYING', 'CREDITS', 'README.md', 'THIRDPARTY')
        }
        if (-not $keep) { continue }
        $target = Join-Path (Join-Path $stageRoot 'mariadb') ($relative.Replace('/', '\'))
        if ($entry.FullName.EndsWith('/')) {
            New-Item -ItemType Directory -Force -Path $target | Out-Null
            continue
        }
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        $sourceStream = $entry.Open()
        $targetStream = [IO.File]::Create($target)
        try { $sourceStream.CopyTo($targetStream) } finally { $targetStream.Dispose(); $sourceStream.Dispose() }
    }
} finally { $archive.Dispose() }

$mariaServer = Join-Path $stageRoot 'mariadb\bin\mariadbd.exe'
$mariaInstaller = Join-Path $stageRoot 'mariadb\bin\mariadb-install-db.exe'
if (-not (Test-Path -LiteralPath $mariaServer) -or -not (Test-Path -LiteralPath $mariaInstaller)) {
    throw 'The pinned MariaDB ZIP did not contain the Windows server and initialization tools.'
}
Copy-Item -LiteralPath $mariaServer -Destination (Join-Path $stageRoot 'mariadb\bin\mysqld.exe')
Copy-Item -LiteralPath $vcRedist -Destination (Join-Path $stageRoot 'VC_redist.x64.exe')

$pythonBase = (& $python -c "import sys; print(sys.base_prefix)").Trim()
$pythonLicense = Join-Path $pythonBase 'LICENSE.txt'
if (-not (Test-Path -LiteralPath $pythonLicense)) { throw 'The Python 3.12 license file was not found beside the build interpreter.' }
New-Item -ItemType Directory -Force -Path (Join-Path $stageRoot 'licenses') | Out-Null
Copy-Item -LiteralPath $pythonLicense -Destination (Join-Path $stageRoot 'licenses\Python-LICENSE.txt')
Copy-Item -LiteralPath (Join-Path $installerRoot 'THIRD-PARTY-NOTICES.md') -Destination (Join-Path $stageRoot 'THIRD-PARTY-NOTICES.md')
Copy-Item -LiteralPath (Join-Path $installerRoot 'licenses\WinSW-LICENSE.txt') -Destination (Join-Path $stageRoot 'WinSW-LICENSE.txt')

$env:PYTHONPATH = "$applicationRoot;$updaterRoot"
& $python -m PyInstaller --noconfirm --clean --onedir --windowed --noupx --name POS --paths $applicationRoot --paths $updaterRoot --add-data "$versionFile;." --distpath $stageRoot --workpath (Join-Path $workRoot 'pyinstaller') --specpath (Join-Path $workRoot 'spec') (Join-Path $installerRoot 'pos_entry.py')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller could not package the POS application.' }

& $python -m PyInstaller --noconfirm --clean --onefile --windowed --noupx --name UpdateRunner --paths $updaterRoot --distpath (Join-Path $workRoot 'updater-runner-dist') --workpath (Join-Path $workRoot 'updater-runner-work') --specpath (Join-Path $workRoot 'updater-runner-spec') (Join-Path $updaterRoot 'update_runner_entry.py')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller could not package the detached update runner.' }
Copy-Item -LiteralPath (Join-Path $workRoot 'updater-runner-dist\UpdateRunner.exe') -Destination (Join-Path $stageRoot 'UpdateRunner.exe')

Copy-Item -LiteralPath $winSw -Destination (Join-Path $stageRoot 'POSService.exe')
Copy-Item -LiteralPath $winSw -Destination (Join-Path $stageRoot 'UpdaterService.exe')
Copy-Item -LiteralPath (Join-Path $installerRoot 'POSService.xml') -Destination $stageRoot
Copy-Item -LiteralPath (Join-Path $installerRoot 'UpdaterService.xml') -Destination $stageRoot
Copy-Item -LiteralPath (Join-Path $applicationRoot 'db') -Destination $stageRoot -Recurse

Push-Location $installerRoot
try {
    & $compiler /Qp "/DAppVersion=$version" "/DAppVersionFourPart=$fourPartVersion" "/O$outputRoot" 'AdvancedBusinessPOS.iss'
    if ($LASTEXITCODE -ne 0) { throw 'Inno Setup reported a compiler error.' }
} finally { Pop-Location }

if (-not (Test-Path -LiteralPath $installer) -or (Get-Item -LiteralPath $installer).Length -lt 20000000) {
    throw 'The installer was not produced or is missing its bundled runtime and database.'
}
Write-Output "Created $installer ($([math]::Round((Get-Item -LiteralPath $installer).Length / 1MB, 1)) MB) for version $version"
