import ctypes
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import threading
import time
import requests

# 1. Détection du dossier réel (script Python ou exécutable PyInstaller)
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from agent_modules import AGENT_VERSION
from agent_modules.config_store import (
    GestionnaireAntiDoublon,
    assurer_cle_locale,
    build_config_defaults,
    charger_config as _charger_config,
    sauvegarder_config as _sauvegarder_config,
)
from agent_modules.contacts_cache import (
    ContactsCache,
    formater_prenom_affichage,
    telephone_vers_meta_digits,
)
from agent_modules.local_bridge import (
    DEFAULT_BRIDGE_HOST,
    DEFAULT_BRIDGE_PORT,
    LocalBridgeServer,
)
from agent_modules.pdf_extractor import (
    DOMAINES_URL_IGNORES,
    MOTIF_ENTETE_LABO,
    MOTIF_MOBILE_DZ,
    MOTIF_NETTOYAGE_LABO,
    MOTIF_URL,
    MOTS_CLES_PATIENT,
    analyser_pdf_enrichi as _analyser_pdf_enrichi,
    analyser_pdf_local as _analyser_pdf_local,
    attendre_stabilite_pdf as _attendre_stabilite_pdf,
    decoder_qr_depuis_pages,
    detecter_nom_labo_pdf,
    extraire_dossier_ref,
    extraire_prenom_patient,
    extraire_telephone_patient,
    normaliser_mobile_dz,
)
from agent_modules.auto_updater import (
    DEFAULT_UPDATE_MANIFEST_URL,
    UPDATE_CHECK_INTERVAL_SEC,
    UPDATE_INITIAL_DELAY_SEC,
    verifier_et_appliquer_mise_a_jour,
)
from agent_modules.diagnostic import (
    executer_diagnostic,
    formater_rapport_texte,
    lancer_interface_diagnostic,
)
from agent_modules.quiet_hours import FileAttenteNocturne, ReglagesHeuresCalmes

CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")
HISTORY_PATH = os.path.join(BASE_DIR, "sent_history.json")
QUEUE_PATH = os.path.join(BASE_DIR, "pending_queue.json")
CACHE_DB_PATH = os.path.join(BASE_DIR, "pharmakode_cache.db")
LOG_PATH = os.path.join(BASE_DIR, "pharmakode.log")
ICON_PATH = os.path.join(BASE_DIR, "pharmakode.ico")

_DISPATCH_LOCK = threading.Lock()

AWS_TIMEOUT = (5, 15)
MAX_RETRIES_AWS = 3
MAX_RETRIES_FICHIER = 3
FENETRE_RATTRAPAGE_DEMARRAGE_SEC = 7200  # Traite les PDF de moins de 2h au démarrage
HEARTBEAT_INTERVAL_SEC = 4 * 3600        # Signal de vie toutes les 4 heures
HEARTBEAT_RETRY_SEC = 900                # Nouvelle tentative après 15 min si hors-ligne au boot
CACHE_PURGE_INTERVAL_SEC = 24 * 3600     # Purge quotidienne SQLite (Loi 18-07)


def _lire_delai_tampon(labo_cfg) -> int:
    try:
        val = int(str(labo_cfg.get("delai_tampon_secondes", "0")).strip() or "0")
    except (TypeError, ValueError):
        return 0
    return max(0, min(val, 1800))


def pdf_pret_apres_tampon(mtime: float, delai_tampon_sec: int, now_ts: float | None = None) -> bool:
    """
    Délai tampon anti-correction biologiste : attend `delai_tampon_sec` secondes sans
    réécriture du PDF avant d'envoyer la notification WhatsApp.
    """
    if delai_tampon_sec <= 0:
        return True
    maintenant = time.time() if now_ts is None else now_ts
    return (maintenant - float(mtime)) >= delai_tampon_sec

CONFIG_DEFAULTS = build_config_defaults(BASE_DIR)


