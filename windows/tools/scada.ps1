# Avvio comodo di scada-lite su Windows: PLC simulato (facoltativo), daemon+logger, HMI.
#
#   scada start [opzioni]   avvia i componenti in background (quelli già attivi non si duplicano)
#   scada stop              ferma tutto (arresto ordinato: il logger svuota la coda)
#   scada restart [opz.]    stop + start
#   scada status            stato dei processi, OPC UA e MariaDB
#   scada logs [comp.]      ultime righe dei log e segue quello indicato (daemon | hmi | sim)
#   scada remoto            finestra «Gestione remota» (utenti e servizio di accesso remoto)
#   scada licenza [attiva FILE]   licenza in uso e codice richiesta di questo PC
#
# Opzioni di start:
#   --demo       PLC simulato + logger in dry-run (nessun PLC né MariaDB necessari)
#   --sim        avvia anche il PLC simulato OPC UA
#   --dry-run    il logger stampa i record invece di scriverli su MariaDB
#   --no-logger  daemon senza logger
#   --no-hmi     non avvia l'HMI (solo acquisizione e registrazione)
#   --edit       apre l'HMI in modalità modifica
#   -c FILE      configurazione (default: config\plant.yaml)
#
# Le variabili d'ambiente (PLC_ENDPOINT, PLC_USER, PLC_PASSWORD, DB_HOST, DB_USER, DB_PASSWORD...)
# si possono scrivere in config\ambiente.env, una per riga: NOME=valore

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$VenvDir = Join-Path $Root '.venv'
$Py = Join-Path $VenvDir 'Scripts\python.exe'
$LogDir = Join-Path $Root 'logs'
$RunDir = Join-Path $Root 'run'
$Config = Join-Path $Root 'config\plant.yaml'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }

$Components = [ordered]@{
    sim    = @{ Module = 'plc_daemon.simulator'; Label = 'PLC simulato' }
    daemon = @{ Module = 'plc_daemon run';       Label = 'Daemon + logger' }
    hmi    = @{ Module = 'hmi';                  Label = 'HMI' }
}

function Info([string]$Text) { Write-Host '  * ' -ForegroundColor Green -NoNewline; Write-Host $Text }
function Warn([string]$Text) { Write-Host '  ! ' -ForegroundColor Yellow -NoNewline; Write-Host $Text }
function Fail([string]$Text) { Write-Host '  x ' -ForegroundColor Red -NoNewline; Write-Host $Text }

function Import-EnvFile {
    $file = Join-Path (Split-Path -Parent $Config) 'ambiente.env'
    if (-not (Test-Path $file)) { return }
    foreach ($line in Get-Content -LiteralPath $file -Encoding UTF8) {
        $line = $line.Trim()
        if ($line -eq '' -or $line.StartsWith('#') -or -not $line.Contains('=')) { continue }
        $name, $value = $line.Split('=', 2)
        $value = $value.Trim()
        if ($value.Length -ge 2 -and (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        [Environment]::SetEnvironmentVariable($name.Trim(), $value, 'Process')
    }
}

# Processi Python di un componente. La riga di comando contiene il percorso assoluto della
# configurazione, quindi non si confondono con altre installazioni. Il python.exe del .venv
# avvia l'interprete di base come figlio: si trovano entrambi.
# Chiamarla sempre come @(Get-ComponentProcesses ...): PowerShell "srotola" la lista restituita,
# e con zero o un processo .Count su $null o sul singolo oggetto è un errore in StrictMode (PS 5.1).
function Get-ComponentProcesses([string]$Name) {
    $pattern = '* -m ' + $Components[$Name].Module + ' -c ' + $Config + '*'
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -and ($_.CommandLine -replace '"', '') -like $pattern })
}

function Test-Port([string]$HostName, [int]$Port) {
    $client = New-Object Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostName, $Port, $null, $null)
        if ($async.AsyncWaitHandle.WaitOne(1000)) { $client.EndConnect($async); return $true }
        return $false
    } catch { return $false } finally { $client.Close() }
}

