from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
import socket
import subprocess
import sys
import time
import requests

from agent_modules import AGENT_VERSION
from agent_modules.config_store import assurer_cle_locale, charger_config, sauvegarder_config
from agent_modules.contacts_cache import ContactsCache
from agent_modules.local_bridge import DEFAULT_BRIDGE_HOST, DEFAULT_BRIDGE_PORT

FIREWALL_RULE_NAME = "Pharmakode Pont Local (LAN)"


@dataclass
class CheckResult:
    cle: str
    titre: str
    statut: str  # "OK", "WARN", "ERROR"
    resume: str
    detail: str = ""


def masquer_secret(secret: str) -> str:
    """Masque le jeton API pour qu'une capture d'écran WhatsApp reste 100 % sûre."""
    s = str(secret or "").strip()
    if not s:
        return "(absent)"
    if len(s) <= 8:
        return "••••" + s[-2:]
    return f"{s[:4]}••••{s[-4:]}"


def _verifier_config(config_path: str, base_dir: str) -> tuple[CheckResult, object]:
    if not os.path.exists(config_path):
        return (
            CheckResult(
                cle="config",
                titre="Configuration (config.ini)",
                statut="ERROR",
                resume="Fichier config.ini introuvable",
                detail=f"Attendu dans : {config_path}",
            ),
            None,
        )

    try:
        cfg = charger_config(config_path, base_dir)
    except Exception as exc:
        return (
            CheckResult(
                cle="config",
                titre="Configuration (config.ini)",
                statut="ERROR",
                resume="Fichier config.ini illisible",
                detail=str(exc),
            ),
            None,
        )

    labo_id = cfg["LABORATOIRE"].get("labo_id", "").strip()
    labo_nom = cfg["LABORATOIRE"].get("labo_nom", "").strip()
    lambda_url = cfg["API"].get("lambda_url", "").strip()
    api_secret = cfg["API"].get("api_secret", "").strip()

    problemes = []
    if not labo_id or labo_id == "A_CONFIGURER":
        problemes.append("labo_id non configuré (A_CONFIGURER)")
    if not lambda_url.lower().startswith(("https://", "http://")):
        problemes.append("lambda_url invalide")
    if not api_secret or api_secret == "phk_mvp_2026":
        problemes.append("api_secret manquant ou par défaut")

    detail = f"labo_id : {labo_id or '—'}  |  nom : {labo_nom or 'AUTO'}  |  jeton : {masquer_secret(api_secret)}"
    if problemes:
        return (
            CheckResult(
                cle="config",
                titre="Configuration (config.ini)",
                statut="ERROR",
                resume=" ; ".join(problemes),
                detail=detail,
            ),
            cfg,
        )

    return (
        CheckResult(
            cle="config",
            titre="Configuration (config.ini)",
            statut="OK",
            resume=f"Valide ({labo_id})",
            detail=detail,
        ),
        cfg,
    )


def _verifier_dossier_sil(config) -> CheckResult:
    if config is None:
        return CheckResult(
            cle="dossier",
            titre="Dossier d'export SIL",
            statut="ERROR",
            resume="Non vérifié (config.ini invalide)",
        )

    dossier = config["LABORATOIRE"].get("dossier_export", "").strip()
    type_chemin = "Réseau UNC" if dossier.startswith(("\\\\", "//")) else "Local"
    if not dossier:
        return CheckResult(
            cle="dossier",
            titre="Dossier d'export SIL",
            statut="ERROR",
            resume="Chemin dossier_export vide dans config.ini",
        )

    if not os.path.isdir(dossier):
        return CheckResult(
            cle="dossier",
            titre="Dossier d'export SIL",
            statut="ERROR",
            resume=f"Inaccessible ({type_chemin})",
            detail=f"Chemin : {dossier} — vérifiez que le dossier ou partage réseau existe.",
        )

    nb_pdf = 0
    dernier_mtime = 0.0
    try:
        pile = [dossier]
        dossiers_scannes = 0
        while pile and dossiers_scannes < 200:
            courant = pile.pop()
            dossiers_scannes += 1
            with os.scandir(courant) as entries:
                for ent in entries:
                    try:
                        if ent.is_dir(follow_symlinks=False):
                            pile.append(ent.path)
                        elif ent.is_file(follow_symlinks=False) and ent.name.lower().endswith(".pdf"):
                            nb_pdf += 1
                            mt = ent.stat(follow_symlinks=False).st_mtime
                            if mt > dernier_mtime:
                                dernier_mtime = mt
                    except OSError:
                        continue
    except OSError as exc:
        return CheckResult(
            cle="dossier",
            titre="Dossier d'export SIL",
            statut="ERROR",
            resume="Accès refusé en lecture",
            detail=f"{dossier} ({exc})",
        )

    dernier_txt = (
        datetime.fromtimestamp(dernier_mtime).strftime("%d/%m/%Y %H:%M")
        if dernier_mtime > 0
        else "aucun PDF détecté"
    )
    return CheckResult(
        cle="dossier",
        titre="Dossier d'export SIL",
        statut="OK",
        resume=f"Accessible ({type_chemin}) · {nb_pdf} PDF",
        detail=f"Chemin : {dossier}  |  Dernier PDF : {dernier_txt}",
    )


