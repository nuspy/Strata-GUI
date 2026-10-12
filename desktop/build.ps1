<#
.SYNOPSIS
    Compila Strata GUI, StrataGUI.exe (l'app di Windows: Strata in una sua finestra, con l'icona nell'area di notifica).

.DESCRIPTION
    dotnet publish di desktop\StrataApp (net8.0-windows, WinForms + WebView2), dipendente dal runtime .NET 8 (non
    autonomo), in una cartella sola: desktop\dist\StrataGUI\StrataGUI.exe.  StrataGUI.exe trova da solo la cartella di
    Strata (risale fino ad Avvia-Strata.ps1).  Serve il runtime "Microsoft Edge WebView2" (c'e' in Windows 11).
#>
$ErrorActionPreference = 'Stop'
$proj = Join-Path $PSScriptRoot 'StrataApp\StrataApp.csproj'
$out  = Join-Path $PSScriptRoot 'dist\StrataGUI'
dotnet publish $proj -c Release -r win-x64 --self-contained false -p:PublishSingleFile=false -o $out
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "StrataGUI.exe: $(Join-Path $out 'StrataGUI.exe')" -ForegroundColor Green