function Split-Endpoint([string]$Url) {  # opc.tcp://host:4840/percorso -> host, porta
    $hostPort = ($Url -replace '^[a-zA-Z.]+://', '').Split('/')[0]
    $index = $hostPort.LastIndexOf(':')
    if ($index -lt 0) { return @($hostPort, 4840) }
    return @($hostPort.Substring(0, $index), [int]$hostPort.Substring($index + 1))
}

function Get-OpcUaEndpoints {  # @{Name; Url} per ogni connessione OPC UA
    $helper = Join-Path $PSScriptRoot 'opcua_endpoints.py'
    # stderr reindirizzato + ErrorActionPreference Stop = eccezione in PowerShell 5.1
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $lines = & $Py $helper $Config 2>$null } catch { $lines = @() } finally { $ErrorActionPreference = $previous }
    foreach ($line in @($lines)) {
        $parts = "$line".Split(' ', 2)
        if ($parts.Count -eq 2 -and $parts[1]) { [pscustomobject]@{ Name = $parts[0]; Url = $parts[1] } }
    }
}

# Cartella dei log configurata in plant.yaml (logging.file; menu Impostazioni dell'HMI): anche i
# log della console vanno lì, così si possono tenere su un disco diverso da quello di sistema.
function Resolve-LogDir {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $env:PYTHONUTF8 = '1'
        $dir = & $Py -m scada_core.log_paths -c $Config 2>$null
        if ($LASTEXITCODE -eq 0 -and $dir) { $script:LogDir = "$(@($dir)[-1])".Trim() }
    } catch { } finally { $ErrorActionPreference = $previous }
    New-Item -ItemType Directory -Force -Path $script:LogDir | Out-Null
}

