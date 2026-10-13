<#
.SYNOPSIS
    Ferma il server di Strata GUI (porta 7232 se non si sceglie altro) avviato da Avvia-Strata.ps1 o dall'app.
    English: stops a Strata GUI server (port 7232 unless another is given) started by Avvia-Strata.ps1 or the app.

.DESCRIPTION
    1. trova il server: dal file logs\strata-orca.pid (PID + ora di avvio) o da chi ascolta sulla porta;
    2. chiede al server di scaricare il modello (POST /unload): il motore esce da solo e libera la memoria;
    3. termina il server; il motore e l'encoder, legati al server da un Job Object, terminano con lui
       (se dopo 60 secondi ci sono ancora, li termina);
    4. controlla che non resti nessun motore e che la RAM sia tornata disponibile.

.PARAMETER Port
    La porta del server da fermare (anche --port N; predefinita: quella della configurazione, 7232).  Con piu'
    server attivi si fermano solo quello sulla porta e il suo motore.  Funziona con ogni modo di Avvia-Strata.ps1
    (-gui, -browser, -server); un server avviato dall'app si spegne meglio dall'app (icona -> Spegni).

.PARAMETER Prova
    Dice quale server e quale motore fermerebbe, senza fermare niente (anche --prova).

.PARAMETER Lang
    La lingua dei messaggi: it oppure en (anche --lang it); come Avvia-Strata.ps1.
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [int]$Port = 0,
    [switch]$Prova,
    [string]$Lang,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Resto
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$Root       = $PSScriptRoot
$ConfigPath = Join-Path $Root 'strata-orca-iq3_xxs.json'
$PidFile    = Join-Path $Root 'logs\strata-orca.pid'
# le stesse forme di Avvia-Strata.ps1: uno o due trattini, --nome=valore, maiuscole e minuscole indifferenti
$altri = @($Resto | Where-Object { $_ })
$sbagliato = $null
for ($i = 0; $i -lt $altri.Count; $i++) {
    $x = [string]$altri[$i]
    if ($x -match '^--?port=(\d+)$') { $Port = [int]$Matches[1] }
    elseif ($x -match '^--?port$' -and $i + 1 -lt $altri.Count) { $Port = [int]$altri[$i + 1]; $i++ }
    elseif ($x -match '^--?prova$') { $Prova = [switch]$true }
    elseif ($x -match '^--?lang=(.*)$') { $Lang = $Matches[1] }
    elseif ($x -match '^--?lang$' -and $i + 1 -lt $altri.Count) { $Lang = [string]$altri[$i + 1]; $i++ }
    elseif (-not $sbagliato) { $sbagliato = $x }
}
# la lingua: --lang > STRATA_LANG > "lang" nelle impostazioni per utente > inglese (mai quella di Windows)
function Lingua-Scelta {
    foreach ($l in @($Lang, $env:STRATA_LANG)) { if ($l -and $l.Trim().ToLowerInvariant() -in @('it', 'en')) { return $l.Trim().ToLowerInvariant() } }
    $dati = if ($env:STRATA_LOADER_DATA) { $env:STRATA_LOADER_DATA } elseif ($env:APPDATA) { Join-Path $env:APPDATA 'StrataPannello' } else { $null }
    if ($dati) {
        try {
            $s = Get-Content -LiteralPath (Join-Path $dati 'settings.json') -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($s.PSObject.Properties['lang'] -and [string]$s.lang -in @('it', 'en')) { return [string]$s.lang }
        } catch { }
    }
    return 'en'
}
$Lingua = Lingua-Scelta
function T([string]$it, [string]$en) { if ($Lingua -eq 'it') { return $it } else { return $en } }
if ($sbagliato) { Write-Host ("  [X]   " + (T "argomento sconosciuto: $sbagliato (si usano -port/--port N, -prova e --lang it|en)" "unknown option: $sbagliato (the options are -port/--port N, -prova and --lang it|en)")) -ForegroundColor Red; exit 1 }
if ($PSBoundParameters.ContainsKey('Port') -or $Port -ne 0) {
    if ($Port -lt 1 -or $Port -gt 65535) { Write-Host ("  [X]   " + (T "porta non valida: $Port (da 1 a 65535)" "invalid port: $Port (1 to 65535)")) -ForegroundColor Red; exit 1 }
    if ($Port -ne 7232) { $PidFile = Join-Path $Root "logs\strata-orca-$Port.pid" }
}

function Scrivi([string]$testo, [string]$colore = 'Gray') { Write-Host $testo -ForegroundColor $colore }
function Ok([string]$t)      { Scrivi "  [ok]  $t" 'Green' }
function Avviso([string]$t)  { Scrivi "  [!]   $t" 'Yellow' }
function Errore([string]$t)  { Scrivi "  [X]   $t" 'Red' }

