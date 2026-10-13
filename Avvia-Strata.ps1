<#
.SYNOPSIS
    Avvia Strata GUI: di norma apre l'app (StrataGUI.exe); con -browser apre la chat nel browser; con -server
    avvia solo il server (agenti).
    English: starts Strata GUI - the app by default, the chat in the browser with -browser, the server alone with
    -server (agents). Messages follow --lang it|en, else STRATA_LANG, else the language chosen in the app or the
    web page, else English.

.DESCRIPTION
    Tre modi, con gli stessi nomi di Avvia-Basalt.ps1 (ogni opzione vale con uno o due trattini, maiuscole o
    minuscole come capita: -gui, --gui, -GUI):

      -gui      (predefinito, anche senza opzioni) apre l'app Strata GUI (StrataGUI.exe), l'interfaccia principale,
                passandole --config / --model / --port / --vram-libera. L'app avvia il server web senza modello e
                mostra il Loader: si sceglie e si carica da li'. Il browser NON si apre, ma l'indirizzo resta
                disponibile e viene scritto qui. Se l'app non e' compilata lo dice (pwsh -File desktop\build.ps1) e
                ripiega su -browser. Se un server e' gia' acceso l'app chiede "Collegati / Cambia modello".
      -browser  il server resta legato a QUESTA finestra (chiuderla o Ctrl+C ferma server e motore), il modello si
                carica subito e la chat si apre nel browser; nessuna app. Se un server e' gia' acceso apre il
                browser su quello.
      -server   solo il server, staccato dalla finestra (nascosto: PID in logs\strata-orca*.pid, output in logs\),
                niente app ne' browser. Ritorna quando il modello e' carico; si ferma con Ferma-Strata.ps1. Per gli
                agenti. Se un server e' gia' acceso con gli stessi parametri di caricamento si collega a quello; con
                parametri diversi (il modello o un valore del profilo; senza --config conta il profilo predefinito)
                una finestra elenca le differenze e chiede "Riusa il server avviato" / "Riavvia con i nuovi
                parametri". -riusa / -riavvia rispondono in anticipo; senza desktop e senza risposta, o senza
                risposta entro 60 secondi, riusa (non ferma mai un server senza una risposta).

    Il modello: --model > quello del profilo indicato con --config > il modello predefinito per il server (scelto nel
    Loader: "Usa come modello predefinito per il server") > quello della configurazione di base
    (strata-orca-iq3_xxs.json, se esiste). Senza nessuno dei quattro si ferma e dice come sceglierlo.
    Prima controlla tutto (file, porta, RAM fisica, memoria impegnabile, VRAM), poi avvia il server
    (python -m serve.server --engine strata --config <configurazione del profilo> --lazy) a priorita' Normale e
    fa caricare il modello (POST /load): le domande scritte nella chat aspettano che il caricamento finisca.
    Il legame con la finestra e' un Job Object di Windows con "kill on job close": anche se PowerShell viene
    chiuso di colpo, Windows termina tutto l'albero dei processi.

    Non usa mai il file di paging: se la RAM fisica o la memoria impegnabile non bastano, non parte. La quota di
    RAM e di commit da lasciare libera e' quella scelta nella configurazione guidata (15% se non la si e' fatta).

    Nomi vecchi, ancora accettati con un avviso: -Sfondo (= -server), -SenzaBrowser (server legato alla finestra
    senza browser: oggi -server o -gui).

.PARAMETER Gui
    Apre l'app (predefinito).

.PARAMETER Browser
    Server legato alla finestra e chat nel browser, senza app.

.PARAMETER Server
    Solo il server, staccato dalla finestra; ritorna quando il modello e' carico (fermarlo con Ferma-Strata.ps1).

.PARAMETER Riusa
    Con -server: se un server e' gia' acceso con parametri diversi, riusa quello senza chiedere.

.PARAMETER Riavvia
    Con -server: se un server e' gia' acceso con parametri diversi, lo ferma e riparte con quelli chiesti.

.PARAMETER Lang
    La lingua dei messaggi: it oppure en (anche --lang it).

.PARAMETER Prova
    Fa tutti i controlli e mostra cosa avvierebbe, senza avviare niente.

.PARAMETER TimeoutMinuti
    Quanto aspettare che il server risponda (predefinito 10 minuti).