def initialiser_logs():
    log = logging.getLogger("PharmakodeAgent")
    log.setLevel(logging.INFO)
    if not log.handlers:
        handler = RotatingFileHandler(
            LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)
        log.addHandler(handler)
    return log


logger = initialiser_logs()


# Wrappers rétrocompatibles conservant exactement les signatures historiques
def charger_config():
    return _charger_config(CONFIG_PATH, BASE_DIR, logger=logger)


def sauvegarder_config(config):
    return _sauvegarder_config(config, CONFIG_PATH, logger=logger)


def attendre_stabilite_pdf(chemin_pdf, max_attente=15.0, intervalle=0.4):
    return _attendre_stabilite_pdf(
        chemin_pdf, max_attente=max_attente, intervalle=intervalle, logger=logger
    )


def analyser_pdf_local(chemin_pdf, config, ocr_fn=None):
    return _analyser_pdf_local(
        chemin_pdf, config, config_path=CONFIG_PATH, logger=logger, ocr_fn=ocr_fn
    )


def analyser_pdf_enrichi(chemin_pdf, config, ocr_fn=None):
    return _analyser_pdf_enrichi(
        chemin_pdf, config, config_path=CONFIG_PATH, logger=logger, ocr_fn=ocr_fn
    )


def verrou_instance_unique():
    """Empêche deux instances de tourner simultanément sur le même poste Windows."""
    if os.name == "nt":
        mutex = ctypes.windll.kernel32.CreateMutexW(
            None, False, "Global\\PharmakodeAgentMutex_Universal"
        )
        if ctypes.windll.kernel32.GetLastError() == 183:
            logger.warning("Instance déjà active détectée. Fermeture du doublon.")
            sys.exit(0)
        return mutex
    return None


def _est_chemin_unc(chemin: str) -> bool:
    return str(chemin or "").startswith(("\\\\", "//"))


def preparer_dossier_export(dossier_export: str) -> bool:
    """
    Crée le dossier d'export local si absent sans jamais faire planter l'agent
    si un partage réseau UNC est temporairement injoignable au démarrage.
    """
    if not dossier_export:
        return False
    if os.path.isdir(dossier_export):
        return True
    if _est_chemin_unc(dossier_export):
        logger.warning(
            f"Partage réseau UNC temporairement inaccessible au démarrage : {dossier_export}. "
            "L'agent attendra sa disponibilité."
        )
        return False
    try:
        os.makedirs(dossier_export, exist_ok=True)
        return True
    except OSError as exc:
        logger.warning(f"Impossible de créer le dossier '{dossier_export}' : {exc}")
        return False


def _valider_lambda_url(lambda_url: str) -> bool:
    return bool(lambda_url and lambda_url.lower().startswith(("https://", "http://")))


def envoyer_vers_lambda(session, api_cfg, payload, heures_calmes=None) -> str:
    """
    Envoie un payload JSON vers AWS Lambda avec retries sur erreurs réseau/5xx/429.
    Retourne 'OK', 'PERMANENT_ERROR' (4xx non retryable) ou 'TRANSIENT_ERROR'.
    """
    lambda_url = api_cfg.get("lambda_url", "").strip()
    api_secret = api_cfg.get("api_secret", "").strip()

    if not _valider_lambda_url(lambda_url):
        logger.error("URL AWS Lambda invalide ou absente dans config.ini.")
        return "PERMANENT_ERROR"

    for tentative in range(1, MAX_RETRIES_AWS + 1):
        try:
            resp = session.post(
                lambda_url,
                json=payload,
                headers={"x-api-key": api_secret, "x-api-secret": api_secret},
                timeout=AWS_TIMEOUT,
            )
            if 200 <= resp.status_code < 300:
                if heures_calmes is not None:
                    try:
                        body_json = resp.json()
                        if isinstance(body_json, dict) and "quiet_hours" in body_json:
                            heures_calmes.appliquer_distant(body_json.get("quiet_hours"), logger=logger)
                    except Exception:
                        pass
                return "OK"
            if resp.status_code == 402:
                logger.error(
                    "CRÉDITS ÉPUISÉS sur le compte Pharmakode (HTTP 402). Recharge requise."
                )
                return "PERMANENT_ERROR"
            if resp.status_code == 429 or resp.status_code >= 500:
                logger.warning(
                    f"Réponse AWS temporaire HTTP {resp.status_code} "
                    f"(tentative {tentative}/{MAX_RETRIES_AWS}) : {resp.text[:200]}"
                )
            elif 400 <= resp.status_code < 500:
                logger.error(
                    f"Requête rejetée par AWS HTTP {resp.status_code} : {resp.text[:200]}"
                )
                return "PERMANENT_ERROR"
        except requests.Timeout:
            logger.warning(f"Timeout AWS (tentative {tentative}/{MAX_RETRIES_AWS})")
        except requests.RequestException as exc:
            logger.warning(f"Erreur réseau AWS (tentative {tentative}/{MAX_RETRIES_AWS}) : {exc}")

        if tentative < MAX_RETRIES_AWS:
            time.sleep(2 * tentative)

    return "TRANSIENT_ERROR"


