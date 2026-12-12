# Installazione di scada-lite su Windows (utente corrente, nessun diritto di amministratore).
#
#   installa.bat                     installa o aggiorna: Python, ambiente .venv, collegamenti
#   installa.bat -AvvioAutomatico    in più avvia SCADA all'accesso dell'utente (cartella Esecuzione automatica)
#   installa.bat -Online             scarica i pacchetti da Internet invece di usare la cartella pacchetti
#   installa.bat -Rimuovi            toglie collegamenti e avvio automatico (la cartella resta)
#   installa.bat -AccettaEula        accetta l'EULA senza chiedere (installazioni automatiche)
#
# All'inizio viene mostrato il contratto di licenza con l'utente finale (EULA.txt), da accettare
# per proseguire. L'accettazione è registrata in eula-accettata.txt e richiesta di nuovo solo se
# il testo dell'EULA cambia.
#
# La cartella può stare dove si vuole (es. C:\SCADA): i collegamenti puntano a questa posizione,
# quindi se la si sposta basta rilanciare installa.bat.

param(
    [switch]$AvvioAutomatico,
    [switch]$Online,
    [switch]$Rimuovi,
    [switch]$AccettaEula
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$PythonVersion = '3.12'
$VenvDir = Join-Path $Root '.venv'
$Py = Join-Path $VenvDir 'Scripts\python.exe'
$Packages = Join-Path $Root 'pacchetti'
$StartupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'SCADA.lnk'
$MenuDir = Join-Path ([Environment]::GetFolderPath('Programs')) 'SCADA'
$Desktop = [Environment]::GetFolderPath('Desktop')
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }

function Step([string]$Text) { Write-Host ''; Write-Host "== $Text" -ForegroundColor Cyan }
function Info([string]$Text) { Write-Host "   $Text" }
function Fail([string]$Text) {
    Write-Host "   ERRORE: $Text" -ForegroundColor Red
    if ($script:LogFile) { Write-Host "   Registro completo: $script:LogFile (da inviare all'assistenza)" }
    exit 1
}
$script:LogFile = $null

# Windows PowerShell 5.1 trasforma in errore ciò che un programma scrive su stderr quando è
# reindirizzato (2>$null): con ErrorActionPreference = Stop si interromperebbe lo script.
function Invoke-Quiet([string]$Exe, [string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Exe @Arguments 2>$null } catch { } finally { $ErrorActionPreference = $previous }
}

# Esegue un programma mostrando anche stderr; l'output passa da Out-Host perché in PowerShell 5.1
# Start-Transcript registra solo ciò che passa da lì (pip scrive gli errori su stderr).
function Invoke-Logged([string]$Exe, [string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } | Out-Host } finally { $ErrorActionPreference = $previous }
    return $LASTEXITCODE
}

function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
    $code = Invoke-Logged $Exe $Arguments
    if ($code -ne 0) { Fail "comando non riuscito ($code): $Exe $($Arguments -join ' ')" }
}

function Test-Internet {  # PyPI raggiungibile in HTTPS (anche attraverso il proxy di sistema)
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $request = [Net.WebRequest]::Create('https://pypi.org/simple/pip/')
        $request.Method = 'HEAD'
        $request.Timeout = 8000
        $request.GetResponse().Close()
        return $true
    } catch { return $false }
}

# ---- Python ------------------------------------------------------------------------------
function Find-Python {
    $candidates = @()
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        $path = Invoke-Quiet $launcher.Source @("-$PythonVersion", '-c', 'import sys; print(sys.executable)')
        if ($LASTEXITCODE -eq 0 -and $path) { $candidates += "$(@($path)[0])".Trim() }
    }
    $short = $PythonVersion.Replace('.', '')
    $candidates += @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python$short\python.exe"),
        (Join-Path $env:ProgramFiles "Python$short\python.exe")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) { return $candidate }
    }
    return $null
}

function Install-Python {
    $installer = Get-ChildItem -Path (Join-Path $Root 'python') -Filter "python-$PythonVersion*-amd64.exe" -ErrorAction SilentlyContinue |
        Sort-Object Name | Select-Object -Last 1
    if (-not $installer) {
        Fail "Python $PythonVersion non trovato e installer assente nella cartella python. Installa Python $PythonVersion (64 bit) da https://www.python.org/downloads/windows/ e rilancia."
    }
    Info "installazione di $($installer.Name) per l'utente corrente (qualche minuto)..."
    $process = Start-Process -FilePath $installer.FullName -Wait -PassThru -ArgumentList @(
        '/quiet', 'InstallAllUsers=0', 'PrependPath=0', 'Include_launcher=1', 'InstallLauncherAllUsers=0',
        'Include_test=0', 'Include_doc=0', 'Shortcuts=0', 'AssociateFiles=0'
    )
    if ($process.ExitCode -ne 0) { Fail "installazione di Python non riuscita (codice $($process.ExitCode))" }
}

