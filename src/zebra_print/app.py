"""Loopback-only interface for local Zebra printer jobs."""

from __future__ import annotations

import json
import html
import logging
import os
import re
import secrets
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from zebra_print.jobs import MAX_UPLOAD_BYTES, JobStore, PrintBatch, PrintJob
from zebra_print.image_assets import MAX_IMAGE_BYTES
from zebra_print.label_editor import build_label_raster, preview_bytes, render_label
from zebra_print.label_pdf import build_label_pdf
from zebra_print.i18n import (
    SUPPORTED_LANGUAGES,
    LocalizedOverflowError,
    LocalizedValueError,
    catalog,
    manual_language,
    negotiate_language,
    translate,
)
from zebra_print.pdf import convert_pdf, label_bitmap
from zebra_print.profiles import (
    MEDIA_BY_ID,
    MediaCatalog,
    PrinterProfile,
    config_path,
    load_profile,
    profile_from_data,
    save_profile,
)
from zebra_print.templates import MAX_TEMPLATE_BYTES, TemplateStore, template_content_revision

logger = logging.getLogger("zebra_print")
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


def _read_static(name: str) -> bytes:
    return (Path(__file__).parent / "static" / name).read_bytes()


def _printer_payload(profile: PrinterProfile, revision: str) -> dict[str, object]:
    return {
        "name": profile.name,
        "host": profile.host,
        "port": profile.port,
        "dpi": profile.dpi,
        "media_id": profile.media_id,
        "media_width_mm": profile.media_width_mm,
        "media_height_mm": profile.media_height_mm,
        "media_orientation": profile.media_orientation,
        "revision": revision,
    }


class LocalPrintServer(ThreadingHTTPServer):
    daemon_threads = False
    request_queue_size = 8

    def __init__(
        self,
        address: tuple[str, int],
        config: Path,
        workdir: Path,
        template_dir: Path | None = None,
    ) -> None:
        super().__init__(address, PrintHandler)
        self.media_lock = threading.RLock()
        self.media_catalog = MediaCatalog(config.parent / "media.json")
        try:
            self.profile = load_profile(config, self.media_catalog.resolve)
            self.job_store = JobStore(workdir)
        except BaseException:
            super().server_close()
            raise
        self.config_path = config
        self.template_store: TemplateStore | None = None
        try:
            self.template_store = TemplateStore(
                template_dir or workdir.parent / "templates", self.media_catalog.resolve,
            )
        except OSError as exc:
            logger.warning("template storage unavailable error_type=%s", type(exc).__name__)
        self.profile_revision = secrets.token_urlsafe(24) if self.profile else ""
        self.sessions: dict[str, tuple[str, float]] = {}
        self.session_lock = threading.Lock()
        self.upload_lock = threading.Lock()

    def profile_snapshot(self) -> tuple[PrinterProfile | None, str]:
        with self.job_store.lock:
            return self.profile, self.profile_revision

    def update_profile(self, profile: PrinterProfile) -> dict[str, object]:
        with self.media_lock:
            self.media_catalog.ensure_healthy()
            with self.job_store.lock:
                save_profile(self.config_path, profile)
                if profile != self.profile:
                    self.profile = profile
                    self.profile_revision = secrets.token_urlsafe(24)
                return _printer_payload(profile, self.profile_revision)

    def media_in_use(self, identifier: str) -> bool:
        with self.media_lock:
            profile, _ = self.profile_snapshot()
            if profile and profile.media_id == identifier:
                return True
            if self.template_store is None:
                return True
            references, uncertain = self.template_store.media_references()
            return uncertain or identifier in references

    def media_payload(self) -> dict[str, object]:
        with self.media_lock:
            media_profiles = self.media_catalog.list()
            profile, _ = self.profile_snapshot()
            used = {profile.media_id} if profile else set()
            if self.template_store is None:
                used.update(media.identifier for media in media_profiles if media.identifier not in MEDIA_BY_ID)
            else:
                references, uncertain = self.template_store.media_references()
                if uncertain:
                    used.update(media.identifier for media in media_profiles if media.identifier not in MEDIA_BY_ID)
                used.update(references)
            return {
                "media": [
                    {
                        "id": media.identifier,
                        "name": media.name,
                        "width_mm": media.width_mm,
                        "height_mm": media.height_mm,
                        "builtin": media.identifier in MEDIA_BY_ID,
                        "in_use": media.identifier in used,
                    }
                    for media in media_profiles
                ]
            }

    def matches_profile(self, job: PrintJob) -> bool:
        # Called under the store lock, at the same point as send admission.
        return job.profile_revision == self.profile_revision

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
        try:
            super().server_close()
        finally:
            self.job_store.close()