def envoyer_heartbeat(session, config, heures_calmes=None) -> bool:
    """Envoie un signal de vie léger (action='heartbeat') au backend AWS Lambda et synchronise les réglages."""
    api_cfg = config["API"]
    labo_cfg = config["LABORATOIRE"]
    lambda_url = api_cfg.get("lambda_url", "").strip()
    api_secret = api_cfg.get("api_secret", "").strip()
    labo_id = labo_cfg.get("labo_id", "").strip()

    if not labo_id or labo_id == "A_CONFIGURER" or not _valider_lambda_url(lambda_url):
        return False

    payload = {
        "action": "heartbeat",
        "labo_id": labo_id,
        "agent_version": AGENT_VERSION,
        "dossier_export": labo_cfg.get("dossier_export", "").strip(),
    }

    try:
        resp = session.post(
            lambda_url,
            json=payload,
            headers={"x-api-key": api_secret, "x-api-secret": api_secret},
            timeout=AWS_TIMEOUT,
        )
        if 200 <= resp.status_code < 300:
            if heures_calmes is not None:
                try:
                    body_json = resp.json()
                    if isinstance(body_json, dict) and "quiet_hours" in body_json:
                        heures_calmes.appliquer_distant(body_json.get("quiet_hours"), logger=logger)
                except Exception:
                    pass
            logger.info(
                f"Heartbeat OK | labo={labo_id} | version={AGENT_VERSION} | dossier={payload['dossier_export']}"
            )
            return True
        logger.warning(f"Heartbeat rejeté HTTP {resp.status_code} : {resp.text[:160]}")
    except requests.RequestException as exc:
        logger.warning(f"Heartbeat hors-ligne (sera retenté) : {exc}")
    return False


