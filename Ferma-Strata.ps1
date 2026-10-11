<#
.SYNOPSIS
    Ferma Strata (OrcaRouter IQ3_XXS, porta 7232) avviato da Avvia-Strata.ps1, in finestra o in sfondo.

.DESCRIPTION
    1. trova il server: dal file logs\strata-orca.pid (PID + ora di avvio) o da chi ascolta sulla porta;
    2. chiede al server di scaricare il modello (POST /unload): il motore esce da solo e libera la memoria;
    3. termina il server; il motore e l'encoder, legati al server da un Job Object, terminano con lui
       (se dopo 60 secondi ci sono ancora, li termina);
    4. controlla che non resti nessun motore e che la RAM sia tornata disponibile.
#>
[CmdletBinding()]
param()

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$Root       = $PSScriptRoot
$ConfigPath = Join-Path $Root 'strata-orca-iq3_xxs.json'
$PidFile    = Join-Path $Root 'logs\strata-orca.pid'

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
    if (Lanciato-Da-Esplora) { try { Read-Host 'Premi Invio per chiudere' | Out-Null } catch { } }
    exit $codice
}
function RamDisponibileGiB {
    # FreePhysicalMemory di Win32_OperatingSystem = la memoria "Disponibile" del Task Manager (in KB)
    $os = Get-CimInstance Win32_OperatingSystem
    return [math]::Round([double]$os.FreePhysicalMemory / 1MB, 1)
}
function Motori {
    # i motori di QUESTA cartella (strata.exe, strata-vision.exe), anche se rimasti senza server
    return @(Get-CimInstance Win32_Process -Filter "Name='strata.exe' OR Name='strata-vision.exe'" |
             Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Root, [StringComparison]::OrdinalIgnoreCase) })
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
Scrivi '=== Ferma Strata ===' 'Cyan'
$Porta = 7232
try {
    $cfg = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($cfg.PSObject.Properties['port'] -and $cfg.port) { $Porta = [int]$cfg.port }
} catch { }

# ------------------------------------------------------------------ 1. trova il server
$serverPid = $null
$modo = $null
if (Test-Path -LiteralPath $PidFile) {
    try {
        $info = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
        $pp = Get-Process -Id ([int]$info.pid) -ErrorAction Stop
        if ([string]$pp.StartTime.ToUniversalTime().Ticks -eq [string]$info.avvio) {
            $serverPid = [int]$info.pid; $modo = [string]$info.modo
        }
    } catch { }
}
if (-not $serverPid) {
    $ascolta = Processo-In-Ascolto $Porta
    if ($ascolta -and (E-Server-Strata $ascolta)) { $serverPid = $ascolta }
    elseif ($ascolta) {
        Avviso "sulla porta $Porta ascolta un altro programma (PID $ascolta): non e' Strata, non lo tocco."
    }
}
$motori = @(Motori)
if (-not $serverPid -and $motori.Count -eq 0) {
    Ok "Strata non e' in esecuzione."
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    Esci 0
}
$ramPrima = RamDisponibileGiB
if ($serverPid) {
    $testoModo = ''
    if ($modo -eq 'finestra') { $testoModo = ' (legato alla finestra di Avvia-Strata: si chiudera'' anche quella)' }
    elseif ($modo -eq 'sfondo') { $testoModo = ' (in sfondo)' }
    Scrivi "  server: PID $serverPid$testoModo"
}
if ($motori.Count -gt 0) { Scrivi "  motore: PID $(($motori | ForEach-Object ProcessId) -join ', ')" }
Scrivi "  RAM disponibile adesso: $ramPrima GiB"

# ------------------------------------------------------------------ 2. scarica il modello (uscita ordinata del motore)
if ($serverPid) {
    Scrivi '  chiedo al server di scaricare il modello ...'
    try {
        $r = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Porta/unload" -ContentType 'application/json' -Body '{}' -TimeoutSec 180
        Ok "modello scaricato ($($r.status))"
    } catch {
        Avviso "il server non ha scaricato il modello ($($_.Exception.Message)): lo termino comunque"
    }

    # -------------------------------------------------------------- 3. termina il server
    try {
        Stop-Process -Id $serverPid -Force -ErrorAction Stop
        Ok 'server terminato'
    } catch {
        if (Get-Process -Id $serverPid -ErrorAction SilentlyContinue) { Errore "non riesco a terminare il server (PID $serverPid): $($_.Exception.Message)" }
    }
}

# ------------------------------------------------------------------ 4. il motore deve sparire
$scadenza = (Get-Date).AddSeconds(60)
while (@(Motori).Count -gt 0 -and (Get-Date) -lt $scadenza) { Start-Sleep -Seconds 1 }
$rimasti = @(Motori)
if ($rimasti.Count -gt 0) {
    Avviso "il motore e' ancora attivo dopo 60 secondi: lo termino (PID $(($rimasti | ForEach-Object ProcessId) -join ', '))"
    foreach ($m in $rimasti) { Stop-Process -Id $m.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 3
}
Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue

# la memoria fissata (pinned) viene restituita dal driver qualche istante dopo l'uscita
Start-Sleep -Seconds 3
$ramDopo = RamDisponibileGiB
$problemi = 0
if (@(Motori).Count -gt 0) { Errore 'un motore Strata e'' ancora in esecuzione'; $problemi++ } else { Ok 'nessun motore Strata in esecuzione' }
$ascolta = Processo-In-Ascolto $Porta
if ($ascolta -and (E-Server-Strata $ascolta)) { Errore "la porta $Porta e' ancora del server Strata (PID $ascolta)"; $problemi++ }
else { Ok "porta $Porta libera" }
Scrivi ("  RAM disponibile: {0} GiB prima, {1} GiB adesso ({2:+0.0;-0.0} GiB)" -f $ramPrima, $ramDopo, ($ramDopo - $ramPrima))
if ($problemi -gt 0) { Esci 1 }
Ok 'Strata fermato e memoria liberata.'
Esci 0
