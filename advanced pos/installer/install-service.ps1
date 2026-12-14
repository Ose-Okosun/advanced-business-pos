param([string]$SetupExe = '')
$ErrorActionPreference = 'Stop'

$appRoot = Split-Path -Parent $PSScriptRoot
$appVersion = (Get-Content -LiteralPath (Join-Path $appRoot 'VERSION') -Raw -Encoding ASCII).Trim()
if ($appVersion -notmatch '^\d+\.\d+\.\d+$') { throw "The installed VERSION file is invalid: $appVersion" }
$programDataRoot = Join-Path $env:ProgramData 'AdvancedBusinessPOS'
$dataRoot = Join-Path $programDataRoot 'data'
$spoolRoot = Join-Path $programDataRoot 'spool'
$mariaBin = Join-Path $appRoot 'mariadb\bin'
$pythonApp = Join-Path $appRoot 'server\POS.exe'
$dbService = 'AdvancedBusinessPOSMariaDB'
$posService = 'AdvancedBusinessPOS'
$log = Join-Path $programDataRoot 'install.log'

function Write-Log([string]$text) {
    Add-Content -LiteralPath $log -Value "$(Get-Date -Format s) $text" -Encoding UTF8
}

function Invoke-Hidden([string]$file, [string]$arguments, [string]$stdinPath = $null, [switch]$ReturnOutput) {
    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = $file
    $start.Arguments = $arguments
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    if ($stdinPath) { $start.RedirectStandardInput = $true }
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $start
    [void]$process.Start()
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    if ($stdinPath) {
        $sql = [IO.File]::ReadAllText($stdinPath, [Text.Encoding]::UTF8)
        $process.StandardInput.Write($sql)
        $process.StandardInput.Close()
    }
    $process.WaitForExit()
    $outText = $stdout.Result
    $errText = $stderr.Result
    if ($outText) { Write-Log $outText.Trim() }
    if ($errText) { Write-Log $errText.Trim() }
    $code = $process.ExitCode
    $process.Dispose()
    if ($code -ne 0) { throw "$([IO.Path]::GetFileName($file)) failed (exit code $code). $($errText.Trim())" }
    if ($ReturnOutput) { return $outText }
}

function New-Secret {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
}

function Set-SystemOnlyAcl([string]$path) {
    # Only change this directory. Applying /T here would replace ACLs beneath
    # ProgramData, including MariaDB's data files, during an upgrade.
    & icacls.exe $path /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not secure $path." }
}

function Repair-SystemOnlyTreeAcl([string]$path) {
    if (-not (Test-Path -LiteralPath $path -PathType Container)) { return }
    & takeown.exe /F $path /A /R /D Y | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not repair ownership under $path." }
    & icacls.exe $path /reset /T | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not reset inherited permissions under $path." }
    & icacls.exe $path /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not secure $path." }
    & icacls.exe $path /grant '*S-1-5-18:F' '*S-1-5-32-544:F' /T | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not repair permissions beneath $path." }
}

function Set-SystemOnlyFileAcl([string]$path) {
    & icacls.exe $path /inheritance:r /grant:r '*S-1-5-18:F' '*S-1-5-32-544:F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not secure $path." }
}