.PARAMETER Config
    Il profilo di carico da usare (il nome scritto nel Loader della pagina web o dell'app; anche --config "nome").
    Senza: il profilo predefinito scelto nel Loader ("Machine Default" dopo la configurazione guidata, altrimenti
    "Valori sicuri"). Un nome sconosciuto elenca i profili disponibili ed esce con 1.

.PARAMETER Port
    La porta del server (1-65535; anche --port N): vince su quella del profilo.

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
    pwsh -File .\Avvia-Strata.ps1

    Apre l'app con il profilo predefinito.

.EXAMPLE
    pwsh -File .\Avvia-Strata.ps1 -prova -server

.EXAMPLE
    pwsh -File .\Avvia-Strata.ps1 --config "Contesto corto" --port 7300 --server -riavvia --lang en

    Agenti: docs/WINDOWS_APP.md.
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [switch]$Gui,
    [switch]$Browser,
    [switch]$Server,
    [switch]$Prova,
    [string]$Config,
    [int]$Port = 0,
    [string]$Model,
    [double]$VramLibera = 0,
    [switch]$Prepara,
    [switch]$Riusa,
    [switch]$Riavvia,
    [string]$Lang,
    [int]$TimeoutMinuti = 10,
    [switch]$VerificaJob,
    # interno: l'app avvia cosi' il server web (legato all'app, nessuna interfaccia, modello non caricato)
    [Parameter(DontShow)][switch]$PerApp,
    # nomi vecchi
    [Parameter(DontShow)][switch]$Sfondo,
    [Parameter(DontShow)][switch]$SenzaBrowser,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Resto
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# ------------------------------------------------------------------ la lingua dei messaggi
# --lang it|en > STRATA_LANG > "lang" nelle impostazioni per utente (scelta nell'app o nella pagina web) > inglese
# (mai la lingua di Windows)
$altri = @($Resto | Where-Object { $_ })
for ($i = 0; $i -lt $altri.Count; $i++) {
    if ([string]$altri[$i] -match '^--?lang=(.*)$') { $Lang = $Matches[1] }
    elseif ([string]$altri[$i] -match '^--?lang$' -and $i + 1 -lt $altri.Count) { $Lang = [string]$altri[$i + 1] }
}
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
# un messaggio di serve/loader_cli.py nella lingua scelta: "<campo>_it" o "<campo>"
function Da-Cli($j, [string]$campo) {
    if ($Lingua -eq 'it' -and $j.PSObject.Properties["${campo}_it"]) { return $j."${campo}_it" }
    if ($j.PSObject.Properties[$campo]) { return $j.$campo }
    return $j."${campo}_it"
}

# ------------------------------------------------------------------ impostazioni
$Root        = $PSScriptRoot
$ConfigPath  = Join-Path $Root 'strata-orca-iq3_xxs.json'
$VenvPython  = Join-Path $Root '.venv\Scripts\python.exe'
$LogDir      = Join-Path $Root 'logs'
$PidFile     = Join-Path $LogDir 'strata-orca.pid'
$GgufPy      = Join-Path $Root 'build-sm120\_deps\strata_llamacpp-src\gguf-py'
# l'app di Windows, Strata GUI (desktop\build.ps1); STRATA_APP_EXE la sostituisce (prove)
$AppExe      = if ($env:STRATA_APP_EXE) { $env:STRATA_APP_EXE } else { Join-Path $Root 'desktop\dist\StrataGUI\StrataGUI.exe' }

# Ogni opzione anche con due trattini e nelle forme --nome=valore (PowerShell lega da solo "-config nome"; "--config"
# arriva qui come testo). Maiuscole e minuscole non contano.
$interruttori = @{ 'gui' = 'Gui'; 'browser' = 'Browser'; 'server' = 'Server'; 'prova' = 'Prova'; 'prepara' = 'Prepara';
                   'riusa' = 'Riusa'; 'riavvia' = 'Riavvia';
                   'verifica-job' = 'VerificaJob'; 'verificajob' = 'VerificaJob'; 'per-app' = 'PerApp'; 'perapp' = 'PerApp';
                   'sfondo' = 'Sfondo'; 'senza-browser' = 'SenzaBrowser'; 'senzabrowser' = 'SenzaBrowser' }
$valori = @('config', 'port', 'model', 'vram-libera', 'vram-free', 'vramlibera', 'timeout-minuti', 'timeoutminuti', 'lang')
for ($i = 0; $i -lt $altri.Count; $i++) {
    $x = [string]$altri[$i]
    if ($x -match '^--?([a-z-]+)=(.*)$' -and $Matches[1].ToLowerInvariant() -in $valori) {
        $nome = $Matches[1].ToLowerInvariant(); $valore = $Matches[2]
    } elseif ($x -match '^--?([a-z-]+)$' -and $Matches[1].ToLowerInvariant() -in $valori -and $i + 1 -lt $altri.Count) {
        $nome = $Matches[1].ToLowerInvariant(); $valore = [string]$altri[$i + 1]; $i++
    } elseif ($x -match '^--?([a-z-]+)$' -and $interruttori.ContainsKey($Matches[1].ToLowerInvariant())) {
        Set-Variable -Name $interruttori[$Matches[1].ToLowerInvariant()] -Value ([switch]$true)
        continue
    } else {
        Write-Host ("  [X]   " + (T "argomento sconosciuto: $x (si usano -gui, -browser, -server, -prova, -prepara, -riusa, -riavvia, --config ""profilo"", --model ""modello"", --port N, --vram-libera GB, --lang it|en)" `
                                   "unknown option: $x (the options are -gui, -browser, -server, -prova, -prepara, -riusa, -riavvia, --config ""profile"", --model ""model"", --port N, --vram-libera GB, --lang it|en)")) -ForegroundColor Red
        exit 1
    }
    try {
        switch -Regex ($nome) {
            '^config$'          { $Config = $valore }
            '^port$'            { $Port = [int]$valore }
            '^model$'           { $Model = $valore }
            '^vram'             { $VramLibera = [double]::Parse($valore.Replace(',', '.'), [Globalization.CultureInfo]::InvariantCulture) }
            '^timeout'          { $TimeoutMinuti = [int]$valore }
            '^lang$'            { }
        }
    } catch { Write-Host ("  [X]   " + (T "valore non valido per --${nome}: $valore" "invalid value for --${nome}: $valore")) -ForegroundColor Red; exit 1 }
}
if ($PSBoundParameters.ContainsKey('Port') -or $Port -ne 0) {
    if ($Port -lt 1 -or $Port -gt 65535) { Write-Host ("  [X]   " + (T "porta non valida: $Port (da 1 a 65535)" "invalid port: $Port (1 to 65535)")) -ForegroundColor Red; exit 1 }
}
if ($Riusa -and $Riavvia) { Write-Host ("  [X]   " + (T 'scegli -riusa oppure -riavvia, non tutti e due' 'choose -riusa or -riavvia, not both')) -ForegroundColor Red; exit 1 }

# il modo: gui (predefinito), browser, server; perapp e' quello con cui l'app avvia il suo server
$scelti = @(@('gui', $Gui), @('browser', $Browser), @('server', $Server), @('perapp', $PerApp) | Where-Object { $_[1] } | ForEach-Object { $_[0] })
if ($scelti.Count -gt 1) { Write-Host ("  [X]   " + (T "scegli un solo modo: -gui, -browser oppure -server (dati: $($scelti -join ', '))" "choose one mode: -gui, -browser or -server (given: $($scelti -join ', '))")) -ForegroundColor Red; exit 1 }
$ApriBrowser = $true
$Avvisi = @()
if ($scelti.Count -eq 1) { $Modo = $scelti[0] }
elseif ($Sfondo) {
    $Modo = 'server'
    $Avvisi += T "-Sfondo e' un nome vecchio: ora si scrive -server (solo server, staccato dalla finestra)." '-Sfondo is an old name: it is now -server (the server only, detached from the window).'
} elseif ($SenzaBrowser) {
    $Modo = 'browser'; $ApriBrowser = $false
    $Avvisi += T "-SenzaBrowser e' un nome vecchio: per il solo server usa -server, per l'app -gui (che non apre il browser)." '-SenzaBrowser is an old name: use -server for the server only, -gui for the app (which does not open the browser).'
} else { $Modo = 'gui' }
if ($Modo -ne 'browser' -and ($Sfondo -or $SenzaBrowser) -and $scelti.Count -eq 1) {
    $Avvisi += T "-Sfondo / -SenzaBrowser sono nomi vecchi e qui non servono: vale -$Modo." "-Sfondo / -SenzaBrowser are old names and not needed here: -$Modo applies."
}
if (($Riusa -or $Riavvia) -and $Modo -ne 'server') { $Avvisi += T '-riusa / -riavvia valgono solo con -server: qui non cambiano niente.' '-riusa / -riavvia apply to -server only: here they change nothing.' }
if ($Modo -in @('server', 'perapp')) { $ApriBrowser = $false }
$Staccato = ($Modo -eq 'server')          # -server: il processo del server non e' legato a questa finestra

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
        try { Read-Host (T 'Premi Invio per chiudere' 'Press Enter to close') | Out-Null } catch { }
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
    // -server: il server staccato non deve ereditare stdin/stdout/stderr di questo PowerShell, altrimenti chi lo ha
    // lanciato leggendone l'output (un agente) aspetterebbe la fine del server invece di questo script
    public static class Std {
        [DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int n);
        [DllImport("kernel32.dll")] static extern bool SetHandleInformation(IntPtr h, uint mask, uint flags);
        public static void Inherit(bool on) {
            foreach (int n in new int[] { -10, -11, -12 }) {
                IntPtr h = GetStdHandle(n);
                if (h != IntPtr.Zero && h != new IntPtr(-1)) SetHandleInformation(h, 1, on ? 1u : 0u);   // HANDLE_FLAG_INHERIT
            }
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
    if (-not $ApriBrowser) { return }
    try { Start-Process $url | Out-Null; Ok (T "browser aperto su $url" "browser opened on $url") }
    catch { Avviso (T "non riesco ad aprire il browser: apri tu $url" "cannot open the browser: open $url yourself") }
}

function Percorso-Assoluto([string]$p, [string]$base) {
    if (-not $p) { return $null }
    if ([System.IO.Path]::IsPathRooted($p)) { return $p }
    return [System.IO.Path]::GetFullPath((Join-Path $base $p))
}

# -server con un server gia' acceso e parametri diversi: riusarlo o riavviarlo? -riusa / -riavvia rispondono in
# anticipo; altrimenti una finestra (o la console, senza desktop) per al massimo $secondi; senza risposta: riusa
function Chiedi-Server($s, $diff) {
    if ($Riusa) { return @('riusa', '-riusa') }
    if ($Riavvia) { return @('riavvia', '-riavvia') }
    $secondi = 60
    if ($env:STRATA_DIALOG_TIMEOUT_S -match '^\d+$') { $secondi = [int]$env:STRATA_DIALOG_TIMEOUT_S }
    $righe = @($diff | ForEach-Object {
        $n = if ($Lingua -eq 'it') { $_.name_it } else { $_.name }
        "  - {0}: {1}  ->  {2}" -f $n, $(if ($null -eq $_.running) { '-' } else { $_.running }), $(if ($null -eq $_.requested) { '-' } else { $_.requested })
    })
    $titolo = T "Sulla porta $($s.port) c'e' gia' un server Strata con altri parametri di caricamento" "A Strata server with other load settings already runs on port $($s.port)"
    $testo = (T "In uso  ->  chiesti:" "In use  ->  asked:") + "`n" + ($righe -join "`n")
    $nota = T "Senza risposta entro $secondi secondi riuso il server avviato." "Without an answer within $secondi seconds the running server is reused."
    $desktop = [Environment]::UserInteractive -and -not $env:STRATA_NO_DESKTOP
    try { if ((Get-Process -Id $PID).SessionId -eq 0) { $desktop = $false } } catch { }
    if ($desktop) {
        try {
            Add-Type -AssemblyName System.Windows.Forms
            if ('System.Windows.Forms.TaskDialog' -as [type]) {
                [System.Windows.Forms.Application]::EnableVisualStyles()
                $bRiusa = [System.Windows.Forms.TaskDialogButton]::new((T 'Riusa il server avviato' 'Reuse the running server'))
                $bRiavvia = [System.Windows.Forms.TaskDialogButton]::new((T 'Riavvia con i nuovi parametri' 'Restart with the new settings'))
                $pagina = [System.Windows.Forms.TaskDialogPage]::new()
                $pagina.Caption = 'Strata GUI'
                $pagina.Heading = $titolo
                $pagina.Text = $testo
                $pagina.Footnote = [System.Windows.Forms.TaskDialogFootnote]::new($nota)
                $pagina.Icon = [System.Windows.Forms.TaskDialogIcon]::Information
                $pagina.Buttons.Add($bRiusa); $pagina.Buttons.Add($bRiavvia)
                $pagina.DefaultButton = $bRiusa
                $stato = @{ scaduto = $false }
                $timer = [System.Windows.Forms.Timer]::new()
                $timer.Interval = [Math]::Max(1, $secondi) * 1000
                $timer.add_Tick({ $timer.Stop(); $stato.scaduto = $true; $bRiusa.PerformClick() }.GetNewClosure())
                $pagina.add_Created({ $timer.Start() }.GetNewClosure())
                $r = [System.Windows.Forms.TaskDialog]::ShowDialog($pagina)
                $timer.Dispose()
                if ($stato.scaduto) { return @('riusa', (T "nessuna risposta in $secondi s" "no answer in $secondi s")) }
                if ($r -eq $bRiavvia) { return @('riavvia', (T 'scelto nella finestra' 'chosen in the window')) }
                return @('riusa', (T 'scelto nella finestra' 'chosen in the window'))
            }
            # senza TaskDialog (Windows PowerShell 5.1): una finestra Si'/No che si chiude da sola
            $wsh = New-Object -ComObject WScript.Shell
            $r = $wsh.Popup("$titolo`n`n$testo`n`n" + (T 'Si = riusa il server avviato, No = riavvia con i nuovi parametri.' 'Yes = reuse the running server, No = restart with the new settings.') + "`n$nota", $secondi, 'Strata GUI', 4 + 32)
            if ($r -eq 7) { return @('riavvia', (T 'scelto nella finestra' 'chosen in the window')) }
            if ($r -eq -1) { return @('riusa', (T "nessuna risposta in $secondi s" "no answer in $secondi s")) }
            return @('riusa', (T 'scelto nella finestra' 'chosen in the window'))
        } catch { $desktop = $false }
    }
    if (-not [Console]::IsInputRedirected) {
        Scrivi $titolo 'Yellow'
        Scrivi $testo 'Yellow'
        Scrivi ("  " + (T "[R] riusa il server avviato   [A] riavvia con i nuovi parametri   ($nota)" "[R] reuse the running server   [A] restart with the new settings   ($nota)")) 'Yellow'
        $fine = (Get-Date).AddSeconds($secondi)
        while ((Get-Date) -lt $fine) {
            if ([Console]::KeyAvailable) {
                $k = [Console]::ReadKey($true).KeyChar.ToString().ToLowerInvariant()
                if ($k -eq 'a') { return @('riavvia', (T 'scelto nella console' 'chosen in the console')) }
                if ($k -eq 'r') { return @('riusa', (T 'scelto nella console' 'chosen in the console')) }
            }
            Start-Sleep -Milliseconds 100
        }
        return @('riusa', (T "nessuna risposta in $secondi s" "no answer in $secondi s"))
    }
    return @('riusa', (T 'nessun desktop e nessuna risposta (-riusa / -riavvia)' 'no desktop and no answer (-riusa / -riavvia)'))
}

# ------------------------------------------------------------------ preparazione ambiente
Remove-Item Env:_CL_, Env:CL -ErrorAction SilentlyContinue        # il profilo utente ha _CL_=/std:c++20
$env:PYTHONUNBUFFERED = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:STRATA_REQUEST_LINES = '1'                                  # una riga per richiesta nel log dal vivo
$env:STRATA_LANG = $Lingua                                       # i processi figli parlano la stessa lingua
if (Test-Path -LiteralPath $GgufPy) { $env:STRATA_GGUF_PY = $GgufPy }
$env:VIRTUAL_ENV = Join-Path $Root '.venv'                       # "attiva" la venv per i processi figli
$env:PATH = (Join-Path $Root '.venv\Scripts') + ';' + $env:PATH
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

# ------------------------------------------------------------------ diagnostica del Job Object
if ($VerificaJob) {
    Scrivi ''
    Scrivi (T '=== Verifica del legame con la finestra (processo finto, niente modello) ===' '=== Checking the tie to the window (a dummy process, no model) ===') 'Cyan'
    $py = $VenvPython
    if (-not (Test-Path -LiteralPath $py)) { $py = 'python' }
    $finto = Join-Path $LogDir 'verifica-job.py'
    Set-Content -LiteralPath $finto -Encoding ASCII -Value @(
        'import os, subprocess, sys, time',
        'time.sleep(2)   # come il server vero: i figli nascono dopo l''ingresso nel job',
        'c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"])',
        'print("  dummy server PID", os.getpid(), "- its child PID", c.pid, flush=True)',
        'open(sys.argv[1], "w").write(f"{os.getpid()} {c.pid}")',
        'time.sleep(3600)')
    [StrataWin.Job]::Create()
    $p = Start-Process -FilePath $py -ArgumentList @(('"' + $finto + '"'), ('"' + (Join-Path $LogDir 'verifica-job.pid') + '"')) -NoNewWindow -PassThru
    [StrataWin.Job]::Assign($p.Handle)
    Ok (T "processo finto avviato (PID $($p.Id)) e legato a questa finestra" "dummy process started (PID $($p.Id)) and tied to this window")
    Scrivi (T '  Chiudi questa finestra: il processo finto e suo figlio devono sparire.' '  Close this window: the dummy process and its child must disappear.') 'Cyan'
    try { $p.WaitForExit() } finally { if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } }
    exit 0
}

# ------------------------------------------------------------------ 1. file
function Leggi-Config([string]$percorso) {
    # la configurazione di esecuzione: porta, cartella, log del motore
    try { $c = Get-Content -LiteralPath $percorso -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { Errore (T "la configurazione $percorso non e' JSON valido: $($_.Exception.Message)" "the run config $percorso is not valid JSON: $($_.Exception.Message)"); Esci 1 }
    $script:cfg = $c
    $script:Cwd = $Root
    if ($c.PSObject.Properties['cwd'] -and $c.cwd) { $script:Cwd = Percorso-Assoluto ([string]$c.cwd) $Root }
    $script:EngineLog = $null
    if ($c.PSObject.Properties['log'] -and $c.log) { $script:EngineLog = Percorso-Assoluto ([string]$c.log) $script:Cwd }
}

Scrivi ''
Scrivi '=== Strata GUI ===' 'Cyan'
if ($Prova) { Scrivi (T '    (prova: solo controlli, non si avvia niente)' '    (dry run: checks only, nothing starts)') 'Cyan' }
$descrizioni = @{ 'gui' = (T "-gui: l'app Strata GUI (il browser non si apre)" '-gui: the Strata GUI app (the browser does not open)');
                  'browser' = (T "-browser: server legato a questa finestra, chat nel browser$(if (-not $ApriBrowser) { ' (senza aprirlo)' })" "-browser: server tied to this window, chat in the browser$(if (-not $ApriBrowser) { ' (not opened)' })");
                  'server' = (T '-server: solo il server, staccato dalla finestra (agenti)' '-server: the server only, detached from the window (agents)');
                  'perapp' = (T "per l'app: server web legato all'app, il modello si carica dal Loader" 'for the app: web server tied to the app, the model is loaded from the Loader') }
Scrivi ("    " + (T 'modo' 'mode') + " $($descrizioni[$Modo])") 'Cyan'
foreach ($a in $Avvisi) { Scrivi "  [!]   $a" 'Yellow' }
if ($Modo -eq 'gui' -and -not (Test-Path -LiteralPath $AppExe)) {
    Scrivi ("  [!]   " + (T "l'app non e' compilata ($AppExe): la si compila con   pwsh -File desktop\build.ps1   (serve il .NET 8 SDK)." "the app is not built ($AppExe): build it with   pwsh -File desktop\build.ps1   (needs the .NET 8 SDK).")) 'Yellow'
    Scrivi ("        " + (T 'Per ora apro la chat nel browser (-browser).' 'For now the chat opens in the browser (-browser).')) 'Yellow'
    $Modo = 'browser'; $ApriBrowser = $true
}
Scrivi ''
Scrivi (T '1. Python e configurazione di base' '1. Python and the base config')
if (-not (Test-Path -LiteralPath $VenvPython)) { Errore (T "manca il Python della venv: $VenvPython (SETUP.bat)" "the venv's Python is missing: $VenvPython (SETUP.bat)"); Esci 1 }
Ok (T 'Python della venv' "the venv's Python")
$cfg = $null
$Cwd = $Root
$EngineLog = $null
$Porta = 7232
if (Test-Path -LiteralPath $ConfigPath) {
    Leggi-Config $ConfigPath
    if ($cfg.PSObject.Properties['port'] -and $cfg.port) { $Porta = [int]$cfg.port }
    Ok ((T 'configurazione di base' 'base config') + ": $(Split-Path $ConfigPath -Leaf)")
} else {
    Scrivi ("  " + (T "nessuna configurazione di base ($(Split-Path $ConfigPath -Leaf)): la scrivo dal modello scelto" "no base config ($(Split-Path $ConfigPath -Leaf)): it is written from the chosen model")) 'DarkGray'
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
        Errore (T ("nessun profilo di carico si chiama '{0}'. Profili disponibili: {1}" -f $Config, ($nomi -join ', ')) `
                  ("no load profile is named '{0}'. The profiles: {1}" -f $Config, ($nomi -join ', ')))
        Esci 1
    }
}
Scrivi ''
Scrivi (T "2. Strata e' gia' in esecuzione (su qualunque porta)?" '2. Is Strata already running (on any port)?')
Push-Location $Root
try { $attivi = Loader-Cli @('running', '--ports', [string]$(if ($Port) { $Port } else { 7232 })) } finally { Pop-Location }
$servers = @()
if ($attivi.json -and $attivi.json.PSObject.Properties['servers']) { $servers = @($attivi.json.servers) }
$servers = @($servers | Where-Object { $_.answers })
if ($servers.Count -gt 0) {
    foreach ($s in $servers) {
        $prof = if ($s.profile) { $s.profile } else { (T '(non indicato)' '(not said)') }
        $stato = if ($s.loaded) { (T 'modello caricato' 'model loaded') } else { (T 'modello non ancora caricato' 'model not loaded yet') }
        Ok ((T "Strata e' gia' attivo: {0}  -  profilo {1}  -  modello {2} ({3}){4}" 'Strata already runs: {0}  -  profile {1}  -  model {2} ({3}){4}') -f $s.url, $prof, $s.model, $stato,
            $(if ($s.pid) { "  -  PID $($s.pid)" } else { '' }))
    }
    $riavvio = $false
    if ($Modo -eq 'server') {
        # gli stessi parametri di caricamento (risolti come per un avvio nuovo: senza --config il profilo predefinito)?
        $s = @($servers | Where-Object { $Port -and [int]$_.port -eq $Port })[0]
        if (-not $s) { $s = $servers[0] }
        $parametri = @('compare', '--base', $ConfigPath, '--running-port', [string]$s.port)
        if ($Config) { $parametri += @('--profile', $Config) }
        if ($Model) { $parametri += @('--model', $Model) }
        if ($VramLibera -gt 0) { $parametri += @('--vram-reserve-mib', [string][int]([math]::Round($VramLibera * 1024))) }
        Push-Location $Root
        try { $cmp = Loader-Cli $parametri } finally { Pop-Location }
        if ($cmp.codice -eq 5 -and $cmp.json) {
            $decisione = Chiedi-Server $s @($cmp.json.differences)
            if ($decisione[0] -eq 'riavvia') {
                Ok (T "deciso: riavvio con i nuovi parametri ($($decisione[1]))" "decided: restart with the new settings ($($decisione[1]))")
                $riavvio = $true
            } else {
                Ok (T "deciso: riuso il server avviato ($($decisione[1]))" "decided: reuse the running server ($($decisione[1]))")
            }
        } elseif ($cmp.codice -eq 0) {
            Ok (T 'gli stessi parametri di caricamento: mi collego a quello' 'the same load settings: attaching to it')
        } elseif ($cmp.json) {
            Avviso ((T 'non riesco a confrontare i parametri, riuso il server avviato: ' 'the settings cannot be compared, the running server is reused: ') + (Da-Cli $cmp.json 'error'))
        }
        if ($riavvio -and $Prova) {
            Ok (T "prova finita: fermerei il server sulla porta $($s.port) (Ferma-Strata.ps1) e ne avvierei uno con i parametri chiesti." "dry run done: the server on port $($s.port) would be stopped (Ferma-Strata.ps1) and one started with the asked settings.")
            Esci 0
        }
        if ($riavvio) {
            # solo quel server e il suo motore, come Ferma-Strata.ps1 --port (PID file / porta, mai il nome)
            & (Get-Process -Id $PID).Path -NoProfile -File (Join-Path $Root 'Ferma-Strata.ps1') --port ([string]$s.port) --lang $Lingua | ForEach-Object { Scrivi "    $_" 'DarkGray' }
            if (Risponde ([int]$s.port)) { Errore (T "il server sulla porta $($s.port) non si e' fermato: non ne avvio un altro." "the server on port $($s.port) did not stop: no other one is started."); Esci 1 }
            $servers = @()
        }
    } elseif ($Model) {
        Push-Location $Root
        try { $trovato = Loader-Cli @('models', '--find', $Model, '--base', $ConfigPath) } finally { Pop-Location }
        $chiesti = if ($trovato.json -and $trovato.json.model) { @($trovato.json.served_names) } else { @($Model) }
        if (-not ($servers | Where-Object { $chiesti -icontains [string]$_.model })) {
            Avviso ((T ("hai chiesto il modello '{0}', ma il server attivo usa '{1}': non ne carico un altro. Per cambiarlo: " +
                        "Ferma-Strata.ps1 --port {2} e poi di nuovo questo comando (o 'Cambia modello' in Strata GUI).") `
                       ("you asked for the model '{0}', but the running server uses '{1}': no other one is loaded. To change it: " +
                        "Ferma-Strata.ps1 --port {2}, then this command again (or 'Cambia modello' in Strata GUI).")) -f $Model, $servers[0].model, $servers[0].port)
        }
    }
    if (-not $riavvio) {
        if ($Modo -eq 'gui') {
            Scrivi ("  " + (T "Non ne avvio un altro: l'app chiede se collegarsi a quello attivo o cambiare modello." 'No other one is started: the app asks whether to attach to it or change the model.')) 'Cyan'
        } else {
            Scrivi ("  " + (T 'Non ne avvio un altro: mi collego a quello attivo (per fermarlo: Ferma-Strata.ps1 --port N).' 'No other one is started: attaching to the running one (to stop it: Ferma-Strata.ps1 --port N).')) 'Cyan'
            if (-not $Prova -and $Modo -eq 'browser') { Apri-Browser $servers[0].url }
            Esci 0
        }
    }
} else { Ok (T 'no' 'no') }

