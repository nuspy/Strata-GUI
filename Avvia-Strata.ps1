<#
.SYNOPSIS
    Avvia un server Strata (porta 7232 se non si sceglie altro) con il modello scelto.

.DESCRIPTION
    Il modello: --model > quello del profilo indicato con --config > il modello predefinito per il server (scelto nel
    Loader: "Usa come modello predefinito per il server") > quello della configurazione di base
    (strata-orca-iq3_xxs.json, se esiste). Senza nessuno dei quattro si ferma e dice come sceglierlo.
    Prima controlla tutto (file, porta, RAM fisica, memoria impegnabile, VRAM), poi avvia il server
    (python -m serve.server --engine strata --config <configurazione del profilo> --lazy) a priorita' Normale.
    Appena il server web risponde (pochi secondi) apre la chat su http://127.0.0.1:7232 e intanto fa caricare
    il modello (POST /load): le domande scritte nella chat aspettano che il caricamento finisca.

    Modo normale (predefinito): il server resta legato a QUESTA finestra, come START-HERE.bat.
    La finestra mostra il log dal vivo; chiuderla (X) o premere Ctrl+C ferma server e motore e libera la RAM.
    Il legame e' un Job Object di Windows con "kill on job close": anche se PowerShell viene chiuso di colpo,
    Windows termina tutto l'albero dei processi.

    -Sfondo: il server parte staccato dalla finestra (nascosto), con PID in logs\strata-orca.pid e output in logs\.
    Si ferma con Ferma-Strata.ps1 (che funziona anche nel modo normale).

    Non usa mai il file di paging: se la RAM fisica o la memoria impegnabile non bastano, non parte.

.PARAMETER Prova
    Fa tutti i controlli e mostra cosa avvierebbe, senza avviare niente.

.PARAMETER Sfondo
    Avvia il server staccato dalla finestra (fermarlo poi con Ferma-Strata.ps1).

.PARAMETER TimeoutMinuti
    Quanto aspettare che il server risponda (predefinito 10 minuti).

