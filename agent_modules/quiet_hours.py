from __future__ import annotations

from datetime import datetime
import json
import os
import re
import time

HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_QUIET_START = "21:00"
DEFAULT_QUIET_END = "07:30"
MAX_QUEUE_AGE_SEC = 48 * 3600  # Ne jamais envoyer un bilan oublié de plus de 48h


def parse_hhmm_minutes(raw: str, default_str: str) -> int:
    val = str(raw or "").strip()
    m = HHMM_RE.match(val) or HHMM_RE.match(default_str)
    if not m:
        return 0
    return int(m.group(1)) * 60 + int(m.group(2))


def est_heure_calme(
    now: datetime | None = None,
    actif: bool = False,
    debut: str = DEFAULT_QUIET_START,
    fin: str = DEFAULT_QUIET_END,
) -> bool:
    """
    Détermine si l'heure locale `now` se situe dans la plage d'heures calmes [debut, fin).
    Gère aussi bien les plages nocturnes traversant minuit (ex: 21:00 -> 07:30)
    que les plages intra-journée (ex: 12:30 -> 14:00).
    """
    if not actif:
        return False

    ref = now if now is not None else datetime.now()
    cur_min = ref.hour * 60 + ref.minute
    start_min = parse_hhmm_minutes(debut, DEFAULT_QUIET_START)
    end_min = parse_hhmm_minutes(fin, DEFAULT_QUIET_END)

    if start_min == end_min:
        return False
    if start_min < end_min:
        # Plage dans la même journée (ex: 12:00 -> 14:00)
        return start_min <= cur_min < end_min
    # Plage nocturne traversant minuit (ex: 21:00 -> 07:30)
    return cur_min >= start_min or cur_min < end_min


def _parse_bool(raw) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "oui", "on")


class ReglagesHeuresCalmes:
    """État en mémoire des heures calmes (initialisé depuis config.ini puis synchronisé via AWS Lambda)."""

    def __init__(
        self,
        actif: bool = False,
        debut: str = DEFAULT_QUIET_START,
        fin: str = DEFAULT_QUIET_END,
    ):
        self.actif = bool(actif)
        self.debut = debut if HHMM_RE.match(str(debut or "")) else DEFAULT_QUIET_START
        self.fin = fin if HHMM_RE.match(str(fin or "")) else DEFAULT_QUIET_END

    @classmethod
    def depuis_config(cls, labo_cfg) -> "ReglagesHeuresCalmes":
        if not labo_cfg:
            return cls()
        return cls(
            actif=_parse_bool(labo_cfg.get("heures_calmes_actives", "false")),
            debut=str(labo_cfg.get("heure_calme_debut", DEFAULT_QUIET_START)).strip(),
            fin=str(labo_cfg.get("heure_calme_fin", DEFAULT_QUIET_END)).strip(),
        )

    def appliquer_distant(self, remote_dict: dict | None, logger=None) -> bool:
        """Applique les réglages `quiet_hours` reçus depuis Lambda. Retourne True si changement."""
        if not isinstance(remote_dict, dict):
            return False
        new_actif = _parse_bool(remote_dict.get("actif", False))
        raw_deb = str(remote_dict.get("debut") or DEFAULT_QUIET_START).strip()
        raw_fin = str(remote_dict.get("fin") or DEFAULT_QUIET_END).strip()
        new_deb = raw_deb if HHMM_RE.match(raw_deb) else DEFAULT_QUIET_START
        new_fin = raw_fin if HHMM_RE.match(raw_fin) else DEFAULT_QUIET_END

        changed = (new_actif != self.actif) or (new_deb != self.debut) or (new_fin != self.fin)
        self.actif = new_actif
        self.debut = new_deb
        self.fin = new_fin
        if changed and logger:
            if self.actif:
                logger.info(f"Heures calmes activées ({self.debut}–{self.fin})")
            else:
                logger.info("Heures calmes désactivées (envoi immédiat 24h/24)")
        return changed

    def est_actif_maintenant(self, now: datetime | None = None) -> bool:
        return est_heure_calme(now=now, actif=self.actif, debut=self.debut, fin=self.fin)


