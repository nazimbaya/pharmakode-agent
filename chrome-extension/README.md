# Extension Chrome / Edge — Pharmakode SIL Bridge (Manifest V3)

Cette extension travaille en binôme avec **l'agent Windows Pharmakode (v1.3.0+)** pour capturer silencieusement le couple **`NIP / IDP + Téléphone mobile`** saisi à l'accueil dans votre SIL web (ex. **eLIS**) et le mettre en cache 100 % local dans l'agent.

> **Conformité Loi 18-07 (Algérie) :** l'extension ne lit **aucun résultat biologique**, ne stocke aucune donnée médicale et ne communique **jamais** avec Internet. Toutes les requêtes restent strictement sur le poste ou le réseau local du laboratoire (`127.0.0.1` ou IP LAN privée).

---

## 1. Installer l'extension dans Chrome ou Microsoft Edge (2 minutes)

1. Copiez le dossier `chrome-extension/` sur le PC d'accueil (et, si besoin, sur le PC de validation du biologiste).
2. Ouvrez **`chrome://extensions`** (Google Chrome) ou **`edge://extensions`** (Microsoft Edge).
3. Activez le **Mode développeur** (interrupteur en haut à droite).
4. Cliquez sur **« Charger l'extension non empaquetée »** (*Load unpacked*) et sélectionnez le dossier `chrome-extension/`.
5. Épinglez l'icône **Pharmakode SIL Bridge** dans la barre d'outils pour voir le voyant d'état (`OK` vert / `OFF` rouge).

---

## 2. Configuration Mono-PC (`127.0.0.1`)

Cas où l'agent Windows Pharmakode et le navigateur ouvrant le SIL tournent sur **le même ordinateur** :

1. Sur Windows, ouvrez le raccourci **Menu Démarrer → Pharmakode → Diagnostiquer Pharmakode**.
2. Cliquez sur le bouton **« Copier clé extension »** (copie la clé `X-Pharmakode-Local-Key` générée automatiquement dans `C:\Pharmakode\config.ini`).
3. Cliquez sur l'icône de l'extension Chrome **Pharmakode SIL Bridge** :
   - **URL de l'agent local :** laissez `http://127.0.0.1:17420`
   - **Clé locale :** collez la clé (`phk_loc_...`)
   - **Profil SIL :** laissez `Automatique` (ou choisissez `eLIS`)
4. Cliquez sur **« Enregistrer & Tester »** → le voyant passe au **vert (`OK`)**.

---

## 3. Configuration Multi-PC (Réseau local LAN)

Cas où la secrétaire saisit les patients sur le **PC Accueil** et l'agent Windows Pharmakode tourne sur le **PC Serveur / Biologiste** (ex. IP fixe `192.168.1.50`) :

### A. Sur le PC qui héberge l'agent Pharmakode
1. Ouvrez `C:\Pharmakode\config.ini` et modifiez la section `[PONT_LOCAL]` :
   ```ini
   [PONT_LOCAL]
   enabled = true
   host = 0.0.0.0
   port = 17420
   local_key = phk_loc_... (conserver la clé existante)
   ```
2. Redémarrez la tâche Windows `PharmakodeAgent` (ou redémarrez le poste).
3. Ouvrez **PowerShell en Administrateur** et autorisez le port `17420` **uniquement pour le réseau local du laboratoire** :
   ```powershell
   New-NetFirewallRule `
     -DisplayName "Pharmakode Pont Local (LAN)" `
     -Direction Inbound `
     -Protocol TCP `
     -LocalPort 17420 `
     -RemoteAddress LocalSubnet `
     -Action Allow
   ```

### B. Sur chaque PC Accueil / Biologiste (Chrome / Edge)
1. Ouvrez la popup **Pharmakode SIL Bridge**.
2. Saisissez l'URL LAN du PC agent : `http://192.168.1.50:17420`
3. Collez la même **Clé locale (`X-Pharmakode-Local-Key`)** que dans `config.ini`.
4. Cliquez sur **« Enregistrer & Tester »** et acceptez la demande d'autorisation d'accès à `http://192.168.1.50:17420/*`.

---

## 4. Calibrer un nouveau SIL sur le terrain en 5 minutes (Mode Debug)

Lors d'une visite chez un nouveau laboratoire utilisant eLIS (version personnalisée) ou un autre SIL web (SoftLAM, Santymed, SIL maison) :

1. Ouvrez la fiche d'accueil patient dans Chrome/Edge avec un patient test (saisissez un `NIP`, `IDP`, `Nom`, `Prénom` et un mobile `05/06/07`).
2. Dans la popup **Pharmakode SIL Bridge**, cochez **« Mode Debug / Inspection terrain »** puis cliquez sur **« Enregistrer & Tester »**.
3. Cliquez sur **« Inspecter »** dans la popup (ou ouvrez `F12` → onglet **Console**).
4. L'extension affiche immédiatement un tableau propre indiquant :
   - L'adaptateur sélectionné (`elis` ou `generic`)
   - Chaque champ détecté (`nip`, `idp`, `nom`, `prenom`, `phoneMasked`) et le sélecteur CSS qui a matché.
5. Si un champ indique `(non trouvé)` :
   - Faites **clic droit → Inspecter** sur le champ du SIL pour relever son attribut `id` ou `name` (ex. `ctl00_ContentPlaceHolder1_txtMobilePatient`).
   - Ajoutez ce sélecteur dans l'objet `ELIS_SELECTORS` en haut de [`adapters/elis.js`](adapters/elis.js) (zones marquées `// TODO: calibrer sur poste réel`).
   - Cliquez sur le bouton **Actualiser (↻)** de l'extension dans `chrome://extensions` puis re-cliquez sur **« Inspecter »**.
6. Une fois tous les champs détectés, **décochez le mode Debug** et validez le premier bilan test : le mobile est résolu instantanément par l'agent et aucun doublon n'est envoyé même si le biologiste valide ET réimprime le PDF.