def _verifier_connexion_aws(config, session=None) -> CheckResult:
    if config is None:
        return CheckResult(
            cle="aws",
            titre="Connexion AWS & Jeton",
            statut="ERROR",
            resume="Non vérifié (config.ini invalide)",
        )

    lambda_url = config["API"].get("lambda_url", "").strip()
    api_secret = config["API"].get("api_secret", "").strip()
    labo_id = config["LABORATOIRE"].get("labo_id", "").strip()
    dossier = config["LABORATOIRE"].get("dossier_export", "").strip()

    if not labo_id or labo_id == "A_CONFIGURER" or not lambda_url.lower().startswith(("https://", "http://")):
        return CheckResult(
            cle="aws",
            titre="Connexion AWS & Jeton",
            statut="ERROR",
            resume="Identifiant ou URL AWS manquant",
        )

    http = session if session is not None else requests
    t0 = time.monotonic()
    try:
        resp = http.post(
            lambda_url,
            json={
                "action": "heartbeat",
                "labo_id": labo_id,
                "agent_version": AGENT_VERSION,
                "dossier_export": dossier,
            },
            headers={"x-api-key": api_secret, "x-api-secret": api_secret},
            timeout=(4, 7),
        )
        latence_ms = int((time.monotonic() - t0) * 1000)
    except requests.Timeout:
        return CheckResult(
            cle="aws",
            titre="Connexion AWS & Jeton",
            statut="ERROR",
            resume="Délai dépassé (Timeout)",
            detail="Vérifiez la connexion Internet ou le pare-feu du laboratoire.",
        )
    except requests.RequestException as exc:
        return CheckResult(
            cle="aws",
            titre="Connexion AWS & Jeton",
            statut="ERROR",
            resume="Serveur Pharmakode injoignable",
            detail=f"Erreur réseau : {type(exc).__name__}",
        )

    if 200 <= resp.status_code < 300:
        qh_info = ""
        try:
            data = resp.json()
            qh = data.get("quiet_hours") if isinstance(data, dict) else None
            if isinstance(qh, dict) and qh.get("actif"):
                qh_info = f"  |  Heures calmes : {qh.get('debut', '21:00')}–{qh.get('fin', '07:30')}"
        except Exception:
            pass
        return CheckResult(
            cle="aws",
            titre="Connexion AWS & Jeton",
            statut="OK",
            resume=f"Connecté · Jeton accepté ({latence_ms} ms)",
            detail=f"Serveur eu-north-1 opérationnel{qh_info}",
        )

    if resp.status_code == 401:
        return CheckResult(
            cle="aws",
            titre="Connexion AWS & Jeton",
            statut="ERROR",
            resume="Jeton API invalide (HTTP 401)",
            detail="Téléchargez le config.ini à jour depuis la console Super-Admin.",
        )
    if resp.status_code == 403:
        return CheckResult(
            cle="aws",
            titre="Connexion AWS & Jeton",
            statut="ERROR",
            resume="Laboratoire introuvable ou suspendu (HTTP 403)",
            detail=f"Vérifiez labo_id='{labo_id}' et le statut du compte.",
        )

    return CheckResult(
        cle="aws",
        titre="Connexion AWS & Jeton",
        statut="ERROR",
        resume=f"Erreur serveur AWS (HTTP {resp.status_code})",
        detail=str(resp.text or "")[:160],
    )


