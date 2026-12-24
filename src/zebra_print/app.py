"""Loopback-only interface for local Zebra printer jobs."""

from __future__ import annotations

import json
import html
import logging
import os
import secrets
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from zebra_print.jobs import JobStore
from zebra_print.pdf import convert_pdf
from zebra_print.profiles import PrinterProfile, config_path, load_profile, profile_from_data, save_profile

logger = logging.getLogger("zebra_print")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


def _read_static(name: str) -> bytes:
    return (Path(__file__).parent / "static" / name).read_bytes()


class LocalPrintServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, address: tuple[str, int], config: Path, workdir: Path) -> None:
        super().__init__(address, PrintHandler)
        self.config_path = config
        self.profile = load_profile(config)
        self.job_store = JobStore(workdir)
        self.sessions: dict[str, tuple[str, float]] = {}
        self.session_lock = threading.Lock()
        self.convert_lock = threading.Lock()

    def get_session(self, token: str) -> str | None:
        with self.session_lock:
            session = self.sessions.get(token)
            if session is None:
                return None
            csrf, expires_at = session
            if expires_at <= time.monotonic():
                del self.sessions[token]
                return None
            return csrf

    def create_session(self) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        with self.session_lock:
            self.sessions[token] = (csrf, time.monotonic() + 8 * 60 * 60)
        return token, csrf

    def server_close(self) -> None:
        self.job_store.close()
        super().server_close()