def dispatcher_notification(
    tel: str,
    prenom: str,
    dossier: str,
    url_portail: str,
    config,
    anti_doublon,
    session,
    contacts_cache: ContactsCache | None = None,
    idp: str = "",
    nip: str = "",
    canal: str = "pdf",
    file_attente=None,
    heures_calmes=None,
    maintenant=None,
) -> str:
    """
    Point unique d'envoi vers AWS Lambda (partagé par le pipeline PDF et le pont extension Chrome).
    Garantit l'anti-doublon atomique multi-canaux (sent_notifications + sent_history.json)
    et le respect des heures calmes sans jamais consommer de crédit en double.
    Retourne : 'OK', 'DUPLICATE', 'QUEUED', 'CONFIG_INCOMPLETE', 'PERMANENT_ERROR' ou 'TRANSIENT_ERROR'.
    """
    labo_cfg = config["LABORATOIRE"]
    tel_meta = telephone_vers_meta_digits(tel) or str(tel or "").strip()
    if not tel_meta:
        return "PERMANENT_ERROR"

    dossier_clean = str(dossier or idp or nip or "BILAN").strip() or "BILAN"
    prenom_clean = str(prenom or "Patient").strip() or "Patient"

    url_finale = str(url_portail or "").strip()
    if not url_finale:
        url_defaut = labo_cfg.get("url_portail_defaut", "").strip()
        if url_defaut:
            url_finale = f"{url_defaut.rstrip('/')}/r/{dossier_clean}"
        else:
            url_finale = "Disponible à l'accueil du laboratoire"

    cle_dedup = f"{tel_meta}_{dossier_clean}"
    cles_sqlite = (
        contacts_cache.construire_cles_dedup(idp=idp, nip=nip, dossier_ref=dossier_clean)
        if contacts_cache is not None
        else []
    )
    date_jour = maintenant.strftime("%Y-%m-%d") if maintenant is not None else None

    with _DISPATCH_LOCK:
        if anti_doublon.est_doublon(cle_dedup):
            logger.info(
                f"Doublon bloqué (fenêtre anti-doublon) | canal={canal} | cle={cle_dedup}"
            )
            return "DUPLICATE"

        if contacts_cache is not None and cles_sqlite:
            if not contacts_cache.reserver_envoi_unique(
                cles_sqlite, canal=canal, date_jour=date_jour
            ):
                logger.info(
                    f"Doublon multi-canal bloqué (SQLite sent_notifications) | canal={canal} | cles={cles_sqlite}"
                )
                return "DUPLICATE"

        labo_id = labo_cfg.get("labo_id", "").strip()
        if not labo_id or labo_id == "A_CONFIGURER":
            if contacts_cache is not None and cles_sqlite:
                contacts_cache.annuler_reservation_envoi(cles_sqlite, date_jour=date_jour)
            logger.warning(
                "Configuration incomplète (labo_id=A_CONFIGURER) — envoi suspendu. "
                "Vérifiez C:\\Pharmakode\\config.ini."
            )
            return "CONFIG_INCOMPLETE"

        nom_labo_envoi = labo_cfg.get("labo_nom", "").strip()
        if not nom_labo_envoi or nom_labo_envoi.upper() == "AUTO":
            nom_labo_envoi = "Votre Laboratoire d'Analyses"

        payload = {
            "labo_id": labo_id,
            "labo_nom": nom_labo_envoi,
            "dossier_ref": dossier_clean,
            "patient_prenom": prenom_clean,
            "patient_tel": tel_meta,
            "url_portail": url_finale,
        }

        # Heures calmes (anti-envoi nocturne) : mise en attente locale jusqu'à l'heure de reprise
        if (
            file_attente is not None
            and heures_calmes is not None
            and heures_calmes.est_actif_maintenant(now=maintenant)
        ):
            ajoute = file_attente.ajouter(cle_dedup, payload)
            if ajoute:
                logger.info(
                    f"Heures calmes ({heures_calmes.debut}–{heures_calmes.fin}) | canal={canal} | "
                    f"mis en attente pour {heures_calmes.fin} | dossier={dossier_clean} | tel=***{tel_meta[-4:]}"
                )
            return "QUEUED"

    statut_envoi = envoyer_vers_lambda(session, config["API"], payload, heures_calmes=heures_calmes)
    if statut_envoi == "OK":
        with _DISPATCH_LOCK:
            anti_doublon.marquer_envoye(cle_dedup)
        logger.info(
            f"OK | canal={canal} | labo={payload['labo_id']} | dossier={dossier_clean} | tel=***{tel_meta[-4:]}"
        )
        return "OK"

    if contacts_cache is not None and cles_sqlite:
        contacts_cache.annuler_reservation_envoi(cles_sqlite, date_jour=date_jour)

    if statut_envoi == "PERMANENT_ERROR":
        return "PERMANENT_ERROR"

    logger.error(f"Échec temporaire envoi AWS après {MAX_RETRIES_AWS} essais | canal={canal} | dossier={dossier_clean}")
    return "TRANSIENT_ERROR"


