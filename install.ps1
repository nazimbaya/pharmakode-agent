$ErrorActionPreference = "Stop"

$InstallDir = "C:\Pharmakode"
$ExeSource  = Join-Path $PSScriptRoot "agent_pharmakode.exe"
$CfgSource  = Join-Path $PSScriptRoot "config.ini"
$ExeDest    = Join-Path $InstallDir "agent_pharmakode.exe"
$CfgDest    = Join-Path $InstallDir "config.ini"
$LogDest    = Join-Path $InstallDir "pharmakode.log"
$TaskName   = "PharmakodeAgent"

Write-Host "====================================================" -ForegroundColor Cyan
Write-Host "   INSTALLATION DE L'AGENT PHARMAKODE (WINDOWS)     " -ForegroundColor Cyan
Write-Host "====================================================`n" -ForegroundColor Cyan

if (-not (Test-Path $ExeSource)) {
    Write-Host "[ERREUR] agent_pharmakode.exe introuvable dans : $PSScriptRoot" -ForegroundColor Red
    exit 1
}

Write-Host "[1/5] Arrêt des instances précédentes..." -ForegroundColor Gray
Stop-Process -Name "agent_pharmakode" -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 800

Write-Host "[2/5] Préparation du dossier $InstallDir..." -ForegroundColor Gray
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
try {
    Add-MpPreference -ExclusionPath $InstallDir -ErrorAction SilentlyContinue
} catch {}

Write-Host "[3/5] Installation de l'agent et de la configuration..." -ForegroundColor Gray
Copy-Item -Path $ExeSource -Destination $ExeDest -Force

if (Test-Path $CfgSource) {
    Copy-Item -Path $CfgSource -Destination $CfgDest -Force
    Write-Host "      -> Fichier config.ini du pack appliqué." -ForegroundColor Green
} elseif (Test-Path $CfgDest) {
    Write-Host "      -> Configuration existante conservée ($CfgDest)." -ForegroundColor Green
} else {
    Write-Host "`nAucun fichier config.ini fourni. Saisie rapide :" -ForegroundColor Yellow
    $laboId  = (Read-Host "      Identifiant laboratoire (ex: labo_dr_gherbi)").Trim()
    $secret  = (Read-Host "      Jeton agent (ex: phk_...)").Trim()
    $dossier = (Read-Host "      Dossier d'export PDF du SIL [Entrée = C:\Pharmakode\Exports_SIL]").Trim()
    if ([string]::IsNullOrWhiteSpace($dossier)) { $dossier = "C:\Pharmakode\Exports_SIL" }

    $configContent = @"
[API]
lambda_url = https://fzajtajg4baxxmdxumk6xvaxqm0vvvga.lambda-url.eu-north-1.on.aws/
api_secret = $secret

[LABORATOIRE]
labo_id = $laboId
labo_nom = AUTO
dossier_export = $dossier
url_portail_defaut =
tels_labo_ignorer =
anti_doublon_heures = 24

[EXTRACTION_SIL]
regex_dossier = (?:N[\xB0o]?\s*)?(?:Dossier|Demande|R[\xE9e]f|Ref|Bilan|Code|ID)\s*[:#\xB0-]?\s*([A-Z0-9/_-]{3,})
regex_patient = (?:Patient|Nom\s*(?:&|et)?\s*Pr[\xE9e]nom|Nom|B[\xE9e]n[\xE9e]ficiaire)\s*[:#-]?\s*([A-Za-z\xC0-\xFF.'-]+(?:[^\S\r\n]+[A-Za-z\xC0-\xFF.'-]+)*)
"@
    [IO.File]::WriteAllText($CfgDest, $configContent, (New-Object Text.UTF8Encoding($false)))
    Write-Host "      -> Fichier config.ini créé en UTF-8." -ForegroundColor Green
}

$ligneExport = Select-String -Path $CfgDest -Pattern "^\s*dossier_export\s*=\s*(.+)$" | Select-Object -First 1
if ($ligneExport) {
    $dossierSil = $ligneExport.Matches.Groups[1].Value.Trim()
    if ($dossierSil) {
        New-Item -ItemType Directory -Path $dossierSil -Force | Out-Null
    }
}

Write-Host "[4/5] Configuration du démarrage automatique Windows..." -ForegroundColor Gray
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue

$action    = New-ScheduledTaskAction -Execute $ExeDest -WorkingDirectory $InstallDir
$trigBoot  = New-ScheduledTaskTrigger -AtStartup
$trigLogon = New-ScheduledTaskTrigger -AtLogOn
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings  = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger @($trigBoot, $trigLogon) `
    -Principal $principal `
    -Settings $settings | Out-Null

Write-Host "[5/5] Démarrage du service Pharmakode..." -ForegroundColor Gray
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3

$proc = Get-Process -Name "agent_pharmakode" -ErrorAction SilentlyContinue
if ($proc) {
    Write-Host "`n[OK] Agent Pharmakode actif (PID $($proc.Id)) !" -ForegroundColor Green
    if (Test-Path $LogDest) {
        Write-Host "Dernière ligne du journal :" -ForegroundColor Gray
        Get-Content $LogDest -Tail 2
    }
} else {
    Write-Host "`n[ATTENTION] Le processus ne semble pas actif. Vérifiez $LogDest" -ForegroundColor Yellow
}