# ---- EULA --------------------------------------------------------------------------------
function Confirm-Eula {
    Step "Contratto di licenza con l'utente finale (EULA)"
    $eula = Join-Path $Root 'EULA.txt'
    $record = Join-Path $Root 'eula-accettata.txt'
    if (-not (Test-Path -LiteralPath $eula)) { Fail "EULA.txt non trovato in $Root : pacchetto incompleto" }
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $eula).Hash.ToLower()
    $version = @(Get-Content -LiteralPath $eula -Encoding UTF8 -TotalCount 2)[-1]
    if ((Test-Path -LiteralPath $record) -and (Select-String -LiteralPath $record -SimpleMatch "SHA-256: $hash" -Quiet)) {
        Info "già accettato ($version)"
        return
    }
    if ($AccettaEula) {
        $how = 'opzione -AccettaEula'
        Info 'accettato con -AccettaEula'
    } else {
        Info "Il testo si apre nel Blocco note (la Licenza d'uso completa è in LICENZA.txt)."
        Start-Process -FilePath 'notepad.exe' -ArgumentList ('"' + $eula + '"')
        $answer = Read-Host "   Accetti l'EULA e la Licenza d'uso commerciale? Scrivi SI per accettare"
        if (@('SI', 'SÌ', 'S', 'YES', 'Y') -notcontains "$answer".Trim().ToUpper()) {
            Write-Host '   EULA non accettato: installazione annullata, nulla è stato modificato.' -ForegroundColor Red
            exit 3
        }
        $how = "risposta '$answer' nella finestra di installazione"
        Info 'EULA accettato'
    }
    Set-Content -LiteralPath $record -Encoding UTF8 -Value @(
        "Accettazione dell'EULA di scada-lite",
        "Testo: $version",
        "SHA-256: $hash",
        "Accettato da: $env:USERNAME su $env:COMPUTERNAME",
        "Data: $((Get-Date).ToString('s'))",
        "Modo: $how"
    )
    Info 'registrato in eula-accettata.txt'
}

# ---- collegamenti ------------------------------------------------------------------------
function New-Shortcut([string]$Path, [string]$Arguments, [string]$Description, [int]$WindowStyle, [string]$Icon = '') {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($Path)
    $link.TargetPath = Join-Path $Root 'scada.bat'
    $link.Arguments = $Arguments
    $link.WorkingDirectory = $Root
    $link.Description = $Description
    $link.WindowStyle = $WindowStyle   # 1 normale, 7 ridotta a icona
    if ($Icon) { $link.IconLocation = $Icon }
    $link.Save()
}

function Remove-Shortcuts {
    Remove-Item -LiteralPath $MenuDir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $Desktop 'SCADA.lnk') -Force -ErrorAction SilentlyContinue
}

function Install-Shortcuts {
    Remove-Shortcuts
    New-Item -ItemType Directory -Force -Path $MenuDir | Out-Null
    $icon = "$env:SystemRoot\System32\imageres.dll,"
    New-Shortcut (Join-Path $Desktop 'SCADA.lnk') 'start' 'Avvia daemon, logger e HMI' 1 ($icon + '109')
    New-Shortcut (Join-Path $MenuDir 'SCADA - Avvia.lnk') 'start' 'Avvia daemon, logger e HMI' 1 ($icon + '109')
    New-Shortcut (Join-Path $MenuDir 'SCADA - Modifica pagine.lnk') 'start --edit' 'Avvia SCADA con l''HMI in modalità modifica' 1 ($icon + '109')
    New-Shortcut (Join-Path $MenuDir 'SCADA - Demo (PLC simulato).lnk') 'start --demo' 'PLC simulato, nessun database' 1 ($icon + '109')
    New-Shortcut (Join-Path $MenuDir 'SCADA - Arresta.lnk') 'stop' 'Ferma HMI, daemon e simulatore' 1 ($icon + '98')
    New-Shortcut (Join-Path $MenuDir 'SCADA - Stato.lnk') 'status' 'Stato dei processi, PLC e database' 1
    New-Shortcut (Join-Path $MenuDir 'SCADA - Log.lnk') 'logs' 'Log del daemon in tempo reale' 1
    New-Shortcut (Join-Path $MenuDir 'SCADA - Gestione remota.lnk') 'remoto' 'Utenti e servizio di accesso remoto' 7 ($icon + '27')
    $shell = New-Object -ComObject WScript.Shell
    $folder = $shell.CreateShortcut((Join-Path $MenuDir 'Cartella SCADA.lnk'))
    $folder.TargetPath = $Root
    $folder.Save()
    Info "menu Start > SCADA e icona SCADA sul desktop"
}

