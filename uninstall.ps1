$ErrorActionPreference = "Stop"

$InstallDir = "C:\Pharmakode"
$TaskName   = "PharmakodeAgent"

Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "  DÉSINSTALLATION DE L'AGENT PHARMAKODE (WINDOWS)   " -ForegroundColor Cyan
Write-Host "====================================================`n" -ForegroundColor Cyan

Write-Host "[1/4] Arrêt du processus agent_pharmakode..." -ForegroundColor Gray
Stop-Process -Name "agent_pharmakode" -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 800

Write-Host "[2/4] Suppression de la tâche planifiée Windows..." -ForegroundColor Gray
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue

Write-Host "[3/4] Suppression de l'exclusion Windows Defender..." -ForegroundColor Gray
try {
    Remove-MpPreference -ExclusionPath $InstallDir -ErrorAction SilentlyContinue
} catch {}

Write-Host "[4/4] Nettoyage du dossier $InstallDir..." -ForegroundColor Gray
if (Test-Path $InstallDir) {
    $fichiersAgent = @(
        "agent_pharmakode.exe",
        "config.ini",
        "sent_history.json",
        "sent_history.json.tmp",
        "pharmakode.log",
        "pharmakode.log.1",
        "pharmakode.log.2",
        "pharmakode.log.3"
    )
    foreach ($f in $fichiersAgent) {
        $cible = Join-Path $InstallDir $f
        if (Test-Path $cible) {
            Remove-Item -Path $cible -Force -ErrorAction SilentlyContinue
        }
    }

    $restants = Get-ChildItem -Path $InstallDir -Recurse -File -ErrorAction SilentlyContinue
    if (-not $restants) {
        Remove-Item -Path $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "`n[OK] Pharmakode a été complètement désinstallé." -ForegroundColor Green
    } else {
        Write-Host "`n[OK] Service désinstallé. Le dossier $InstallDir a été conservé car il contient encore des bilans PDF." -ForegroundColor Yellow
    }
} else {
    Write-Host "`n[OK] Aucun dossier $InstallDir trouvé. Le système est propre." -ForegroundColor Green
}