# ------------------------------------------------------------------ -gui: l'app fa il resto
if ($Modo -eq 'gui') {
    # la porta che l'app usera': --port, altrimenti quella del profilo (scelto o predefinito), altrimenti 7232
    $portaApp = $Port
    if (-not $portaApp -and $servers.Count -gt 0) { $portaApp = [int]$servers[0].port }
    if (-not $portaApp) {
        Push-Location $Root
        try { $elenco = Loader-Cli @('profiles', '--base', $ConfigPath) } finally { Pop-Location }
        $voce = $null
        if ($elenco.json) {
            $voce = if ($Config) { @($elenco.json.items | Where-Object { [string]$_.name -ieq $Config.Trim() }) | Select-Object -First 1 }
                    else { @($elenco.json.items | Where-Object { [string]$_.id -eq [string]$elenco.json.default }) | Select-Object -First 1 }
        }
        $portaApp = if ($voce -and $voce.port) { [int]$voce.port } else { 7232 }
    }
    $argApp = @('--lang', $Lingua)
    if ($Config) { $argApp += @('--config', $Config) }
    if ($Model) { $argApp += @('--model', $Model) }
    if ($Port) { $argApp += @('--port', [string]$Port) }
    if ($VramLibera -gt 0) { $argApp += @('--vram-libera', $VramLibera.ToString([Globalization.CultureInfo]::InvariantCulture)) }
    $urlApp = "http://127.0.0.1:$portaApp/"
    Scrivi ''
    Scrivi (T "3. L'app" '3. The app')
    Scrivi ("  " + (T 'app:      ' 'app:      ') + " $AppExe")
    Scrivi ("  " + (T 'argomenti:' 'arguments:') + " $(($argApp | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' ')")
    Scrivi ("  " + (T 'indirizzo:' 'address:  ') + " $urlApp  " + (T "(anche per il browser e per gli altri programmi; l'app non apre il browser)" '(also for the browser and other programs; the app does not open the browser)'))
    if ($Prova) {
        Scrivi ''
        Ok (T "prova finita: aprirei l'app con gli argomenti sopra." 'dry run done: the app would open with the arguments above.')
        Esci 0
    }
    $quoted = @($argApp | ForEach-Object { if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ } })
    $app = Start-Process -FilePath $AppExe -ArgumentList $quoted -WorkingDirectory (Split-Path $AppExe -Parent) -PassThru
    Ok (T "app aperta (PID $($app.Id)): scegli e carica il modello dal suo Loader" "app opened (PID $($app.Id)): choose and load the model in its Loader")
    # l'app avvia il server web in pochi secondi: l'indirizzo si scrive appena risponde
    $inizio = Get-Date
    while (((Get-Date) - $inizio).TotalSeconds -lt 90 -and -not $app.HasExited -and -not (Risponde $portaApp)) { Start-Sleep -Milliseconds 700 }
    if (Risponde $portaApp) { Ok ((T 'server web attivo' 'web server up') + ": $urlApp  (API: ${urlApp}v1)") }
    elseif ($app.HasExited -and $app.ExitCode -eq 0) { Ok (T "l'app era gia' aperta: l'ho riportata in primo piano" 'the app was already open: it was brought to the front') }
    else { Avviso (T "il server web non risponde ancora su $urlApp : guarda la finestra dell'app." "the web server does not answer on $urlApp yet: look at the app's window.") }
    Esci 0
}

