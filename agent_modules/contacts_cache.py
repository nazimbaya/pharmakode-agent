from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import sqlite3
import threading
import unicodedata

_CIVILITES = {
    "m",
    "mr",
    "mme",
    "mlle",
    "monsieur",
    "madame",
    "mademoiselle",
    "dr",
    "pr",
    "enfant",
    "enf",
    "bebe",
    "bb",
    "ep",
    "epouse",
    "vve",
    "veuve",
}


def normaliser_telephone_e164_dz(brut: str) -> str | None:
    """
    Normalise strictement un numéro mobile algérien vers le format E.164 `+213[567]XXXXXXXX`.
    Accepte : 05/06/07 XX XX XX XX, 00213..., +213..., +213 (0)..., 213...
    Rejette systématiquement les fixes (02x/03x/04x) et tout format invalide.
    """
    raw = str(brut or "").strip()
    if not raw:
        return None

    # Nettoyer "(0)" éventuel juste après 213 (ex: +213 (0) 555 12 34 56)
    cleaned = re.sub(r"^\+?0*213\s*\(\s*0\s*\)", "213", raw)
    digits = re.sub(r"\D", "", cleaned)
    if not digits:
        return None

    if digits.startswith("00213"):
        digits = digits[5:]
    elif digits.startswith("213"):
        digits = digits[3:]

    if digits.startswith("0") and len(digits) == 10:
        digits = digits[1:]

    if len(digits) == 9 and digits[0] in ("5", "6", "7"):
        return f"+213{digits}"
    return None


def telephone_vers_meta_digits(phone_e164: str) -> str:
    """Convertit '+213555123456' vers '213555123456' (format attendu par l'agent et Meta)."""
    norm = normaliser_telephone_e164_dz(phone_e164)
    return norm[1:] if norm else ""


def normaliser_identifiant(val: str) -> str:
    """Normalise un NIP ou un IDP / N° de dossier (majuscules, espaces supprimés)."""
    s = str(val or "").strip().upper()
    s = re.sub(r"\s+", "", s)
    return s[:64]


def normaliser_nom(val: str) -> str:
    """Normalise un nom ou prénom pour le rapprochement (sans accents, sans civilités, majuscules)."""
    s = str(val or "").strip()
    if not s:
        return ""
    decomposed = unicodedata.normalize("NFKD", s)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    ascii_only = re.sub(r"['’`]+", "", ascii_only)
    ascii_only = re.sub(r"[^A-Za-z0-9\s]", " ", ascii_only)
    tokens = [
        tok.upper()
        for tok in ascii_only.split()
        if tok and tok.lower() not in _CIVILITES
    ]
    return " ".join(tokens)[:120]


def formater_prenom_affichage(prenom: str, nom: str = "") -> str:
    """Retourne un prénom propre pour la salutation WhatsApp."""
    p = str(prenom or "").strip()
    if p:
        mots = [m for m in re.split(r"\s+", p) if m.strip(".,").lower() not in _CIVILITES]
        if mots:
            return " ".join(w.capitalize() for w in mots)[:80]
    n = str(nom or "").strip()
    if n:
        mots = [m for m in re.split(r"\s+", n) if m.strip(".,").lower() not in _CIVILITES]
        if mots:
            return mots[0].capitalize()[:80]
    return "Patient"