def traiter_pdf(
    chemin,
    config,
    anti_doublon,
    session,
    file_attente=None,
    heures_calmes=None,
    maintenant=None,
    contacts_cache: ContactsCache | None = None,
) -> bool:
    nom_fichier = os.path.basename(chemin)

    if not attendre_stabilite_pdf(chemin):
        return False

    try:
        infos = analyser_pdf_enrichi(chemin, config)
    except Exception as exc:
        logger.error(f"Erreur lecture PDF '{nom_fichier}' : {exc}")
        return False

    tel = infos.get("tel")
    prenom = infos.get("prenom") or "Patient"
    dossier = infos.get("dossier_ref") or "BILAN"
    url_portail = infos.get("url_portail") or ""
    nip = infos.get("nip") or ""
    idp = infos.get("idp") or ""
    nom = infos.get("nom") or ""

    # Fallback hybride : si le PDF ne contient aucun mobile, résoudre via le cache SQLite alimenté par l'extension Chrome
    if not tel and contacts_cache is not None:
        contact = contacts_cache.resoudre_contact(idp=idp, nip=nip, nom=nom, prenom=prenom)
        if contact:
            tel = telephone_vers_meta_digits(contact["phone_e164"])
            idp = idp or contact.get("idp", "")
            nip = nip or contact.get("nip", "")
            if dossier == "BILAN":
                dossier = idp or nip or "BILAN"
            if prenom == "Patient":
                prenom = formater_prenom_affichage(contact.get("prenom", ""), contact.get("nom_normalise", ""))
            logger.info(
                f"Mobile résolu via cache local ({contact['match_by']}) | "
                f"fichier={nom_fichier} | dossier={dossier} | tel=***{tel[-4:]}"
            )
        else:
            logger.warning(
                f"Mobile patient introuvable (ni dans le PDF, ni dans le cache local) : {nom_fichier} "
                f"[idp={idp or '-'}, nip={nip or '-'}] — ignoré sans consommer de crédit."
            )
            return True

    if not tel:
        logger.info(f"Ignoré (aucun mobile patient trouvé) : {nom_fichier}")
        return True

    statut = dispatcher_notification(
        tel=tel,
        prenom=prenom,
        dossier=dossier,
        url_portail=url_portail,
        config=config,
        anti_doublon=anti_doublon,
        session=session,
        contacts_cache=contacts_cache,
        idp=idp,
        nip=nip,
        canal="pdf",
        file_attente=file_attente,
        heures_calmes=heures_calmes,
        maintenant=maintenant,
    )

    if statut in ("OK", "DUPLICATE", "QUEUED", "PERMANENT_ERROR"):
        return True
    return False