function Repair-MariaDbDataAcl([string]$path, [switch]$IncludeServiceAccount) {
    if (-not (Test-Path -LiteralPath $path -PathType Container)) {
        throw "MariaDB data directory is missing: $path"
    }
    $identities = @('*S-1-5-18', '*S-1-5-32-544')
    $serviceLabel = 'SYSTEM and Administrators'
    if ($IncludeServiceAccount) {
        $serviceAccount = New-Object System.Security.Principal.NTAccount("NT SERVICE\$dbService")
        $serviceSid = $serviceAccount.Translate([System.Security.Principal.SecurityIdentifier]).Value
        $identities += "*$serviceSid"
        $serviceLabel += ", $serviceAccount"
    }

    # Reclaim ownership first so an empty or damaged DACL cannot block repair.
    & takeown.exe /F $path /A /R /D Y | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not take ownership of the MariaDB data directory: $path" }

    $inheritableEntries = @($identities | ForEach-Object { "${_}:(OI)(CI)F" })
    & icacls.exe $path /inheritance:r /grant:r $inheritableEntries | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not set MariaDB data directory permissions: $path" }

    # Add direct full-control entries to every existing item as well as the
    # inheritable entries on the root, so old protected/empty child ACLs recover.
    $directEntries = @($identities | ForEach-Object { "${_}:F" })
    & icacls.exe $path /grant $directEntries /T | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not restore permissions throughout the MariaDB data directory: $path" }
    Write-Log "Restored MariaDB data permissions for $serviceLabel."
}

function New-VerifiedDatabaseBackup([string]$rootClient) {
    $backupDir = Join-Path $programDataRoot 'backups'
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    Set-SystemOnlyAcl $backupDir
    $version = (Get-Content -LiteralPath (Join-Path $appRoot 'VERSION') -Raw -Encoding ASCII).Trim()
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $backup = Join-Path $backupDir "pre-migration-$version-$stamp.sql"
    $dump = Join-Path $mariaBin 'mariadb-dump.exe'
    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = $dump
    $start.Arguments = "--defaults-extra-file=`"$rootClient`" --skip-ssl --single-transaction --routines --events --triggers --add-drop-table --databases shop"
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $start
    [void]$process.Start()
    $stderr = $process.StandardError.ReadToEndAsync()
    $out = [IO.File]::Create($backup)
    try { $process.StandardOutput.BaseStream.CopyTo($out) } finally { $out.Dispose() }
    $process.WaitForExit()
    $errText = $stderr.Result
    $code = $process.ExitCode
    $process.Dispose()
    if ($code -ne 0) {
        Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
        throw "MariaDB backup failed (exit code $code). $($errText.Trim())"
    }
    if (-not (Test-Path -LiteralPath $backup) -or (Get-Item -LiteralPath $backup).Length -lt 1024) {
        throw 'The database backup is missing or too small to be valid.'
    }
    $stream = [IO.File]::OpenRead($backup)
    try {
        $head = New-Object byte[] 8192
        $read = $stream.Read($head, 0, $head.Length)
        $null = $stream.Seek([Math]::Max(0, $stream.Length - 8192), [IO.SeekOrigin]::Begin)
        $tail = New-Object byte[] ([int][Math]::Min(8192, $stream.Length))
        $tailRead = $stream.Read($tail, 0, $tail.Length)
    } finally { $stream.Dispose() }
    $headText = [Text.Encoding]::ASCII.GetString($head, 0, $read)
    $tailText = [Text.Encoding]::ASCII.GetString($tail, 0, $tailRead)
    if ($headText -notmatch 'CREATE DATABASE' -or $tailText -notmatch 'Dump completed') {
        throw 'The database backup did not pass its completion checks.'
    }
    $hash = (Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash.ToLowerInvariant()
    [ordered]@{ version = $version; file = [IO.Path]::GetFileName($backup); size = (Get-Item -LiteralPath $backup).Length; sha256 = $hash; created_at = (Get-Date).ToUniversalTime().ToString('o') } |
        ConvertTo-Json | Set-Content -LiteralPath ([IO.Path]::ChangeExtension($backup, '.json')) -Encoding UTF8
    Write-Log "Verified full database backup $backup (SHA-256 $hash)."
}

function Invoke-MariaStatement([string]$statement, [switch]$ReturnOutput) {
    $sqlFile = Join-Path $programDataRoot ("migration-" + [Guid]::NewGuid().ToString('N') + '.sql')
    [IO.File]::WriteAllText($sqlFile, $statement, (New-Object Text.UTF8Encoding($false)))
    try {
        return Invoke-Hidden (Join-Path $mariaBin 'mariadb.exe') "--defaults-extra-file=`"$(Join-Path $programDataRoot 'root-client.ini')`" --skip-ssl --protocol=tcp --host=127.0.0.1 --port=3307 --batch --skip-column-names --database=shop" $sqlFile -ReturnOutput:$ReturnOutput
    } finally { Remove-Item -LiteralPath $sqlFile -Force -ErrorAction SilentlyContinue }
}