function Start-Component([string]$Name, [string[]]$Extra) {
    $label = $Components[$Name].Label
    $running = @(Get-ComponentProcesses $Name)
    if ($running.Count) {
        Info "$label già attivo (PID $(($running | ForEach-Object ProcessId) -join ', '))"
        return $true
    }
    $console = Join-Path $LogDir "$Name.console.log"
    $stopFile = Join-Path $RunDir "$Name.stop"
    Remove-Item -LiteralPath $stopFile -ErrorAction SilentlyContinue
    $arguments = @('-m') + $Components[$Name].Module.Split(' ') + @('-c', "`"$Config`"") + $Extra
    # cmd.exe solo per reindirizzare l'output su file; la console resta nascosta.
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $env:ComSpec
    $info.Arguments = '/d /s /c ""' + $Py + '" ' + ($arguments -join ' ') + ' > "' + $console + '" 2>&1"'
    $info.WorkingDirectory = $Root
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.EnvironmentVariables['SCADA_STOP_FILE'] = $stopFile
    $info.EnvironmentVariables['PYTHONUTF8'] = '1'
    $info.EnvironmentVariables['PYTHONUNBUFFERED'] = '1'
    [void][Diagnostics.Process]::Start($info)
    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Milliseconds 300
        $running = @(Get-ComponentProcesses $Name)
        if ($running.Count) { break }
    }
    Start-Sleep -Milliseconds 700
    $running = @(Get-ComponentProcesses $Name)
    if ($running.Count) {
        Info "$label avviato (PID $(($running | ForEach-Object ProcessId) -join ', ')) - log: $console"
        return $true
    }
    Fail "$label non è partito. Ultime righe di ${console}:"
    if (Test-Path $console) { Get-Content -LiteralPath $console -Tail 15 -Encoding UTF8 | ForEach-Object { Write-Host "      $_" } }
    return $false
}

function Stop-Component([string]$Name) {
    $label = $Components[$Name].Label
    $running = @(Get-ComponentProcesses $Name)
    if (-not $running.Count) { return $false }
    if ($Name -eq 'hmi') {
        # chiusura della finestra: se ci sono modifiche non salvate l'HMI lo chiede
        foreach ($p in $running) {
            $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
            if ($proc -and $proc.MainWindowHandle -ne [IntPtr]::Zero) { [void]$proc.CloseMainWindow() }
        }
        $timeout = 30
    } else {
        New-Item -ItemType File -Force -Path (Join-Path $RunDir "$Name.stop") | Out-Null
        $timeout = 15
    }
    for ($i = 0; $i -lt $timeout * 4; $i++) {
        if (-not @(Get-ComponentProcesses $Name).Count) { break }
        Start-Sleep -Milliseconds 250
    }
    $running = @(Get-ComponentProcesses $Name)
    if ($running.Count) {
        Warn "$label non risponde, terminazione forzata"
        $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    }
    Remove-Item -LiteralPath (Join-Path $RunDir "$Name.stop") -ErrorAction SilentlyContinue
    Info "$label fermato"
    return $true
}

function Invoke-Start([string[]]$Options) {
    $sim = $false; $hmi = $true; $daemonArgs = @(); $hmiArgs = @()
    for ($i = 0; $i -lt $Options.Count; $i++) {
        switch ($Options[$i].TrimStart('-', '/').ToLower()) {
            'demo'      { $sim = $true; $daemonArgs += '--dry-run' }
            'sim'       { $sim = $true }
            'dry-run'   { $daemonArgs += '--dry-run' }
            'no-logger' { $daemonArgs += '--no-logger' }
            'no-hmi'    { $hmi = $false }
            'edit'      { $hmiArgs += '--edit' }
            'c'         { $i++; $script:Config = (Resolve-Path $Options[$i]).Path }
            default     { Fail "opzione sconosciuta: $($Options[$i])"; exit 2 }
        }
    }
    if (-not (Test-Path $Py)) { Fail 'scada-lite non è installato: esegui installa.bat'; exit 1 }
    if (-not (Test-Path $Config)) { Fail "configurazione non trovata: $Config"; exit 1 }
    New-Item -ItemType Directory -Force -Path $RunDir | Out-Null
    Import-EnvFile
    Resolve-LogDir

    if ($sim -and -not (Start-Component 'sim' @())) { exit 1 }
    # attesa dei server OPC UA (il simulatore impiega qualche secondo ad aprire le porte)
    foreach ($endpoint in @(Get-OpcUaEndpoints)) {
        $hostName, $port = Split-Endpoint $endpoint.Url
        $ok = $false
        for ($i = 0; $i -lt 15 -and -not $ok; $i++) {
            $ok = Test-Port $hostName $port
            if (-not $ok) { Start-Sleep -Seconds 1 }
        }
        if (-not $ok) {
            Warn "OPC UA $($endpoint.Name) ($hostName`:$port) non raggiungibile: il daemon riproverà a collegarsi (--sim o --demo per il PLC simulato)"
        }
    }
    $daemonRunning = @(Get-ComponentProcesses 'daemon').Count -gt 0
    if (-not $daemonRunning -and $daemonArgs -notcontains '--dry-run' -and $daemonArgs -notcontains '--no-logger') {
        $dbHost = if ($env:DB_HOST) { $env:DB_HOST } else { '127.0.0.1' }
        if (-not (Test-Port $dbHost 3306)) {
            Warn "MariaDB $dbHost`:3306 non raggiungibile: i record restano in coda finché non torna (oppure usa --dry-run)"
        }
    }
    if (-not (Start-Component 'daemon' $daemonArgs)) { exit 1 }
    if ($hmi -and -not (Start-Component 'hmi' $hmiArgs)) { exit 1 }
}

function Invoke-Stop {
    $any = $false
    foreach ($name in @('hmi', 'daemon', 'sim')) {  # ordine inverso all'avvio
        if (Stop-Component $name) { $any = $true }
    }
    if (-not $any) { Info 'nessun componente attivo' }
}