class FileAttenteNocturne:
    """
    File d'attente locale persistante (`pending_queue.json`, 100 % locale Loi 18-07)
    stockant les notifications mises en pause pendant les heures calmes jusqu'à l'heure de reprise.
    """

    def __init__(self, chemin_fichier: str, max_age_sec: int = MAX_QUEUE_AGE_SEC, logger=None):
        self.chemin = chemin_fichier
        self.max_age_sec = max_age_sec
        self.logger = logger
        self.items: list[dict] = self._charger()

    def _charger(self) -> list[dict]:
        if not os.path.exists(self.chemin):
            return []
        try:
            with open(self.chemin, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return [x for x in data if isinstance(x, dict) and isinstance(x.get("payload"), dict)]
        except Exception as exc:
            if self.logger:
                self.logger.warning(f"Impossible de lire la file d'attente nocturne : {exc}")
        return []

    def _sauvegarder(self) -> None:
        maintenant = time.time()
        self.items = [
            it
            for it in self.items
            if isinstance(it.get("queued_at"), (int, float))
            and (maintenant - float(it["queued_at"])) < self.max_age_sec
        ]
        tmp_path = f"{self.chemin}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.items, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self.chemin)
        except Exception as exc:
            if self.logger:
                self.logger.error(f"Erreur sauvegarde file d'attente nocturne : {exc}")

    def __len__(self) -> int:
        return len(self.items)

    def ajouter(self, cle_dedup: str, payload: dict) -> bool:
        """Ajoute une notification en attente (dédupliquée par cle_dedup). Retourne True si ajoutée."""
        if any(it.get("cle_dedup") == cle_dedup for it in self.items):
            return False
        self.items.append(
            {
                "cle_dedup": cle_dedup,
                "queued_at": time.time(),
                "payload": dict(payload),
            }
        )
        self._sauvegarder()
        return True

    def depiler_tous(self, send_fn, anti_doublon, delai_entre_envois: float = 0.35) -> int:
        """
        Envoie toutes les notifications en attente dans l'ordre chronologique.
        Conserve en file uniquement les échecs réseau temporaires (`TRANSIENT_ERROR`).
        Retourne le nombre de notifications effectivement envoyées.
        """
        if not self.items:
            return 0

        maintenant = time.time()
        envoyes = 0
        restants: list[dict] = []

        for idx, entry in enumerate(self.items):
            queued_at = entry.get("queued_at", 0)
            if not isinstance(queued_at, (int, float)) or (maintenant - float(queued_at)) >= self.max_age_sec:
                if self.logger:
                    self.logger.info(f"Notification nocturne expirée (> 48h), ignorée : {entry.get('cle_dedup')}")
                continue

            cle_dedup = str(entry.get("cle_dedup") or "")
            payload = entry.get("payload") or {}
            if cle_dedup and anti_doublon.est_doublon(cle_dedup):
                continue

            statut = send_fn(payload)
            if statut == "OK":
                if cle_dedup:
                    anti_doublon.marquer_envoye(cle_dedup)
                envoyes += 1
                if self.logger:
                    dossier = payload.get("dossier_ref", "")
                    tel = str(payload.get("patient_tel", ""))
                    self.logger.info(
                        f"OK (file nocturne) | labo={payload.get('labo_id')} | dossier={dossier} | tel=***{tel[-4:]}"
                    )
                if delai_entre_envois > 0 and idx + 1 < len(self.items):
                    time.sleep(delai_entre_envois)
            elif statut == "PERMANENT_ERROR":
                continue
            else:
                # Erreur réseau temporaire : conserver dans la file pour la prochaine itération
                restants.append(entry)

        self.items = restants
        self._sauvegarder()
        return envoyes
