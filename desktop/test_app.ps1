<#
.SYNOPSIS
    Prova StrataPannello.exe con il motore finto (--mock) su un'altra porta: avvio, finestra con la chat, chiusura (resta
    nell'area di notifica, il server resta acceso), seconda istanza (riporta la finestra), --spegni (server spento).
    Non tocca il server Strata vero (la porta 7232).

.PARAMETER Porta
    La porta del server finto (predefinita 7298).
.PARAMETER Config
    Una copia di una configurazione (strata-<modello>.json) per il motore finto.
.PARAMETER Screenshot
    Dove salvare le immagini della finestra.
#>
param([int]$Porta = 7298, [Parameter(Mandatory)][string]$Config, [Parameter(Mandatory)][string]$Screenshot)
$ErrorActionPreference = 'Stop'
$exe = Join-Path $PSScriptRoot 'dist\StrataPannello\StrataPannello.exe'
if ($Porta -eq 7232) { throw 'non sulla porta del server vero' }
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System; using System.Runtime.InteropServices;
public static class W {
  [StructLayout(LayoutKind.Sequential)] public struct R { public int L, T, Ri, B; }
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out R r);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, int m, IntPtr w, IntPtr l);
  [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int a, out R r, int s);
}
'@
function Shot([System.Diagnostics.Process]$p, [string]$name) {
    $p.Refresh(); $h = $p.MainWindowHandle
    [W]::SetForegroundWindow($h) | Out-Null; Start-Sleep -Milliseconds 600
    $r = New-Object W+R; [W]::DwmGetWindowAttribute($h, 9, [ref]$r, 16) | Out-Null
    $bmp = New-Object System.Drawing.Bitmap ($r.Ri - $r.L), ($r.B - $r.T)
    $g = [System.Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($r.L, $r.T, 0, 0, $bmp.Size)
    $bmp.Save((Join-Path $Screenshot $name)); $g.Dispose(); $bmp.Dispose()
    Write-Host "  immagine: $name"
}
function Health { try { (Invoke-RestMethod "http://127.0.0.1:$Porta/health" -TimeoutSec 2).service -eq 'strata' } catch { $false } }

# 0. lo stato dell'app passa in %APPDATA%\StrataPannello: una copia una tantum di quello vecchio (cartelle di prova)
$tmp = Join-Path ([IO.Path]::GetTempPath()) "strata-app-test-$PID"
New-Item -ItemType Directory -Path (Join-Path $tmp 'local\Strata') -Force | Out-Null
'{"lastModel":"C:/m/x.gguf"}' | Set-Content (Join-Path $tmp 'local\Strata\app-state.json')
$m = Start-Process $exe -ArgumentList @('--solo-migrazione', '--dati', (Join-Path $tmp 'roaming')) -Environment @{ LOCALAPPDATA = (Join-Path $tmp 'local') } -Wait -PassThru
$copiato = Test-Path (Join-Path $tmp 'roaming\app-state.json')
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
if ($m.ExitCode -eq 0 -and $copiato) { Write-Host '  [ok]  app-state.json copiato da LOCALAPPDATA ad APPDATA' -ForegroundColor Green }
else { Write-Host '  [X]   migrazione di app-state.json' -ForegroundColor Red; exit 1 }

# 1. senza --subito l'app si apre sul Loader (il server web parte senza modello)
$app = Start-Process $exe -ArgumentList @('--mock', '--porta', $Porta, '--profilo', 'Valori sicuri', '--base', $Config) -PassThru
$t = Get-Date
while (-not (Health) -and ((Get-Date) - $t).TotalSeconds -lt 60) { Start-Sleep 1 }
if (-not (Health)) { throw 'il server finto non risponde' }
Start-Sleep 6
Shot $app 'app-loader.png'
Start-Process $exe -ArgumentList @('--mock', '--porta', $Porta, '--spegni') -Wait
$app.WaitForExit(60000) | Out-Null
Start-Sleep 2

$app = Start-Process $exe -ArgumentList @('--mock', '--porta', $Porta, '--subito', '--profilo', 'Valori sicuri', '--base', $Config) -PassThru
$t = Get-Date
while (-not (Health) -and ((Get-Date) - $t).TotalSeconds -lt 60) { Start-Sleep 1 }
if (-not (Health)) { throw 'il server finto non risponde' }
Start-Sleep 6                                   # WebView2 carica la pagina
Shot $app 'app-window.png'
$ok = 0
# 1. chiudere la finestra (X): l'app resta nell'area di notifica e il server resta acceso
$app.Refresh(); [W]::SendMessage($app.MainWindowHandle, 0x0112, [IntPtr]0xF060, [IntPtr]::Zero) | Out-Null   # the X: WM_SYSCOMMAND SC_CLOSE
Start-Sleep 2
if (-not $app.HasExited -and (Health)) { Write-Host '  [ok]  chiusa la finestra: app e server ancora attivi' -ForegroundColor Green; $ok++ }
else { Write-Host '  [X]   la chiusura ha fermato qualcosa' -ForegroundColor Red }
# 2. una seconda istanza riporta la finestra e termina subito
$second = Start-Process $exe -ArgumentList @('--mock', '--porta', $Porta) -PassThru
$second.WaitForExit(10000) | Out-Null
Start-Sleep 2
$app.Refresh()
if ($second.HasExited -and [W]::IsWindowVisible($app.MainWindowHandle)) { Write-Host '  [ok]  seconda istanza: finestra riportata, una sola app' -ForegroundColor Green; $ok++ }
else { Write-Host '  [X]   seconda istanza' -ForegroundColor Red }
Shot $app 'app-window-again.png'
# 3. --spegni: server e motore spenti, l'app esce
Start-Process $exe -ArgumentList @('--mock', '--porta', $Porta, '--spegni') -Wait
$app.WaitForExit(60000) | Out-Null
Start-Sleep 2
if ($app.HasExited -and -not (Health)) { Write-Host '  [ok]  --spegni: app uscita, server spento' -ForegroundColor Green; $ok++ }
else { Write-Host '  [X]   --spegni' -ForegroundColor Red }
if ($ok -ne 3) { exit 1 }