# ------------------------------------------------------------------ 3. profilo di carico e memoria
Scrivi ''
Scrivi (T '3. Profilo di carico e memoria (gli stessi controlli del Loader: resta libera la quota di RAM e di commit scelta, il 15% se non e'' stata cambiata; il file di paging non cresce)' `
          '3. Load profile and memory (the Loader''s checks: the chosen share of the RAM and of the commit stays free, 15% unless it was changed; the page file does not grow)')
$parametri = @('resolve', '--base', $ConfigPath)
if ($Config) { $parametri += @('--profile', $Config) }
if ($Port) { $parametri += @('--port', [string]$Port) }
if ($Model) { $parametri += @('--model', $Model) }
if ($VramLibera -gt 0) { $parametri += @('--vram-reserve-mib', [string][int]([math]::Round($VramLibera * 1024))) }
if ($Prova) { $parametri += '--check-only' }
if ($Modo -eq 'perapp') { $parametri += '--write-tight' }   # il Loader dell'app sistema un piano che ora non entra
Push-Location $Root
try { $ris = Loader-Cli $parametri } finally { Pop-Location }
$j = $ris.json
if (-not $j) { Errore (T "il controllo del profilo non ha risposto (codice $($ris.codice))" "the profile check did not answer (code $($ris.codice))"); Esci 1 }
if ($ris.codice -eq 4) {
    # il modello e' compatibile ma non ancora preparato: -Prepara lo prepara qui (pack e bozza MTP)
    if (-not $Prepara -or $Prova) { Errore ([string](Da-Cli $j 'error')); Esci 1 }
    Scrivi ("  " + (T 'preparo il modello' 'preparing the model') + ": $($j.model_file)") 'Cyan'
    Push-Location $Root
    try { & $VenvPython -m serve.loader_cli prepare --model ([string]$j.model_file) | ForEach-Object { Scrivi $_ 'DarkGray' } }
    finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { Errore (T 'la preparazione non e'' riuscita (log sopra).' 'the preparation did not work (log above).'); Esci 1 }
    Ok (T 'modello preparato' 'model prepared')
    Push-Location $Root
    try { $ris = Loader-Cli $parametri } finally { Pop-Location }
    $j = $ris.json
    if (-not $j) { Errore (T "il controllo del profilo non ha risposto (codice $($ris.codice))" "the profile check did not answer (code $($ris.codice))"); Esci 1 }
}
if ($ris.codice -eq 1 -or $ris.codice -eq 3 -or $ris.codice -eq 4) { Errore ([string](Da-Cli $j 'error')); Esci 1 }
$fonte = @{ '--model' = '--model'; 'profile' = (T 'dal profilo' 'from the profile'); 'default' = (T 'modello predefinito per il server' 'default server model'); 'base' = (T 'dalla configurazione di base' 'from the base config') }[[string]$j.model_source]
Scrivi ((T '  modello: {0}  ({1})' '  model:   {0}  ({1})') -f $j.model_label, $fonte)
Scrivi ((T '  profilo: {0}  -  porta {1}  -  VRAM libera {2:N1} GB  -  {3}' '  profile: {0}  -  port {1}  -  VRAM left free {2:N1} GB  -  {3}') -f $j.profile, $j.port, ([double]$j.vram_reserve_mib / 1024), (Da-Cli $j 'summary'))
if ($j.PSObject.Properties['free_share'] -and $j.free_share) { Scrivi ((T '  RAM e commit lasciati liberi: {0:N0}%' '  RAM and commit left free: {0:N0}%') -f ([double]$j.free_share * 100)) }
$mancano = 0
foreach ($k in $j.files.PSObject.Properties) {
    if ($k.Value -and (Test-Path -LiteralPath ([string]$k.Value))) { Ok "$($k.Name)" }
    else { Errore ("$($k.Name) " + (T 'mancante' 'missing') + ": $($k.Value)"); $mancano++ }
}
if ($mancano -gt 0) { Errore (T "mancano $mancano file: non avvio." "$mancano files are missing: nothing starts."); Esci 1 }
foreach ($w in @(Da-Cli $j 'warnings')) { if ($w) { Avviso $w } }
$memOk = $true
$vramOk = $true
if ($ris.codice -eq 2 -and $Modo -eq 'perapp') {
    # per l'app il modello non si carica adesso: il suo Loader mostra lo stesso problema e lascia cambiare i valori
    foreach ($pr in @(Da-Cli $j 'problems')) { if ($pr) { Avviso ("$pr " + (T "(si sistema nel Loader dell'app prima di caricare)" "(fix it in the app's Loader before loading)")) } }
} elseif ($ris.codice -eq 2) {
    foreach ($pr in @(Da-Cli $j 'problems')) { if ($pr) { Errore $pr } }
    $memOk = $false
} else { Ok (T 'il profilo entra nella memoria di questo PC' "the profile fits this PC's memory") }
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
    Errore (T "la porta $Porta e' occupata da un altro programma (PID $ascolta): $cmd" "port $Porta is taken by another program (PID $ascolta): $cmd")
    Esci 1
}
if (Test-Path -LiteralPath $PidFile) {
    try {
        $info = Get-Content -LiteralPath $PidFile -Raw | ConvertFrom-Json
        $pp = Get-Process -Id ([int]$info.pid) -ErrorAction Stop
        if ([string]$pp.StartTime.ToUniversalTime().Ticks -eq [string]$info.avvio) {
            Avviso (T "Strata (PID $($info.pid)) sta ancora caricando il modello: aspetta, oppure fermalo con Ferma-Strata.ps1." "Strata (PID $($info.pid)) is still loading the model: wait, or stop it with Ferma-Strata.ps1.")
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
    Errore (T "c'e' gia' un motore Strata attivo senza server (PID $(($orfani | ForEach-Object ProcessId) -join ', ')): usa Ferma-Strata.ps1." "a Strata engine runs without its server (PID $(($orfani | ForEach-Object ProcessId) -join ', ')): use Ferma-Strata.ps1.")
    Esci 1
}

# ------------------------------------------------------------------ 5. avvio
# --lazy: il server web risponde subito (la chat si apre in pochi secondi) e il modello si carica con POST /load
# (STRATA_ENGINE=mock: il motore finto, solo per le prove degli script e dell'app; niente modello)
$motore = if ($env:STRATA_ENGINE -eq 'mock') { 'mock' } else { 'strata' }
$pyArgs = @('-m', 'serve.server', '--engine', $motore, '--config', ('"' + $ConfigPath + '"'), '--lazy')
if ($motore -eq 'mock') { $pyArgs += @('--port', [string]$Porta) }
$comando = "`"$VenvPython`" " + ($pyArgs -join ' ')
Scrivi ''
Scrivi (T '4. Avvio' '4. Start')
Scrivi ((T '  cartella:  ' '  folder:    ') + $Root)
Scrivi ((T '  comando:   ' '  command:   ') + $comando)
Scrivi (T "  priorita': Normale (BelowNormal rallenta molto il caricamento)" '  priority:  Normal (BelowNormal slows the load down a lot)')
if ($Staccato) { Scrivi (T "  modo:      solo server, staccato dalla finestra (PID in $PidFile; fermarlo con Ferma-Strata.ps1)" "  mode:      server only, detached from the window (PID in $PidFile; stop it with Ferma-Strata.ps1)") }
elseif ($Modo -eq 'perapp') { Scrivi (T "  modo:      per l'app, legato all'app (chiuderla con Spegni ferma tutto)" "  mode:      for the app, tied to the app (closing it with Spegni stops everything)") }
else         { Scrivi (T '  modo:      legato a questa finestra (chiuderla o Ctrl+C ferma tutto)' '  mode:      tied to this window (closing it or Ctrl+C stops everything)') }
if ($Modo -eq 'perapp') { Scrivi (T "  poi:       il server web risponde su $url e il modello si carica dal Loader dell'app" "  then:      the web server answers on $url and the model is loaded from the app's Loader") }
elseif ($ApriBrowser) { Scrivi (T "  poi:       apre $url appena il server web risponde (pochi secondi) e carica il modello con POST ${url}load" "  then:      opens $url as soon as the web server answers (a few seconds) and loads the model with POST ${url}load") }
else { Scrivi (T "  poi:       carica il modello con POST ${url}load appena il server web risponde (pochi secondi); il browser non si apre" "  then:      loads the model with POST ${url}load as soon as the web server answers (a few seconds); no browser") }
if ($EngineLog) { Scrivi ((T '  log motore: ' '  engine log: ') + $EngineLog) }

if (-not ($memOk -and $vramOk)) {
    Scrivi ''
    Errore (T 'Il server NON viene avviato: i controlli sopra non sono superati.' 'The server is NOT started: the checks above failed.')
    Esci 1
}
if ($Prova) {
    Scrivi ''
    Ok (T 'prova finita: tutti i controlli superati, avvierei il comando sopra.' 'dry run done: every check passed, the command above would start.')
    Esci 0
}

# il server e i suoi figli (motore, encoder) a priorita' Normale anche se questa finestra non lo e'
try { (Get-Process -Id $PID).PriorityClass = 'Normal' } catch { }
$suffisso = if ($Porta -eq 7232) { '' } else { "-$Porta" }
$OutLog = Join-Path $LogDir "strata-server$suffisso.out.log"
$ErrLog = Join-Path $LogDir "strata-server$suffisso.err.log"
$EngineLogInizio = 0L
if ($EngineLog -and (Test-Path -LiteralPath $EngineLog)) { $EngineLogInizio = (Get-Item -LiteralPath $EngineLog).Length }

if ($Staccato) {
    [StrataWin.Std]::Inherit($false)
    try {
        $p = Start-Process -FilePath $VenvPython -ArgumentList $pyArgs -WorkingDirectory $Root -WindowStyle Hidden `
                           -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog -PassThru
    } finally { [StrataWin.Std]::Inherit($true) }
} else {
    # legato a questa finestra (o all'app che ha avviato questo script: un Job Object dentro il suo)
    [StrataWin.Job]::Create()
    # stessa console: il server scrive qui il suo log dal vivo e riceve Ctrl+C e la chiusura della finestra
    $p = Start-Process -FilePath $VenvPython -ArgumentList $pyArgs -WorkingDirectory $Root -NoNewWindow -PassThru
    [StrataWin.Job]::Assign($p.Handle)   # subito: il motore nasce solo dopo, alla richiesta /load
}
$null = $p.Handle                    # tenere l'handle: senza, .NET non sa dare il codice di uscita
try { $p.PriorityClass = 'Normal' } catch { }
$avvio = [string]$p.StartTime.ToUniversalTime().Ticks       # con il PID riconosce il processo (i PID si riusano)
(@{ pid = $p.Id; avvio = $avvio; porta = $Porta; modo = $(if ($Staccato) { 'sfondo' } elseif ($Modo -eq 'perapp') { 'app' } else { 'finestra' });
   profilo = $ProfiloNome; modello = [string]$j.model } |
    ConvertTo-Json -Compress) | Set-Content -LiteralPath $PidFile -Encoding ASCII
Ok (T "server avviato (PID $($p.Id))" "server started (PID $($p.Id))")

function Mostra-Log {
    # nel modo finestra il server scrive gia' qui; in sfondo si mostra il suo output dai file
    if ($Staccato) {
        foreach ($r in (Righe-Nuove $OutLog)) { Scrivi "  [server] $r" 'DarkGray' }
        foreach ($r in (Righe-Nuove $ErrLog)) { Scrivi "  [server] $r" 'DarkYellow' }
    }
}
function Coda-Log-Motore {
    if (-not $EngineLog -or -not (Test-Path -LiteralPath $EngineLog)) { return }
    Scrivi (T "  ultime righe del log del motore ($EngineLog):" "  the engine log's last lines ($EngineLog):") 'Yellow'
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
    Scrivi (T "  attendo il server web su $url ..." "  waiting for the web server on $url ...")
    while (-not $p.HasExited -and ((Get-Date) - $inizio).TotalSeconds -lt 120) {
        Mostra-Log
        if (Risponde $Porta) { break }
        Start-Sleep -Milliseconds 500
    }
    Mostra-Log
    if ($p.HasExited -or -not (Risponde $Porta)) {
        if ($p.HasExited) { Errore (T "il server si e' chiuso subito (codice $($p.ExitCode))." "the server closed at once (code $($p.ExitCode)).") }
        else { Errore (T 'il server web non risponde dopo 2 minuti.' 'the web server does not answer after 2 minutes.') }
        if ($Staccato -and (Test-Path -LiteralPath $ErrLog)) { Get-Content -LiteralPath $ErrLog -Tail 25 | ForEach-Object { Scrivi "    $_" 'DarkYellow' } }
        if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        $finito = $true
        Esci 1
    }

    if ($Modo -eq 'perapp') {
        # l'app mostra il Loader: si sceglie e si carica da li'; questo script resta finche' il server vive
        Ok ((T "server web attivo in {0:N0} s su {1}: il modello si carica dal Loader dell'app" "web server up in {0:N0} s on {1}: the model is loaded from the app's Loader") -f ((Get-Date) - $inizio).TotalSeconds, $url)
        $pronto = $true
        while (-not $p.HasExited) { Start-Sleep -Seconds 1 }
        Scrivi ("  " + (T "Strata si e' fermato (codice $($p.ExitCode))." "Strata stopped (code $($p.ExitCode))."))
        $finito = $true
        Esci 0
    }
    # b) subito la pagina web, poi il caricamento del modello (POST /load, la richiesta che usa la pagina Monitor)
    if ($ApriBrowser) { Ok ((T 'server web attivo in {0:N0} s: apro la chat (le domande aspettano che il modello sia caricato)' 'web server up in {0:N0} s: opening the chat (questions wait until the model is loaded)') -f ((Get-Date) - $inizio).TotalSeconds) }
    else { Ok ((T 'server web attivo in {0:N0} s su {1}' 'web server up in {0:N0} s on {1}') -f ((Get-Date) - $inizio).TotalSeconds, $url) }
    Apri-Browser $url
    Scrivi (T '  carico il modello (le prime volte servono alcuni minuti; avanzamento qui sotto) ...' '  loading the model (the first times take a few minutes; progress below) ...') 'Cyan'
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
            Avviso (T "dopo $TimeoutMinuti minuti il modello non e' ancora caricato." "after $TimeoutMinuti minutes the model is not loaded yet.")
            if ($Staccato) { break }
            Avviso (T 'Continuo ad aspettare: chiudi la finestra o premi Ctrl+C per rinunciare.' 'Still waiting: close the window or press Ctrl+C to give up.')
        }
        if (((Get-Date) - $ultimoAvviso).TotalSeconds -ge 30) {
            $ultimoAvviso = Get-Date
            $mm = [StrataWin.Mem]::Status()
            Scrivi ((T '  ... {0:mm\:ss} di caricamento, RAM disponibile {1} GiB' '  ... {0:mm\:ss} of loading, RAM available {1} GiB') -f ((Get-Date) - $inizioCarico), (GiB $mm.ullAvailPhys)) 'Cyan'
        }
        Start-Sleep -Seconds 1
    }
    Mostra-Log
    if ($p.HasExited) {
        Errore (T "il server si e' chiuso durante il caricamento (codice $($p.ExitCode))." "the server closed while loading (code $($p.ExitCode)).")
        Coda-Log-Motore
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        $finito = $true
        Esci 1
    }
    if (-not $caricamento.IsCompleted) {
        # solo in sfondo: il server continua a caricare da solo
        Avviso (T 'Lo lascio caricare in sfondo (la prima lettura del modello dal disco puo'' essere lenta).' 'It keeps loading in the background (the first read of the model from the disk can be slow).')
        Avviso (T 'La chat e'' gia'' aperta: le domande aspettano il modello. Per fermarlo: Ferma-Strata.ps1' 'The chat is already open: questions wait for the model. To stop it: Ferma-Strata.ps1')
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
        Errore (T "il modello non si e' caricato (HTTP $codiceHttp): $risposta" "the model did not load (HTTP $codiceHttp): $risposta")
        Coda-Log-Motore
        Errore (T 'Fermo il server: niente resta in memoria.' 'Stopping the server: nothing stays in memory.')
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        $finito = $true
        Esci 1
    }
    $pronto = $true
    Scrivi ''
    Ok ((T 'modello caricato in {0:mm\:ss}: chat {1}  -  API {1}v1' 'model loaded in {0:mm\:ss}: chat {1}  -  API {1}v1') -f ((Get-Date) - $inizioCarico), $url)
    if ($Staccato) {
        Scrivi ("  " + (T "Il server resta attivo in sfondo (PID $($p.Id)). Per fermarlo: " "The server keeps running in the background (PID $($p.Id)). To stop it: ") + "Ferma-Strata.ps1$(if ($Porta -ne 7232) { " --port $Porta" })") 'Cyan'
        $finito = $true
        Esci 0
    }
    Scrivi (T '  Per fermare Strata chiudi questa finestra oppure premi Ctrl+C (o usa Ferma-Strata.ps1).' '  To stop Strata close this window or press Ctrl+C (or use Ferma-Strata.ps1).') 'Cyan'
    Scrivi ''
    while (-not $p.HasExited) { Start-Sleep -Seconds 1 }
    Scrivi ("  " + (T "Strata si e' fermato (codice $($p.ExitCode))." "Strata stopped (code $($p.ExitCode))."))
    $finito = $true
} finally {
    if ($http) { $http.Dispose() }
    if (-not $Staccato -and -not $p.HasExited) {
        # Ctrl+C: anche il server lo riceve e chiude il motore da se'; gli lascio il tempo di liberare la memoria
        Scrivi (T '  fermo Strata (attendo che il motore liberi la memoria) ...' '  stopping Strata (waiting for the engine to free its memory) ...') 'Cyan'
        if (-not $p.WaitForExit(90000)) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
        $finito = $true
    }
    if (-not $Staccato) { Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue }
}
if (-not $Staccato -and $finito) { Esci 0 }