def lister_pdfs_scandir(dossier_racine: str) -> tuple[bool, dict[str, float]]:
    """
    Parcours rapide via os.scandir.
    Retourne (accessible, {chemin_pdf: mtime}) afin de distinguer une coupure UNC
    d'un dossier vide et d'éviter de purger etat_fichiers en cas de perte réseau.
    """
    if not dossier_racine or not os.path.isdir(dossier_racine):
        return False, {}

    fichiers_pdf = {}
    pile_dossiers = [dossier_racine]

    while pile_dossiers:
        courant = pile_dossiers.pop()
        try:
            with os.scandir(courant) as entrees:
                for entree in entrees:
                    try:
                        if entree.is_dir(follow_symlinks=False):
                            pile_dossiers.append(entree.path)
                        elif entree.is_file(follow_symlinks=False) and entree.name.lower().endswith(".pdf"):
                            fichiers_pdf[entree.path] = entree.stat(follow_symlinks=False).st_mtime
                    except OSError:
                        continue
        except OSError:
            if courant == dossier_racine:
                return False, {}
            continue

    return True, fichiers_pdf


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)

    # Mode « Diagnostiquer Pharmakode » (exécuté AVANT le mutex pour cohabiter avec le service SYSTEM)
    if "--diagnostic" in args or "-d" in args:
        rc = lancer_interface_diagnostic(
            config_path=CONFIG_PATH,
            base_dir=BASE_DIR,
            history_path=HISTORY_PATH,
            queue_path=QUEUE_PATH,
            log_path=LOG_PATH,
            icon_path=ICON_PATH,
        )
        sys.exit(rc)

    if "--diagnostic-cli" in args:
        rapport = executer_diagnostic(
            config_path=CONFIG_PATH,
            base_dir=BASE_DIR,
            history_path=HISTORY_PATH,
            queue_path=QUEUE_PATH,
            log_path=LOG_PATH,
        )
        print(formater_rapport_texte(rapport))
        sys.exit(0 if rapport["statut_global"] == "OK" else 1)

    _mutex = verrou_instance_unique()
    config = charger_config()
    config_mtime = os.path.getmtime(CONFIG_PATH) if os.path.exists(CONFIG_PATH) else 0.0
    labo_cfg = config["LABORATOIRE"]

    dossier_export = labo_cfg["dossier_export"].strip()
    preparer_dossier_export(dossier_export)

    anti_doublon = GestionnaireAntiDoublon(
        HISTORY_PATH, fenetre_heures=labo_cfg.get("anti_doublon_heures", 24), logger=logger
    )
    heures_calmes = ReglagesHeuresCalmes.depuis_config(labo_cfg)
    delai_tampon_sec = _lire_delai_tampon(labo_cfg)
    file_attente = FileAttenteNocturne(QUEUE_PATH, logger=logger)
    contacts_cache = ContactsCache(CACHE_DB_PATH, logger=logger)
    contacts_cache.purger_donnees_expirees()
    prochaine_purge_cache = time.monotonic() + CACHE_PURGE_INTERVAL_SEC
    session_http = requests.Session()
    session_bridge = requests.Session()

    # Référence mutable partagée avec le thread du pont HTTP local pour supporter le rechargement à chaud
    runtime_state = {"config": config, "heures_calmes": heures_calmes}

    def _on_extension_validated(evt: dict) -> str:
        return dispatcher_notification(
            tel=evt["phone_e164"],
            prenom=evt.get("prenom") or "Patient",
            dossier=evt.get("idp") or evt.get("nip") or "BILAN",
            url_portail=evt.get("url_portail") or "",
            config=runtime_state["config"],
            anti_doublon=anti_doublon,
            session=session_bridge,
            contacts_cache=contacts_cache,
            idp=evt.get("idp") or "",
            nip=evt.get("nip") or "",
            canal="extension",
            file_attente=file_attente,
            heures_calmes=runtime_state["heures_calmes"],
        )

    def _lire_params_pont(cfg) -> tuple[bool, str, int, str]:
        p = cfg["PONT_LOCAL"] if cfg.has_section("PONT_LOCAL") else {}
        en = str(p.get("enabled", "true")).strip().lower() not in (
            "0", "false", "no", "non", "off"
        )
        h = str(p.get("host", DEFAULT_BRIDGE_HOST)).strip() or DEFAULT_BRIDGE_HOST
        try:
            pt = int(str(p.get("port", DEFAULT_BRIDGE_PORT)).strip())
        except ValueError:
            pt = DEFAULT_BRIDGE_PORT
        k = str(p.get("local_key", "")).strip()
        return en, h, pt, k

    local_bridge: LocalBridgeServer | None = None
    pont_enabled, bridge_host, bridge_port, _ = _lire_params_pont(config)
    if pont_enabled:
        local_key = assurer_cle_locale(config, CONFIG_PATH, logger=logger)
        if os.path.exists(CONFIG_PATH):
            config_mtime = os.path.getmtime(CONFIG_PATH)
        local_bridge = LocalBridgeServer(
            cache=contacts_cache,
            local_key=local_key,
            host=bridge_host,
            port=bridge_port,
            on_validated=_on_extension_validated,
            logger=logger,
        )
        local_bridge.start()

    seuil_demarrage = time.time() - FENETRE_RATTRAPAGE_DEMARRAGE_SEC
    accessible, init_pdfs = lister_pdfs_scandir(dossier_export)
    dossier_initialise = accessible
    dossier_etait_inaccessible = not accessible

    etat_fichiers = {
        chemin: mtime for chemin, mtime in init_pdfs.items() if mtime < seuil_demarrage
    }
    echecs_par_fichier = {}

    logger.info(
        f"Agent Pharmakode v{AGENT_VERSION} démarré | labo_id={labo_cfg['labo_id']} | "
        f"labo_nom={labo_cfg['labo_nom']} | dossier={dossier_export}"
    )

    # Heartbeat initial au démarrage (puis toutes les 4h, ou retry après 15 min si échec initial)
    hb_ok = envoyer_heartbeat(session_http, config, heures_calmes=heures_calmes)
    prochain_heartbeat = time.monotonic() + (
        HEARTBEAT_INTERVAL_SEC if hb_ok else HEARTBEAT_RETRY_SEC
    )
    prochaine_verif_maj = time.monotonic() + UPDATE_INITIAL_DELAY_SEC

    try:
        while True:
            try:
                # Rechargement à chaud si config.ini est modifié sur le disque
                try:
                    mtime_actuel = os.path.getmtime(CONFIG_PATH)
                    if mtime_actuel != config_mtime:
                        config_mtime = mtime_actuel
                        config = charger_config()
                        labo_cfg = config["LABORATOIRE"]
                        heures_calmes = ReglagesHeuresCalmes.depuis_config(labo_cfg)
                        delai_tampon_sec = _lire_delai_tampon(labo_cfg)
                        runtime_state["config"] = config
                        runtime_state["heures_calmes"] = heures_calmes
                        new_enabled, new_host, new_port, nouvelle_cle = _lire_params_pont(config)
                        if not new_enabled and local_bridge is not None:
                            local_bridge.stop()
                            local_bridge = None
                            logger.info("[PONT_LOCAL] Pont HTTP arrêté suite au rechargement de config.ini.")
                        elif new_enabled:
                            cle_eff = nouvelle_cle or assurer_cle_locale(config, CONFIG_PATH, logger=logger)
                            if os.path.exists(CONFIG_PATH):
                                config_mtime = os.path.getmtime(CONFIG_PATH)
                            if (
                                local_bridge is None
                                or local_bridge.host != new_host
                                or local_bridge.port != new_port
                            ):
                                if local_bridge is not None:
                                    local_bridge.stop()
                                local_bridge = LocalBridgeServer(
                                    cache=contacts_cache,
                                    local_key=cle_eff,
                                    host=new_host,
                                    port=new_port,
                                    on_validated=_on_extension_validated,
                                    logger=logger,
                                )
                                local_bridge.start()
                            else:
                                local_bridge.local_key = cle_eff
                        nouveau_dossier = labo_cfg["dossier_export"].strip()
                        if nouveau_dossier != dossier_export:
                            dossier_export = nouveau_dossier
                            preparer_dossier_export(dossier_export)
                        logger.info(
                            f"Configuration rechargée à chaud | labo_id={labo_cfg['labo_id']} | dossier={dossier_export}"
                        )
                        if envoyer_heartbeat(session_http, config, heures_calmes=heures_calmes):
                            prochain_heartbeat = time.monotonic() + HEARTBEAT_INTERVAL_SEC
                except OSError:
                    pass

                now_mono = time.monotonic()
                if now_mono >= prochaine_purge_cache:
                    prochaine_purge_cache = now_mono + CACHE_PURGE_INTERVAL_SEC
                    contacts_cache.purger_donnees_expirees()

                if now_mono >= prochain_heartbeat:
                    hb_ok = envoyer_heartbeat(session_http, config, heures_calmes=heures_calmes)
                    prochain_heartbeat = now_mono + (
                        HEARTBEAT_INTERVAL_SEC if hb_ok else HEARTBEAT_RETRY_SEC
                    )

                # Vérification quotidienne d'auto-mise à jour silencieuse (uniquement en mode .exe compilé)
                if now_mono >= prochaine_verif_maj:
                    prochaine_verif_maj = now_mono + UPDATE_CHECK_INTERVAL_SEC
                    auto_upd_on = str(labo_cfg.get("auto_update", "true")).strip().lower() not in (
                        "0", "false", "no", "non", "off"
                    )
                    manifest_url = str(
                        labo_cfg.get("update_manifest_url", DEFAULT_UPDATE_MANIFEST_URL)
                    ).strip()
                    maj_statut = verifier_et_appliquer_mise_a_jour(
                        session=session_http,
                        manifest_url=manifest_url,
                        current_version=AGENT_VERSION,
                        auto_update_enabled=auto_upd_on,
                        logger=logger,
                    )
                    if maj_statut == "UPDATE_LAUNCHED":
                        logger.info("Mise à jour silencieuse en cours — arrêt propre imminent.")
                        time.sleep(5.0)

                # Dépilement automatique de la file nocturne dès la sortie des heures calmes
                if len(file_attente) > 0 and not heures_calmes.est_actif_maintenant():
                    nb_depiles = file_attente.depiler_tous(
                        lambda p: envoyer_vers_lambda(
                            session_http, config["API"], p, heures_calmes=heures_calmes
                        ),
                        anti_doublon,
                    )
                    if nb_depiles > 0:
                        logger.info(f"Reprise matinale : {nb_depiles} notification(s) nocturne(s) envoyée(s).")

                accessible, actuels = lister_pdfs_scandir(dossier_export)
                if not accessible:
                    if not dossier_etait_inaccessible:
                        logger.warning(
                            f"Dossier d'export inaccessible (coupure réseau/UNC ?) : {dossier_export}"
                        )
                        dossier_etait_inaccessible = True
                    time.sleep(3.0)
                    continue

                if dossier_etait_inaccessible:
                    logger.info(f"Dossier d'export de nouveau accessible : {dossier_export}")
                    dossier_etait_inaccessible = False

                if not dossier_initialise:
                    # Premier accès réussi après démarrage hors-ligne : ignorer les vieux PDF
                    for chemin, mtime in actuels.items():
                        if mtime < seuil_demarrage:
                            etat_fichiers[chemin] = mtime
                    dossier_initialise = True

                # Purge mémoire des fichiers supprimés/archivés (évite toute fuite mémoire 24/7)
                for chemin_obsolete in [c for c in etat_fichiers if c not in actuels]:
                    etat_fichiers.pop(chemin_obsolete, None)
                for cle_obsolete in [k for k in echecs_par_fichier if k[0] not in actuels]:
                    echecs_par_fichier.pop(cle_obsolete, None)

                for chemin, mtime in actuels.items():
                    if etat_fichiers.get(chemin) != mtime:
                        if not pdf_pret_apres_tampon(mtime, delai_tampon_sec):
                            continue
                        cle_tentative = (chemin, mtime)
                        if echecs_par_fichier.get(cle_tentative, 0) >= MAX_RETRIES_FICHIER:
                            etat_fichiers[chemin] = mtime
                            echecs_par_fichier.pop(cle_tentative, None)
                            logger.error(f"Abandon après {MAX_RETRIES_FICHIER} échecs : {chemin}")
                            continue

                        if traiter_pdf(
                            chemin,
                            config,
                            anti_doublon,
                            session_http,
                            file_attente=file_attente,
                            heures_calmes=heures_calmes,
                            contacts_cache=contacts_cache,
                        ):
                            etat_fichiers[chemin] = mtime
                            echecs_par_fichier.pop(cle_tentative, None)
                        else:
                            echecs_par_fichier[cle_tentative] = (
                                echecs_par_fichier.get(cle_tentative, 0) + 1
                            )
            except Exception as exc:
                logger.exception(f"Erreur boucle principale : {exc}")

            time.sleep(1.5)
    finally:
        if local_bridge is not None:
            local_bridge.stop()
        contacts_cache.close()
        session_bridge.close()
        session_http.close()


if __name__ == "__main__":
    main()