class PrintHandler(BaseHTTPRequestHandler):
    server: LocalPrintServer
    protocol_version = "HTTP/1.1"
    timeout = 5

    def log_message(self, format: str, *args: object) -> None:
        logger.info("client=%s " + format, self.client_address[0], *args)

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data: blob:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Connection", "close")
        if extra:
            for name, value in extra.items():
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: dict[str, object], extra: dict[str, str] | None = None) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", extra)

    def _language(self) -> str:
        return negotiate_language(self.headers.get("Accept-Language", ""), self.headers.get("Cookie", ""))

    def _error_response(
        self,
        status: int,
        key: str,
        *,
        params: dict[str, object] | None = None,
        state: str | None = None,
        fields: dict[str, object] | None = None,
    ) -> tuple[int, bytes, str, dict[str, str] | None]:
        """Build an error response tuple without writing to the socket.

        Used by handlers that must finish computing a response while a lock is
        held and send it only after the lock is released (REV-005).
        """
        safe_params = dict(params or {})
        payload: dict[str, object] = {
            "error": translate(self._language(), key, safe_params),
            "error_code": key,
            "error_params": safe_params,
        }
        if state is not None:
            payload["state"] = state
        if fields:
            payload.update(fields)
        return status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8", None

    def _error(
        self,
        status: int,
        key: str,
        *,
        params: dict[str, object] | None = None,
        state: str | None = None,
        fields: dict[str, object] | None = None,
    ) -> None:
        self._send(*self._error_response(status, key, params=params, state=state, fields=fields))

    def _json_body(self, max_bytes: int = 16 * 1024) -> dict[str, object] | None:
        content_type = self.headers.get("Content-Type", "")
        if not content_type.startswith("application/json"):
            return None
        length = self._content_length()
        if length is None or length > max_bytes:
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
            return None
        if not self._origin_allowed():
            logger.warning("change rejected: origin")
            return None
        token, csrf, _ = self._session()
        supplied = self.headers.get("X-CSRF-Token", "")
        if not token or not csrf:
            logger.warning("change rejected: session")
            return None
        if not secrets.compare_digest(csrf, supplied):
            logger.warning("change rejected: csrf")
            return None
        return token

    def _job_payload(self, job: PrintJob) -> dict[str, object]:
        with self.server.job_store.lock:
            payload: dict[str, object] = {"id": job.identifier, "state": job.state}
            profile = job.profile
            if profile is not None:
                payload.update(
                    filename=job.filename, type=job.file_type, pages=job.page_count,
                    dpi=profile.dpi, width_dots=profile.width_dots, height_dots=profile.height_dots,
                    printer=_printer_payload(profile, job.profile_revision),
                )
            return payload

    def _batch_payload(self, batch: PrintBatch) -> dict[str, object]:
        store = self.server.job_store
        with store.lock:
            current = next(
                (index for index, item in enumerate(batch.items)
                 if item.sent + item.skipped < item.copies),
                len(batch.items),
            )
            items = []
            for index, item in enumerate(batch.items):
                complete = item.sent + item.skipped >= item.copies
                item_state = (
                    "unknown" if item.unknown else
                    "sent" if complete and not item.skipped else
                    "skipped" if complete else
                    "sending" if batch.state == "sending" and index == current else
                    "queued"
                )
                items.append({
                    "job_id": item.job_id,
                    "template_id": item.template_id,
                    "template_revision": item.template_revision or None,
                    "printer": _printer_payload(item.profile, item.profile_revision) if item.profile else None,
                    "type": item.file_type,
                    "pages": item.page_count,
                    "copies": item.copies,
                    "sent": item.sent,
                    "skipped": item.skipped,
                    "unknown": item.unknown,
                    "state": item_state,
                })
            return {
                "id": batch.identifier,
                "state": batch.state,
                "attempt": batch.attempt,
                "items": items,
                "total_copies": sum(item.copies for item in batch.items),
                "sent_copies": sum(item.sent for item in batch.items),
                "skipped_copies": sum(item.skipped for item in batch.items),
                "unknown_copies": sum(item.unknown for item in batch.items),
            }

    def _profile_changed(self) -> None:
        profile, revision = self.server.profile_snapshot()
        self._error(
            409,
            "error.profile_changed",
            state="profile_changed",
            fields={"printer": _printer_payload(profile, revision) if profile else None},
        )

    def _template_error(self, exc: LocalizedValueError) -> None:
        status = 400
        if exc.key == "error.template_not_found":
            status = HTTPStatus.NOT_FOUND
        elif exc.key in {
            "error.template_corrupt", "error.template_version_unknown", "error.template_library_full",
            "error.template_media_mismatch", "error.template_changed", "error.image_library_full",
        }:
            status = HTTPStatus.CONFLICT
        self._error(status, exc.key, params=exc.params)

    def _media_error(self, exc: LocalizedValueError) -> None:
        status = HTTPStatus.BAD_REQUEST
        if exc.key == "error.media_not_found":
            status = HTTPStatus.NOT_FOUND
        elif exc.key in {"error.media_in_use", "error.media_readonly", "error.media_limit"}:
            status = HTTPStatus.CONFLICT
        elif exc.key == "error.media_storage_failed":
            status = HTTPStatus.SERVICE_UNAVAILABLE
        self._error(status, exc.key, params=exc.params)

    def _template_store_unavailable(self, exc: OSError | None = None) -> None:
        if exc:
            logger.warning("template storage unavailable error_type=%s", type(exc).__name__)
        self._error(HTTPStatus.SERVICE_UNAVAILABLE, "error.template_storage_failed")

    def do_GET(self) -> None:
        if not self._host_allowed():
            self._error(HTTPStatus.BAD_REQUEST, "error.host_not_allowed")
            return
        path = urlsplit(self.path).path
        if path == "/healthz":
            self._json(200, {"service": "Zebra Print", "ready": True})
            return
        if path == "/static/app.css":
            self._send(200, _read_static("app.css"), "text/css; charset=utf-8")
            return
        if path == "/static/app.js":
            self._send(200, _read_static("app.js"), "text/javascript; charset=utf-8")
            return
        if path.startswith("/i18n/"):
            filename = path.removeprefix("/i18n/")
            language = filename.removesuffix(".json") if filename.endswith(".json") else ""
            if language not in SUPPORTED_LANGUAGES or filename != f"{language}.json":
                self._error(HTTPStatus.NOT_FOUND, "error.page_not_found")
                return
            body = json.dumps(catalog(language), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/media":
            token, _, _ = self._session()
            if not token:
                self._error(HTTPStatus.FORBIDDEN, "error.request_rejected")
                return
            try:
                with self.server.media_lock:
                    self._json(HTTPStatus.OK, self.server.media_payload())
            except LocalizedValueError as exc:
                self._media_error(exc)
            except OSError as exc:
                logger.warning("media catalog read failed error_type=%s", type(exc).__name__)
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "error.media_storage_failed")
            return
        if path == "/templates" or path.startswith("/templates/"):
            token, _, _ = self._session()
            if not token:
                self._error(HTTPStatus.FORBIDDEN, "error.request_rejected")
                return
            if self.server.template_store is None:
                self._template_store_unavailable()
                return
            try:
                with self.server.media_lock:
                    if path == "/templates":
                        templates, errors = self.server.template_store.list_templates()
                        summaries = [
                            {
                                "id": template["id"],
                                "name": template["name"],
                                "media_id": template["media_id"],
                                "updated_at": template["updated_at"],
                                "printable": bool(template["elements"]),
                            }
                            for template in templates
                        ]
                        self._json(HTTPStatus.OK, {"templates": summaries, "errors": errors})
                        return
                    pieces = path.strip("/").split("/")
                    if len(pieces) == 2:
                        self._json(HTTPStatus.OK, self.server.template_store.get(pieces[1]))
                        return
                    self._error(HTTPStatus.NOT_FOUND, "error.template_not_found")
            except LocalizedValueError as exc:
                self._template_error(exc)
            except OSError as exc:
                self._template_store_unavailable(exc)
            return
        if path == "/":
            language = self._language()
            messages = catalog(language)
            _, csrf, cookie = self._session(create=True)
            profile, revision = self.server.profile_snapshot()
            template = (Path(__file__).parent / "templates" / "index.html").read_text(encoding="utf-8")
            page = template.replace("__CSRF_TOKEN__", csrf or "")
            page = page.replace("__LANG__", language)
            page = page.replace("__PRINTER_REVISION__", revision)
            page = page.replace(
                "__PRINTER_LABEL__",
                html.escape(profile.name if profile else translate(language, "printer.not_configured"), quote=True),
            )
            page = page.replace("__PRINTER_NAME__", html.escape(profile.name if profile else "", quote=True))
            page = page.replace(
                "__PRINTER_ADDRESS__",
                html.escape(profile.host if profile else translate(language, "printer.address_missing"), quote=True),
            )
            page = page.replace("__PRINTER_HOST__", html.escape(profile.host if profile else "", quote=True))
            page = page.replace("__PRINTER_PORT__", str(profile.port) if profile else "9100")
            selected_dpi = profile.dpi if profile else 203
            page = page.replace(
                f'value="{selected_dpi}">', f'value="{selected_dpi}" selected>'
            )
            selected_media = profile.media_id if profile else "100x150"
            media_options = "".join(
                f'<option value="{media.identifier}" data-width-mm="{media.width_mm}" '
                f'data-height-mm="{media.height_mm}"{" selected" if media.identifier == selected_media else ""}>'
                f'{html.escape(media.name)}</option>'
                for media in self.server.media_catalog.display()
            )
            page = page.replace("__MEDIA_OPTIONS__", media_options)
            page = page.replace("__EDITOR_MEDIA_OPTIONS__", media_options)
            page = page.replace("__PROFILE_CLASS__", "" if profile else "offline")
            page = page.replace("__PROFILE_CONFIGURED__", "true" if profile else "false")
            page = page.replace(
                "__PROFILE_LABEL__",
                html.escape(translate(language, "printer.configured" if profile else "printer.unconfigured"), quote=True),
            )
            selected_language = manual_language(self.headers.get("Cookie", "")) or "browser"
            for option in ("browser", *SUPPORTED_LANGUAGES):
                page = page.replace(
                    f"__LANG_SELECTED_{option}__",
                    "selected" if option == selected_language else "",
                )
            page = re.sub(
                r"__I18N_([A-Za-z0-9_.]+)__",
                lambda match: html.escape(messages.get(match.group(1), match.group(0)), quote=True),
                page,
            )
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
            preview = self.server.job_store.read_preview(job, page_number) if job else None
            if preview is not None:
                self._send(200, preview, "image/png")
                return
            self._error(HTTPStatus.NOT_FOUND, "error.preview_not_found")
            return
        if len(pieces) == 2 and pieces[0] == "jobs":
            token, _, _ = self._session()
            job = self.server.job_store.get(pieces[1], token or "")
            if job:
                self._json(200, self._job_payload(job))
            else:
                self._error(404, "error.job_not_found")
            return
        if len(pieces) == 2 and pieces[0] == "batches":
            token, _, _ = self._session()
            batch = self.server.job_store.get_batch(pieces[1], token or "")
            if batch:
                self._json(200, self._batch_payload(batch))
            else:
                self._error(404, "error.batch_not_found")
            return
        self._error(404, "error.page_not_found")

    def do_POST(self) -> None:
        token = self._authorize_change()
        if token is None:
            self._error(403, "error.request_rejected")
            return
        path = urlsplit(self.path).path
        if path == "/media":
            data = self._json_body(4096)
            if data is None:
                self._error(HTTPStatus.BAD_REQUEST, "error.media_invalid")
                return
            try:
                with self.server.media_lock:
                    media = self.server.media_catalog.create(data)
                self._json(HTTPStatus.CREATED, {
                    "id": media.identifier,
                    "name": media.name,
                    "width_mm": media.width_mm,
                    "height_mm": media.height_mm,
                    "builtin": False,
                    "in_use": False,
                })
            except LocalizedValueError as exc:
                self._media_error(exc)
            except OSError as exc:
                logger.warning("media catalog write failed error_type=%s", type(exc).__name__)
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "error.media_storage_failed")
            return
        if path == "/templates/assets":
            if self.server.template_store is None:
                self._template_store_unavailable()
                return
            length = self._content_length()
            if length is None:
                self._error(HTTPStatus.LENGTH_REQUIRED, "error.content_length")
                return
            if length > MAX_IMAGE_BYTES:
                self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "error.image_too_large")
                return
            if length < 1:
                self._error(HTTPStatus.BAD_REQUEST, "error.image_invalid")
                return
            if not self.server.upload_lock.acquire(blocking=False):
                self._error(HTTPStatus.TOO_MANY_REQUESTS, "error.concurrent_job")
                return
            try:
                contents = self.rfile.read(length)
                if len(contents) != length:
                    self._error(HTTPStatus.BAD_REQUEST, "error.incomplete_upload")
                    return
                try:
                    asset = self.server.template_store.upload_asset(token, contents)
                except LocalizedValueError as exc:
                    self._error(HTTPStatus.BAD_REQUEST, exc.key, params=exc.params)
                    return
                except OSError as exc:
                    self._template_store_unavailable(exc)
                    return
                self._json(HTTPStatus.CREATED, asset)
            finally:
                self.server.upload_lock.release()
            return
        if path == "/templates":
            if self.server.template_store is None:
                self._template_store_unavailable()
                return
            data = self._json_body(MAX_TEMPLATE_BYTES)
            if data is None:
                self._error(400, "error.template_invalid")
                return
            try:
                with self.server.media_lock:
                    template = self.server.template_store.create(data, owner=token)
            except LocalizedValueError as exc:
                self._template_error(exc)
                return
            except OSError as exc:
                self._template_store_unavailable(exc)
                return
            self._json(HTTPStatus.CREATED, template)
            return
        if path == "/labels/preview":
            if not self.server.upload_lock.acquire(blocking=False):
                self._error(HTTPStatus.TOO_MANY_REQUESTS, "error.concurrent_job")
                return
            try:
                with self.server.media_lock:
                    response = self._create_label_preview(token)
            finally:
                self.server.upload_lock.release()
            self._send(*response)
            return
        if path == "/labels/pdf":
            if not self.server.upload_lock.acquire(blocking=False):
                self._error(HTTPStatus.TOO_MANY_REQUESTS, "error.concurrent_job")
                return
            try:
                with self.server.media_lock:
                    response = self._create_label_pdf(token)
            finally:
                self.server.upload_lock.release()
            self._send(*response)
            return
        if path == "/settings/language":
            data = self._json_body()
            language = data.get("language") if data is not None else object()
            if language is not None and (not isinstance(language, str) or language not in SUPPORTED_LANGUAGES):
                self._error(400, "error.invalid_language")
                return
            if data is None or "language" not in data:
                self._error(400, "error.invalid_language")
                return
            if language is None:
                effective = negotiate_language(self.headers.get("Accept-Language", ""))
                cookie = "zp_language=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
                manual = False
            else:
                effective = language
                cookie = f"zp_language={language}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000"
                manual = True
            self._json(200, {"ok": True, "language": effective, "manual": manual}, {"Set-Cookie": cookie})
            return
        if path == "/settings/printer":
            data = self._json_body()
            if not data:
                self._error(400, "error.printer_settings_invalid")
                return
            try:
                with self.server.media_lock:
                    self.server.media_catalog.ensure_healthy()
                    profile = profile_from_data(data, self.server.media_catalog.resolve)
                    printer = self.server.update_profile(profile)
            except LocalizedValueError as exc:
                if exc.key == "error.media_storage_failed":
                    self._media_error(exc)
                else:
                    self._error(400, exc.key, params=exc.params)
                return
            except (ValueError, OSError) as exc:
                logger.warning("printer profile update failed type=%s", type(exc).__name__)
                self._error(400, "error.printer_save_failed")
                return
            self._json(200, {"ok": True, "name": profile.name, "dpi": profile.dpi, "printer": printer})
            return
        if path == "/labels":
            with self.server.media_lock:
                self._create_label_job(token)
            return
        if path == "/jobs":
            self._create_job(token)
            return
        if path == "/batches":
            data = self._json_body()
            raw_items = data.get("items") if data is not None else None
            if not isinstance(raw_items, list):
                self._error(400, "error.batch_invalid")
                return
            try:
                items = []
                for item in raw_items:
                    if not isinstance(item, dict) or not isinstance(item.get("job_id"), str):
                        raise LocalizedValueError("error.batch_invalid")
                    copies = item.get("copies", 1)
                    items.append((item["job_id"], copies))
                batch = self.server.job_store.create_batch(
                    token, items, self.server.matches_profile, identifier=data.get("id")
                )
            except LocalizedValueError as exc:
                if exc.key == "error.profile_changed":
                    self._profile_changed()
                    return
                status = (
                    404 if exc.key == "error.job_not_found"
                    else 409 if exc.key in {"error.batch_job_reserved", "error.batch_id_conflict"}
                    else 400
                )
                self._error(status, exc.key, params=exc.params)
                return
            self._json(201, self._batch_payload(batch))
            return
        pieces = path.strip("/").split("/")
        if len(pieces) == 3 and pieces[0] == "batches":
            data = self._json_body()
            if data is None:
                self._error(400, "error.batch_invalid")
                return
            batch = self.server.job_store.get_batch(pieces[1], token)
            if not batch:
                self._error(404, "error.batch_not_found", state="expired")
                return
            action = pieces[2]
            if action == "discard":
                if not self.server.job_store.discard_batch(batch):
                    self._error(409, "error.printer_busy", state=batch.state)
                    return
                self._json(200, {"ok": True})
                return
            if action == "replace":
                raw_items = data.get("items")
                if not isinstance(raw_items, list):
                    self._error(400, "error.batch_invalid")
                    return
                try:
                    replacements = []
                    for item in raw_items:
                        if (
                            not isinstance(item, dict)
                            or type(item.get("index")) is not int
                            or not isinstance(item.get("job_id"), str)
                        ):
                            raise ValueError
                        replacements.append((item["index"], item["job_id"]))
                except (KeyError, ValueError):
                    self._error(400, "error.batch_invalid")
                    return
                state = self.server.job_store.replace_batch_jobs(
                    batch, replacements, token, self.server.matches_profile
                )
                if state == "ready":
                    self._json(200, self._batch_payload(batch))
                elif state == "profile_changed":
                    self._profile_changed()
                elif state == "template_changed":
                    self._error(409, "error.template_changed", state=state)
                elif state == "expired":
                    self._error(404, "error.job_expired", state=state)
                else:
                    self._error(400 if state == "invalid" else 409, "error.batch_invalid", state=state)
                return
            if action == "start":
                attempt = data.get("attempt")
                skip_unknown = data.get("skip_unknown", False)
                if type(skip_unknown) is not bool:
                    self._error(400, "error.batch_invalid")
                    return
                state = self.server.job_store.start_batch(
                    batch, attempt, self.server.matches_profile, skip_unknown=skip_unknown
                )
                if state == "profile_changed":
                    self._profile_changed()
                    return
                status_and_key = {
                    "connection_failed": (503, "error.connection_failed"),
                    "printer_busy": (503, "error.printer_busy"),
                    "unknown": (503, "error.send_unknown"),
                    "preparation_failed": (422, "error.preparation_failed"),
                    "expired": (404, "error.batch_not_found"),
                    "invalid": (400, "error.batch_attempt_invalid"),
                }
                if state in status_and_key:
                    status, key = status_and_key[state]
                    self._error(status, key, state=state, fields={"batch": self._batch_payload(batch)})
                else:
                    self._json(200, self._batch_payload(batch))
                return
            self._error(404, "error.page_not_found")
            return
        if len(pieces) == 3 and pieces[0] == "jobs" and pieces[2] in {"print", "discard"}:
            if self._json_body() is None:
                self._error(400, "error.print_confirmation_invalid")
                return
            job = self.server.job_store.get(pieces[1], token)
            if not job:
                self._error(404, "error.job_expired", state="expired")
                return
            if pieces[2] == "discard":
                if not self.server.job_store.discard(job):
                    self._error(409, "error.batch_job_reserved", state="batch_reserved")
                    return
                self._json(200, {"ok": True})
                return
            state = self.server.job_store.print_job(job, self.server.matches_profile)
            if state == "profile_changed":
                self._profile_changed()
                return
            status = {
                "sent": 200, "sending": 200, "batch_reserved": 409,
                "preparation_failed": 422, "expired": 404,
            }.get(state, 503)
            error_keys = {
                "preparation_failed": "error.preparation_failed",
                "expired": "error.job_expired",
                "connection_failed": "error.connection_failed",
                "printer_busy": "error.printer_busy",
                "batch_reserved": "error.batch_job_reserved",
                "unknown": "error.send_unknown",
            }
            if state in error_keys:
                self._error(status, error_keys[state], state=state, fields={"job": self._job_payload(job)})
            else:
                self._json(status, {"state": state, "job": self._job_payload(job)})
            return
        self._error(404, "error.page_not_found")

    def do_PUT(self) -> None:
        token = self._authorize_change()
        if token is None:
            self._error(HTTPStatus.FORBIDDEN, "error.request_rejected")
            return
        pieces = urlsplit(self.path).path.strip("/").split("/")
        if len(pieces) == 2 and pieces[0] == "media":
            data = self._json_body(4096)
            if data is None:
                self._error(HTTPStatus.BAD_REQUEST, "error.media_invalid")
                return
            try:
                with self.server.media_lock:
                    self.server.media_catalog.update(
                        pieces[1], data, is_in_use=self.server.media_in_use,
                    )
            except LocalizedValueError as exc:
                self._media_error(exc)
                return
            except OSError as exc:
                logger.warning("media catalog update failed error_type=%s", type(exc).__name__)
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "error.media_storage_failed")
                return
            self._json(HTTPStatus.OK, {"updated": True})
            return
        if len(pieces) != 2 or pieces[0] != "templates":
            self._error(HTTPStatus.NOT_FOUND, "error.page_not_found")
            return
        if self.server.template_store is None:
            self._template_store_unavailable()
            return
        data = self._json_body(MAX_TEMPLATE_BYTES)
        if data is None:
            self._error(HTTPStatus.BAD_REQUEST, "error.template_invalid")
            return
        try:
            with self.server.media_lock:
                template = self.server.template_store.update(pieces[1], data, owner=token)
        except LocalizedValueError as exc:
            self._template_error(exc)
            return
        except OSError as exc:
            self._template_store_unavailable(exc)
            return
        self._json(HTTPStatus.OK, template)

    def do_DELETE(self) -> None:
        token = self._authorize_change()
        if token is None:
            self._error(HTTPStatus.FORBIDDEN, "error.request_rejected")
            return
        pieces = urlsplit(self.path).path.strip("/").split("/")
        if len(pieces) == 2 and pieces[0] == "media":
            try:
                with self.server.media_lock:
                    self.server.media_catalog.delete(pieces[1], is_in_use=self.server.media_in_use)
            except LocalizedValueError as exc:
                self._media_error(exc)
                return
            except OSError as exc:
                logger.warning("media catalog delete failed error_type=%s", type(exc).__name__)
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "error.media_storage_failed")
                return
            self._json(HTTPStatus.OK, {"deleted": True})
            return
        if len(pieces) != 2 or pieces[0] != "templates":
            self._error(HTTPStatus.NOT_FOUND, "error.page_not_found")
            return
        if self.server.template_store is None:
            self._template_store_unavailable()
            return
        try:
            with self.server.media_lock:
                self.server.template_store.delete(pieces[1])
        except LocalizedValueError as exc:
            self._template_error(exc)
            return
        except OSError as exc:
            self._template_store_unavailable(exc)
            return
        self._json(HTTPStatus.OK, {"deleted": True})

    def _create_job(self, token: str) -> None:
        if not self.server.upload_lock.acquire(blocking=False):
            self._error(429, "error.concurrent_job")
            return
        try:
            self._prepare_job(token)
        finally:
            self.server.upload_lock.release()

    def _create_label_job(self, token: str) -> None:
        if not self.server.upload_lock.acquire(blocking=False):
            self._error(429, "error.concurrent_job")
            return
        try:
            data = self._json_body()
            if data is None:
                self._error(400, "error.layout_invalid", params={"max": 20})
                return
            profile, revision = self.server.profile_snapshot()
            if not profile:
                self._error(409, "error.configure_printer")
                return
            if self.headers.get("X-Printer-Revision") != revision:
                self._profile_changed()
                return
            try:
                elements = data.get("elements")
                template_id = None
                template_revision = ""
                if "template_id" in data:
                    allowed_fields = {"template_id", "template_revision"}
                    if (
                        not isinstance(data["template_id"], str)
                        or set(data) not in ({"template_id"}, allowed_fields)
                        or ("template_revision" in data and (
                            not isinstance(data["template_revision"], str)
                            or not re.fullmatch(r"[0-9a-f]{64}", data["template_revision"])
                        ))
                    ):
                        self._error(400, "error.template_invalid")
                        return
                    if self.server.template_store is None:
                        self._template_store_unavailable()
                        return
                    template_id = data["template_id"]
                    template = self.server.template_store.get(template_id)
                    template_revision = template_content_revision(template)
                    if "template_revision" in data and data["template_revision"] != template_revision:
                        raise LocalizedValueError("error.template_changed")
                    if template["media_id"] != profile.media_id:
                        raise LocalizedValueError("error.template_media_mismatch")
                    elements = template["elements"]
                elif set(data) != {"elements"}:
                    self._error(400, "error.layout_invalid", params={"max": 20})
                    return
                asset_loader = None
                if self.server.template_store is not None:
                    asset_loader = lambda asset_id, digest, image_format: self.server.template_store.get_asset(
                        asset_id, digest, image_format, owner=token,
                    )
                image, zpl = render_label(elements, profile, asset_loader)
                job = self.server.job_store.create(
                    token,
                    profile,
                    "designed-label.zpl",
                    "label",
                    zpl,
                    lambda *_: 1,
                    profile_revision=revision,
                    preview=preview_bytes(image),
                    template_id=template_id,
                    template_revision=template_revision,
                )
            except LocalizedOverflowError as exc:
                self._error(429, exc.key, params=exc.params)
                return
            except OverflowError:
                self._error(429, "error.job_storage_full")
                return
            except LocalizedValueError as exc:
                if exc.key.startswith("error.template_"):
                    self._template_error(exc)
                else:
                    self._error(400, exc.key, params=exc.params)
                return
            except (ValueError, OSError) as exc:
                logger.warning("label preparation failed error_type=%s", type(exc).__name__)
                self._error(400, "error.label_render_failed")
                return
            except Exception:
                logger.exception("unexpected label preparation failure")
                self._error(500, "error.label_render_failed")
                return
            self._json(201, self._job_payload(job))
        finally:
            self.server.upload_lock.release()

    def _create_label_preview(self, token: str) -> tuple[int, bytes, str, dict[str, str] | None]:
        data = self._json_body(MAX_TEMPLATE_BYTES)
        if data is None or set(data) != {"media_id", "elements"}:
            return self._error_response(HTTPStatus.BAD_REQUEST, "error.layout_invalid", params={"max": 20})
        media_id = data.get("media_id")
        media = self.server.media_catalog.resolve(media_id) if isinstance(media_id, str) else None
        if media is None:
            return self._error_response(HTTPStatus.BAD_REQUEST, "error.printer_media_invalid")
        active_profile, _ = self.server.profile_snapshot()
        dpi = active_profile.dpi if active_profile else 203
        dots_per_mm = 8 if dpi == 203 else 12
        profile = PrinterProfile(
            identifier=active_profile.identifier if active_profile else "preview",
            name=active_profile.name if active_profile else "Preview",
            host=active_profile.host if active_profile else "127.0.0.1",
            port=active_profile.port if active_profile else 9100,
            dpi=dpi,
            media_id=media.identifier,
            media_width_mm=media.width_mm,
            media_height_mm=media.height_mm,
            width_dots=media.width_mm * dots_per_mm,
            height_dots=media.height_mm * dots_per_mm,
        )
        try:
            asset_loader = None
            if self.server.template_store is not None:
                asset_loader = lambda asset_id, digest, image_format: self.server.template_store.get_asset(
                    asset_id, digest, image_format, owner=token,
                )
            raster = label_bitmap(build_label_raster(data.get("elements"), profile, asset_loader))
            return HTTPStatus.OK, preview_bytes(raster), "image/png", None
        except LocalizedValueError as exc:
            return self._error_response(HTTPStatus.BAD_REQUEST, exc.key, params=exc.params)
        except (ValueError, OSError) as exc:
            logger.warning("label preview failed error_type=%s", type(exc).__name__)
            return self._error_response(HTTPStatus.BAD_REQUEST, "error.label_render_failed")
        except Exception:
            logger.exception("unexpected label preview failure")
            return self._error_response(HTTPStatus.INTERNAL_SERVER_ERROR, "error.label_render_failed")

    def _create_label_pdf(self, token: str) -> tuple[int, bytes, str, dict[str, str] | None]:
        data = self._json_body(MAX_TEMPLATE_BYTES)
        if data is None or not {"media_id", "elements"} <= set(data) or not set(data) <= {"media_id", "elements", "name"}:
            return self._error_response(HTTPStatus.BAD_REQUEST, "error.layout_invalid", params={"max": 20})
        media_id = data.get("media_id")
        media = self.server.media_catalog.resolve(media_id) if isinstance(media_id, str) else None
        if media is None:
            return self._error_response(HTTPStatus.BAD_REQUEST, "error.printer_media_invalid")
        active_profile, _ = self.server.profile_snapshot()
        dpi = active_profile.dpi if active_profile else 203
        dots_per_mm = 8 if dpi == 203 else 12
        profile = PrinterProfile(
            identifier=active_profile.identifier if active_profile else "preview",
            name=active_profile.name if active_profile else "Preview",
            host=active_profile.host if active_profile else "127.0.0.1",
            port=active_profile.port if active_profile else 9100,
            dpi=dpi,
            media_id=media.identifier,
            media_width_mm=media.width_mm,
            media_height_mm=media.height_mm,
            width_dots=media.width_mm * dots_per_mm,
            height_dots=media.height_mm * dots_per_mm,
        )
        try:
            elements = data.get("elements")
            if not isinstance(elements, list):
                raise LocalizedValueError("error.layout_invalid", {"max": 20})
            geometry_keys = ("x_mm", "y_mm", "width_mm", "height_mm")
            if all(
                isinstance(element, dict)
                and all(
                    isinstance(element.get(key), (int, float)) and not isinstance(element.get(key), bool)
                    for key in geometry_keys
                )
                for element in elements
            ):
                TemplateStore._reject_overlaps(elements)
            asset_loader = None
            if self.server.template_store is not None:
                asset_loader = lambda asset_id, digest, image_format: self.server.template_store.get_asset(
                    asset_id, digest, image_format, owner=token,
                )
            raster = label_bitmap(build_label_raster(elements, profile, asset_loader))
            pdf_bytes = build_label_pdf(raster, media.width_mm, media.height_mm, dpi)
            name = data.get("name")
            if isinstance(name, str):
                cleaned = re.sub(r"[\x00-\x1f\x7f/\\]", "", name).strip()
                cleaned = re.sub(r"^[.\s]+|[.\s]+$", "", cleaned)[:120]
            else:
                cleaned = ""
            filename = (cleaned or "label") + ".pdf"
            disposition = (
                "attachment; filename=\"label.pdf\"; filename*=UTF-8''"
                + quote(filename)
            )
            return HTTPStatus.OK, pdf_bytes, "application/pdf", {"Content-Disposition": disposition}
        except LocalizedValueError as exc:
            return self._error_response(HTTPStatus.BAD_REQUEST, exc.key, params=exc.params)
        except (ValueError, OSError) as exc:
            logger.warning("label pdf failed error_type=%s", type(exc).__name__)
            return self._error_response(HTTPStatus.BAD_REQUEST, "error.label_render_failed")
        except Exception:
            logger.exception("unexpected label pdf failure")
            return self._error_response(HTTPStatus.INTERNAL_SERVER_ERROR, "error.label_render_failed")

    def _prepare_job(self, token: str) -> None:
        length = self._content_length()
        if length is None:
            self._error(411, "error.content_length")
            return
        if not 1 <= length <= MAX_UPLOAD_BYTES:
            self._error(413, "error.upload_too_large", params={"max": MAX_UPLOAD_BYTES // (1024 * 1024)})
            return
        profile, revision = self.server.profile_snapshot()
        if not profile:
            self._error(409, "error.configure_printer")
            return
        if self.headers.get("X-Printer-Revision") != revision:
            self._profile_changed()
            return
        try:
            filename = unquote(self.headers.get("X-Filename", "label"), errors="strict").strip()
        except UnicodeDecodeError:
            self._error(400, "error.invalid_filename")
            return
        filename = Path(filename.replace("\\", "/")).name[:255]
        extension = Path(filename).suffix.lower()
        if extension not in {".pdf", ".zpl"}:
            self._error(400, "error.file_type")
            return
        contents = self.rfile.read(length)
        if len(contents) != length:
            self._error(400, "error.incomplete_upload")
            return
        file_type = "pdf" if extension == ".pdf" else "zpl"
        if file_type == "pdf" and not contents.startswith(b"%PDF-"):
            self._error(400, "error.invalid_pdf_header")
            return
        if file_type == "zpl" and not contents:
            self._error(400, "error.empty_zpl")
            return

        def convert(source: Path, directory: Path, selected_profile: PrinterProfile) -> int:
            return convert_pdf(
                source,
                directory,
                selected_profile,
                os.environ.get("PDFINFO", "pdfinfo"),
                os.environ.get("PDFTOPPM", "pdftoppm"),
            )

        try:
            job = self.server.job_store.create(
                token, profile, filename, file_type, contents, convert, profile_revision=revision
            )
        except LocalizedOverflowError as exc:
            self._error(429, exc.key, params=exc.params)
            return
        except OverflowError:
            self._error(429, "error.job_storage_full")
            return
        except LocalizedValueError as exc:
            logger.warning("job preparation failed type=%s code=%s", file_type, exc.key)
            self._error(400, exc.key, params=exc.params)
            return
        except (ValueError, OSError) as exc:
            logger.warning("job preparation failed type=%s error_type=%s", file_type, type(exc).__name__)
            self._error(400, "error.unexpected")
            return
        except Exception:
            logger.exception("unexpected job preparation failure type=%s", file_type)
            self._error(500, "error.unexpected")
            return
        self._json(201, self._job_payload(job))


def run(host: str = "127.0.0.1", port: int = 8765) -> None:
    if host != "127.0.0.1":
        raise ValueError("Інтерфейс Zebra Print приймає локальні підключення.")
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    workdir = Path(os.environ.get("ZEBRA_PRINT_WORKDIR", base / "zebra-print" / "jobs"))
    template_dir = Path(os.environ.get("ZEBRA_PRINT_TEMPLATE_DIR", base / "zebra-print" / "templates"))
    server = LocalPrintServer((host, port), config_path(), workdir, template_dir)
    logger.info("Zebra Print listening at http://%s:%s", host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

