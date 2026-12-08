[Setup]
AppId={{8F3A2B1C-4D5E-6F70-8A9B-0C1D2E3F4A5B}
AppName=Pharmakode Agent
AppVersion=1.1.0
AppPublisher=Pharmakode
DefaultDirName=C:\Pharmakode
DisableDirPage=yes
DefaultGroupName=Pharmakode
DisableProgramGroupPage=yes
OutputDir=dist_installer
OutputBaseFilename=Setup_Pharmakode
SetupIconFile=pharmakode.ico
UninstallDisplayIcon={app}\agent_pharmakode.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
CloseApplications=force

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Files]
Source: "dist\agent_pharmakode\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
Name: "{code:GetDossierExport}"; Check: IsLocalExportDir

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""try {{ Add-MpPreference -ExclusionPath '{app}' -ErrorAction SilentlyContinue }} catch {{}}"""; Flags: runhidden waituntilterminated
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Unregister-ScheduledTask -TaskName 'PharmakodeAgent' -Confirm:$false -ErrorAction SilentlyContinue; $a = New-ScheduledTaskAction -Execute '{app}\agent_pharmakode.exe' -WorkingDirectory '{app}'; $t = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -AtLogOn)); $p = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest; $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1); Register-ScheduledTask -TaskName 'PharmakodeAgent' -Action $a -Trigger $t -Principal $p -Settings $s -Force | Out-Null; Start-ScheduledTask -TaskName 'PharmakodeAgent'"""; Flags: runhidden waituntilterminated

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/F /IM agent_pharmakode.exe"; Flags: runhidden waituntilterminated; RunOnceId: "KillAgent"
Filename: "schtasks.exe"; Parameters: "/Delete /TN ""PharmakodeAgent"" /F"; Flags: runhidden waituntilterminated; RunOnceId: "DelTask"
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""try {{ Remove-MpPreference -ExclusionPath '{app}' -ErrorAction SilentlyContinue }} catch {{}}"""; Flags: runhidden waituntilterminated; RunOnceId: "DelExcl"

[UninstallDelete]
Type: files; Name: "{app}\config.ini"
Type: files; Name: "{app}\sent_history.json*"
Type: files; Name: "{app}\pharmakode.log*"

[Code]
var
  LaboPage: TInputQueryWizardPage;
  DossierPage: TInputDirWizardPage;
  LambdaUrlValue: String;
  TelsIgnorerValue: String;
  AntiDoublonValue: String;
  RegexDossierValue: String;
  RegexPatientValue: String;

procedure InitializeWizard;
var
  SrcIni, ExistingIni, ActiveIni: String;
  DefLaboId, DefLaboNom, DefSecret, DefUrl, DefDossier: String;
begin
  SrcIni := ExpandConstant('{src}\config.ini');
  ExistingIni := 'C:\Pharmakode\config.ini';

  if FileExists(SrcIni) then
    ActiveIni := SrcIni
  else if FileExists(ExistingIni) then
    ActiveIni := ExistingIni
  else
    ActiveIni := SrcIni;

  DefLaboId := GetIniString('LABORATOIRE', 'labo_id', '', ActiveIni);
  DefLaboNom := GetIniString('LABORATOIRE', 'labo_nom', 'AUTO', ActiveIni);
  DefSecret := GetIniString('API', 'api_secret', '', ActiveIni);
  DefUrl := GetIniString('LABORATOIRE', 'url_portail_defaut', '', ActiveIni);
  DefDossier := GetIniString('LABORATOIRE', 'dossier_export', 'C:\Pharmakode\Exports_SIL', ActiveIni);

  LambdaUrlValue := GetIniString('API', 'lambda_url', 'https://fzajtajg4baxxmdxumk6xvaxqm0vvvga.lambda-url.eu-north-1.on.aws/', ActiveIni);
  TelsIgnorerValue := GetIniString('LABORATOIRE', 'tels_labo_ignorer', '', ActiveIni);
  AntiDoublonValue := GetIniString('LABORATOIRE', 'anti_doublon_heures', '24', ActiveIni);
  RegexDossierValue := GetIniString('EXTRACTION_SIL', 'regex_dossier', '(?:N[\xB0o]?\s*)?(?:Dossier|Demande|R[\xE9e]f|Ref|Bilan|Code|ID)\s*(?:N[\xB0o]\s*)?[:#\xB0-]?\s*([A-Z0-9/_-]{3,})', ActiveIni);
  RegexPatientValue := GetIniString('EXTRACTION_SIL', 'regex_patient', '(?:Patient|Nom\s*(?:&|et)?\s*Pr[\xE9e]nom|Nom|B[\xE9e]n[\xE9e]ficiaire)\s*[:#-]?\s*([A-Za-z\xC0-\xFF.''-]+(?:[^\S\r\n]+[A-Za-z\xC0-\xFF.''-]+)*)', ActiveIni);

  LaboPage := CreateInputQueryPage(
    wpWelcome,
    'Configuration du Laboratoire',
    'Renseignez les identifiants fournis par la console Pharmakode',
    'Si un fichier config.ini est placé à côté de Setup_Pharmakode.exe (ou déjà installé dans C:\Pharmakode), ces champs sont pré-remplis automatiquement.'
  );
  LaboPage.Add('Identifiant laboratoire (labo_id) :', False);
  LaboPage.Add('Nom du laboratoire (ou AUTO) :', False);
  LaboPage.Add('Jeton API secret (api_secret) :', False);
  LaboPage.Add('URL portail résultats (optionnel) :', False);

  LaboPage.Values[0] := DefLaboId;
  LaboPage.Values[1] := DefLaboNom;
  LaboPage.Values[2] := DefSecret;
  LaboPage.Values[3] := DefUrl;

  DossierPage := CreateInputDirPage(
    LaboPage.ID,
    'Dossier d''export des bilans PDF (SIL)',
    'Sélectionnez le dossier local ou réseau (ex: \\SERVEUR\Exports) où le SIL enregistre les bilans validés',
    'Cliquez sur Parcourir pour choisir le dossier surveillé par Pharmakode, puis cliquez sur Suivant.',
    False,
    ''
  );
  DossierPage.Add('');
  DossierPage.Values[0] := DefDossier;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = LaboPage.ID then
  begin
    if Trim(LaboPage.Values[0]) = '' then
    begin
      MsgBox('Veuillez saisir l''identifiant du laboratoire (ex: labo_dr_khoudour).', mbError, MB_OK);
      Result := False;
    end
    else if Trim(LaboPage.Values[2]) = '' then
    begin
      MsgBox('Veuillez saisir le jeton API secret (ex: phk_...).', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function GetDossierExport(Param: String): String;
begin
  Result := Trim(DossierPage.Values[0]);
  if Result = '' then
    Result := 'C:\Pharmakode\Exports_SIL';
end;

function IsLocalExportDir: Boolean;
var
  DirPath: String;
begin
  DirPath := GetDossierExport('');
  Result := (Pos('\\', DirPath) <> 1);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec('taskkill.exe', '/F /IM agent_pharmakode.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Lines: TArrayOfString;
  LaboNomVal: String;
begin
  if CurStep = ssPostInstall then
  begin
    LaboNomVal := Trim(LaboPage.Values[1]);
    if LaboNomVal = '' then
      LaboNomVal := 'AUTO';

    SetArrayLength(Lines, 16);
    Lines[0] := '[API]';
    Lines[1] := 'lambda_url = ' + LambdaUrlValue;
    Lines[2] := 'api_secret = ' + Trim(LaboPage.Values[2]);
    Lines[3] := '';
    Lines[4] := '[LABORATOIRE]';
    Lines[5] := 'labo_id = ' + Trim(LaboPage.Values[0]);
    Lines[6] := 'labo_nom = ' + LaboNomVal;
    Lines[7] := 'dossier_export = ' + GetDossierExport('');
    Lines[8] := 'url_portail_defaut = ' + Trim(LaboPage.Values[3]);
    Lines[9] := 'tels_labo_ignorer = ' + TelsIgnorerValue;
    Lines[10] := 'anti_doublon_heures = ' + AntiDoublonValue;
    Lines[11] := '';
    Lines[12] := '[EXTRACTION_SIL]';
    Lines[13] := 'regex_dossier = ' + RegexDossierValue;
    Lines[14] := 'regex_patient = ' + RegexPatientValue;
    Lines[15] := '';

    SaveStringsToUTF8File(ExpandConstant('{app}\config.ini'), Lines, False);
  end;
end;