.PARAMETER Config
    Il profilo di carico da usare (il nome scritto nel Loader della pagina web o dell'app; anche --config "nome").
    Senza: il profilo predefinito scelto nel Loader ("Valori sicuri" finche' non se ne sceglie un altro).
    Un nome sconosciuto elenca i profili disponibili ed esce con 1.

.PARAMETER Port
    La porta del server (1-65535; anche --port N): vince su quella del profilo.

.PARAMETER SenzaBrowser
    Non apre il browser (l'app di Windows e gli agenti: "Avvia solo server" = -Sfondo -SenzaBrowser).

.PARAMETER Model
    Il modello da servire (anche --model): lo shard 1 di un GGUF (o un suo shard qualsiasi) oppure il nome di un
    modello della cartella dei modelli. Vince sul modello del profilo e su quello predefinito. Un modello "da
    preparare" si ferma con le istruzioni (oppure -Prepara); uno non compatibile viene rifiutato con il motivo.

.PARAMETER Prepara
    Se il modello e' "da preparare", lo prepara qui (pack e bozza MTP, con il log) e poi avvia.

.PARAMETER VramLibera
    La VRAM da lasciare libera in GB (anche --vram-libera N): vince su quella del profilo (--vram-reserve-mib).

.PARAMETER VerificaJob
    Diagnostica: invece di Strata avvia un processo finto innocuo (python che dorme, con un figlio) legato
    alla finestra nello stesso modo, per verificare che chiudendo la finestra muoia tutto. Nessun controllo
    di memoria, nessun modello caricato.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Avvia-Strata.ps1 -Prova

.EXAMPLE
    pwsh -File .\Avvia-Strata.ps1 --config "Contesto corto" --port 7300 -Sfondo -SenzaBrowser

    Se un server Strata di questa cartella e' gia' attivo (su qualunque porta) non ne avvia un altro: dice indirizzo,
    profilo e modello ed esce con 0.  Agenti: docs/WINDOWS_APP.md.
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [switch]$Prova,
    [switch]$Sfondo,
    [int]$TimeoutMinuti = 10,
    [switch]$VerificaJob,
    [string]$Config,
    [int]$Port = 0,
    [switch]$SenzaBrowser,
    [string]$Model,
    [switch]$Prepara,
    [double]$VramLibera = 0,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Resto
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# ------------------------------------------------------------------ impostazioni
$Root        = $PSScriptRoot
$ConfigPath  = Join-Path $Root 'strata-orca-iq3_xxs.json'
$VenvPython  = Join-Path $Root '.venv\Scripts\python.exe'
$LogDir      = Join-Path $Root 'logs'
$PidFile     = Join-Path $LogDir 'strata-orca.pid'
$GgufPy      = Join-Path $Root 'build-sm120\_deps\strata_llamacpp-src\gguf-py'
$ArenaGiBDefault = 49.8      # docs/ORCA.md: l'arena degli esperti; si legge dal pack quando c'e'
$BufferGiB       = 6.0       # buffer del motore, bozza MTP e runtime oltre all'arena
$QuotaLiberaRam  = 0.15      # 15% della RAM fisica resta sempre libera
$VramMinGiB      = 6.0

# --config / --port anche nelle forme --config=nome, --port=N (PowerShell lega da solo "--config nome")
$altri = @($Resto | Where-Object { $_ })
for ($i = 0; $i -lt $altri.Count; $i++) {
    $x = [string]$altri[$i]
    if ($x -match '^--?config=(.*)$') { $Config = $Matches[1] }
    elseif ($x -match '^--?port=(.*)$') { $Port = [int]$Matches[1] }
    elseif ($x -match '^--?model=(.*)$') { $Model = $Matches[1] }
    elseif ($x -match '^--?vram-(libera|free)=(.*)$') { $VramLibera = [double]$Matches[2] }
    elseif ($x -match '^--?(config|port|model|vram-libera|vram-free)$' -and $i + 1 -lt $altri.Count) {
        switch ($Matches[1]) {
            'config' { $Config = [string]$altri[$i + 1] }
            'port'   { $Port = [int]$altri[$i + 1] }
            'model'  { $Model = [string]$altri[$i + 1] }
            default  { $VramLibera = [double]$altri[$i + 1] }
        }
        $i++
    } else { Write-Host "  [X]   argomento sconosciuto: $x (si usano -Config/--config, -Port/--port, -Model/--model, -VramLibera/--vram-libera, -Sfondo, -Prova, -Prepara)" -ForegroundColor Red; exit 1 }
}
if ($PSBoundParameters.ContainsKey('Port') -or $Port -ne 0) {
    if ($Port -lt 1 -or $Port -gt 65535) { Write-Host "  [X]   porta non valida: $Port (da 1 a 65535)" -ForegroundColor Red; exit 1 }
}

# ------------------------------------------------------------------ utilita'
function Scrivi([string]$testo, [string]$colore = 'Gray') { Write-Host $testo -ForegroundColor $colore }
function Ok([string]$t)      { Scrivi "  [ok]  $t" 'Green' }
function Avviso([string]$t)  { Scrivi "  [!]   $t" 'Yellow' }
function Errore([string]$t)  { Scrivi "  [X]   $t" 'Red' }
function GiB([double]$byte)  { return [math]::Round($byte / 1GB, 1) }

function Lanciato-Da-Esplora {
    # "Esegui con PowerShell" dal menu del tasto destro: il padre e' explorer.exe e la finestra si chiuderebbe subito
    try {
        $me = Get-CimInstance Win32_Process -Filter "ProcessId=$PID" -ErrorAction Stop
        $padre = Get-CimInstance Win32_Process -Filter "ProcessId=$($me.ParentProcessId)" -ErrorAction Stop
        return ($padre.Name -ieq 'explorer.exe')
    } catch { return $false }
}

function Esci([int]$codice) {
    if (Lanciato-Da-Esplora) {
        try { Read-Host 'Premi Invio per chiudere' | Out-Null } catch { }
    }
    exit $codice
}

if (-not ('StrataWin.Mem' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace StrataWin {
    public static class Mem {
        [StructLayout(LayoutKind.Sequential)]
        public struct MEMORYSTATUSEX {
            public uint dwLength; public uint dwMemoryLoad;
            public ulong ullTotalPhys; public ulong ullAvailPhys;
            public ulong ullTotalPageFile; public ulong ullAvailPageFile;
            public ulong ullTotalVirtual; public ulong ullAvailVirtual; public ulong ullAvailExtendedVirtual;
        }
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GlobalMemoryStatusEx(ref MEMORYSTATUSEX m);
        public static MEMORYSTATUSEX Status() {
            MEMORYSTATUSEX m = new MEMORYSTATUSEX();
            m.dwLength = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX));
            if (!GlobalMemoryStatusEx(ref m)) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            return m;
        }
    }
    // Un Job Object con JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: l'unico handle e' di questo PowerShell; quando
    // PowerShell termina (finestra chiusa, Ctrl+C, crash, Task Manager) Windows chiude l'handle e uccide
    // ogni processo del job, figli e nipoti compresi.
    public static class Job {
        [StructLayout(LayoutKind.Sequential)]
        struct BASIC {
            public long PerProcessUserTimeLimit; public long PerJobUserTimeLimit; public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize; public UIntPtr MaximumWorkingSetSize; public uint ActiveProcessLimit;
            public UIntPtr Affinity; public uint PriorityClass; public uint SchedulingClass;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct IOC { public ulong R, W, O, RT, WT, OT; }
        [StructLayout(LayoutKind.Sequential)]
        struct EXT {
            public BASIC Basic; public IOC Io; public UIntPtr ProcessMemoryLimit; public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed; public UIntPtr PeakJobMemoryUsed;
        }
        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        static extern IntPtr CreateJobObject(IntPtr attr, string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool SetInformationJobObject(IntPtr job, int cls, ref EXT info, uint len);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        static IntPtr handle = IntPtr.Zero;   // mai chiuso a mano: lo chiude Windows quando PowerShell termina
        public static void Create() {
            if (handle != IntPtr.Zero) return;
            IntPtr h = CreateJobObject(IntPtr.Zero, null);
            if (h == IntPtr.Zero) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            EXT info = new EXT();
            info.Basic.LimitFlags = 0x2000;   // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if (!SetInformationJobObject(h, 9, ref info, (uint)Marshal.SizeOf(typeof(EXT))))   // 9 = ExtendedLimitInformation
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
            handle = h;
        }
        public static void Assign(IntPtr process) {
            if (!AssignProcessToJobObject(handle, process))
                throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        }
    }
}
'@
}

# legge le righe nuove di un file di log scritto da un altro processo (condiviso in lettura/scrittura)
$script:posizioni = @{}
function Righe-Nuove([string]$file) {
    if (-not $file -or -not (Test-Path -LiteralPath $file)) { return @() }
    $pos = 0L
    if ($script:posizioni.ContainsKey($file)) { $pos = $script:posizioni[$file] }
    try {
        $fs = [System.IO.File]::Open($file, 'Open', 'Read', 'ReadWrite,Delete')
    } catch { return @() }
    try {
        if ($fs.Length -lt $pos) { $pos = 0L }
        $fs.Seek($pos, 'Begin') | Out-Null
        $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
        $testo = $sr.ReadToEnd()
        $script:posizioni[$file] = $fs.Position
    } finally { $fs.Dispose() }
    if (-not $testo) { return @() }
    return @($testo -split "`r?`n" | Where-Object { $_.Trim() -ne '' })
}

function Risponde([int]$porta) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$porta/health" -UseBasicParsing -TimeoutSec 3
        return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 500)
    } catch [System.Net.WebException] {
        # una risposta HTTP (anche 503) vuol dire che qualcuno ascolta; nessuna risposta = non ancora
        return ($null -ne $_.Exception.Response)
    } catch { return $false }
}

function Processo-In-Ascolto([int]$porta) {
    try {
        $c = Get-NetTCPConnection -LocalPort $porta -State Listen -ErrorAction Stop | Select-Object -First 1
        if ($c) { return [int]$c.OwningProcess }
    } catch { }
    return $null
}

function Apri-Browser([string]$url) {
    if ($SenzaBrowser) { return }
    try { Start-Process $url | Out-Null; Ok "browser aperto su $url" }
    catch { Avviso "non riesco ad aprire il browser: apri tu $url" }
}

function Arg-Valore($lista, [string]$nome) {
    $i = [array]::IndexOf($lista, $nome)
    if ($i -ge 0 -and $i + 1 -lt $lista.Count) { return [string]$lista[$i + 1] }
    return $null
}
function Percorso-Assoluto([string]$p, [string]$base) {
    if (-not $p) { return $null }
    if ([System.IO.Path]::IsPathRooted($p)) { return $p }
    return [System.IO.Path]::GetFullPath((Join-Path $base $p))
}

# ------------------------------------------------------------------ preparazione ambiente
Remove-Item Env:_CL_, Env:CL -ErrorAction SilentlyContinue        # il profilo utente ha _CL_=/std:c++20
$env:PYTHONUNBUFFERED = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:STRATA_REQUEST_LINES = '1'                                  # una riga per richiesta nel log dal vivo
if (Test-Path -LiteralPath $GgufPy) { $env:STRATA_GGUF_PY = $GgufPy }
$env:VIRTUAL_ENV = Join-Path $Root '.venv'                       # "attiva" la venv per i processi figli
$env:PATH = (Join-Path $Root '.venv\Scripts') + ';' + $env:PATH
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

# ------------------------------------------------------------------ diagnostica del Job Object
if ($VerificaJob) {
    Scrivi ''
    Scrivi '=== Verifica del legame con la finestra (processo finto, niente modello) ===' 'Cyan'
    $py = $VenvPython
    if (-not (Test-Path -LiteralPath $py)) { $py = 'python' }
    $finto = Join-Path $LogDir 'verifica-job.py'
    Set-Content -LiteralPath $finto -Encoding ASCII -Value @(
        'import os, subprocess, sys, time',
        'time.sleep(2)   # come il server vero: i figli nascono dopo l''ingresso nel job',
        'c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"])',
        'print("  finto server PID", os.getpid(), "- suo figlio PID", c.pid, flush=True)',
        'open(sys.argv[1], "w").write(f"{os.getpid()} {c.pid}")',
        'time.sleep(3600)')
    [StrataWin.Job]::Create()
    $p = Start-Process -FilePath $py -ArgumentList @(('"' + $finto + '"'), ('"' + (Join-Path $LogDir 'verifica-job.pid') + '"')) -NoNewWindow -PassThru
    [StrataWin.Job]::Assign($p.Handle)
    Ok "processo finto avviato (PID $($p.Id)) e legato a questa finestra"
    Scrivi '  Chiudi questa finestra: il processo finto e suo figlio devono sparire.' 'Cyan'
    try { $p.WaitForExit() } finally { if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } }
    exit 0
}

