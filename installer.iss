[Setup]
AppId={{8F3A2B1C-4D5E-6F70-8A9B-0C1D2E3F4A5B}
AppName=Pharmakode Agent
AppVersion=1.3.1
AppVerName=Pharmakode Agent 1.3.1
AppPublisher=Pharmakode
AppPublisherURL=https://pharmakode.dz
AppSupportURL=https://pharmakode.dz/dashboard
VersionInfoVersion=1.3.1.0
VersionInfoCompany=Pharmakode
VersionInfoDescription=Assistant d'installation Pharmakode Agent (Notifications WhatsApp)
VersionInfoProductName=Pharmakode Agent
DefaultDirName=C:\Pharmakode
DisableDirPage=yes
DefaultGroupName=Pharmakode
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableReadyPage=no
OutputDir=dist_installer
OutputBaseFilename=Setup_Pharmakode
SetupIconFile=pharmakode.ico
UninstallDisplayIcon={app}\pharmakode.ico
WizardStyle=modern
WizardResizable=no
WizardImageFile=assets\wizard_sidebar_100.bmp,assets\wizard_sidebar_125.bmp,assets\wizard_sidebar_150.bmp,assets\wizard_sidebar_175.bmp,assets\wizard_sidebar_200.bmp,assets\wizard_sidebar_250.bmp
WizardSmallImageFile=assets\wizard_header_100.bmp,assets\wizard_header_125.bmp,assets\wizard_header_150.bmp,assets\wizard_header_175.bmp,assets\wizard_header_200.bmp,assets\wizard_header_250.bmp
WizardImageStretch=yes
Compression=lzma2/max
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
CloseApplications=force

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Messages]
SetupWindowTitle=Installation — Pharmakode Agent 1.3.1
WelcomeLabel1=Bienvenue dans l'assistant d'installation de Pharmakode
WelcomeLabel2=Cet assistant installe Pharmakode Agent (v1.3.1) en service d'arrière-plan Windows sur le poste de votre laboratoire.%n%n• 100 %% local : aucun bilan PDF ne quitte le laboratoire (Loi 18-07).%n• Compatible dossier local, partage réseau (\\SERVEUR\Dossier) et extension Chrome/Edge SIL.%n• Démarrage automatique silencieux avec Windows.%n%nCliquez sur Suivant pour configurer votre laboratoire.
FinishedHeadingLabel=Pharmakode Agent est installé et actif !
FinishedLabel=L'installation est terminée avec succès.%n%nL'agent Pharmakode fonctionne désormais silencieusement en arrière-plan et démarrera automatiquement à chaque allumage du poste.%n%nVous pouvez vérifier son état à tout moment via le raccourci « Diagnostiquer Pharmakode » dans le Menu Démarrer.%n%nEspace Laboratoire : https://pharmakode.dz/dashboard

[Files]
Source: "dist\agent_pharmakode\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "chrome-extension\*"; DestDir: "{app}\chrome-extension"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "pharmakode.ico"; DestDir: "{app}"; Flags: ignoreversion; AfterInstall: WriteConfigIni

[Dirs]
Name: "{code:GetDossierExport}"; Check: IsLocalExportDir

