import configparser
import json
import os
import secrets
import time


def build_config_defaults(base_dir: str) -> dict:
    """Retourne les valeurs par défaut rétrocompatibles de config.ini."""
    return {
        "API": {
            "lambda_url": "https://fzajtajg4baxxmdxumk6xvaxqm0vvvga.lambda-url.eu-north-1.on.aws/",
            "api_secret": "phk_mvp_2026",
        },
        "LABORATOIRE": {
            "labo_id": "A_CONFIGURER",
            "labo_nom": "AUTO",
            "dossier_export": os.path.join(base_dir, "Exports_SIL"),
            "url_portail_defaut": "",
            "tels_labo_ignorer": "",
            "anti_doublon_heures": "24",
            "delai_tampon_secondes": "0",
            "heures_calmes_actives": "false",
            "heure_calme_debut": "21:00",
            "heure_calme_fin": "07:30",
            "auto_update": "true",
            "update_manifest_url": "https://pharmakode.dz/agent/version.json",
        },
        "EXTRACTION_SIL": {
            "regex_dossier": r"(?:N[\xB0o]?\s*)?(?:Dossier|Demande|R[\xE9e]f|Ref|Bilan|Code|ID)\s*(?:N[\xB0o]\s*)?[:#\xB0-]?\s*([A-Z0-9/_-]{3,})",
            "regex_patient": r"(?:Patient|Nom\s*(?:&|et)?\s*Pr[\xE9e]nom|Nom|B[\xE9e]n[\xE9e]ficiaire)\s*[:#-]?\s*([A-Za-z\xC0-\xFF.'-]+(?:[^\S\r\n]+[A-Za-z\xC0-\xFF.'-]+)*)",
        },
        "PONT_LOCAL": {
            "enabled": "true",
            "host": "127.0.0.1",
            "port": "17420",
            "local_key": "",
        },
    }


def sauvegarder_config(config: configparser.ConfigParser, config_path: str, logger=None) -> bool:
    """Écriture atomique de config.ini pour éviter toute corruption en cas de coupure secteur."""
    tmp_path = f"{config_path}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            config.write(f)
        os.replace(tmp_path, config_path)
        return True
    except Exception as exc:
        if logger:
            logger.warning(f"Impossible de mettre à jour config.ini : {exc}")
        return False


def assurer_cle_locale(config: configparser.ConfigParser, config_path: str | None = None, logger=None) -> str:
    """Garantit la présence d'une clé locale forte X-Pharmakode-Local-Key dans [PONT_LOCAL]."""
    if "PONT_LOCAL" not in config:
        config["PONT_LOCAL"] = {
            "enabled": "true",
            "host": "127.0.0.1",
            "port": "17420",
            "local_key": "",
        }
    cle = config["PONT_LOCAL"].get("local_key", "").strip()
    if not cle:
        cle = f"phk_loc_{secrets.token_hex(16)}"
        config["PONT_LOCAL"]["local_key"] = cle
        if config_path:
            sauvegarder_config(config, config_path, logger=logger)
    return cle


def charger_config(config_path: str, base_dir: str, logger=None) -> configparser.ConfigParser:
    """Charge config.ini avec repli automatique sur les valeurs par défaut (sans KeyError)."""
    config = configparser.ConfigParser(interpolation=None)
    config.read_dict(build_config_defaults(base_dir))

    if not os.path.exists(config_path):
        assurer_cle_locale(config, config_path=None, logger=logger)
        sauvegarder_config(config, config_path, logger=logger)
    else:
        config.read(config_path, encoding="utf-8-sig")
        assurer_cle_locale(config, config_path=config_path, logger=logger)

    return config


class GestionnaireAntiDoublon:
    """Anti-doublon local persistant (sent_history.json) à écriture atomique."""

    def __init__(self, chemin_fichier: str, fenetre_heures=24, logger=None):
        self.chemin = chemin_fichier
        self.logger = logger
        try:
            heures = int(fenetre_heures)
        except (TypeError, ValueError):
            heures = 24
        self.fenetre_sec = max(1, heures) * 3600
        self.retention_sec = max(7 * 86400, self.fenetre_sec)
        self.historique = self._charger()

    def _charger(self) -> dict:
        if not os.path.exists(self.chemin):
            return {}
        try:
            with open(self.chemin, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _sauvegarder(self) -> None:
        maintenant = time.time()
        self.historique = {
            k: ts
            for k, ts in self.historique.items()
            if isinstance(ts, (int, float)) and (maintenant - ts) < self.retention_sec
        }
        tmp_path = f"{self.chemin}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.historique, f, indent=2)
            os.replace(tmp_path, self.chemin)
        except Exception as exc:
            if self.logger:
                self.logger.error(f"Erreur sauvegarde historique : {exc}")

    def est_doublon(self, cle: str) -> bool:
        ts = self.historique.get(cle)
        return bool(isinstance(ts, (int, float)) and (time.time() - ts) < self.fenetre_sec)

    def marquer_envoye(self, cle: str) -> None:
        self.historique[cle] = time.time()
        self._sauvegarder()