function Remove-AutoStart {
    if (Test-Path -LiteralPath $StartupLink) {
        Remove-Item -LiteralPath $StartupLink -Force
        Info 'avvio automatico rimosso'
    }
}

function Install-AutoStart {
    # il daemon riprova da solo a collegarsi se all'accesso la rete o il PLC non sono pronti
    New-Shortcut $StartupLink 'start' 'Avvia scada-lite all''accesso' 7 ("$env:SystemRoot\System32\imageres.dll," + '109')
    Info "avvio automatico all'accesso di $env:USERNAME (cartella Esecuzione automatica)"
}

# ---- main --------------------------------------------------------------------------------
Write-Host "scada-lite - installazione in $Root" -ForegroundColor White

if ($Rimuovi) {
    Step 'Rimozione collegamenti e avvio automatico'
    Remove-Shortcuts
    Remove-AutoStart
    Info "fatto. Per eliminare del tutto il programma ferma SCADA e cancella la cartella $Root"
    exit 0
}

if ($Root -match '[\[\]]') { Fail 'il percorso della cartella non deve contenere parentesi quadre' }

# Pacchetto completo? Se manca qualcosa di solito è stato aperto dall'interno dello zip
# (Esplora file ne estrae solo una parte in una cartella temporanea).
if ((Test-Path -LiteralPath (Join-Path $Root 'AGGIORNAMENTO.txt')) -and -not (Test-Path -LiteralPath (Join-Path $Root 'config'))) {
    Fail "questo è un pacchetto di solo aggiornamento (senza config). Copia il contenuto di questa cartella dentro la cartella dove SCADA è installato, scegli ""Sostituisci i file"" e lancia installa.bat da lì. Per una prima installazione serve il pacchetto completo. Istruzioni in AGGIORNAMENTO.txt"
}
$required = @('EULA.txt', 'LICENZA.txt', 'config', 'tools\scada.ps1')
if (-not $Online) { $required += 'pacchetti' }
$missing = @($required | Where-Object { -not (Test-Path -LiteralPath (Join-Path $Root $_)) })
if ($missing.Count -gt 0) {
    $hint = 'Estrai tutto lo zip (tasto destro sul file .zip > Estrai tutto...) e lancia installa.bat dalla cartella estratta.'
    if ($env:TEMP -and $Root.StartsWith($env:TEMP, [StringComparison]::OrdinalIgnoreCase)) {
        $hint = "installa.bat è stato avviato dall'interno dello zip (cartella temporanea). $hint"
    }
    Fail "pacchetto incompleto in $Root, manca: $($missing -join ', '). $hint"
}

New-Item -ItemType Directory -Force -Path (Join-Path $Root 'logs') | Out-Null
$script:LogFile = Join-Path $Root 'logs\installazione.log'
try { Start-Transcript -LiteralPath $script:LogFile -Append | Out-Null } catch { $script:LogFile = $null }
Info "Windows $([Environment]::OSVersion.Version), PowerShell $($PSVersionTable.PSVersion), utente $env:USERNAME"

Confirm-Eula

Step "Python $PythonVersion"
$basePython = Find-Python
if (-not $basePython) {
    Install-Python
    $basePython = Find-Python
    if (-not $basePython) { Fail 'Python installato ma non trovato: riavvia il PC e rilancia installa.bat' }
}
Info $basePython

Step 'Ambiente Python (.venv)'
if ((Test-Path $Py) -and -not (Invoke-Quiet $Py @('-c', 'import sys; print(sys.version_info[:2] == (3, 12))') | Select-String 'True')) {
    Info 'versione di Python cambiata: ricreo .venv'
    Remove-Item -LiteralPath $VenvDir -Recurse -Force
}
if (-not (Test-Path $Py)) { Invoke-Checked $basePython @('-m', 'venv', $VenvDir) }
Info $VenvDir