[Icons]
Name: "{group}\Diagnostiquer Pharmakode"; Filename: "{app}\agent_pharmakode.exe"; Parameters: "--diagnostic"; WorkingDir: "{app}"; IconFilename: "{app}\pharmakode.ico"; Comment: "Vérifier en 3 secondes la connexion et le fonctionnement de Pharmakode"
Name: "{group}\Extension Chrome (dossier)"; Filename: "{app}\chrome-extension"; IconFilename: "{app}\pharmakode.ico"; Comment: "Ouvrir le dossier de l'extension Chrome/Edge Pharmakode SIL Bridge"
Name: "{group}\Ouvrir le dossier Pharmakode"; Filename: "{app}"; IconFilename: "{app}\pharmakode.ico"
Name: "{group}\Journal d'activité (pharmakode.log)"; Filename: "{app}\pharmakode.log"
Name: "{group}\Désinstaller Pharmakode Agent"; Filename: "{uninstallexe}"; IconFilename: "{app}\pharmakode.ico"

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""try {{ Add-MpPreference -ExclusionPath '{app}' -ErrorAction SilentlyContinue }} catch {{}}"""; StatusMsg: "Configuration de l'exclusion Windows Defender..."; Flags: runhidden waituntilterminated
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Unregister-ScheduledTask -TaskName 'PharmakodeAgent' -Confirm:$false -ErrorAction SilentlyContinue; $a = New-ScheduledTaskAction -Execute '{app}\agent_pharmakode.exe' -WorkingDirectory '{app}'; $t = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -AtLogOn)); $p = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest; $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1); Register-ScheduledTask -TaskName 'PharmakodeAgent' -Action $a -Trigger $t -Principal $p -Settings $s -Force | Out-Null; Start-ScheduledTask -TaskName 'PharmakodeAgent'; Start-Sleep -Seconds 2"""; StatusMsg: "Activation et démarrage du service Windows Pharmakode..."; Flags: runhidden waituntilterminated
Filename: "{app}\agent_pharmakode.exe"; Parameters: "--diagnostic"; WorkingDir: "{app}"; Description: "Lancer « Diagnostiquer Pharmakode » pour vérifier la connexion"; Flags: postinstall nowait skipifsilent
Filename: "notepad.exe"; Parameters: """{app}\pharmakode.log"""; Description: "Ouvrir le journal d'activité (pharmakode.log)"; Flags: postinstall nowait skipifsilent unchecked

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/F /IM agent_pharmakode.exe"; Flags: runhidden waituntilterminated; RunOnceId: "KillAgent"
Filename: "schtasks.exe"; Parameters: "/Delete /TN ""PharmakodeAgent"" /F"; Flags: runhidden waituntilterminated; RunOnceId: "DelTask"
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""try {{ Remove-NetFirewallRule -DisplayName 'Pharmakode Pont Local (LAN)' -ErrorAction SilentlyContinue }} catch {{}}; try {{ Remove-MpPreference -ExclusionPath '{app}' -ErrorAction SilentlyContinue }} catch {{}}"""; Flags: runhidden waituntilterminated; RunOnceId: "DelExcl"

[UninstallDelete]
Type: files; Name: "{app}\config.ini"
Type: files; Name: "{app}\config.ini.tmp"
Type: files; Name: "{app}\sent_history.json*"
Type: files; Name: "{app}\pending_queue.json*"
Type: files; Name: "{app}\pharmakode_cache.db*"
Type: files; Name: "{app}\pharmakode.log*"
Type: filesandordirs; Name: "{app}\chrome-extension"

[Code]
var
  LaboPage: TInputQueryWizardPage;
  DossierPage: TInputDirWizardPage;
  ImportBtn: TNewButton;
  ImportStatusLabel: TNewStaticText;
  LambdaUrlValue: String;
  TelsIgnorerValue: String;
  AntiDoublonValue: String;
  DelaiTamponValue: String;
  RegexDossierValue: String;
  RegexPatientValue: String;
  PontEnabledValue: String;
  PontHostValue: String;
  PontPortValue: String;
  PontLocalKeyValue: String;

procedure LoadConfigFromIni(const IniPath: String);
var
  EffectiveIni, TempIni, SecretVal: String;
  RawBytes: AnsiString;
  BracketPos: Integer;
begin
  EffectiveIni := IniPath;
  // Supprime tout BOM UTF-8 (EF BB BF) ou caractère invisible avant le premier '['
  // afin que Windows GetIniString lise toujours la première section [API]
  if FileExists(IniPath) and LoadStringFromFile(IniPath, RawBytes) then
  begin
    BracketPos := Pos('[', RawBytes);
    if BracketPos > 1 then
    begin
      Delete(RawBytes, 1, BracketPos - 1);
      TempIni := ExpandConstant('{tmp}\pharmakode_import_clean.ini');
      if SaveStringToFile(TempIni, RawBytes, False) then
        EffectiveIni := TempIni;
    end;
  end;

  SecretVal := Trim(GetIniString('API', 'api_secret', '', EffectiveIni));
  if SecretVal = '' then
    SecretVal := Trim(GetIniString('API', 'agent_token', '', EffectiveIni));
  if SecretVal = '' then
    SecretVal := Trim(GetIniString('API', 'api_key', '', EffectiveIni));

  LaboPage.Values[0] := Trim(GetIniString('LABORATOIRE', 'labo_id', '', EffectiveIni));
  LaboPage.Values[1] := Trim(GetIniString('LABORATOIRE', 'labo_nom', 'AUTO', EffectiveIni));
  LaboPage.Values[2] := SecretVal;
  LaboPage.Values[3] := Trim(GetIniString('LABORATOIRE', 'url_portail_defaut', '', EffectiveIni));
  DossierPage.Values[0] := Trim(GetIniString('LABORATOIRE', 'dossier_export', 'C:\Pharmakode\Exports_SIL', EffectiveIni));

  LambdaUrlValue := Trim(GetIniString('API', 'lambda_url', 'https://fzajtajg4baxxmdxumk6xvaxqm0vvvga.lambda-url.eu-north-1.on.aws/', EffectiveIni));
  TelsIgnorerValue := Trim(GetIniString('LABORATOIRE', 'tels_labo_ignorer', '', EffectiveIni));
  AntiDoublonValue := Trim(GetIniString('LABORATOIRE', 'anti_doublon_heures', '24', EffectiveIni));
  DelaiTamponValue := Trim(GetIniString('LABORATOIRE', 'delai_tampon_secondes', '0', EffectiveIni));
  RegexDossierValue := GetIniString('EXTRACTION_SIL', 'regex_dossier', '(?:N[\xB0o]?\s*)?(?:Dossier|Demande|R[\xE9e]f|Ref|Bilan|Code|ID)\s*(?:N[\xB0o]\s*)?[:#\xB0-]?\s*([A-Z0-9/_-]{3,})', EffectiveIni);
  RegexPatientValue := GetIniString('EXTRACTION_SIL', 'regex_patient', '(?:Patient|Nom\s*(?:&|et)?\s*Pr[\xE9e]nom|Nom|B[\xE9e]n[\xE9e]ficiaire)\s*[:#-]?\s*([A-Za-z\xC0-\xFF.''-]+(?:[^\S\r\n]+[A-Za-z\xC0-\xFF.''-]+)*)', EffectiveIni);
  PontEnabledValue := Trim(GetIniString('PONT_LOCAL', 'enabled', 'true', EffectiveIni));
  PontHostValue := Trim(GetIniString('PONT_LOCAL', 'host', '127.0.0.1', EffectiveIni));
  PontPortValue := Trim(GetIniString('PONT_LOCAL', 'port', '17420', EffectiveIni));
  PontLocalKeyValue := Trim(GetIniString('PONT_LOCAL', 'local_key', '', EffectiveIni));
end;

procedure OnImportConfigClick(Sender: TObject);
var
  SelectedFile: String;
begin
  SelectedFile := '';
  if GetOpenFileName(
    'Sélectionner le fichier config.ini du laboratoire',
    SelectedFile,
    ExpandConstant('{userdocs}'),
    'Fichiers de configuration (*.ini)|*.ini|Tous les fichiers (*.*)|*.*',
    'ini'
  ) then
  begin
    LoadConfigFromIni(SelectedFile);
    ImportStatusLabel.Caption := 'Configuration importée depuis : ' + ExtractFileName(SelectedFile);
    ImportStatusLabel.Font.Color := $005B6E0A;
  end;
end;

procedure InitializeWizard;
var
  SrcIni, ExistingIni: String;
  I, RowTop: Integer;
begin
  LaboPage := CreateInputQueryPage(
    wpWelcome,
    'Configuration du Laboratoire',
    'Importez votre config.ini ou renseignez les identifiants Pharmakode',
    'Importez le fichier config.ini téléchargé depuis la console Admin pour tout pré-remplir :'
  );
  LaboPage.Add('Identifiant laboratoire (labo_id) :', False);
  LaboPage.Add('Nom du laboratoire (ou AUTO pour détection automatique) :', False);
  LaboPage.Add('Jeton API secret (api_secret) :', False);
  LaboPage.Add('URL du portail résultats patients (optionnel) :', False);

  // Mise en page calibrée (100% à 200% DPI) : bouton Importer en haut, 4 champs en dessous
  LaboPage.SubCaptionLabel.Height := ScaleY(18);

  ImportBtn := TNewButton.Create(LaboPage);
  ImportBtn.Parent := LaboPage.Surface;
  ImportBtn.Left := 0;
  ImportBtn.Top := ScaleY(24);
  ImportBtn.Width := ScaleX(158);
  ImportBtn.Height := ScaleY(25);
  ImportBtn.Caption := 'Importer config.ini...';
  ImportBtn.OnClick := @OnImportConfigClick;

  ImportStatusLabel := TNewStaticText.Create(LaboPage);
  ImportStatusLabel.Parent := LaboPage.Surface;
  ImportStatusLabel.Left := ImportBtn.Left + ImportBtn.Width + ScaleX(10);
  ImportStatusLabel.Top := ScaleY(29);
  ImportStatusLabel.Width := LaboPage.SurfaceWidth - ImportStatusLabel.Left;
  ImportStatusLabel.Height := ScaleY(18);
  ImportStatusLabel.AutoSize := False;

  for I := 0 to 3 do
  begin
    RowTop := ScaleY(58 + I * 42);
    LaboPage.PromptLabels[I].Top := RowTop;
    LaboPage.Edits[I].Top := RowTop + ScaleY(15);
  end;

  DossierPage := CreateInputDirPage(
    LaboPage.ID,
    'Dossier d''export des bilans PDF (SIL)',
    'Choisissez le dossier où votre logiciel de laboratoire enregistre les bilans validés',
    'Sélectionnez un dossier local (ex: C:\Pharmakode\Exports_SIL) ou saisissez directement un partage réseau UNC (ex: \\SERVEUR\Exports), puis cliquez sur Suivant.',
    False,
    ''
  );
  DossierPage.Add('Dossier surveillé en temps réel :');

  SrcIni := ExpandConstant('{src}\config.ini');
  ExistingIni := 'C:\Pharmakode\config.ini';

  if FileExists(SrcIni) then
  begin
    LoadConfigFromIni(SrcIni);
    ImportStatusLabel.Caption := 'Pré-rempli depuis config.ini (adjacent).';
    ImportStatusLabel.Font.Color := $005B6E0A;
  end
  else if FileExists(ExistingIni) then
  begin
    LoadConfigFromIni(ExistingIni);
    ImportStatusLabel.Caption := 'Configuration existante reprise (mise à jour).';
    ImportStatusLabel.Font.Color := $005B6E0A;
  end
  else
  begin
    LoadConfigFromIni(SrcIni);
    ImportStatusLabel.Caption := 'Ou saisissez les identifiants ci-dessous.';
    ImportStatusLabel.Font.Color := $00646464;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  LaboIdClean, SecretClean: String;
begin
  Result := True;
  if CurPageID = LaboPage.ID then
  begin
    LaboIdClean := Trim(LaboPage.Values[0]);
    SecretClean := Trim(LaboPage.Values[2]);

    if LaboIdClean = '' then
    begin
      MsgBox('Veuillez saisir l''identifiant du laboratoire (ex: labo_dr_brahimi) ou importer votre fichier config.ini.', mbError, MB_OK);
      Result := False;
    end
    else if Pos(' ', LaboIdClean) > 0 then
    begin
      MsgBox('L''identifiant laboratoire (labo_id) ne doit pas contenir d''espaces (ex: labo_dr_brahimi).', mbError, MB_OK);
      Result := False;
    end
    else if SecretClean = '' then
    begin
      MsgBox('Veuillez saisir le jeton API secret (ex: phk_...) fourni dans la console Pharmakode.', mbError, MB_OK);
      Result := False;
    end;
  end
  else if CurPageID = DossierPage.ID then
  begin
    if Trim(DossierPage.Values[0]) = '' then
    begin
      MsgBox('Veuillez sélectionner ou saisir le dossier d''export des bilans PDF.', mbError, MB_OK);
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

function MaskSecret(const Secret: String): String;
var
  S: String;
  L: Integer;
begin
  S := Trim(Secret);
  L := Length(S);
  if L <= 8 then
    Result := '••••••••'
  else
    Result := Copy(S, 1, 4) + '••••••••' + Copy(S, L - 3, 4);
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
var
  S, NomVal, UrlVal, DossierVal, TypeDossier: String;
begin
  NomVal := Trim(LaboPage.Values[1]);
  if NomVal = '' then
    NomVal := 'AUTO (détection depuis le bilan PDF)';

  UrlVal := Trim(LaboPage.Values[3]);
  if UrlVal = '' then
    UrlVal := 'Aucune (message standard : disponible à l''accueil)';

  DossierVal := GetDossierExport('');
  if IsLocalExportDir then
    TypeDossier := 'Dossier local'
  else
    TypeDossier := 'Partage réseau UNC';

  S := 'Paramètres du laboratoire :' + NewLine;
  S := S + Space + 'Identifiant (labo_id) : ' + Trim(LaboPage.Values[0]) + NewLine;
  S := S + Space + 'Nom du laboratoire : ' + NomVal + NewLine;
  S := S + Space + 'Jeton API secret : ' + MaskSecret(LaboPage.Values[2]) + NewLine;
  S := S + Space + 'Portail résultats : ' + UrlVal + NewLine + NewLine;

  S := S + 'Surveillance des bilans PDF (SIL) :' + NewLine;
  S := S + Space + 'Dossier surveillé : ' + DossierVal + ' (' + TypeDossier + ')' + NewLine;
  S := S + Space + 'Confidentialité : 100 % local — aucun PDF envoyé (Loi 18-07)' + NewLine + NewLine;

  S := S + 'Service d''arrière-plan Windows :' + NewLine;
  S := S + Space + 'Installation : C:\Pharmakode' + NewLine;
  S := S + Space + 'Tâche planifiée : PharmakodeAgent (SYSTEM, démarrage auto, 24h/24)' + NewLine;

  Result := S;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec('taskkill.exe', '/F /IM agent_pharmakode.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

procedure WriteConfigIni;
var
  Lines: TArrayOfString;
  LaboNomVal, TargetIni: String;
  RawBytes: AnsiString;
begin
  TargetIni := ExpandConstant('{app}\config.ini');

  // Lors d'une mise à jour silencieuse (/VERYSILENT), préserver intégralement le config.ini existant
  if WizardSilent and FileExists(TargetIni) then
    Exit;

  LaboNomVal := Trim(LaboPage.Values[1]);
  if LaboNomVal = '' then
    LaboNomVal := 'AUTO';

  SetArrayLength(Lines, 23);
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
  Lines[11] := 'delai_tampon_secondes = ' + DelaiTamponValue;
  Lines[12] := '';
  Lines[13] := '[EXTRACTION_SIL]';
  Lines[14] := 'regex_dossier = ' + RegexDossierValue;
  Lines[15] := 'regex_patient = ' + RegexPatientValue;
  Lines[16] := '';
  Lines[17] := '[PONT_LOCAL]';
  Lines[18] := 'enabled = ' + PontEnabledValue;
  Lines[19] := 'host = ' + PontHostValue;
  Lines[20] := 'port = ' + PontPortValue;
  Lines[21] := 'local_key = ' + PontLocalKeyValue;
  Lines[22] := '';

  // Écrit en UTF-8 sans BOM AVANT l'exécution de [Run] (compatible toutes versions Inno Setup 6.x)
  SaveStringsToUTF8File(TargetIni, Lines, False);
  if LoadStringFromFile(TargetIni, RawBytes) then
  begin
    if (Length(RawBytes) >= 3) and (Ord(RawBytes[1]) = $EF) and (Ord(RawBytes[2]) = $BB) and (Ord(RawBytes[3]) = $BF) then
    begin
      Delete(RawBytes, 1, 3);
      SaveStringToFile(TargetIni, RawBytes, False);
    end;
  end;
end;