function Lanciato-Da-Esplora {
    try {
        $me = Get-CimInstance Win32_Process -Filter "ProcessId=$PID" -ErrorAction Stop
        $padre = Get-CimInstance Win32_Process -Filter "ProcessId=$($me.ParentProcessId)" -ErrorAction Stop
        return ($padre.Name -ieq 'explorer.exe')
    } catch { return $false }
}
function Esci([int]$codice) {
    if (Lanciato-Da-Esplora) { try { Read-Host (T 'Premi Invio per chiudere' 'Press Enter to close') | Out-Null } catch { } }
    exit $codice
}
function RamDisponibileGiB {
    # FreePhysicalMemory di Win32_OperatingSystem = la memoria "Disponibile" del Task Manager (in KB)
    $os = Get-CimInstance Win32_OperatingSystem
    return [math]::Round([double]$os.FreePhysicalMemory / 1MB, 1)
}
$script:mieiMotori = $null          # con il server noto: solo i SUOI motori (altri server possono essere attivi)
$script:percorsiMotore = @()        # i percorsi COMPLETI del motore e dell'encoder (dalla configurazione), mai il nome
function Motori {
    # i processi del motore riconosciuti dal percorso completo dell'eseguibile (strata.exe e strata-vision.exe della
    # configurazione): mai dal nome, che altri programmi possono avere (l'app di Windows, per esempio)
    $tutti = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and ($script:percorsiMotore -icontains $_.ExecutablePath) })
    if ($null -ne $script:mieiMotori) { return @($tutti | Where-Object { $script:mieiMotori -contains [int]$_.ProcessId }) }
    # senza un server noto: solo gli ORFANI, il cui processo padre non esiste piu'. Il motore di un server ancora vivo
    # (un'altra porta, un altro programma) non si tocca mai.
    return @($tutti | Where-Object { -not (Get-Process -Id ([int]$_.ParentProcessId) -ErrorAction SilentlyContinue) })
}
function Processo-In-Ascolto([int]$porta) {
    try {
        $c = Get-NetTCPConnection -LocalPort $porta -State Listen -ErrorAction Stop | Select-Object -First 1
        if ($c) { return [int]$c.OwningProcess }
    } catch { }
    return $null
}
function E-Server-Strata([int]$id) {
    try {
        $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction Stop).CommandLine
        return ($cmd -match 'serve\.server|serve\\server\.py|serve/server\.py')
    } catch { return $false }
}

Scrivi ''
Scrivi ((T '=== Strata GUI: ferma il server' '=== Strata GUI: stop the server') + "$(if ($Port) { (T " (porta $Port)" " (port $Port)") }) ===") 'Cyan'
$Porta = 7232
try {
    $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cfg.PSObject.Properties['port'] -and $cfg.port) { $Porta = [int]$cfg.port }
    $cwd = if ($cfg.PSObject.Properties['cwd'] -and $cfg.cwd) { [string]$cfg.cwd } else { $Root }
    $exe = [string]$cfg.exe
    if ($exe -and -not [System.IO.Path]::IsPathRooted($exe)) { $exe = [System.IO.Path]::GetFullPath((Join-Path $cwd $exe)) }
    if ($exe) { $script:percorsiMotore = @($exe, (Join-Path (Split-Path $exe -Parent) 'strata-vision.exe')) }
} catch { }
if ($Port) { $Porta = $Port }