# ------------------------------------------------------------------ 1. file
function Leggi-Config([string]$percorso) {
    # la configurazione di esecuzione: porta, cartella, log del motore
    try { $c = Get-Content -LiteralPath $percorso -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { Errore "la configurazione $percorso non e' JSON valido: $($_.Exception.Message)"; Esci 1 }
    $script:cfg = $c
    $script:Cwd = $Root
    if ($c.PSObject.Properties['cwd'] -and $c.cwd) { $script:Cwd = Percorso-Assoluto ([string]$c.cwd) $Root }
    $script:EngineLog = $null
    if ($c.PSObject.Properties['log'] -and $c.log) { $script:EngineLog = Percorso-Assoluto ([string]$c.log) $script:Cwd }
}

Scrivi ''
Scrivi '=== Strata ===' 'Cyan'
if ($Prova) { Scrivi '    (prova: solo controlli, non si avvia niente)' 'Cyan' }
Scrivi ''
Scrivi '1. Python e configurazione di base'
if (-not (Test-Path -LiteralPath $VenvPython)) { Errore "manca il Python della venv: $VenvPython (SETUP.bat)"; Esci 1 }
Ok 'Python della venv'
$cfg = $null
$Cwd = $Root
$EngineLog = $null
$Porta = 7232
if (Test-Path -LiteralPath $ConfigPath) {
    Leggi-Config $ConfigPath
    if ($cfg.PSObject.Properties['port'] -and $cfg.port) { $Porta = [int]$cfg.port }
    Ok "configurazione di base: $(Split-Path $ConfigPath -Leaf)"
} else {
    Scrivi "  nessuna configurazione di base ($(Split-Path $ConfigPath -Leaf)): la scrivo dal modello scelto" 'DarkGray'
}

# ------------------------------------------------------------------ 2. gia' in esecuzione?
function Loader-Cli([string[]]$parametri) {
    # serve/loader_cli.py: i profili di carico e i server attivi (un oggetto JSON su stdout)
    $uscita = & $VenvPython -m serve.loader_cli @parametri 2>$null
    $codice = $LASTEXITCODE
    $json = $null
    try { $json = ($uscita | Select-Object -Last 1) | ConvertFrom-Json } catch { }
    return @{ codice = $codice; json = $json }
}
if ($Config) {                       # un nome sbagliato si dice subito, anche se un server e' gia' attivo
    Push-Location $Root
    try { $elenco = Loader-Cli @('profiles', '--base', $ConfigPath) } finally { Pop-Location }
    $nomi = @()
    if ($elenco.json) { $nomi = @($elenco.json.items | ForEach-Object { [string]$_.name }) }
    if ($nomi.Count -gt 0 -and -not ($nomi | Where-Object { $_ -ieq $Config.Trim() })) {
        Errore ("nessun profilo di carico si chiama '{0}'. Profili disponibili: {1}" -f $Config, ($nomi -join ', '))
        Esci 1
    }
}
Scrivi ''
Scrivi "2. Strata e' gia' in esecuzione (su qualunque porta)?"
Push-Location $Root
try { $attivi = Loader-Cli @('running', '--ports', [string]$(if ($Port) { $Port } else { 7232 })) } finally { Pop-Location }
$servers = @()
if ($attivi.json -and $attivi.json.PSObject.Properties['servers']) { $servers = @($attivi.json.servers) }
$servers = @($servers | Where-Object { $_.answers })
if ($servers.Count -gt 0) {
    foreach ($s in $servers) {
        $prof = if ($s.profile) { $s.profile } else { '(non indicato)' }
        $stato = if ($s.loaded) { 'modello caricato' } else { 'modello non ancora caricato' }
        Ok ("Strata e' gia' attivo: {0}  -  profilo {1}  -  modello {2} ({3}){4}" -f $s.url, $prof, $s.model, $stato,
            $(if ($s.pid) { "  -  PID $($s.pid)" } else { '' }))
    }
    if ($Model) {
        Push-Location $Root
        try { $trovato = Loader-Cli @('models', '--find', $Model, '--base', $ConfigPath) } finally { Pop-Location }
        $chiesti = if ($trovato.json -and $trovato.json.model) { @($trovato.json.served_names) } else { @($Model) }
        if (-not ($servers | Where-Object { $chiesti -icontains [string]$_.model })) {
            $testo = ("hai chiesto il modello '{0}', ma il server attivo usa '{1}': non ne carico un altro. Per cambiarlo: " +
                      "Ferma-Strata.ps1 --port {2} e poi di nuovo questo comando (o 'Cambia modello' in StrataPannello.exe).") -f `
                     $Model, $servers[0].model, $servers[0].port
            Avviso $testo
        }
    }
    Scrivi '  Non ne avvio un altro: mi collego a quello attivo (per fermarlo: Ferma-Strata.ps1 --port N).' 'Cyan'
    if (-not $Prova -and -not $Sfondo) { Apri-Browser $servers[0].url }
    Esci 0
}
Ok 'no'

# ------------------------------------------------------------------ 3. profilo di carico e memoria
Scrivi ''
Scrivi '3. Profilo di carico e memoria (gli stessi controlli del Loader: il 15% della RAM e del limite di commit resta libero, il file di paging non cresce)'
$parametri = @('resolve', '--base', $ConfigPath)
if ($Config) { $parametri += @('--profile', $Config) }
if ($Port) { $parametri += @('--port', [string]$Port) }
if ($Model) { $parametri += @('--model', $Model) }
if ($VramLibera -gt 0) { $parametri += @('--vram-reserve-mib', [string][int]([math]::Round($VramLibera * 1024))) }
if ($Prova) { $parametri += '--check-only' }
Push-Location $Root
try { $ris = Loader-Cli $parametri } finally { Pop-Location }
$j = $ris.json
if (-not $j) { Errore "il controllo del profilo non ha risposto (codice $($ris.codice))"; Esci 1 }
if ($ris.codice -eq 4) {
    # il modello e' compatibile ma non ancora preparato: -Prepara lo prepara qui (pack e bozza MTP)
    if (-not $Prepara -or $Prova) { Errore ([string]$j.error_it); Esci 1 }
    Scrivi "  preparo il modello: $($j.model_file)" 'Cyan'
    Push-Location $Root
    try { & $VenvPython -m serve.loader_cli prepare --model ([string]$j.model_file) | ForEach-Object { Scrivi $_ 'DarkGray' } }
    finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { Errore 'la preparazione non e'' riuscita (log sopra).'; Esci 1 }
    Ok 'modello preparato'
    Push-Location $Root
    try { $ris = Loader-Cli $parametri } finally { Pop-Location }
    $j = $ris.json
    if (-not $j) { Errore "il controllo del profilo non ha risposto (codice $($ris.codice))"; Esci 1 }
}
if ($ris.codice -eq 1 -or $ris.codice -eq 3 -or $ris.codice -eq 4) { Errore ([string]$j.error_it); Esci 1 }
$fonte = @{ '--model' = '--model'; 'profile' = 'dal profilo'; 'default' = 'modello predefinito per il server'; 'base' = 'dalla configurazione di base' }[[string]$j.model_source]
Scrivi ("  modello: {0}  ({1})" -f $j.model_label, $fonte)
Scrivi ("  profilo: {0}  -  porta {1}  -  VRAM libera {2:N1} GB  -  {3}" -f $j.profile, $j.port, ([double]$j.vram_reserve_mib / 1024), $j.summary_it)
$mancano = 0
foreach ($k in $j.files.PSObject.Properties) {
    if ($k.Value -and (Test-Path -LiteralPath ([string]$k.Value))) { Ok "$($k.Name)" }
    else { Errore "$($k.Name) mancante: $($k.Value)"; $mancano++ }
}
if ($mancano -gt 0) { Errore "mancano $mancano file: non avvio."; Esci 1 }
foreach ($w in @($j.warnings_it)) { if ($w) { Avviso $w } }
$memOk = $true
$vramOk = $true
if ($ris.codice -eq 2) {
    foreach ($pr in @($j.problems_it)) { if ($pr) { Errore $pr } }
    $memOk = $false
} else { Ok 'il profilo entra nella memoria di questo PC' }
$ProfiloNome = [string]$j.profile
$Porta = [int]$j.port
$PidFile = [string]$j.pid_file
$url = "http://127.0.0.1:$Porta/"
if ($j.PSObject.Properties['config'] -and $j.config) {
    $ConfigPath = [string]$j.config
    Leggi-Config $ConfigPath
}
$ascolta = Processo-In-Ascolto $Porta
if ($ascolta) {
    $cmd = ''
    try { $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId=$ascolta").CommandLine } catch { }
    Errore "la porta $Porta e' occupata da un altro programma (PID $ascolta): $cmd"
    Esci 1
}
if (Test-Path -LiteralPath $PidFile) {
    try {
        $info = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
        $pp = Get-Process -Id ([int]$info.pid) -ErrorAction Stop
        if ([string]$pp.StartTime.ToUniversalTime().Ticks -eq [string]$info.avvio) {
            Avviso "Strata (PID $($info.pid)) sta ancora caricando il modello: aspetta, oppure fermalo con Ferma-Strata.ps1."
            Esci 0
        }
    } catch { }
    if (-not $Prova) { Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue }
}
# un motore ORFANO: il percorso completo del motore della configurazione (mai il nome: anche l'app di Windows e
# altri programmi possono chiamarsi cosi') e nessun processo padre vivo; il motore di un server vivo non conta qui
$percorsiMotore = @()
$exeMotore = [string]$j.exe
if ($exeMotore) { $percorsiMotore = @($exeMotore, (Join-Path (Split-Path $exeMotore -Parent) 'strata-vision.exe')) }
$orfani = @(Get-CimInstance Win32_Process |
            Where-Object { $_.ExecutablePath -and ($percorsiMotore -icontains $_.ExecutablePath) -and
                           -not (Get-Process -Id ([int]$_.ParentProcessId) -ErrorAction SilentlyContinue) })
if ($orfani.Count -gt 0) {
    Errore "c'e' gia' un motore Strata attivo senza server (PID $(($orfani | ForEach-Object ProcessId) -join ', ')): usa Ferma-Strata.ps1."
    Esci 1
}

# ------------------------------------------------------------------ 5. avvio
# --lazy: il server web risponde subito (la chat si apre in pochi secondi) e il modello si carica con POST /load
$pyArgs = @('-m', 'serve.server', '--engine', 'strata', '--config', ('"' + $ConfigPath + '"'), '--lazy')
$comando = "`"$VenvPython`" " + ($pyArgs -join ' ')
Scrivi ''
Scrivi '4. Avvio'
Scrivi "  cartella:  $Root"
Scrivi "  comando:   $comando"
Scrivi "  priorita': Normale (BelowNormal rallenta molto il caricamento)"
if ($Sfondo) { Scrivi "  modo:      in sfondo (PID in $PidFile; fermarlo con Ferma-Strata.ps1)" }
else         { Scrivi '  modo:      legato a questa finestra (chiuderla o Ctrl+C ferma tutto)' }
Scrivi "  poi:       apre $url appena il server web risponde (pochi secondi) e carica il modello con POST ${url}load"
if ($EngineLog) { Scrivi "  log motore: $EngineLog" }

if (-not ($memOk -and $vramOk)) {
    Scrivi ''
    Errore 'Strata NON viene avviato: i controlli sopra non sono superati.'
    Esci 1
}
if ($Prova) {
    Scrivi ''
    Ok 'prova finita: tutti i controlli superati, avvierei il comando sopra.'
    Esci 0
}

# il server e i suoi figli (motore, encoder) a priorita' Normale anche se questa finestra non lo e'
try { (Get-Process -Id $PID).PriorityClass = 'Normal' } catch { }
$suffisso = if ($Porta -eq 7232) { '' } else { "-$Porta" }
$OutLog = Join-Path $LogDir "strata-server$suffisso.out.log"
$ErrLog = Join-Path $LogDir "strata-server$suffisso.err.log"
$EngineLogInizio = 0L
if ($EngineLog -and (Test-Path -LiteralPath $EngineLog)) { $EngineLogInizio = (Get-Item -LiteralPath $EngineLog).Length }

if ($Sfondo) {
    $p = Start-Process -FilePath $VenvPython -ArgumentList $pyArgs -WorkingDirectory $Root -WindowStyle Hidden `
                       -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog -PassThru
} else {
    [StrataWin.Job]::Create()
    # stessa console: il server scrive qui il suo log dal vivo e riceve Ctrl+C e la chiusura della finestra
    $p = Start-Process -FilePath $VenvPython -ArgumentList $pyArgs -WorkingDirectory $Root -NoNewWindow -PassThru
    [StrataWin.Job]::Assign($p.Handle)   # subito: il motore nasce solo dopo, alla richiesta /load
}
$null = $p.Handle                    # tenere l'handle: senza, .NET non sa dare il codice di uscita
try { $p.PriorityClass = 'Normal' } catch { }
$avvio = [string]$p.StartTime.ToUniversalTime().Ticks       # con il PID riconosce il processo (i PID si riusano)
(@{ pid = $p.Id; avvio = $avvio; porta = $Porta; modo = $(if ($Sfondo) { 'sfondo' } else { 'finestra' });
   profilo = $ProfiloNome; modello = [string]$j.model } |
    ConvertTo-Json -Compress) | Set-Content -LiteralPath $PidFile -Encoding ASCII
Ok "server avviato (PID $($p.Id))"

function Mostra-Log {
    # nel modo finestra il server scrive gia' qui; in sfondo si mostra il suo output dai file
    if ($Sfondo) {
        foreach ($r in (Righe-Nuove $OutLog)) { Scrivi "  [server] $r" 'DarkGray' }
        foreach ($r in (Righe-Nuove $ErrLog)) { Scrivi "  [server] $r" 'DarkYellow' }
    }
}
function Coda-Log-Motore {
    if (-not $EngineLog -or -not (Test-Path -LiteralPath $EngineLog)) { return }
    Scrivi "  ultime righe del log del motore ($EngineLog):" 'Yellow'
    $script:posizioni[$EngineLog] = $EngineLogInizio
    @(Righe-Nuove $EngineLog) | Select-Object -Last 25 | ForEach-Object { Scrivi "    $_" 'DarkGray' }
}
function Stato-Caricato {
    try {
        $s = Invoke-RestMethod -Uri "http://127.0.0.1:$Porta/v1/status" -TimeoutSec 3
        return [bool]$s.loaded
    } catch { return $false }
}

$inizio = Get-Date
$finito = $false
$pronto = $false
$http = $null
$caricamento = $null
try {
    # a) il server HTTP risponde dopo pochi secondi (--lazy: il modello non e' ancora caricato)
    Scrivi "  attendo il server web su $url ..."
    while (-not $p.HasExited -and ((Get-Date) - $inizio).TotalSeconds -lt 120) {
        Mostra-Log
        if (Risponde $Porta) { break }
        Start-Sleep -Milliseconds 500
    }
    Mostra-Log
    if ($p.HasExited -or -not (Risponde $Porta)) {
        if ($p.HasExited) { Errore "il server si e' chiuso subito (codice $($p.ExitCode))." }
        else { Errore 'il server web non risponde dopo 2 minuti.' }
        if ($Sfondo -and (Test-Path -LiteralPath $ErrLog)) { Get-Content -LiteralPath $ErrLog -Tail 25 | ForEach-Object { Scrivi "    $_" 'DarkYellow' } }
        if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        $finito = $true
        Esci 1
    }

    # b) subito la pagina web, poi il caricamento del modello (POST /load, la richiesta che usa la pagina Monitor)
    Ok ("server web attivo in {0:N0} s: apro la chat (le domande aspettano che il modello sia caricato)" -f ((Get-Date) - $inizio).TotalSeconds)
    Apri-Browser $url
    Scrivi '  carico il modello (le prime volte servono alcuni minuti; avanzamento qui sotto) ...' 'Cyan'
    Add-Type -AssemblyName System.Net.Http
    $http = New-Object System.Net.Http.HttpClient
    $http.Timeout = [System.Threading.Timeout]::InfiniteTimeSpan
    $corpo = New-Object System.Net.Http.StringContent('{}', [System.Text.Encoding]::UTF8, 'application/json')
    $caricamento = $http.PostAsync("http://127.0.0.1:$Porta/load", $corpo)
    $inizioCarico = Get-Date
    $ultimoAvviso = Get-Date
    $avvisatoTimeout = $false
    while ($true) {
        Mostra-Log
        if ($p.HasExited) { break }
        if ($caricamento.IsCompleted) { break }
        if (-not $avvisatoTimeout -and ((Get-Date) - $inizioCarico).TotalMinutes -ge $TimeoutMinuti) {
            $avvisatoTimeout = $true
            Avviso "dopo $TimeoutMinuti minuti il modello non e' ancora caricato."
            if ($Sfondo) { break }
            Avviso 'Continuo ad aspettare: chiudi la finestra o premi Ctrl+C per rinunciare.'
        }
        if (((Get-Date) - $ultimoAvviso).TotalSeconds -ge 30) {
            $ultimoAvviso = Get-Date
            $mm = [StrataWin.Mem]::Status()
            Scrivi ("  ... {0:mm\:ss} di caricamento, RAM disponibile {1} GiB" -f ((Get-Date) - $inizioCarico), (GiB $mm.ullAvailPhys)) 'Cyan'
        }
        Start-Sleep -Seconds 1
    }
    Mostra-Log
    if ($p.HasExited) {
        Errore "il server si e' chiuso durante il caricamento (codice $($p.ExitCode))."
        Coda-Log-Motore
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        $finito = $true
        Esci 1
    }
    if (-not $caricamento.IsCompleted) {
        # solo in sfondo: il server continua a caricare da solo
        Avviso 'Lo lascio caricare in sfondo (la prima lettura del modello dal disco puo'' essere lenta).'
        Avviso 'La chat e'' gia'' aperta: le domande aspettano il modello. Per fermarlo: Ferma-Strata.ps1'
        $finito = $true
        Esci 1
    }
    $codiceHttp = 0
    $risposta = ''
    if (-not $caricamento.IsFaulted) {
        $codiceHttp = [int]$caricamento.Result.StatusCode
        $risposta = $caricamento.Result.Content.ReadAsStringAsync().Result
    }
    if ($codiceHttp -ne 200 -and -not (Stato-Caricato)) {
        Errore "il modello non si e' caricato (HTTP $codiceHttp): $risposta"
        Coda-Log-Motore
        Errore 'Fermo il server: niente resta in memoria.'
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        $finito = $true
        Esci 1
    }
    $pronto = $true
    Scrivi ''
    Ok ("modello caricato in {0:mm\:ss}: chat {1}  -  API {1}v1" -f ((Get-Date) - $inizioCarico), $url)
    if ($Sfondo) {
        Scrivi "  Il server resta attivo in sfondo (PID $($p.Id)). Per fermarlo: Ferma-Strata.ps1" 'Cyan'
        $finito = $true
        Esci 0
    }
    Scrivi '  Per fermare Strata chiudi questa finestra oppure premi Ctrl+C (o usa Ferma-Strata.ps1).' 'Cyan'
    Scrivi ''
    while (-not $p.HasExited) { Start-Sleep -Seconds 1 }
    Scrivi "  Strata si e' fermato (codice $($p.ExitCode))."
    $finito = $true
} finally {
    if ($http) { $http.Dispose() }
    if (-not $Sfondo -and -not $p.HasExited) {
        # Ctrl+C: anche il server lo riceve e chiude il motore da se'; gli lascio il tempo di liberare la memoria
        Scrivi '  fermo Strata (attendo che il motore liberi la memoria) ...' 'Cyan'
        if (-not $p.WaitForExit(90000)) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
        $finito = $true
    }
    if (-not $Sfondo) { Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue }
}
if (-not $Sfondo -and $finito) { Esci 0 }