function Invoke-Status {
    Write-Host "scada-lite - $Root"
    foreach ($name in $Components.Keys) {
        $running = @(Get-ComponentProcesses $name)
        $label = $Components[$name].Label.PadRight(16)
        if ($running.Count) {
            Write-Host '  * ' -ForegroundColor Green -NoNewline
            Write-Host "$label attivo (PID $(($running | ForEach-Object ProcessId) -join ', '))"
        } else {
            Write-Host '  o ' -ForegroundColor Red -NoNewline
            Write-Host "$label fermo"
        }
    }
    if (-not (Test-Path $Py)) { Warn 'scada-lite non è installato: esegui installa.bat'; return }
    Import-EnvFile
    foreach ($endpoint in @(Get-OpcUaEndpoints)) {
        $hostName, $port = Split-Endpoint $endpoint.Url
        if (Test-Port $hostName $port) {
            Write-Host "  OPC UA  $($endpoint.Name) ($hostName`:$port) raggiungibile"
        } else {
            Write-Host "  OPC UA  $($endpoint.Name) ($hostName`:$port) " -NoNewline
            Write-Host 'non raggiungibile' -ForegroundColor Red
        }
    }
    $dbHost = if ($env:DB_HOST) { $env:DB_HOST } else { '127.0.0.1' }
    if (Test-Port $dbHost 3306) {
        Write-Host "  MariaDB $dbHost`:3306 raggiungibile"
    } else {
        Write-Host "  MariaDB $dbHost`:3306 " -NoNewline
        Write-Host 'non raggiungibile' -ForegroundColor Red
    }
}

function Invoke-Logs([string[]]$Options) {
    $follow = if ($Options.Count) { $Options[0].ToLower() } else { 'daemon' }
    if (-not $Components.Contains($follow)) { Fail "componente sconosciuto: $follow (daemon | hmi | sim)"; exit 2 }
    if (Test-Path $Py) { Resolve-LogDir }
    foreach ($name in $Components.Keys) {
        $file = Join-Path $LogDir "$name.console.log"
        if ($name -eq $follow -or -not (Test-Path $file)) { continue }
        Write-Host "==> $file <==" -ForegroundColor Cyan
        Get-Content -LiteralPath $file -Tail 10 -Encoding UTF8
    }
    $file = Join-Path $LogDir "$follow.console.log"
    if (-not (Test-Path $file)) { Fail "nessun log per $follow"; exit 1 }
    Write-Host "==> $file (Ctrl+C per uscire) <==" -ForegroundColor Cyan
    Get-Content -LiteralPath $file -Tail 30 -Wait -Encoding UTF8
}

$command = if ($args.Count) { "$($args[0])".ToLower() } else { '' }
$rest = @(); if ($args.Count -gt 1) { $rest = @($args[1..($args.Count - 1)] | ForEach-Object { "$_" }) }
switch ($command) {
    'start'   { Invoke-Start $rest }
    'stop'    { Invoke-Stop }
    'restart' { Invoke-Stop; Invoke-Start $rest }
    'status'  { Invoke-Status }
    'logs'    { Invoke-Logs $rest }
    'remoto'  {
        # pythonw: nessuna finestra della console dietro alla finestra di gestione
        Start-Process -FilePath (Join-Path $VenvDir 'Scripts\pythonw.exe') -WorkingDirectory $Root `
            -ArgumentList @('-m', 'web_remote', 'gestione', '-c', "`"$Config`"")
    }
    'licenza' {
        $licArgs = if ($rest.Count) { $rest } else { @('stato') }
        & $Py -m scada_core.licensing -c $Config @licArgs
        exit $LASTEXITCODE
    }
    default {
        Get-Content -LiteralPath $PSCommandPath -Encoding UTF8 -TotalCount 21 |
            ForEach-Object { $_ -replace '^# ?', '' }
        exit 2
    }
}