# ------------------------------------------------------------------ 1. trova il server
$serverPid = $null
$modo = $null
if (Test-Path -LiteralPath $PidFile) {
    try {
        $info = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
        $pp = Get-Process -Id ([int]$info.pid) -ErrorAction Stop
        $portaFile = if ($info.PSObject.Properties['porta'] -and $info.porta) { [int]$info.porta } else { 7232 }
        if ([string]$pp.StartTime.ToUniversalTime().Ticks -eq [string]$info.avvio -and $portaFile -eq $Porta) {
            $serverPid = [int]$info.pid; $modo = [string]$info.modo
        }
    } catch { }
}
if (-not $serverPid) {
    $ascolta = Processo-In-Ascolto $Porta
    if ($ascolta -and (E-Server-Strata $ascolta)) { $serverPid = $ascolta }
    elseif ($ascolta) {
        Avviso (T "sulla porta $Porta ascolta un altro programma (PID $ascolta): non e' Strata, non lo tocco." "another program listens on port $Porta (PID $ascolta): it is not Strata, it is left alone.")
    }
}
if ($serverPid) {
    # i motori figli di questo server: gli unici da aspettare o terminare
    # (riconosciuti dal percorso completo dell'eseguibile, non dal nome)
    $script:mieiMotori = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$serverPid" |
                           Where-Object { $_.ExecutablePath -and ($script:percorsiMotore -icontains $_.ExecutablePath) } |
                           ForEach-Object { [int]$_.ProcessId })
}
$motori = @(Motori)
if (-not $serverPid -and $motori.Count -eq 0) {
    Ok (T "Strata non e' in esecuzione." 'Strata is not running.')
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    Esci 0
}
$ramPrima = RamDisponibileGiB
if ($serverPid) {
    $testoModo = ''
    if ($modo -eq 'finestra') { $testoModo = T ' (legato alla finestra di Avvia-Strata: si chiudera'' anche quella)' ' (tied to the Avvia-Strata window: that closes too)' }
    elseif ($modo -eq 'sfondo') { $testoModo = T ' (in sfondo, -server)' ' (in the background, -server)' }
    elseif ($modo -eq 'app') { $testoModo = T ' (avviato dall''app: l''app restera'' aperta senza server)' ' (started by the app: the app stays open without a server)' }
    Scrivi "  server: PID $serverPid$testoModo"
}
if ($motori.Count -gt 0) { Scrivi ((T '  motore: PID ' '  engine: PID ') + "$(($motori | ForEach-Object ProcessId) -join ', ')") }
Scrivi (T "  RAM disponibile adesso: $ramPrima GiB" "  RAM available now: $ramPrima GiB")
if ($Prova) {
    Ok (T 'prova: fermerei il server e il motore qui sopra (niente e'' stato fermato).' 'dry run: the server and the engine above would be stopped (nothing was stopped).')
    Esci 0
}

# ------------------------------------------------------------------ 2. scarica il modello (uscita ordinata del motore)
if ($serverPid) {
    Scrivi (T '  chiedo al server di scaricare il modello ...' '  asking the server to unload the model ...')
    try {
        $r = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Porta/unload" -ContentType 'application/json' -Body '{}' -TimeoutSec 180
        Ok (T "modello scaricato ($($r.status))" "model unloaded ($($r.status))")
    } catch {
        Avviso (T "il server non ha scaricato il modello ($($_.Exception.Message)): lo termino comunque" "the server did not unload the model ($($_.Exception.Message)): it is ended anyway")
    }

    # -------------------------------------------------------------- 3. termina il server
    try {
        Stop-Process -Id $serverPid -Force -ErrorAction Stop
        Ok (T 'server terminato' 'server ended')
    } catch {
        if (Get-Process -Id $serverPid -ErrorAction SilentlyContinue) { Errore (T "non riesco a terminare il server (PID $serverPid): $($_.Exception.Message)" "the server cannot be ended (PID $serverPid): $($_.Exception.Message)") }
    }
}

# ------------------------------------------------------------------ 4. il motore deve sparire
$scadenza = (Get-Date).AddSeconds(60)
while (@(Motori).Count -gt 0 -and (Get-Date) -lt $scadenza) { Start-Sleep -Seconds 1 }
$rimasti = @(Motori)
if ($rimasti.Count -gt 0) {
    Avviso (T "il motore e' ancora attivo dopo 60 secondi: lo termino (PID $(($rimasti | ForEach-Object ProcessId) -join ', '))" "the engine still runs after 60 seconds: ending it (PID $(($rimasti | ForEach-Object ProcessId) -join ', '))")
    foreach ($m in $rimasti) { Stop-Process -Id $m.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 3
}
Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue

# la memoria fissata (pinned) viene restituita dal driver qualche istante dopo l'uscita
Start-Sleep -Seconds 3
$ramDopo = RamDisponibileGiB
$problemi = 0
if (@(Motori).Count -gt 0) { Errore (T 'un motore Strata e'' ancora in esecuzione' 'a Strata engine is still running'); $problemi++ } else { Ok (T 'nessun motore Strata in esecuzione' 'no Strata engine running') }
$ascolta = Processo-In-Ascolto $Porta
if ($ascolta -and (E-Server-Strata $ascolta)) { Errore (T "la porta $Porta e' ancora del server Strata (PID $ascolta)" "port $Porta still belongs to the Strata server (PID $ascolta)"); $problemi++ }
else { Ok (T "porta $Porta libera" "port $Porta free") }
Scrivi ((T '  RAM disponibile: {0} GiB prima, {1} GiB adesso ({2:+0.0;-0.0} GiB)' '  RAM available: {0} GiB before, {1} GiB now ({2:+0.0;-0.0} GiB)') -f $ramPrima, $ramDopo, ($ramDopo - $ramPrima))
if ($problemi -gt 0) { Esci 1 }
Ok (T 'Strata fermato e memoria liberata.' 'Strata stopped and its memory freed.')
Esci 0
