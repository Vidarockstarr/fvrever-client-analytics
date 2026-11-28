
import os
import json
import uuid
import urllib.request
import urllib.error
from urllib.parse import urlparse, parse_qs
from http.server import BaseHTTPRequestHandler

from api.auth import _valid


MAX_BODY_SIZE = 16384
ALLOWED_TYPES = {"info", "update", "warning", "maintenance"}


def _json(handler, status, data):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _supabase(path, method="GET", payload=None, prefer=None):
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    base_url = os.environ["SUPABASE_URL"].rstrip("/")
    url = base_url + "/rest/v1/" + path

    headers = {
        "apikey": key,
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
    }

    if prefer:
        headers["Prefer"] = prefer

    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    request = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method=method,
    )

    with urllib.request.urlopen(request, timeout=12) as response:
        return response.read()


def _read_body(handler):
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BODY_SIZE:
            return None

        raw = handler.rfile.read(length)
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def _valid_installation_id(value):
    try:
        return str(uuid.UUID(str(value))) == str(value).lower()
    except (ValueError, TypeError, AttributeError):
        return False


def _error(handler, error):
    if isinstance(error, urllib.error.HTTPError):
        _json(handler, 502, {
            "error": "Error consultando Supabase",
            "status": error.code,
        })
        return

    _json(handler, 502, {
        "error": "No se pudo completar la operación",
    })


class handler(BaseHTTPRequestHandler):

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            params = parse_qs(urlparse(self.path).query)
            installation_id = params.get("installation_id", [None])[0]

            # Administrative listing.
            if _valid(self):
                data = _supabase(
                    "announcements"
                    "?select=id,title,message,type,created_at"
                    "&order=created_at.desc"
                    "&limit=500",
                )

                _json(self, 200, {
                    "announcements": json.loads(data or b"[]")
                })
                return

            # Launcher listing.
            if not _valid_installation_id(installation_id):
                _json(self, 401, {"error": "Instalación no válida"})
                return

            announcements_data = _supabase(
                "announcements"
                "?select=id,title,message,type,created_at"
                "&order=created_at.desc"
                "&limit=100"
            )

            reads_data = _supabase(
                "announcement_reads"
                "?select=announcement_id"
                "&installation_id=eq." + installation_id
                "&limit=1000"
            )

            announcements = json.loads(announcements_data or b"[]")
            reads = json.loads(reads_data or b"[]")

            read_ids = [
                row["announcement_id"]
                for row in reads
                if row.get("announcement_id")
            ]

            _json(self, 200, {
                "announcements": announcements,
                "read_ids": read_ids,
            })

        except Exception as error:
            _error(self, error)

    def do_POST(self):
        data = _read_body(self)

        if data is None:
            _json(self, 400, {"error": "Solicitud no válida"})
            return

        action = str(data.get("action", "")).strip()

        # Publish an announcement. Admin only.
        if action == "create":
            if not _valid(self):
                _json(self, 401, {"error": "No autorizado"})
                return

            title = str(data.get("title", "")).strip()
            message = str(data.get("message", "")).strip()
            announcement_type = str(data.get("type", "info")).strip()

            if not title or not message:
                _json(self, 400, {
                    "error": "El título y el mensaje son obligatorios"
                })
                return

            if len(title) > 120 or len(message) > 5000:
                _json(self, 400, {
                    "error": "El título o mensaje supera el límite permitido"
                })
                return

            if announcement_type not in ALLOWED_TYPES:
                _json(self, 400, {
                    "error": "Tipo de anuncio no válido"
                })
                return

            try:
                result = _supabase(
                    "announcements",
                    method="POST",
                    payload={
                        "title": title,
                        "message": message,
                        "type": announcement_type,
                    },
                    prefer="return=representation",
                )

                created = json.loads(result or b"[]")
                _json(self, 201, {
                    "success": True,
                    "announcement": created[0] if created else None,
                })

            except Exception as error:
                _error(self, error)

            return

        # Mark an announcement as read. Launcher only.
        if action == "mark_read":
            installation_id = str(
                data.get("installation_id", "")
            ).strip()

            announcement_id = str(
                data.get("announcement_id", "")
            ).strip()

            if not _valid_installation_id(installation_id):
                _json(self, 400, {
                    "error": "Instalación no válida"
                })
                return

            try:
                uuid.UUID(announcement_id)

                existing = _supabase(
                    "announcements"
                    "?select=id"
                    "&id=eq." + announcement_id
                    "&limit=1"
                )

                if not json.loads(existing or b"[]"):
                    _json(self, 404, {
                        "error": "El anuncio ya no existe"
                    })
                    return

                _supabase(
                    "announcement_reads"
                    "?on_conflict=announcement_id,installation_id",
                    method="POST",
                    payload={
                        "announcement_id": announcement_id,
                        "installation_id": installation_id,
                    },
                    prefer="resolution=merge-duplicates,return=minimal",
                )

                _json(self, 200, {"success": True})

            except ValueError:
                _json(self, 400, {
                    "error": "Identificador de anuncio no válido"
                })
            except Exception as error:
                _error(self, error)

            return

        _json(self, 400, {"error": "Acción no válida"})

    def do_DELETE(self):
        if not _valid(self):
            _json(self, 401, {"error": "No autorizado"})
            return

        params = parse_qs(urlparse(self.path).query)
        announcement_id = params.get("id", [None])[0]

        try:
            uuid.UUID(str(announcement_id))

            result = _supabase(
                "announcements?id=eq." + announcement_id,
                method="DELETE",
                prefer="return=representation",
            )

            deleted = json.loads(result or b"[]")

            if not deleted:
                _json(self, 404, {
                    "error": "El anuncio no existe"
                })
                return

            _json(self, 200, {
                "success": True,
                "deleted_id": announcement_id,
            })

        except ValueError:
            _json(self, 400, {
                "error": "Identificador no válido"
            })
        except Exception as error:
            _error(self, error)

    def log_message(self, *args):
        pass