function Invoke-SchemaMigrations([bool]$freshInstall) {
    Invoke-MariaStatement 'CREATE TABLE IF NOT EXISTS schema_migrations (migration_id VARCHAR(255) NOT NULL PRIMARY KEY, applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;'
    $migrationDir = Join-Path $appRoot 'db\migrations'
    $files = @(Get-ChildItem -LiteralPath $migrationDir -Filter '*.sql' -File | Where-Object { $_.Name -match '^\d{4}_.*\.sql$' } | Sort-Object Name)
    if ($freshInstall) {
        foreach ($file in $files) {
            if ($file.BaseName -notmatch '^\d{4}_[A-Za-z0-9_.-]+$') { throw "Invalid migration filename: $($file.Name)" }
            Invoke-MariaStatement "INSERT IGNORE INTO schema_migrations (migration_id) VALUES ('$($file.BaseName)');"
        }
        Write-Log "Fresh schema installed; marked $($files.Count) migration(s) as represented by the full schema."
        return
    }
    $appliedOutput = Invoke-MariaStatement 'SELECT migration_id FROM schema_migrations ORDER BY migration_id;' -ReturnOutput
    $applied = @($appliedOutput -split "`r?`n" | Where-Object { $_.Trim() })
    foreach ($file in $files) {
        $migrationId = $file.BaseName
        if ($migrationId -notmatch '^\d{4}_[A-Za-z0-9_.-]+$') { throw "Invalid migration filename: $($file.Name)" }
        if ($applied -contains $migrationId) { continue }
        Write-Log "Applying database migration $migrationId."
        Invoke-Hidden (Join-Path $mariaBin 'mariadb.exe') "--defaults-extra-file=`"$(Join-Path $programDataRoot 'root-client.ini')`" --skip-ssl --protocol=tcp --host=127.0.0.1 --port=3307 --database=shop" $file.FullName
        Invoke-MariaStatement "INSERT INTO schema_migrations (migration_id) VALUES ('$migrationId');"
        Write-Log "Applied database migration $migrationId."
    }
}

try {
    New-Item -ItemType Directory -Force -Path $programDataRoot, $dataRoot, $spoolRoot, (Join-Path $programDataRoot 'logs') | Out-Null
    Set-SystemOnlyAcl $programDataRoot
    Repair-SystemOnlyTreeAcl $spoolRoot
    Repair-SystemOnlyTreeAcl (Join-Path $programDataRoot 'logs')
    $rollbackRoot = Join-Path $programDataRoot 'rollback'
    New-Item -ItemType Directory -Force -Path $rollbackRoot | Out-Null
    Set-SystemOnlyAcl $rollbackRoot
    if ($SetupExe -and (Test-Path -LiteralPath $SetupExe)) {
        Copy-Item -LiteralPath $SetupExe -Destination (Join-Path $rollbackRoot "setup-$appVersion.exe") -Force
    }
    $mariaInstalled = Get-Service -Name $dbService -ErrorAction SilentlyContinue
    Repair-MariaDbDataAcl $dataRoot -IncludeServiceAccount:([bool]$mariaInstalled)

    $configPath = Join-Path $programDataRoot 'config.json'
    if (Test-Path -LiteralPath $configPath) {
        $config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if (-not $config.DB_PASSWORD -or -not $config.MARIADB_ROOT_PASSWORD -or -not $config.SECRET_KEY) {
            throw 'The existing protected settings file is incomplete. Shop data was left untouched.'
        }
        Set-SystemOnlyFileAcl $configPath
    } else {
        if (Test-Path -LiteralPath (Join-Path $dataRoot 'mysql')) {
            throw 'The existing database has no protected settings file. Shop data was left untouched; contact support before continuing.'
        }
        $config = [ordered]@{
            DB_HOST = '127.0.0.1'
            DB_PORT = '3307'
            DB_NAME = 'shop'
            DB_USER = 'shop_app'
            DB_PASSWORD = New-Secret
            SECRET_KEY = New-Secret
            SPOOL_DIR = $spoolRoot
            SHOP_NAME = 'My Shop'
            SHOP_ADDRESS = ''
            SHOP_PHONE = ''
            MARIADB_ROOT_PASSWORD = New-Secret
        }
        $config | ConvertTo-Json | Set-Content -LiteralPath $configPath -Encoding UTF8
        Set-SystemOnlyFileAcl $configPath
    }

    $backupCredential = Join-Path $programDataRoot 'backup.credential'
    if (-not (Test-Path -LiteralPath $backupCredential)) {
        Add-Type -AssemblyName System.Security
        $encrypted = [Security.Cryptography.ProtectedData]::Protect(
            [Text.Encoding]::UTF8.GetBytes([string]$config.DB_PASSWORD),
            [Text.Encoding]::UTF8.GetBytes('AdvancedBusinessPOS backup v1'),
            [Security.Cryptography.DataProtectionScope]::LocalMachine
        )
        [IO.File]::WriteAllBytes($backupCredential, $encrypted)
        & icacls.exe $backupCredential /inheritance:r /grant:r '*S-1-5-18:R' '*S-1-5-32-544:R' '*S-1-5-32-545:R' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Could not secure the backup credentials.' }
    }

    $template = Join-Path $programDataRoot 'my-template.ini'
    @"
[mysqld]
bind-address=127.0.0.1
port=3307
"@ | Set-Content -LiteralPath $template -Encoding ASCII

    $mysqlSystemTables = Join-Path $dataRoot 'mysql'
    $dbExists = Test-Path -LiteralPath (Join-Path $dataRoot 'shop')
    $schemaMarker = Join-Path $programDataRoot 'schema-1.0.6.ready'
    if ($dbExists -and -not (Test-Path -LiteralPath $schemaMarker)) {
        throw 'An existing shop database was found without its install record. Shop data was left untouched; contact support before continuing.'
    }
    if ((Test-Path -LiteralPath $schemaMarker) -and -not $dbExists) {
        throw 'The install record exists, but the shop database is missing. Shop data was left untouched; contact support before continuing.'
    }
    if (-not (Test-Path -LiteralPath $mysqlSystemTables)) {
        if ($mariaInstalled) { & sc.exe delete $dbService | Out-Null; Start-Sleep -Seconds 2 }
        Write-Log 'Initializing the new MariaDB data directory.'
        Invoke-Hidden (Join-Path $mariaBin 'mariadb-install-db.exe') "--datadir=`"$dataRoot`" --service=$dbService --password=$($config.MARIADB_ROOT_PASSWORD) --port=3307 --config=`"$template`""
        $dbExists = $false
    } elseif (-not $mariaInstalled) {
        Write-Log 'Registering the existing MariaDB data directory as a Windows service.'
        Invoke-Hidden (Join-Path $mariaBin 'mariadbd.exe') "--install $dbService --defaults-file=`"$(Join-Path $dataRoot 'my.ini')`""
    }

    Repair-MariaDbDataAcl $dataRoot -IncludeServiceAccount

    $service = Get-Service -Name $dbService -ErrorAction SilentlyContinue
    if (-not $service) { throw 'MariaDB did not register its Windows service.' }
    if ($service.Status -ne 'Running') {
        try {
            Start-Service -Name $dbService -ErrorAction Stop
        } catch {
            Write-Log "MariaDB service start failed; repairing data permissions and retrying. $($_.Exception.Message)"
            Repair-MariaDbDataAcl $dataRoot -IncludeServiceAccount
            Start-Service -Name $dbService -ErrorAction Stop
        }
    }
    $deadline = (Get-Date).AddSeconds(90)
    do {
        $dbReady = $false
        try {
            $tcp = New-Object Net.Sockets.TcpClient
            $result = $tcp.BeginConnect('127.0.0.1', 3307, $null, $null)
            $dbReady = $result.AsyncWaitHandle.WaitOne(1000) -and $tcp.Connected
            $tcp.Close()
        } catch { }
        if (-not $dbReady) { Start-Sleep -Seconds 1 }
    } until ($dbReady -or (Get-Date) -gt $deadline)
    if (-not $dbReady) {
        Write-Log 'MariaDB did not become ready; repairing data permissions and retrying once.'
        Repair-MariaDbDataAcl $dataRoot -IncludeServiceAccount
        Stop-Service -Name $dbService -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
        Start-Service -Name $dbService -ErrorAction Stop
        $deadline = (Get-Date).AddSeconds(90)
        do {
            $dbReady = $false
            try {
                $tcp = New-Object Net.Sockets.TcpClient
                $result = $tcp.BeginConnect('127.0.0.1', 3307, $null, $null)
                $dbReady = $result.AsyncWaitHandle.WaitOne(1000) -and $tcp.Connected
                $tcp.Close()
            } catch { }
            if (-not $dbReady) { Start-Sleep -Seconds 1 }
        } until ($dbReady -or (Get-Date) -gt $deadline)
        if (-not $dbReady) { throw 'MariaDB still did not become ready after repairing its data permissions. Check install.log and the MariaDB error log.' }
    }

    $rootClient = Join-Path $programDataRoot 'root-client.ini'
    @"
[client]
user=root
password=$($config.MARIADB_ROOT_PASSWORD)
host=127.0.0.1
port=3307
protocol=tcp
skip-ssl
"@ | Set-Content -LiteralPath $rootClient -Encoding ASCII
    Set-SystemOnlyFileAcl $rootClient

    if (-not $dbExists) {
        $bootstrap = Join-Path $programDataRoot 'database-bootstrap.sql'
        @"
CREATE DATABASE IF NOT EXISTS shop CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER IF NOT EXISTS 'shop_app'@'%' IDENTIFIED BY '$($config.DB_PASSWORD)';
GRANT USAGE ON *.* TO 'shop_app'@'%';
"@ | Set-Content -LiteralPath $bootstrap -Encoding ASCII
        Invoke-Hidden (Join-Path $mariaBin 'mariadb.exe') "--defaults-extra-file=`"$rootClient`" --protocol=tcp --host=127.0.0.1 --port=3307" $bootstrap
        Invoke-Hidden (Join-Path $mariaBin 'mariadb.exe') "--defaults-extra-file=`"$rootClient`" --protocol=tcp --host=127.0.0.1 --port=3307 --default-character-set=utf8mb4 --database=shop" (Join-Path $appRoot 'db\01-schema.sql')
        Invoke-Hidden (Join-Path $mariaBin 'mariadb.exe') "--defaults-extra-file=`"$rootClient`" --protocol=tcp --host=127.0.0.1 --port=3307" (Join-Path $appRoot 'db\02-grants.sql')
        $schemaCount = Invoke-Hidden (Join-Path $mariaBin 'mariadb.exe') "--defaults-extra-file=`"$rootClient`" --protocol=tcp --host=127.0.0.1 --port=3307 --batch --skip-column-names --database=shop -e `"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='shop';`"" $null -ReturnOutput
        $triggerCount = Invoke-Hidden (Join-Path $mariaBin 'mariadb.exe') "--defaults-extra-file=`"$rootClient`" --protocol=tcp --host=127.0.0.1 --port=3307 --batch --skip-column-names --database=shop -e `"SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema='shop' AND trigger_name='reduce_stock';`"" $null -ReturnOutput
        if ($schemaCount.Trim() -ne '12' -or $triggerCount.Trim() -ne '1') {
            throw 'The database schema or stock-reduction trigger did not initialize correctly. Shop data was left untouched.'
        }
        Set-Content -LiteralPath $schemaMarker -Value '1.0.6' -Encoding ASCII
        Remove-Item -LiteralPath $bootstrap -Force -ErrorAction SilentlyContinue
    }

    if ($dbExists) { New-VerifiedDatabaseBackup $rootClient }
    Invoke-SchemaMigrations (-not $dbExists)

    $updaterExe = Join-Path $appRoot 'UpdaterService.exe'
    $updaterInstalled = Get-Service -Name 'AdvancedBusinessPOSUpdater' -ErrorAction SilentlyContinue
    if ($updaterInstalled) {
        & $updaterExe stop | Out-Null
        & $updaterExe uninstall | Out-Null
        Start-Sleep -Seconds 2
    }
    & $updaterExe install | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The update-check Windows service could not be installed.' }

    $serviceExe = Join-Path $appRoot 'POSService.exe'
    $posServiceExists = Get-Service -Name $posService -ErrorAction SilentlyContinue
    if ($posServiceExists) { & $serviceExe stop | Out-Null; & $serviceExe uninstall | Out-Null; Start-Sleep -Seconds 2 }
    & $serviceExe install | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'The POS Windows service could not be installed.' }

    $sddl = 'D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)(A;;LCRP;;;IU)'
    & sc.exe sdset $posService $sddl | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Windows could not set desktop shortcut permissions for the POS service.' }
    & sc.exe sdset $dbService $sddl | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Windows could not set desktop shortcut permissions for MariaDB.' }
    & sc.exe sdset 'AdvancedBusinessPOSUpdater' $sddl | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Windows could not set desktop shortcut permissions for the updater service.' }

    if (-not (Get-NetFirewallRule -DisplayName 'Advanced Business POS (Private network)' -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName 'Advanced Business POS (Private network)' -Direction Inbound -Protocol TCP -LocalPort 5001 -Action Allow -Profile Private -RemoteAddress LocalSubnet | Out-Null
    }
    if ((Get-Service -Name $posService).Status -ne 'Running') { & $serviceExe start | Out-Null }
    $healthDeadline = (Get-Date).AddSeconds(120)
    $healthy = $false
    do {
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:5001/healthz' -TimeoutSec 2
            if ($health.status -eq 'ok' -and $health.version -eq $appVersion) { $healthy = $true }
        } catch { Start-Sleep -Seconds 1 }
    } until ($healthy -or (Get-Date) -gt $healthDeadline)
    if (-not $healthy) { throw 'The POS service did not become ready. Check the shop computer and try Repair from Apps & features.' }
    & $updaterExe start | Out-Null
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 1056) { throw 'The update-check service could not be started.' }
    $updaterStatus = Get-Service -Name 'AdvancedBusinessPOSUpdater' -ErrorAction Stop
    if ($updaterStatus.Status -ne 'Running') { throw 'The update-check service did not start.' }
    $oldMigrationBackups = @(Get-ChildItem -LiteralPath (Join-Path $programDataRoot 'backups') -Filter 'pre-migration-*.sql' -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -Skip 5)
    foreach ($oldBackup in $oldMigrationBackups) {
        Remove-Item -LiteralPath $oldBackup.FullName -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath ([IO.Path]::ChangeExtension($oldBackup.FullName, '.json')) -Force -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $rootClient -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $template -Force -ErrorAction SilentlyContinue
    Write-Log 'Advanced Business POS is ready.'
    exit 0
} catch {
    Write-Log "ERROR: $($_.Exception.Message)"
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show(
        "Advanced Business POS could not finish installation.`n`n$($_.Exception.Message)`n`nShop data is kept in ProgramData. For support, see the installation log under ProgramData\AdvancedBusinessPOS.",
        'Advanced Business POS setup', 'OK', 'Error'
    )
    exit 1
}