Step 'Pacchetti'
$wheel = Get-ChildItem -Path $Packages -Filter 'scada_lite-*.whl' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $wheel) { Fail "pacchetto scada_lite-*.whl non trovato in $Packages" }
$requirement = "$($wheel.FullName)[hmi]"
$pipArgs = @('-m', 'pip', 'install', '--disable-pip-version-check', '--upgrade', '--force-reinstall', '--no-deps', $wheel.FullName)
if ($Online) {
    Info 'scaricamento da Internet...'
    Invoke-Checked $Py @('-m', 'pip', 'install', '--disable-pip-version-check', '--upgrade', '--find-links', $Packages, $requirement)
} else {
    Info 'dalla cartella pacchetti (senza Internet)...'
    $code = Invoke-Logged $Py @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-index', '--find-links', $Packages, $requirement)
    if ($code -ne 0) {
        # cartella pacchetti incompleta (o preparata per un'altra versione di Python):
        # se c'è Internet si scarica solo ciò che manca, il resto viene comunque dalla cartella
        Write-Host '   nella cartella pacchetti manca qualcosa (vedi sopra)' -ForegroundColor Yellow
        if (-not (Test-Internet)) {
            Fail "pacchetti mancanti e PyPI non raggiungibile. Serve un pacchetto offline completo (windows\build.sh aggiornato) oppure un PC con accesso a https://pypi.org"
        }
        Info 'Internet disponibile: scarico da PyPI solo i pacchetti mancanti...'
        $Online = $true
        Invoke-Checked $Py @('-m', 'pip', 'install', '--disable-pip-version-check', '--upgrade', '--find-links', $Packages, $requirement)
    }
}
# il pacchetto scada-lite si reinstalla sempre: la versione resta 0.1.0 anche quando il codice cambia
Invoke-Checked $Py $pipArgs
# pacchetti facoltativi (adattatori CAN, pywin32, diagnostica): se uno non si installa si prosegue
$optional = Join-Path $Packages 'facoltativi.txt'
if (Test-Path -LiteralPath $optional) {
    foreach ($req in @(Get-Content -LiteralPath $optional | Where-Object { $_.Trim() })) {
        $req = $req.Trim()
        $source = if ($Online) { @('--find-links', $Packages) } else { @('--no-index', '--find-links', $Packages) }
        Invoke-Quiet $Py (@('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check') + $source + @($req)) | Out-Null
        if ($LASTEXITCODE -eq 0) { Info "facoltativo: $req" } else { Info "facoltativo non installato (si prosegue): $req" }
    }
}
Step 'Verifica delle librerie'
# OPC UA, Rockwell (pycomm3), Modbus RTU (pyserial), CAN/CANopen (python-can), MariaDB, HMI
$code = Invoke-Logged $Py @('-m', 'scada_core.verifica_installazione')
if ($code -ne 0) { Fail "$code librerie non si importano (vedi sopra): rilancia installa.bat, oppure installa.bat -Online" }

Step 'Cartelle e configurazione'
New-Item -ItemType Directory -Force -Path (Join-Path $Root 'logs'), (Join-Path $Root 'run'), (Join-Path $Root 'pki') | Out-Null
$envFile = Join-Path $Root 'config\ambiente.env'
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $Root 'config\ambiente.env.esempio') $envFile
    Info 'creato config\ambiente.env (indirizzi PLC e credenziali del database): da compilare'
} else {
    Info 'config\ambiente.env già presente: lasciato com''è'
}

Step 'Collegamenti'
Install-Shortcuts
if ($AvvioAutomatico) { Install-AutoStart }

Step 'Prova dei comandi (scada status)'
# esegue davvero scada.ps1: un errore dello script si vede qui e non al primo avvio
try {
    & (Join-Path $PSScriptRoot 'scada.ps1') status
} catch {
    Fail "scada.ps1 non funziona su questo PC: $($_.Exception.Message) (riga $($_.InvocationInfo.ScriptLineNumber))"
}

Write-Host ''
Write-Host 'Installazione completata.' -ForegroundColor Green
Write-Host '  - prova senza PLC:   menu Start > SCADA > "SCADA - Demo (PLC simulato)"'
Write-Host '  - impianto reale:    compila config\ambiente.env e config\connections.yaml, poi icona SCADA'
Write-Host '  - riga di comando:   scada.bat start | stop | status | logs'
if ($script:LogFile) { Write-Host "  - registro:          $script:LogFile" }