class PrintHandler(BaseHTTPRequestHandler):
    server: LocalPrintServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        logger.info("client=%s " + format, self.client_address[0], *args)

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Frame-Options", "DENY")
        if self.close_connection:
            self.send_header("Connection", "close")
        if extra:
            for name, value in extra.items():
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: dict[str, object], extra: dict[str, str] | None = None) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", extra)

    def _json_body(self) -> dict[str, object] | None:
        content_type = self.headers.get("Content-Type", "")
        if not content_type.startswith("application/json"):
            self.close_connection = True
            return None
        length = self._content_length()
        if length is None or length > 16 * 1024:
            self.close_connection = True
            return None
        try:
            value = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def _content_length(self) -> int | None:
        value = self.headers.get("Content-Length")
        if value is None or not value.isascii() or not value.isdigit():
            return None
        return int(value)

    def _host_allowed(self) -> bool:
        host = self.headers.get("Host", "").lower()
        if host.startswith("["):
            authority = host.split("]", 1)[0] + "]"
        else:
            authority = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return authority in ALLOWED_HOSTS

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return False
        parsed = urlsplit(origin)
        host = self.headers.get("Host", "").lower()
        return parsed.scheme == "http" and parsed.netloc.lower() == host

    def _session(self, create: bool = False) -> tuple[str | None, str | None, dict[str, str] | None]:
        cookie = self.headers.get("Cookie", "")
        token = next(
            (part.strip().split("=", 1)[1] for part in cookie.split(";") if part.strip().startswith("zp_session=") and "=" in part),
            None,
        )
        if token:
            csrf = self.server.get_session(token)
            if csrf:
                return token, csrf, None
        if not create:
            return None, None, None
        token, csrf = self.server.create_session()
        return token, csrf, {"Set-Cookie": f"zp_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800"}

    def _authorize_change(self) -> str | None:
        if not self._host_allowed():
            logger.warning("change rejected: host")
            self.close_connection = True
            return None
        if not self._origin_allowed():
            logger.warning("change rejected: origin")
            self.close_connection = True
            return None
        token, csrf, _ = self._session()
        supplied = self.headers.get("X-CSRF-Token", "")
        if not token or not csrf:
            logger.warning("change rejected: session")
            self.close_connection = True
            return None
        if not secrets.compare_digest(csrf, supplied):
            logger.warning("change rejected: csrf")
            self.close_connection = True
            return None
        return token

    def _job_payload(self, job) -> dict[str, object]:
        return {
            "id": job.identifier,
            "filename": job.filename,
            "type": job.file_type,
            "pages": job.page_count,
            "state": job.state,
            "dpi": job.profile.dpi,
            "width_dots": job.profile.width_dots,
            "height_dots": job.profile.height_dots,
        }

    def do_GET(self) -> None:
        if not self._host_allowed():
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Недозволене ім’я сервера."})
            return
        path = urlsplit(self.path).path
        if path == "/static/app.css":
            self._send(200, _read_static("app.css"), "text/css; charset=utf-8")
            return
        if path == "/static/app.js":
            self._send(200, _read_static("app.js"), "text/javascript; charset=utf-8")
            return
        if path == "/":
            _, csrf, cookie = self._session(create=True)
            profile = self.server.profile
            template = (Path(__file__).parent / "templates" / "index.html").read_text(encoding="utf-8")
            page = template.replace("__CSRF_TOKEN__", csrf or "")
            page = page.replace("__PRINTER_LABEL__", html.escape(profile.name if profile else "Принтер не налаштовано"))
            page = page.replace("__PRINTER_NAME__", html.escape(profile.name if profile else ""))
            page = page.replace("__PRINTER_ADDRESS__", html.escape(profile.host if profile else "Додайте IP-адресу в налаштуваннях"))
            page = page.replace("__PRINTER_HOST__", html.escape(profile.host if profile else ""))
            page = page.replace("__PRINTER_PORT__", str(profile.port) if profile else "9100")
            selected_dpi = profile.dpi if profile else 203
            page = page.replace(
                f'value="{selected_dpi}">', f'value="{selected_dpi}" selected>'
            )
            page = page.replace("__PROFILE_CLASS__", "" if profile else "offline")
            page = page.replace("__PROFILE_LABEL__", "Налаштований профіль" if profile else "Профіль не налаштовано")
            self._send(200, page.encode(), "text/html; charset=utf-8", cookie)
            return
        pieces = path.strip("/").split("/")
        if len(pieces) == 4 and pieces[0] == "jobs" and pieces[2] == "preview":
            token, _, _ = self._session()
            try:
                page_number = int(pieces[3])
            except ValueError:
                page_number = 0
            job = self.server.job_store.get(pieces[1], token or "")
            if job and job.file_type == "pdf" and 1 <= page_number <= job.page_count:
                preview = job.directory / f"page-{page_number:03}.png"
                if preview.is_file():
                    self._send(200, preview.read_bytes(), "image/png")
                    return
            self._json(HTTPStatus.NOT_FOUND, {"error": "Попередній перегляд не знайдено."})
            return
        if len(pieces) == 2 and pieces[0] == "jobs":
            token, _, _ = self._session()
            job = self.server.job_store.get(pieces[1], token or "")
            if job:
                self._json(200, self._job_payload(job))
            else:
                self._json(404, {"error": "Завдання не знайдено."})
            return
        self._json(404, {"error": "Сторінку не знайдено."})

    def do_POST(self) -> None:
        token = self._authorize_change()
        if token is None:
            self._json(403, {"error": "Запит не пройшов перевірку походження або сесії."})
            return
        path = urlsplit(self.path).path
        if path == "/settings/printer":
            data = self._json_body()
            if not data:
                self._json(400, {"error": "Перевірте налаштування принтера."})
                return
            try:
                profile = profile_from_data(data)
                save_profile(self.server.config_path, profile)
            except (ValueError, OSError) as exc:
                self._json(400, {"error": str(exc) or "Не вдалося зберегти налаштування."})
                return
            self.server.profile = profile
            self._json(200, {"ok": True, "name": profile.name, "dpi": profile.dpi})
            return
        if path == "/jobs":
            self._create_job(token)
            return
        pieces = path.strip("/").split("/")
        if len(pieces) == 3 and pieces[0] == "jobs" and pieces[2] == "print":
            if self._json_body() is None:
                self._json(400, {"error": "Некоректне підтвердження друку."})
                return
            job = self.server.job_store.get(pieces[1], token)
            if not job:
                self._json(404, {"error": "Завдання не знайдено."})
                return
            state = self.server.job_store.print_job(job)
            status = 200 if state in {"sent", "sending"} else 503
            self._json(status, {"state": state, "job": self._job_payload(job)})
            return
        self.close_connection = True
        self._json(404, {"error": "Сторінку не знайдено."})

    def _create_job(self, token: str) -> None:
        length = self._content_length()
        if length is None:
            self.close_connection = True
            self._json(411, {"error": "Не вдалося визначити розмір файлу."})
            return
        if not 1 <= length <= MAX_UPLOAD_BYTES:
            self.close_connection = True
            self._json(413, {"error": "Файл перевищує дозволений розмір 20 МіБ."})
            return
        profile = self.server.profile
        if not profile:
            self.close_connection = True
            self._json(409, {"error": "Спочатку налаштуйте принтер."})
            return
        try:
            filename = unquote(self.headers.get("X-Filename", "label"), errors="strict").strip()
        except UnicodeDecodeError:
            self.close_connection = True
            self._json(400, {"error": "Некоректна назва файлу."})
            return
        filename = Path(filename.replace("\\", "/")).name[:255]
        extension = Path(filename).suffix.lower()
        if extension not in {".pdf", ".zpl"}:
            self.close_connection = True
            self._json(400, {"error": "Оберіть PDF або ZPL файл."})
            return
        contents = self.rfile.read(length)
        if len(contents) != length:
            self.close_connection = True
            self._json(400, {"error": "Не вдалося повністю отримати файл."})
            return
        file_type = "pdf" if extension == ".pdf" else "zpl"
        if file_type == "pdf" and not contents.startswith(b"%PDF-"):
            self._json(400, {"error": "Файл не має заголовка PDF."})
            return
        if file_type == "zpl" and not contents:
            self._json(400, {"error": "ZPL файл порожній."})
            return

        def convert(source: Path, directory: Path, selected_profile: PrinterProfile) -> int:
            if file_type == "zpl":
                (directory / "page-001.zpl").write_bytes(source.read_bytes())
                return 1
            return convert_pdf(
                source,
                directory,
                selected_profile,
                os.environ.get("PDFINFO", "pdfinfo"),
                os.environ.get("PDFTOPPM", "pdftoppm"),
            )

        if not self.server.convert_lock.acquire(blocking=False):
            self._json(429, {"error": "Зараз готується інше завдання. Спробуйте пізніше."})
            return
        try:
            job = self.server.job_store.create(token, profile, filename, file_type, contents, convert)
        except OverflowError as exc:
            self._json(429, {"error": str(exc)})
            return
        except (ValueError, OSError) as exc:
            logger.warning("job preparation failed type=%s", file_type)
            self._json(400, {"error": str(exc) or "Не вдалося підготувати файл."})
            return
        finally:
            self.server.convert_lock.release()
        self._json(201, self._job_payload(job))


def run(host: str = "127.0.0.1", port: int = 8765) -> None:
    container_bind = host == "0.0.0.0" and os.environ.get("ZEBRA_PRINT_CONTAINER") == "1"
    if host != "127.0.0.1" and not container_bind:
        raise ValueError("Інтерфейс Zebra Print приймає локальні підключення.")
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    workdir = Path(os.environ.get("ZEBRA_PRINT_WORKDIR", base / "zebra-print" / "jobs"))
    server = LocalPrintServer((host, port), config_path(), workdir)
    logger.info("Zebra Print listening at http://%s:%s", host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