class ContactsCache:
    """
    Cache SQLite 100 % local (Loi 18-07 : AUCUNE donnée médicale ni résultat biologique)
    contenant :
      - `patient_contacts_cache` : correspondance NIP / IDP / Nom+Prénom <-> mobile +213...
      - `sent_notifications` : anti-doublon atomique partagé entre l'extension et le flux PDF.
    """

    def __init__(self, db_path: str, logger=None):
        self.db_path = db_path
        self.logger = logger
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._initialiser_schema()

    def _initialiser_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS patient_contacts_cache (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    nip TEXT NOT NULL DEFAULT '',
                    idp TEXT NOT NULL DEFAULT '',
                    nom_normalise TEXT NOT NULL DEFAULT '',
                    prenom TEXT NOT NULL DEFAULT '',
                    prenom_normalise TEXT NOT NULL DEFAULT '',
                    phone_e164 TEXT NOT NULL,
                    source_sil TEXT NOT NULL DEFAULT 'generic',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_pcc_nip ON patient_contacts_cache(nip);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_pcc_idp ON patient_contacts_cache(idp);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_pcc_nom ON patient_contacts_cache(nom_normalise);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_pcc_updated ON patient_contacts_cache(updated_at);")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sent_notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cle_dossier TEXT NOT NULL,
                    date_jour TEXT NOT NULL,
                    canal_declencheur TEXT NOT NULL DEFAULT 'pdf',
                    sent_at TEXT NOT NULL,
                    UNIQUE(cle_dossier, date_jour)
                );
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_sent_cle_date ON sent_notifications(cle_dossier, date_jour);"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def count_contacts(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM patient_contacts_cache").fetchone()
            return int(row["cnt"]) if row else 0

    def upsert_contact(
        self,
        phone: str,
        nip: str = "",
        idp: str = "",
        nom: str = "",
        prenom: str = "",
        source_sil: str = "generic",
        now_iso: str | None = None,
    ) -> dict | None:
        """
        Normalise le numéro mobile algérien et insère ou met à jour le contact dans SQLite.
        Retourne le dict sauvegardé, ou None si le numéro n'est pas un mobile algérien valide.
        """
        phone_e164 = normaliser_telephone_e164_dz(phone)
        if not phone_e164:
            return None

        nip_n = normaliser_identifiant(nip)
        idp_n = normaliser_identifiant(idp)
        nom_n = normaliser_nom(nom)
        prenom_raw = str(prenom or "").strip()[:80]
        prenom_n = normaliser_nom(prenom_raw)
        source_clean = str(source_sil or "generic").strip()[:40] or "generic"
        ts = now_iso or datetime.now(timezone.utc).isoformat()

        if not any((nip_n, idp_n, nom_n)):
            return None

        with self._lock:
            cur = self._conn.cursor()
            existing = None

            if idp_n:
                existing = cur.execute(
                    "SELECT * FROM patient_contacts_cache WHERE idp = ? ORDER BY updated_at DESC LIMIT 1",
                    (idp_n,),
                ).fetchone()

            if existing is None and nip_n:
                existing = cur.execute(
                    "SELECT * FROM patient_contacts_cache WHERE nip = ? ORDER BY updated_at DESC LIMIT 1",
                    (nip_n,),
                ).fetchone()

            if existing is None and nom_n and prenom_n:
                existing = cur.execute(
                    """
                    SELECT * FROM patient_contacts_cache
                    WHERE nom_normalise = ? AND prenom_normalise = ? AND phone_e164 = ?
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (nom_n, prenom_n, phone_e164),
                ).fetchone()

            if existing is not None:
                merged_nip = nip_n or str(existing["nip"] or "")
                merged_idp = idp_n or str(existing["idp"] or "")
                merged_nom = nom_n or str(existing["nom_normalise"] or "")
                merged_prenom = prenom_raw or str(existing["prenom"] or "")
                merged_prenom_n = prenom_n or str(existing["prenom_normalise"] or "")
                cur.execute(
                    """
                    UPDATE patient_contacts_cache
                    SET nip = ?, idp = ?, nom_normalise = ?, prenom = ?, prenom_normalise = ?,
                        phone_e164 = ?, source_sil = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        merged_nip,
                        merged_idp,
                        merged_nom,
                        merged_prenom,
                        merged_prenom_n,
                        phone_e164,
                        source_clean,
                        ts,
                        existing["id"],
                    ),
                )
                self._conn.commit()
                return {
                    "id": int(existing["id"]),
                    "nip": merged_nip,
                    "idp": merged_idp,
                    "nom_normalise": merged_nom,
                    "prenom": merged_prenom,
                    "phone_e164": phone_e164,
                    "source_sil": source_clean,
                    "updated_at": ts,
                    "action": "updated",
                }

            cur.execute(
                """
                INSERT INTO patient_contacts_cache
                    (nip, idp, nom_normalise, prenom, prenom_normalise, phone_e164, source_sil, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (nip_n, idp_n, nom_n, prenom_raw, prenom_n, phone_e164, source_clean, ts, ts),
            )
            row_id = cur.lastrowid
            self._conn.commit()
            return {
                "id": int(row_id),
                "nip": nip_n,
                "idp": idp_n,
                "nom_normalise": nom_n,
                "prenom": prenom_raw,
                "phone_e164": phone_e164,
                "source_sil": source_clean,
                "updated_at": ts,
                "action": "inserted",
            }

    def resoudre_contact(
        self,
        idp: str = "",
        nip: str = "",
        nom: str = "",
        prenom: str = "",
        fenetre_nom_jours: int = 7,
        now_utc: datetime | None = None,
    ) -> dict | None:
        """
        Résout le téléphone patient par ordre strict de priorité :
          1. Correspondance exacte sur `idp` (dossier du jour)
          2. Correspondance exacte sur `nip` (identifiant permanent)
          3. Fallback sur `nom_normalise + prenom_normalise` uniquement si UN SEUL numéro
             correspond sur les `fenetre_nom_jours` derniers jours (zéro risque d'homonyme).
        """
        idp_n = normaliser_identifiant(idp)
        nip_n = normaliser_identifiant(nip)
        nom_n = normaliser_nom(nom)
        prenom_n = normaliser_nom(prenom)

        with self._lock:
            cur = self._conn.cursor()

            if idp_n:
                row = cur.execute(
                    "SELECT * FROM patient_contacts_cache WHERE idp = ? ORDER BY updated_at DESC LIMIT 1",
                    (idp_n,),
                ).fetchone()
                if row:
                    return self._row_to_result(row, "idp")

            if nip_n:
                row = cur.execute(
                    "SELECT * FROM patient_contacts_cache WHERE nip = ? ORDER BY updated_at DESC LIMIT 1",
                    (nip_n,),
                ).fetchone()
                if row:
                    return self._row_to_result(row, "nip")

            if nom_n and prenom_n:
                ref = now_utc or datetime.now(timezone.utc)
                cutoff = (ref - timedelta(days=max(1, int(fenetre_nom_jours)))).isoformat()
                rows = cur.execute(
                    """
                    SELECT * FROM patient_contacts_cache
                    WHERE nom_normalise = ? AND prenom_normalise = ? AND updated_at >= ?
                    ORDER BY updated_at DESC
                    """,
                    (nom_n, prenom_n, cutoff),
                ).fetchall()
                distinct_phones = {str(r["phone_e164"]) for r in rows if r["phone_e164"]}
                if len(distinct_phones) == 1 and rows:
                    return self._row_to_result(rows[0], "nom_prenom")
                if len(distinct_phones) > 1 and self.logger:
                    self.logger.warning(
                        f"Homonymie détectée ({len(distinct_phones)} numéros distincts) pour "
                        f"{nom_n} {prenom_n} — envoi annulé par sécurité."
                    )

        return None

    @staticmethod
    def _row_to_result(row: sqlite3.Row, match_by: str) -> dict:
        return {
            "nip": str(row["nip"] or ""),
            "idp": str(row["idp"] or ""),
            "nom_normalise": str(row["nom_normalise"] or ""),
            "prenom": str(row["prenom"] or ""),
            "phone_e164": str(row["phone_e164"]),
            "source_sil": str(row["source_sil"] or ""),
            "match_by": match_by,
        }

    # ==================== ANTI-DOUBLON STRICT (sent_notifications) ====================

    @staticmethod
    def construire_cles_dedup(idp: str = "", nip: str = "", dossier_ref: str = "") -> list[str]:
        """
        Construit les clés canoniques d'anti-doublon journalier.
        Si un événement extension connaît (idp, nip) et qu'un PDF connaît idp ou nip,
        les deux partagent au moins une clé commune et bloquent tout double envoi.
        """
        cles: list[str] = []
        idp_n = normaliser_identifiant(idp)
        nip_n = normaliser_identifiant(nip)
        dos_n = normaliser_identifiant(dossier_ref)

        if idp_n:
            cles.append(f"IDP:{idp_n}")
        if dos_n and dos_n != "BILAN" and f"IDP:{dos_n}" not in cles:
            cles.append(f"IDP:{dos_n}")
        if nip_n:
            cles.append(f"NIP:{nip_n}")
        return cles

    def est_deja_envoye_aujourdhui(self, cles: list[str], date_jour: str | None = None) -> bool:
        if not cles:
            return False
        jour = date_jour or datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            placeholders = ",".join("?" for _ in cles)
            row = self._conn.execute(
                f"SELECT 1 FROM sent_notifications WHERE date_jour = ? AND cle_dossier IN ({placeholders}) LIMIT 1",
                [jour, *cles],
            ).fetchone()
            return row is not None

    def reserver_envoi_unique(
        self,
        cles: list[str],
        canal: str = "pdf",
        date_jour: str | None = None,
    ) -> bool:
        """
        Réserve atomiquement l'envoi du jour pour toutes les clés de ce dossier (`IDP:...`, `NIP:...`).
        Retourne True si aucune clé n'avait encore été envoyée aujourd'hui, False si doublon.
        """
        if not cles:
            return True
        jour = date_jour or datetime.now().strftime("%Y-%m-%d")
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self._conn.cursor()
            placeholders = ",".join("?" for _ in cles)
            dup = cur.execute(
                f"SELECT 1 FROM sent_notifications WHERE date_jour = ? AND cle_dossier IN ({placeholders}) LIMIT 1",
                [jour, *cles],
            ).fetchone()
            if dup is not None:
                return False
            try:
                for cle in cles:
                    cur.execute(
                        """
                        INSERT INTO sent_notifications (cle_dossier, date_jour, canal_declencheur, sent_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (cle, jour, str(canal or "pdf")[:24], now_iso),
                    )
                self._conn.commit()
                return True
            except sqlite3.IntegrityError:
                self._conn.rollback()
                return False

    def annuler_reservation_envoi(self, cles: list[str], date_jour: str | None = None) -> None:
        """Annule la réservation si l'envoi AWS échoue temporairement afin de permettre un retry."""
        if not cles:
            return
        jour = date_jour or datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            placeholders = ",".join("?" for _ in cles)
            self._conn.execute(
                f"DELETE FROM sent_notifications WHERE date_jour = ? AND cle_dossier IN ({placeholders})",
                [jour, *cles],
            )
            self._conn.commit()

    def purger_donnees_expirees(
        self,
        retention_contacts_jours: int = 90,
        retention_envois_jours: int = 30,
        now_utc: datetime | None = None,
    ) -> dict[str, int]:
        """
        Purge automatique conforme Loi 18-07 :
          - Supprime les contacts non mis à jour depuis plus de `retention_contacts_jours` (90 j par défaut).
          - Supprime les clés anti-doublon de plus de `retention_envois_jours` (30 j par défaut).
        """
        ref = now_utc or datetime.now(timezone.utc)
        cutoff_contacts = (ref - timedelta(days=max(1, int(retention_contacts_jours)))).isoformat()
        cutoff_envois = (ref - timedelta(days=max(1, int(retention_envois_jours)))).strftime("%Y-%m-%d")

        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "DELETE FROM patient_contacts_cache WHERE updated_at < ?",
                (cutoff_contacts,),
            )
            purged_contacts = int(cur.rowcount or 0)
            cur.execute(
                "DELETE FROM sent_notifications WHERE date_jour < ?",
                (cutoff_envois,),
            )
            purged_envois = int(cur.rowcount or 0)
            self._conn.commit()

        if self.logger and (purged_contacts > 0 or purged_envois > 0):
            self.logger.info(
                f"[LOI 18-07] Purge SQLite locale : {purged_contacts} contact(s) > {retention_contacts_jours}j, "
                f"{purged_envois} historique(s) > {retention_envois_jours}j supprimé(s)."
            )
        return {
            "contacts_purges": purged_contacts,
            "envois_purges": purged_envois,
        }
