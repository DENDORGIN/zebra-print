"""Private, versioned storage for user-authored label templates."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import math
import os
import re
import secrets
import stat
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from zebra_print.i18n import LocalizedValueError
from zebra_print.profiles import MEDIA_BY_ID, MediaProfile
from zebra_print.template_assets import (
    cleanup_unreferenced_assets,
    initialize_asset_store,
    promote_assets,
    read_asset,
    remove_staged_assets,
    rollback_promoted_assets,
    upload_asset as store_upload_asset,
    verify_asset_reference,
)

SCHEMA_VERSION = 1
MAX_TEMPLATES = 100
MAX_LIBRARY_BYTES = 10 * 1024 * 1024
MAX_TEMPLATE_BYTES = 64 * 1024
MAX_ELEMENTS = 20
MAX_TEXT_LENGTH = 512
MAX_QR_BYTES = 512
MAX_CODE128_LENGTH = 80
_ID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_MEDIA_REFERENCE_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_HASH_PATTERN = re.compile(r"[0-9a-f]{64}")
_LOCK_NAME = ".zebra-print-templates.lock"
logger = logging.getLogger("zebra_print.templates")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _reject_constant(_value: str) -> None:
    raise ValueError("Invalid JSON number")


def template_content_revision(template: dict[str, object]) -> str:
    content = {key: template[key] for key in ("id", "name", "media_id", "elements")}
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


class TemplateStore:
    """Store schema-checked templates in a private directory outside the job store."""

    MAX_TEMPLATE_BYTES = MAX_TEMPLATE_BYTES

    def __init__(
        self, root: Path, media_resolver: Callable[[str], MediaProfile | None] | None = None,
    ) -> None:
        self.root = Path(root)
        self.media_resolver = media_resolver or MEDIA_BY_ID.get
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            directory_info = os.fstat(directory_fd)
            if not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_uid != os.geteuid():
                raise OSError("Template directory ownership is invalid")
            os.fchmod(directory_fd, 0o700)
        finally:
            os.close(directory_fd)
        initialize_asset_store(self.root)
        self._thread_lock = threading.RLock()

    @contextmanager
    def _locked_directory(self) -> Iterator[int]:
        with self._thread_lock:
            directory_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            lock_fd = -1
            try:
                directory_info = os.fstat(directory_fd)
                if not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_uid != os.geteuid():
                    raise OSError("Template directory ownership is invalid")
                os.fchmod(directory_fd, 0o700)
                lock_fd = os.open(
                    _LOCK_NAME,
                    os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=directory_fd,
                )
                lock_info = os.fstat(lock_fd)
                if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid():
                    raise OSError("Template lock ownership is invalid")
                os.fchmod(lock_fd, 0o600)
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                yield directory_fd
            finally:
                if lock_fd >= 0:
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_UN)
                    finally:
                        os.close(lock_fd)
                os.close(directory_fd)

    @staticmethod
    def _record_name(identifier: object) -> str:
        if not isinstance(identifier, str) or not _ID_PATTERN.fullmatch(identifier):
            raise LocalizedValueError("error.template_not_found")
        return f"{identifier}.json"

    def _validate_model(
        self, data: object, *, allow_empty: bool = False,
    ) -> tuple[str, str, list[dict[str, object]]]:
        if not isinstance(data, dict) or set(data) != {"name", "media_id", "elements"}:
            raise LocalizedValueError("error.template_invalid")
        name = data.get("name")
        media_id = data.get("media_id")
        elements = data.get("elements")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name.strip()) > 80
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or not isinstance(media_id, str)
            or self.media_resolver(media_id) is None
            or not isinstance(elements, list)
            or len(elements) > MAX_ELEMENTS
        ):
            raise LocalizedValueError("error.template_invalid")
        if not elements and not allow_empty:
            raise LocalizedValueError("error.layout_invalid", {"max": MAX_ELEMENTS})
        try:
            name.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise LocalizedValueError("error.template_invalid") from exc
        media = self.media_resolver(media_id)
        if media is None:
            raise LocalizedValueError("error.template_invalid")
        clean_elements: list[dict[str, object]] = []
        for element in elements:
            base_keys = {"type", "value", "x_mm", "y_mm", "width_mm", "height_mm"}
            image_keys = base_keys | {"asset_id", "asset_sha256", "asset_format"}
            if not isinstance(element, dict):
                raise LocalizedValueError("error.template_invalid")
            element_type = element.get("type")
            if not isinstance(element_type, str) or element_type not in {"text", "qr", "code128", "image"}:
                raise LocalizedValueError("error.template_invalid")
            required_keys = image_keys if element_type == "image" else base_keys
            value = element.get("value")
            if set(element) != required_keys or not isinstance(value, str) or not value:
                raise LocalizedValueError("error.template_invalid")
            if any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise LocalizedValueError("error.template_invalid")
            try:
                value_bytes = value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise LocalizedValueError("error.template_invalid") from exc
            if element_type == "qr" and len(value_bytes) > MAX_QR_BYTES:
                raise LocalizedValueError("error.template_invalid")
            if element_type == "code128" and (
                len(value) > MAX_CODE128_LENGTH or any(not 32 <= ord(char) <= 126 for char in value)
            ):
                raise LocalizedValueError("error.template_invalid")
            if element_type == "text" and len(value) > MAX_TEXT_LENGTH:
                raise LocalizedValueError("error.template_invalid")
            if element_type == "image":
                if (
                    len(value) > 255
                    or not isinstance(element.get("asset_id"), str)
                    or not _ID_PATTERN.fullmatch(element["asset_id"])
                    or not isinstance(element.get("asset_sha256"), str)
                    or not _HASH_PATTERN.fullmatch(element["asset_sha256"])
                    or element.get("asset_format") not in {"png", "svg"}
                ):
                    raise LocalizedValueError("error.template_invalid")
            bounds: dict[str, float] = {}
            for key in ("x_mm", "y_mm", "width_mm", "height_mm"):
                raw = element.get(key)
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    raise LocalizedValueError("error.template_invalid")
                try:
                    number = float(raw)
                except OverflowError as exc:
                    raise LocalizedValueError("error.template_invalid") from exc
                if not math.isfinite(number):
                    raise LocalizedValueError("error.template_invalid")
                bounds[key] = number
            if (
                bounds["x_mm"] < 0
                or bounds["y_mm"] < 0
                or bounds["width_mm"] <= 0
                or bounds["height_mm"] <= 0
                or bounds["x_mm"] + bounds["width_mm"] > media.width_mm
                or bounds["y_mm"] + bounds["height_mm"] > media.height_mm
            ):
                raise LocalizedValueError("error.template_invalid")
            clean_element: dict[str, object] = {
                "type": element_type,
                "value": value,
                "x_mm": element["x_mm"],
                "y_mm": element["y_mm"],
                "width_mm": element["width_mm"],
                "height_mm": element["height_mm"],
            }
            if element_type == "image":
                clean_element.update({
                    "asset_id": element["asset_id"],
                    "asset_sha256": element["asset_sha256"],
                    "asset_format": element["asset_format"],
                })
            clean_elements.append(clean_element)
        return name.strip(), media_id, clean_elements

    def _validate_record(self, data: object, identifier: str, directory_fd: int) -> dict[str, object]:
        if not isinstance(data, dict):
            raise LocalizedValueError("error.template_corrupt")
        if type(data.get("schema_version")) is int and data["schema_version"] != SCHEMA_VERSION:
            raise LocalizedValueError("error.template_version_unknown")
        required = {"schema_version", "id", "name", "media_id", "elements", "created_at", "updated_at"}
        if set(data) != required or type(data.get("schema_version")) is not int:
            raise LocalizedValueError("error.template_corrupt")
        if data.get("id") != identifier:
            raise LocalizedValueError("error.template_corrupt")
        try:
            name, media_id, elements = self._validate_model({
                "name": data.get("name"),
                "media_id": data.get("media_id"),
                "elements": data.get("elements"),
            }, allow_empty=True)
        except LocalizedValueError as exc:
            raise LocalizedValueError("error.template_corrupt") from exc
        try:
            for element in elements:
                if element["type"] == "image":
                    verify_asset_reference(directory_fd, element)
        except LocalizedValueError as exc:
            raise LocalizedValueError("error.template_corrupt") from exc
        created_at = data.get("created_at")
        updated_at = data.get("updated_at")
        if not isinstance(created_at, str) or not isinstance(updated_at, str):
            raise LocalizedValueError("error.template_corrupt")
        try:
            if len(created_at) > 32 or len(updated_at) > 32:
                raise ValueError
            datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise LocalizedValueError("error.template_corrupt") from exc
        return {
            "schema_version": SCHEMA_VERSION,
            "id": identifier,
            "name": name,
            "media_id": media_id,
            "elements": elements,
            "created_at": created_at,
            "updated_at": updated_at,
        }

    def _read_record_data(self, directory_fd: int, identifier: str) -> object:
        filename = self._record_name(identifier)
        try:
            descriptor = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
        except FileNotFoundError as exc:
            raise LocalizedValueError("error.template_not_found") from exc
        except OSError as exc:
            raise LocalizedValueError("error.template_corrupt") from exc
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_size > MAX_TEMPLATE_BYTES
            ):
                raise LocalizedValueError("error.template_corrupt")
            chunks = bytearray()
            while len(chunks) <= MAX_TEMPLATE_BYTES:
                block = os.read(descriptor, min(8192, MAX_TEMPLATE_BYTES + 1 - len(chunks)))
                if not block:
                    break
                chunks.extend(block)
            if len(chunks) > MAX_TEMPLATE_BYTES:
                raise LocalizedValueError("error.template_corrupt")
        finally:
            os.close(descriptor)
        try:
            data = json.loads(chunks, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError) as exc:
            raise LocalizedValueError("error.template_corrupt") from exc
        return data

    def _read_record(self, directory_fd: int, identifier: str) -> dict[str, object]:
        return self._validate_record(self._read_record_data(directory_fd, identifier), identifier, directory_fd)

    @staticmethod
    def _encode(record: dict[str, object]) -> bytes:
        try:
            content = (json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise LocalizedValueError("error.template_invalid") from exc
        if len(content) > MAX_TEMPLATE_BYTES:
            raise LocalizedValueError("error.template_invalid")
        return content

    @staticmethod
    def _reject_overlaps(elements: list[dict[str, object]]) -> None:
        for index, first in enumerate(elements):
            for second in elements[index + 1:]:
                if (
                    first["x_mm"] < second["x_mm"] + second["width_mm"]
                    and second["x_mm"] < first["x_mm"] + first["width_mm"]
                    and first["y_mm"] < second["y_mm"] + second["height_mm"]
                    and second["y_mm"] < first["y_mm"] + first["height_mm"]
                ):
                    raise LocalizedValueError("error.layout_overlap")

    @staticmethod
    def _usage(directory_fd: int) -> tuple[int, int]:
        count = 0
        size = 0
        for filename in os.listdir(directory_fd):
            if not filename.endswith(".json") or not _ID_PATTERN.fullmatch(filename[:-5]):
                continue
            try:
                info = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            count += 1
            size += info.st_size
        return count, size

    @staticmethod
    def _atomic_write(directory_fd: int, filename: str, content: bytes) -> None:
        temporary = f".{secrets.token_hex(16)}.tmp"
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb", closefd=False) as output:
                output.write(content)
                output.flush()
                os.fsync(descriptor)
            os.replace(temporary, filename, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            os.fsync(directory_fd)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            raise
        finally:
            os.close(descriptor)

    def list_templates(self) -> tuple[list[dict[str, object]], list[dict[str, str]]]:
        templates: list[dict[str, object]] = []
        errors: list[dict[str, str]] = []
        with self._locked_directory() as directory_fd:
            identifiers = sorted(
                filename[:-5]
                for filename in os.listdir(directory_fd)
                if filename.endswith(".json") and _ID_PATTERN.fullmatch(filename[:-5])
            )
            for identifier in identifiers:
                try:
                    templates.append(self._read_record(directory_fd, identifier))
                except LocalizedValueError as exc:
                    errors.append({"id": identifier, "error_code": exc.key})
        return templates, errors

    def media_references(self) -> tuple[set[str], bool]:
        references: set[str] = set()
        uncertain = False
        try:
            with self._locked_directory() as directory_fd:
                identifiers = sorted(
                    filename[:-5]
                    for filename in os.listdir(directory_fd)
                    if filename.endswith(".json") and _ID_PATTERN.fullmatch(filename[:-5])
                )
                for identifier in identifiers:
                    try:
                        data = self._read_record_data(directory_fd, identifier)
                    except LocalizedValueError:
                        uncertain = True
                        continue
                    media_id = data.get("media_id") if isinstance(data, dict) else None
                    if not isinstance(media_id, str) or not _MEDIA_REFERENCE_PATTERN.fullmatch(media_id):
                        uncertain = True
                        continue
                    references.add(media_id)
        except OSError:
            return references, True
        return references, uncertain

    def get(self, identifier: str) -> dict[str, object]:
        with self._locked_directory() as directory_fd:
            return self._read_record(directory_fd, identifier)

    def upload_asset(self, owner: str, contents: bytes) -> dict[str, object]:
        with self._locked_directory() as directory_fd:
            return store_upload_asset(directory_fd, owner, contents)

    def get_asset(
        self, asset_id: str, asset_sha256: str, asset_format: str, owner: str | None = None,
    ) -> bytes:
        element: dict[str, object] = {
            "type": "image",
            "asset_id": asset_id,
            "asset_sha256": asset_sha256,
            "asset_format": asset_format,
        }
        with self._locked_directory() as directory_fd:
            return read_asset(directory_fd, element, owner)

    def _cleanup_assets(self, directory_fd: int) -> None:
        try:
            cleanup_unreferenced_assets(directory_fd)
        except OSError as exc:
            logger.warning("image asset cleanup failed error_type=%s", type(exc).__name__)

    def create(self, data: object, owner: str | None = None) -> dict[str, object]:
        name, media_id, elements = self._validate_model(data)
        self._reject_overlaps(elements)
        identifier = str(uuid.uuid4())
        timestamp = _now()
        record: dict[str, object] = {
            "schema_version": SCHEMA_VERSION,
            "id": identifier,
            "name": name,
            "media_id": media_id,
            "elements": elements,
            "created_at": timestamp,
            "updated_at": timestamp,
        }
        content = self._encode(record)
        with self._locked_directory() as directory_fd:
            count, size = self._usage(directory_fd)
            if count >= MAX_TEMPLATES:
                raise LocalizedValueError("error.template_library_full", {"max": MAX_TEMPLATES})
            if size + len(content) > MAX_LIBRARY_BYTES:
                raise LocalizedValueError("error.template_library_full", {"max": MAX_TEMPLATES})
            promoted = promote_assets(directory_fd, elements, owner)
            try:
                self._atomic_write(directory_fd, f"{identifier}.json", content)
            except BaseException:
                rollback_promoted_assets(directory_fd, owner, promoted)
                raise
            try:
                remove_staged_assets(directory_fd, elements, owner)
            except OSError as exc:
                logger.warning("staged image cleanup failed error_type=%s", type(exc).__name__)
            self._cleanup_assets(directory_fd)
        return record

    def update(self, identifier: str, data: object, owner: str | None = None) -> dict[str, object]:
        name, media_id, elements = self._validate_model(data)
        self._reject_overlaps(elements)
        content: bytes
        with self._locked_directory() as directory_fd:
            existing = self._read_record(directory_fd, identifier)
            record: dict[str, object] = {
                "schema_version": SCHEMA_VERSION,
                "id": identifier,
                "name": name,
                "media_id": media_id,
                "elements": elements,
                "created_at": existing["created_at"],
                "updated_at": _now(),
            }
            content = self._encode(record)
            _, size = self._usage(directory_fd)
            old_size = os.stat(self._record_name(identifier), dir_fd=directory_fd, follow_symlinks=False).st_size
            if size - old_size + len(content) > MAX_LIBRARY_BYTES:
                raise LocalizedValueError("error.template_library_full", {"max": MAX_TEMPLATES})
            promoted = promote_assets(directory_fd, elements, owner)
            try:
                self._atomic_write(directory_fd, self._record_name(identifier), content)
            except BaseException:
                rollback_promoted_assets(directory_fd, owner, promoted)
                raise
            try:
                remove_staged_assets(directory_fd, elements, owner)
            except OSError as exc:
                logger.warning("staged image cleanup failed error_type=%s", type(exc).__name__)
            self._cleanup_assets(directory_fd)
        return record

    def delete(self, identifier: str) -> bool:
        with self._locked_directory() as directory_fd:
            self._read_record(directory_fd, identifier)
            os.unlink(self._record_name(identifier), dir_fd=directory_fd)
            os.fsync(directory_fd)
            self._cleanup_assets(directory_fd)
        return True