def _run_hidden_cmd(args: list[str]) -> tuple[int, str]:
    kwargs = {
        "capture_output": True,
        "text": True,
        "timeout": 5,
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    proc = subprocess.run(args, **kwargs)
    return proc.returncode, (proc.stdout or "") + "\n" + (proc.stderr or "")


def _verifier_tache_windows(cmd_runner=None) -> CheckResult:
    if os.name != "nt" and cmd_runner is None:
        return CheckResult(
            cle="service",
            titre="Service Windows (PharmakodeAgent)",
            statut="WARN",
            resume="Vérification réservée à Windows",
            detail="Exécuté hors environnement Windows.",
        )

    runner = cmd_runner if cmd_runner is not None else _run_hidden_cmd
    task_found = False
    task_running = False
    proc_running = False
    status_line = ""

    try:
        rc, out = runner(["schtasks", "/Query", "/TN", "PharmakodeAgent", "/FO", "LIST", "/V"])
        if rc == 0:
            task_found = True
            low = out.lower()
            if "running" in low or "en cours" in low:
                task_running = True
            for line in out.splitlines():
                if any(k in line.lower() for k in ("status:", "statut:", "état:", "etat:")):
                    status_line = line.strip()
                    break
    except Exception:
        pass

    try:
        rc_p, out_p = runner(["tasklist", "/FI", "IMAGENAME eq agent_pharmakode.exe", "/NH"])
        if rc_p == 0 and "agent_pharmakode.exe" in out_p.lower():
            # Compter les processus : en mode --diagnostic, 1 = seulement le diagnostic, >= 2 = service actif + diagnostic
            lignes_proc = [l for l in out_p.splitlines() if "agent_pharmakode.exe" in l.lower()]
            proc_running = len(lignes_proc) >= 2 or task_running
    except Exception:
        pass

    if not task_found:
        return CheckResult(
            cle="service",
            titre="Service Windows (PharmakodeAgent)",
            statut="ERROR",
            resume="Tâche planifiée absente",
            detail="Relancez Setup_Pharmakode.exe en administrateur pour réinstaller le service.",
        )

    if task_running or proc_running:
        return CheckResult(
            cle="service",
            titre="Service Windows (PharmakodeAgent)",
            statut="OK",
            resume="Actif en arrière-plan (SYSTEM)",
            detail=status_line or "Démarrage automatique Windows configuré.",
        )

    return CheckResult(
        cle="service",
        titre="Service Windows (PharmakodeAgent)",
        statut="WARN",
        resume="Tâche installée mais arrêtée",
        detail=status_line or "Redémarrez le poste ou lancez la tâche PharmakodeAgent.",
    )


def _verifier_file_et_historique(history_path: str, queue_path: str) -> CheckResult:
    nb_hist = 0
    if os.path.exists(history_path):
        try:
            with open(history_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    nb_hist = len(data)
        except Exception:
            pass

    nb_queue = 0
    if os.path.exists(queue_path):
        try:
            with open(queue_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    nb_queue = len(data)
        except Exception:
            pass

    if nb_queue > 0:
        return CheckResult(
            cle="local",
            titre="Historique & File nocturne (Local)",
            statut="OK",
            resume=f"{nb_hist} envoi(s) récent(s) · {nb_queue} en attente matinale",
            detail="Stockage 100 % local sur ce poste (conforme Loi 18-07).",
        )

    return CheckResult(
        cle="local",
        titre="Historique & File nocturne (Local)",
        statut="OK",
        resume=f"{nb_hist} envoi(s) en mémoire · File vide",
        detail="Stockage 100 % local sur ce poste (conforme Loi 18-07).",
    )


def detecter_ip_locale_lan() -> str:
    """Détecte l'adresse IPv4 locale (Wi-Fi / Ethernet) du poste sans envoyer aucun paquet réseau."""
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("192.0.2.1", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def detecter_nom_hote_local() -> str:
    """Retourne le nom mDNS `<hostname>.local` utilisable en Multi-PC sans IP fixe."""
    try:
        raw = socket.gethostname().strip()
        if not raw:
            return ""
        base = raw.split(".")[0].strip()
        if base and base.lower() != "localhost":
            return f"{base}.local"
    except OSError:
        pass
    return ""


def _verifier_profil_reseau_windows(cmd_runner=None) -> str:
    """
    Vérifie si le réseau Windows actif est en profil 'Private', 'Public' ou 'Unknown'.
    En mode Multi-PC LAN, un profil 'Public' bloque souvent le port 17420.
    """
    if os.name != "nt" and cmd_runner is None:
        return "Unknown"
    runner = cmd_runner if cmd_runner is not None else _run_hidden_cmd
    try:
        rc, out = runner(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "(Get-NetConnectionProfile | Select-Object -ExpandProperty NetworkCategory) -join ','",
            ]
        )
        if rc != 0:
            return "Unknown"
        low = (out or "").lower()
        if "private" in low or "domainauthenticated" in low:
            return "Private"
        if "public" in low:
            return "Public"
    except Exception:
        pass
    return "Unknown"


def _construire_commande_pare_feu(port: int, activer: bool) -> list[str]:
    if activer:
        ps_cmd = (
            f"Remove-NetFirewallRule -DisplayName '{FIREWALL_RULE_NAME}' -ErrorAction SilentlyContinue; "
            f"New-NetFirewallRule -DisplayName '{FIREWALL_RULE_NAME}' "
            f"-Direction Inbound -Protocol TCP -LocalPort {int(port)} "
            f"-RemoteAddress LocalSubnet -Action Allow | Out-Null"
        )
    else:
        ps_cmd = f"Remove-NetFirewallRule -DisplayName '{FIREWALL_RULE_NAME}' -ErrorAction SilentlyContinue"
    return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd]


def basculer_mode_multi_pc(
    config_path: str,
    base_dir: str,
    activer: bool,
    cmd_runner=None,
) -> tuple[bool, str, str]:
    """
    Active ou désactive en 1 clic le mode Multi-PC LAN :
      - Met à jour `[PONT_LOCAL] host` (`0.0.0.0` ou `127.0.0.1`) dans config.ini
      - Configure ou supprime la règle Pare-feu Windows limitée à `LocalSubnet`
      - Retourne (ok, message_utilisateur, url_cible_extension)
    """
    try:
        cfg = charger_config(config_path, base_dir)
    except Exception as exc:
        return False, f"Impossible de lire config.ini : {exc}", ""

    if not cfg.has_section("PONT_LOCAL"):
        cfg.add_section("PONT_LOCAL")
    cfg["PONT_LOCAL"]["enabled"] = "true"
    cfg["PONT_LOCAL"]["host"] = "0.0.0.0" if activer else DEFAULT_BRIDGE_HOST
    port_raw = str(cfg["PONT_LOCAL"].get("port", DEFAULT_BRIDGE_PORT)).strip()
    try:
        port = int(port_raw)
    except ValueError:
        port = DEFAULT_BRIDGE_PORT
        cfg["PONT_LOCAL"]["port"] = str(port)

    assurer_cle_locale(cfg, config_path)
    if not sauvegarder_config(cfg, config_path):
        return False, "Impossible d'enregistrer config.ini (droits insuffisants ?).", ""

    lan_ip = detecter_ip_locale_lan()
    mdns_host = detecter_nom_hote_local()
    url_mdns = f"http://{mdns_host}:{port}" if mdns_host else ""
    url_ip = f"http://{lan_ip}:{port}"
    url_cible = (url_ip if lan_ip != "127.0.0.1" else (url_mdns or url_ip)) if activer else f"http://127.0.0.1:{port}"

    # Configuration du pare-feu Windows (uniquement sous Windows ou en test injecté)
    firewall_note = ""
    if os.name == "nt" or cmd_runner is not None:
        runner = cmd_runner if cmd_runner is not None else _run_hidden_cmd
        cmd = _construire_commande_pare_feu(port, activer=activer)
        try:
            rc, out = runner(cmd)
        except Exception as exc:
            rc, out = 1, str(exc)

        if rc != 0:
            # Si non-administrateur sous Windows, proposer l'élévation UAC native
            if os.name == "nt" and cmd_runner is None:
                try:
                    import ctypes

                    ps_args = f'-NoProfile -ExecutionPolicy Bypass -Command "{cmd[-1]}"'
                    res = ctypes.windll.shell32.ShellExecuteW(
                        None, "runas", "powershell.exe", ps_args, None, 0
                    )
                    if res > 32:
                        firewall_note = " + règle Pare-feu Windows demandée (UAC)"
                    else:
                        firewall_note = " (Pare-feu non modifié : élévation annulée)"
                except Exception:
                    firewall_note = " (Pare-feu à ouvrir manuellement sur le port " + str(port) + ")"
            else:
                firewall_note = f" (Avertissement Pare-feu : {out.strip()[:80]})"
        else:
            firewall_note = (
                " + règle Pare-feu Windows (réseau local) activée"
                if activer
                else " + règle Pare-feu LAN supprimée"
            )

    if activer:
        secours = f" (ou {url_mdns})" if url_mdns and url_cible != url_mdns else ""
        return (
            True,
            f"Mode Multi-PC activé{firewall_note}. URL PC Accueil : {url_cible}{secours}",
            url_cible,
        )
    return (
        True,
        f"Mode Mono-PC (127.0.0.1) rétabli{firewall_note}.",
        url_cible,
    )


def _verifier_pont_local(
    config, base_dir: str, config_path: str, session=None, cmd_runner=None
) -> tuple[CheckResult, str, dict]:
    """Vérifie la configuration du pont HTTP local et du cache SQLite (extension Chrome/Edge)."""
    extension_dir = os.path.join(base_dir, "chrome-extension")
    default_info = {
        "enabled": False,
        "multi_pc": False,
        "host": DEFAULT_BRIDGE_HOST,
        "port": str(DEFAULT_BRIDGE_PORT),
        "lan_ip": "127.0.0.1",
        "url_lan": f"http://127.0.0.1:{DEFAULT_BRIDGE_PORT}",
        "url_mdns": "",
        "profil_reseau": "Unknown",
        "extension_dir": extension_dir,
        "extension_presente": os.path.isdir(extension_dir),
    }

    if config is None:
        return (
            CheckResult(
                cle="pont_local",
                titre="Pont Extension Chrome (Local)",
                statut="OK",
                resume="Non configuré (config.ini absent)",
            ),
            "",
            default_info,
        )

    pont = config["PONT_LOCAL"] if config.has_section("PONT_LOCAL") else {}
    enabled = str(pont.get("enabled", "true")).strip().lower() not in ("0", "false", "no", "non", "off")
    host = str(pont.get("host", DEFAULT_BRIDGE_HOST)).strip() or DEFAULT_BRIDGE_HOST
    port = str(pont.get("port", DEFAULT_BRIDGE_PORT)).strip() or str(DEFAULT_BRIDGE_PORT)
    is_multi_pc = host == "0.0.0.0"
    lan_ip = detecter_ip_locale_lan() if is_multi_pc else "127.0.0.1"
    mdns_host = detecter_nom_hote_local() if is_multi_pc else ""
    display_host = "127.0.0.1" if is_multi_pc else host
    url_base = f"http://{display_host}:{port}"
    url_lan = f"http://{lan_ip}:{port}"
    url_mdns = f"http://{mdns_host}:{port}" if mdns_host else ""
    profil_reseau = _verifier_profil_reseau_windows(cmd_runner=cmd_runner) if is_multi_pc else "Unknown"

    info = {
        "enabled": enabled,
        "multi_pc": is_multi_pc,
        "host": host,
        "port": port,
        "lan_ip": lan_ip,
        "url_lan": url_lan,
        "url_mdns": url_mdns,
        "profil_reseau": profil_reseau,
        "extension_dir": extension_dir,
        "extension_presente": os.path.isdir(extension_dir),
    }

    if not enabled:
        return (
            CheckResult(
                cle="pont_local",
                titre="Pont Extension Chrome (Local)",
                statut="OK",
                resume="Désactivé dans config.ini",
                detail="Activez [PONT_LOCAL] enabled = true pour utiliser l'extension Chrome/Edge.",
            ),
            "",
            info,
        )

    local_key = ""
    try:
        local_key = assurer_cle_locale(config, config_path)
    except Exception:
        local_key = str(pont.get("local_key", "")).strip()

    nb_contacts = 0
    cache_path = os.path.join(base_dir, "pharmakode_cache.db")
    if os.path.exists(cache_path):
        try:
            cache = ContactsCache(cache_path)
            try:
                nb_contacts = cache.count_contacts()
            finally:
                cache.close()
        except Exception:
            pass

    pont_en_ligne = False
    # Vérification réseau locale uniquement en exécution réelle (pas lors d'un mock de session unitaire)
    if session is None and local_key:
        try:
            r = requests.get(
                f"{url_base}/local/health",
                headers={"X-Pharmakode-Local-Key": local_key},
                timeout=(1, 1.5),
            )
            if r.status_code == 200:
                pont_en_ligne = True
                data = r.json()
                if isinstance(data, dict) and isinstance(data.get("cached_contacts_count"), int):
                    nb_contacts = data["cached_contacts_count"]
        except Exception:
            pass

    etat_txt = "En ligne" if pont_en_ligne else "Prêt"
    ext_txt = "Extension incluse" if info["extension_presente"] else "Extension externe"
    if is_multi_pc:
        cible_principale = url_mdns or url_lan
        cibles_detail = f"{url_mdns} ou {url_lan}" if url_mdns else url_lan
        mode_txt = f"Multi-PC LAN ({cibles_detail})"
    else:
        cible_principale = url_base
        mode_txt = "Mono-PC local (127.0.0.1)"

    statut_pont = "OK"
    alerte_reseau = ""
    if is_multi_pc and profil_reseau == "Public":
        statut_pont = "WARN"
        alerte_reseau = "  ⚠ Wi-Fi en profil Public : passez en « Réseau privé » dans Paramètres Windows."

    return (
        CheckResult(
            cle="pont_local",
            titre="Pont Extension Chrome (Local)",
            statut=statut_pont,
            resume=f"{etat_txt} ({cible_principale}) · {nb_contacts} contact(s)",
            detail=f"Mode : {mode_txt}  |  Clé locale : {masquer_secret(local_key)}  |  {ext_txt} (Loi 18-07){alerte_reseau}",
        ),
        local_key,
        info,
    )


def lire_dernieres_lignes_log(log_path: str, max_lignes: int = 4) -> list[str]:
    if not os.path.exists(log_path):
        return ["(Aucun journal pharmakode.log trouvé)"]
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            lignes = [l.strip() for l in f.readlines() if l.strip()]
        return lignes[-max_lignes:] if lignes else ["(Journal vide)"]
    except OSError as exc:
        return [f"(Impossible de lire le journal : {exc})"]


def executer_diagnostic(
    config_path: str,
    base_dir: str,
    history_path: str,
    queue_path: str,
    log_path: str,
    session=None,
    cmd_runner=None,
) -> dict:
    """Exécute l'ensemble des vérifications terrain et retourne un rapport structuré."""
    horodatage = datetime.now().strftime("%d/%m/%Y à %H:%M:%S")
    res_cfg, cfg = _verifier_config(config_path, base_dir)
    res_dir = _verifier_dossier_sil(cfg)
    res_aws = _verifier_connexion_aws(cfg, session=session)
    res_svc = _verifier_tache_windows(cmd_runner=cmd_runner)
    res_loc = _verifier_file_et_historique(history_path, queue_path)
    res_pont, local_key_plain, pont_info = _verifier_pont_local(
        cfg, base_dir, config_path, session=session, cmd_runner=cmd_runner
    )
    logs = lire_dernieres_lignes_log(log_path, max_lignes=4)

    checks = [res_cfg, res_dir, res_aws, res_svc, res_loc, res_pont]
    if any(c.statut == "ERROR" for c in checks):
        statut_global = "ERROR"
        resume_global = "Anomalie détectée — envoyez cette capture au support Pharmakode"
    elif any(c.statut == "WARN" for c in checks):
        statut_global = "WARN"
        resume_global = "Attention requise sur un point"
    else:
        statut_global = "OK"
        resume_global = "Tous les systèmes Pharmakode fonctionnent normalement"

    return {
        "version": AGENT_VERSION,
        "horodatage": horodatage,
        "statut_global": statut_global,
        "resume_global": resume_global,
        "checks": checks,
        "logs": logs,
        "pont_local_key": local_key_plain,
        "pont_local_info": pont_info,
    }


def formater_rapport_texte(rapport: dict) -> str:
    """Formate le rapport en texte brut propre (copie presse-papiers ou MessageBox de repli)."""
    lignes = [
        f"PHARMAKODE AGENT v{rapport['version']} — DIAGNOSTIC ({rapport['horodatage']})",
        f"ÉTAT GLOBAL : {rapport['statut_global']} — {rapport['resume_global']}",
        "-" * 58,
    ]
    for c in rapport["checks"]:
        lignes.append(f"[{c.statut:<5}] {c.titre} : {c.resume}")
        if c.detail:
            lignes.append(f"        {c.detail}")
    lignes.append("-" * 58)
    lignes.append("Dernières lignes du journal (pharmakode.log) :")
    for log_line in rapport["logs"]:
        lignes.append(f"  {log_line[:110]}")
    return "\n".join(lignes)


def _afficher_fenetre_tkinter(
    config_path: str,
    base_dir: str,
    history_path: str,
    queue_path: str,
    log_path: str,
    icon_path: str = "",
) -> bool:
    try:
        import tkinter as tk
    except Exception:
        return False

    BG = "#F5F4F0"
    HEADER_BG = "#262833"
    CARD_BG = "#FFFFFF"
    BORDER = "#DCE1DC"
    INK = "#141B24"
    MUTED = "#4B5563"
    MINT = "#39E991"
    EMERALD = "#0D8A72"
    COLORS = {
        "OK": ("#0D8A72", "#E6F5F0", "OK"),
        "WARN": ("#B45309", "#FEF3C7", "ATTENTION"),
        "ERROR": ("#B91C1C", "#FEE2E2", "ERREUR"),
    }

    root = tk.Tk()
    root.title(f"Diagnostiquer Pharmakode — v{AGENT_VERSION}")
    root.configure(bg=BG)
    root.geometry("720x690")
    root.minsize(660, 620)

    if icon_path and os.path.exists(icon_path):
        try:
            root.iconbitmap(icon_path)
        except Exception:
            pass

    # En-tête de marque Pharmakode
    header = tk.Frame(root, bg=HEADER_BG, padx=20, pady=14)
    header.pack(fill="x")
    tk.Label(
        header,
        text="</> pharmakode",
        font=("Segoe UI", 14, "bold"),
        fg=MINT,
        bg=HEADER_BG,
    ).pack(side="left")
    lbl_meta = tk.Label(
        header,
        text=f"Diagnostic Agent v{AGENT_VERSION}",
        font=("Segoe UI", 10),
        fg="#D1D5DB",
        bg=HEADER_BG,
    )
    lbl_meta.pack(side="right")

    # Bandeau de statut global
    banner = tk.Frame(root, bg=CARD_BG, padx=20, pady=12, highlightbackground=BORDER, highlightthickness=1)
    banner.pack(fill="x", padx=18, pady=(14, 10))
    lbl_global = tk.Label(
        banner,
        text="Vérification en cours…",
        font=("Segoe UI", 11, "bold"),
        fg=INK,
        bg=CARD_BG,
        anchor="w",
    )
    lbl_global.pack(fill="x")

    # Conteneur des 5 contrôles
    checks_frame = tk.Frame(root, bg=BG)
    checks_frame.pack(fill="both", expand=True, padx=18)

    # Zone dernières lignes de log
    log_frame = tk.Frame(root, bg=CARD_BG, padx=14, pady=10, highlightbackground=BORDER, highlightthickness=1)
    log_frame.pack(fill="x", padx=18, pady=(8, 12))
    tk.Label(
        log_frame,
        text="DERNIÈRE ACTIVITÉ (pharmakode.log)",
        font=("Segoe UI", 8, "bold"),
        fg=MUTED,
        bg=CARD_BG,
        anchor="w",
    ).pack(fill="x")
    lbl_logs = tk.Label(
        log_frame,
        text="",
        font=("Consolas", 8),
        fg=INK,
        bg=CARD_BG,
        justify="left",
        anchor="w",
    )
    lbl_logs.pack(fill="x", pady=(4, 0))

    # Barre Extension Chrome & Multi-PC LAN
    ext_bar = tk.Frame(root, bg=BG, padx=18)
    ext_bar.pack(fill="x", pady=(0, 4))

    # Barre d'actions support en bas
    footer = tk.Frame(root, bg=BG, padx=18)
    footer.pack(fill="x", pady=(4, 12))
    lbl_copied = tk.Label(footer, text="", font=("Segoe UI", 9, "italic"), fg=EMERALD, bg=BG, anchor="w")
    lbl_copied.pack(side="left", fill="x", expand=True)

    state = {"rapport": None}

    def copier_rapport():
        if not state["rapport"]:
            return
        texte = formater_rapport_texte(state["rapport"])
        root.clipboard_clear()
        root.clipboard_append(texte)
        root.update()
        lbl_copied.config(text="Rapport copié dans le presse-papiers ✓", fg=EMERALD)

    def copier_cle_locale():
        if not state["rapport"]:
            return
        cle = state["rapport"].get("pont_local_key") or ""
        if not cle:
            lbl_copied.config(text="Aucune clé locale active dans config.ini", fg="#B45309")
            return
        root.clipboard_clear()
        root.clipboard_append(cle)
        root.update()
        lbl_copied.config(text="Clé extension Chrome copiée (X-Pharmakode-Local-Key) ✓", fg=EMERALD)

    def ouvrir_dossier_extension():
        info = (state["rapport"] or {}).get("pont_local_info") or {}
        ext_dir = info.get("extension_dir") or os.path.join(base_dir, "chrome-extension")
        if not os.path.isdir(ext_dir):
            lbl_copied.config(text=f"Dossier introuvable : {ext_dir}", fg="#B91C1C")
            return
        try:
            if os.name == "nt":
                os.startfile(ext_dir)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", ext_dir])
            else:
                subprocess.Popen(["xdg-open", ext_dir])
            lbl_copied.config(text=f"Dossier extension ouvert : {ext_dir}", fg=EMERALD)
        except Exception as exc:
            lbl_copied.config(text=f"Impossible d'ouvrir le dossier : {exc}", fg="#B91C1C")

    btn_multi_pc = tk.Button(
        ext_bar,
        text="Activer Multi-PC (LAN)",
        font=("Segoe UI", 9, "bold"),
        fg="#1E3A5F",
        bg=CARD_BG,
        relief="solid",
        bd=1,
        padx=12,
        pady=5,
        cursor="hand2",
    )

    def basculer_multi_pc_click():
        info = (state["rapport"] or {}).get("pont_local_info") or {}
        nouveau_mode = not bool(info.get("multi_pc"))
        ok, msg, url_cible = basculer_mode_multi_pc(config_path, base_dir, activer=nouveau_mode)
        if ok and nouveau_mode and url_cible:
            try:
                root.clipboard_clear()
                root.clipboard_append(url_cible)
                root.update()
                msg = f"{msg} (URL copiée ✓)"
            except Exception:
                pass
        lancer_checks()
        lbl_copied.config(text=msg, fg=EMERALD if ok else "#B91C1C")

    btn_multi_pc.config(command=basculer_multi_pc_click)

    def lancer_checks():
        lbl_global.config(text="Vérification en cours…", fg=MUTED)
        lbl_copied.config(text="")
        root.update_idletasks()

        rapport = executer_diagnostic(
            config_path=config_path,
            base_dir=base_dir,
            history_path=history_path,
            queue_path=queue_path,
            log_path=log_path,
        )
        state["rapport"] = rapport
        lbl_meta.config(text=f"Agent v{rapport['version']}  ·  {rapport['horodatage']}")

        info = rapport.get("pont_local_info") or {}
        if info.get("multi_pc"):
            btn_multi_pc.config(text="Repasser en Mono-PC", fg="#B45309")
        else:
            btn_multi_pc.config(text="Activer Multi-PC (LAN)", fg="#1E3A5F")

        fg_g, _, tag_g = COLORS.get(rapport["statut_global"], (INK, CARD_BG, "INFO"))
        lbl_global.config(text=f"[{tag_g}]  {rapport['resume_global']}", fg=fg_g)

        for w in checks_frame.winfo_children():
            w.destroy()

        for c in rapport["checks"]:
            fg_c, bg_c, label_c = COLORS.get(c.statut, (INK, "#F3F4F6", c.statut))
            row = tk.Frame(
                checks_frame,
                bg=CARD_BG,
                padx=14,
                pady=8,
                highlightbackground=BORDER,
                highlightthickness=1,
            )
            row.pack(fill="x", pady=3)

            top = tk.Frame(row, bg=CARD_BG)
            top.pack(fill="x")
            tk.Label(
                top,
                text=f" {label_c} ",
                font=("Segoe UI", 8, "bold"),
                fg=fg_c,
                bg=bg_c,
                padx=6,
                pady=1,
            ).pack(side="left")
            tk.Label(
                top,
                text=c.titre,
                font=("Segoe UI", 9, "bold"),
                fg=INK,
                bg=CARD_BG,
                padx=8,
            ).pack(side="left")
            tk.Label(
                top,
                text=c.resume,
                font=("Segoe UI", 9, "bold"),
                fg=fg_c,
                bg=CARD_BG,
            ).pack(side="right")

            if c.detail:
                tk.Label(
                    row,
                    text=c.detail,
                    font=("Segoe UI", 8),
                    fg=MUTED,
                    bg=CARD_BG,
                    anchor="w",
                    justify="left",
                    wraplength=630,
                ).pack(fill="x", pady=(3, 0))

        lbl_logs.config(text="\n".join(line[:105] for line in rapport["logs"]))

    # Boutons Extension Chrome & Multi-PC
    tk.Button(
        ext_bar,
        text="Copier clé extension",
        command=copier_cle_locale,
        font=("Segoe UI", 9),
        fg=EMERALD,
        bg=CARD_BG,
        relief="solid",
        bd=1,
        padx=12,
        pady=5,
        cursor="hand2",
    ).pack(side="left", padx=(0, 8))

    tk.Button(
        ext_bar,
        text="Ouvrir dossier extension",
        command=ouvrir_dossier_extension,
        font=("Segoe UI", 9),
        fg=INK,
        bg=CARD_BG,
        relief="solid",
        bd=1,
        padx=12,
        pady=5,
        cursor="hand2",
    ).pack(side="left", padx=(0, 8))

    btn_multi_pc.pack(side="left")

    # Boutons Support
    tk.Button(
        footer,
        text="Fermer",
        command=root.destroy,
        font=("Segoe UI", 9),
        fg=INK,
        bg=CARD_BG,
        relief="solid",
        bd=1,
        padx=14,
        pady=5,
        cursor="hand2",
    ).pack(side="right")

    tk.Button(
        footer,
        text="Relancer",
        command=lancer_checks,
        font=("Segoe UI", 9),
        fg=INK,
        bg=CARD_BG,
        relief="solid",
        bd=1,
        padx=14,
        pady=5,
        cursor="hand2",
    ).pack(side="right", padx=(0, 8))

    tk.Button(
        footer,
        text="Copier le rapport",
        command=copier_rapport,
        font=("Segoe UI", 9, "bold"),
        fg="#FFFFFF",
        bg=EMERALD,
        activebackground="#0A6E5B",
        activeforeground="#FFFFFF",
        relief="flat",
        padx=16,
        pady=6,
        cursor="hand2",
    ).pack(side="right", padx=(0, 8))

    root.after(50, lancer_checks)
    root.mainloop()
    return True


def lancer_interface_diagnostic(
    config_path: str,
    base_dir: str,
    history_path: str,
    queue_path: str,
    log_path: str,
    icon_path: str = "",
) -> int:
    """Point d'entrée du mode `--diagnostic` (fenêtre Tkinter, ou repli MessageBoxW / stdout)."""
    if _afficher_fenetre_tkinter(
        config_path=config_path,
        base_dir=base_dir,
        history_path=history_path,
        queue_path=queue_path,
        log_path=log_path,
        icon_path=icon_path,
    ):
        return 0

    rapport = executer_diagnostic(
        config_path=config_path,
        base_dir=base_dir,
        history_path=history_path,
        queue_path=queue_path,
        log_path=log_path,
    )
    texte = formater_rapport_texte(rapport)
    if os.name == "nt":
        try:
            import ctypes

            flags = 0x40 if rapport["statut_global"] == "OK" else 0x30
            ctypes.windll.user32.MessageBoxW(None, texte, f"Diagnostiquer Pharmakode v{AGENT_VERSION}", flags)
            return 0
        except Exception:
            pass
    print(texte)
    return 0 if rapport["statut_global"] == "OK" else 1
