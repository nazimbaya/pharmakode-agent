from __future__ import annotations

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
from urllib.parse import urlparse

from agent_modules import AGENT_VERSION
from agent_modules.contacts_cache import (
    ContactsCache,
    formater_prenom_affichage,
    normaliser_telephone_e164_dz,
)

DEFAULT_BRIDGE_HOST = "127.0.0.1"
DEFAULT_BRIDGE_PORT = 17420
MAX_BODY_BYTES = 32 * 1024


def _cors_origin_for(origin: str) -> str:
    """Autorise proprement les extensions Chrome/Edge/Firefox et localhost."""
    val = str(origin or "").strip()
    if val.startswith(("chrome-extension://", "extension://", "moz-extension://", "http://127.0.0.1", "http://localhost")):
        return val
    return "*"


class LocalBridgeServer:
    """
    Mini-serveur HTTP local léger intégré à l'agent Windows (thread daemon).
    Expose :
      - GET  /local/health
      - POST /local/patients/capture
      - POST /local/events/validated
    Toutes les routes exigent le header `X-Pharmakode-Local-Key`.
    """

    def __init__(
        self,
        cache: ContactsCache,
        local_key: str,
        host: str = DEFAULT_BRIDGE_HOST,
        port: int = DEFAULT_BRIDGE_PORT,
        on_validated=None,
        logger=None,
    ):
        self.cache = cache
        self.local_key = str(local_key or "").strip()
        self.host = str(host or DEFAULT_BRIDGE_HOST).strip() or DEFAULT_BRIDGE_HOST
        self.port = int(port)
        self.on_validated = on_validated
        self.logger = logger
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def server_address(self) -> tuple[str, int]:
        if self._httpd is not None:
            addr = self._httpd.server_address
            return str(addr[0]), int(addr[1])
        return self.host, self.port

    def _build_cors_headers(self, origin: str = "", preflight: bool = False) -> dict[str, str]:
        headers = {
            "Access-Control-Allow-Origin": _cors_origin_for(origin),
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-Pharmakode-Local-Key",
            "Access-Control-Allow-Private-Network": "true",
        }
        if preflight:
            headers["Access-Control-Max-Age"] = "600"
        else:
            headers["Content-Type"] = "application/json; charset=utf-8"
            headers["Cache-Control"] = "no-store"
            headers["X-Content-Type-Options"] = "nosniff"
        return headers

    def handle_request(
        self,
        method: str,
        raw_path: str,
        headers: dict[str, str],
        body_bytes: bytes = b"",
    ) -> tuple[int, dict[str, str], dict | None]:
        """
        Routeur HTTP pur (utilisé par ThreadingHTTPServer et testable en mémoire sans socket).
        Retourne (status_code, response_headers, json_payload_or_none).
        """
        # Lecture insensible à la casse des en-têtes HTTP
        norm_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        origin = norm_headers.get("origin", "")
        meth = str(method or "").upper()
        path = urlparse(raw_path).path.rstrip("/")

        if meth == "OPTIONS":
            return 204, self._build_cors_headers(origin, preflight=True), None

        resp_headers = self._build_cors_headers(origin, preflight=False)

        if meth == "GET":
            if path != "/local/health":
                return 404, resp_headers, {"status": "error", "error": "Route introuvable."}
            if not self._is_authorized(norm_headers):
                return 401, resp_headers, {
                    "status": "error",
                    "error": "Clé locale X-Pharmakode-Local-Key invalide ou absente.",
                }
            return 200, resp_headers, {
                "status": "ok",
                "version": AGENT_VERSION,
                "cached_contacts_count": self.cache.count_contacts(),
            }

        if meth == "POST":
            if path not in ("/local/patients/capture", "/local/events/validated"):
                return 404, resp_headers, {"status": "error", "error": "Route introuvable."}
            if not self._is_authorized(norm_headers):
                return 401, resp_headers, {
                    "status": "error",
                    "error": "Clé locale X-Pharmakode-Local-Key invalide ou absente.",
                }
            if len(body_bytes) > MAX_BODY_BYTES:
                return 413, resp_headers, {"status": "error", "error": "Corps de requête trop volumineux."}
            try:
                body = json.loads((body_bytes or b"{}").decode("utf-8"))
            except Exception:
                return 400, resp_headers, {"status": "error", "error": "JSON invalide."}
            if not isinstance(body, dict):
                return 400, resp_headers, {"status": "error", "error": "Objet JSON attendu."}

            if path == "/local/patients/capture":
                status, payload = self._handle_capture_payload(body)
            else:
                status, payload = self._handle_validated_payload(body)
            return status, resp_headers, payload

        return 405, resp_headers, {"status": "error", "error": "Méthode non autorisée."}

    def _is_authorized(self, norm_headers: dict[str, str]) -> bool:
        provided = str(norm_headers.get("x-pharmakode-local-key") or "").strip()
        expected = self.local_key
        ok = bool(expected and provided and hmac.compare_digest(provided, expected))
        if not ok and self.logger:
            self.logger.warning(
                "[PONT_LOCAL] Requête refusée (HTTP 401) : la clé X-Pharmakode-Local-Key de l'extension "
                "ne correspond pas à [PONT_LOCAL] local_key dans config.ini."
            )
        return ok

    def _handle_capture_payload(self, body: dict) -> tuple[int, dict]:
        phone_raw = str(body.get("phone") or body.get("telephone") or "").strip()
        nip = str(body.get("nip") or "").strip()
        idp = str(body.get("idp") or body.get("dossier") or "").strip()
        nom = str(body.get("nom") or "").strip()
        prenom = str(body.get("prenom") or "").strip()
        source_sil = str(body.get("source_sil") or "generic").strip()

        phone_e164 = normaliser_telephone_e164_dz(phone_raw)
        if not phone_e164:
            return 400, {
                "status": "error",
                "error": "Numéro mobile algérien invalide (seuls 05/06/07 sont acceptés, fixes 02/03/04 rejetés).",
            }

        if not any((nip, idp, nom)):
            return 400, {
                "status": "error",
                "error": "Au moins un identifiant (nip, idp ou nom) est requis.",
            }

        saved = self.cache.upsert_contact(
            phone=phone_e164,
            nip=nip,
            idp=idp,
            nom=nom,
            prenom=prenom,
            source_sil=source_sil,
        )
        if not saved:
            return 400, {"status": "error", "error": "Impossible d'enregistrer ce contact."}

        if self.logger:
            self.logger.info(
                f"[PONT_LOCAL] Capture {saved['action']} | sil={saved['source_sil']} | "
                f"idp={saved['idp'] or '-'} | nip={saved['nip'] or '-'} | tel=***{phone_e164[-4:]}"
            )

        return 200, {
            "status": "ok",
            "action": saved["action"],
            "phone_e164": saved["phone_e164"],
            "cached_contacts_count": self.cache.count_contacts(),
        }

    def _handle_validated_payload(self, body: dict) -> tuple[int, dict]:
        # Si le SIL indique explicitement un impayé (payment_ok === false), ne pas notifier
        if "payment_ok" in body and body.get("payment_ok") is False:
            if self.logger:
                self.logger.info(
                    f"[PONT_LOCAL] Validation ignorée (payment_ok=false) | idp={body.get('idp', '')} | nip={body.get('nip', '')}"
                )
            return 200, {"status": "skipped", "reason": "payment_not_ok"}

        nip = str(body.get("nip") or "").strip()
        idp = str(body.get("idp") or body.get("dossier") or "").strip()
        nom = str(body.get("nom") or "").strip()
        prenom = str(body.get("prenom") or "").strip()
        url_portail = str(body.get("url_portail") or "").strip()

        direct_phone = normaliser_telephone_e164_dz(str(body.get("phone") or ""))
        contact = self.cache.resoudre_contact(idp=idp, nip=nip, nom=nom, prenom=prenom)
        phone_e164 = (contact["phone_e164"] if contact else None) or direct_phone

        if not phone_e164:
            if self.logger:
                self.logger.warning(
                    f"[PONT_LOCAL] Validation sans mobile en cache | idp={idp or '-'} | nip={nip or '-'} — aucun crédit consommé."
                )
            return 200, {"status": "not_found", "reason": "contact_not_in_cache"}

        resolved_idp = idp or (contact["idp"] if contact else "")
        resolved_nip = nip or (contact["nip"] if contact else "")
        resolved_prenom = formater_prenom_affichage(
            prenom or (contact["prenom"] if contact else ""),
            nom or (contact["nom_normalise"] if contact else ""),
        )

        if self.on_validated is None:
            return 200, {"status": "ok", "dispatched": False, "phone_e164": phone_e164}

        res_statut = self.on_validated(
            {
                "phone_e164": phone_e164,
                "idp": resolved_idp,
                "nip": resolved_nip,
                "prenom": resolved_prenom,
                "url_portail": url_portail,
                "canal": "extension",
                "match_by": contact["match_by"] if contact else "direct",
            }
        )
        return 200, {
            "status": "ok",
            "dispatch_status": res_statut,
            "match_by": contact["match_by"] if contact else "direct",
        }

    def start(self) -> bool:
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                # Silence stdout/stderr (agent --noconsole)
                pass

            def _dispatch(self, method: str) -> None:
                body_bytes = b""
                if method == "POST":
                    try:
                        length = int(self.headers.get("Content-Length") or "0")
                    except ValueError:
                        length = -1
                    if length < 0:
                        raw = json.dumps({"status": "error", "error": "Content-Length invalide."}).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    if length > MAX_BODY_BYTES:
                        raw = json.dumps({"status": "error", "error": "Corps de requête trop volumineux."}).encode("utf-8")
                        self.send_response(413)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    body_bytes = self.rfile.read(length) if length > 0 else b"{}"

                status, resp_headers, payload = bridge.handle_request(
                    method=method,
                    raw_path=self.path,
                    headers=dict(self.headers.items()),
                    body_bytes=body_bytes,
                )
                raw = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                for k, v in resp_headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def do_OPTIONS(self):
                self._dispatch("OPTIONS")

            def do_GET(self):
                self._dispatch("GET")

            def do_POST(self):
                self._dispatch("POST")

        class _DualStackHTTPServer(ThreadingHTTPServer):
            address_family = socket.AF_INET6
            allow_reuse_address = True

            def server_bind(self):
                try:
                    self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                except OSError:
                    pass
                super().server_bind()

        try:
            ThreadingHTTPServer.allow_reuse_address = True
            if self.host == "0.0.0.0" and socket.has_ipv6:
                try:
                    self._httpd = _DualStackHTTPServer(("::", self.port), Handler)
                except OSError:
                    self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
            else:
                self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        except OSError as exc:
            if self.logger:
                self.logger.error(
                    f"[PONT_LOCAL] Impossible d'écouter sur {self.host}:{self.port} ({exc}). "
                    "L'agent continue en mode surveillance PDF classique."
                )
            return False

        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.5},
            name="PharmakodeLocalBridge",
            daemon=True,
        )
        self._thread.start()
        if self.logger:
            addr, real_port = self.server_address
            self.logger.info(
                f"[PONT_LOCAL] Pont HTTP démarré sur http://{addr}:{real_port} "
                f"({self.cache.count_contacts()} contact(s) en cache SQLite)"
            )
        return True

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
