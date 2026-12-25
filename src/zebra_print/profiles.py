"""Printer profile validation and private configuration storage."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import stat
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from zebra_print.i18n import LocalizedValueError


@dataclass(frozen=True)
class MediaProfile:
    identifier: str
    name: str
    width_mm: int
    height_mm: int

    @property
    def orientation(self) -> str:
        return "landscape" if self.width_mm > self.height_mm else "portrait"


MEDIA_PROFILES = (
    MediaProfile("100x150", "100 × 150 mm", 100, 150),
    MediaProfile("40x25", "40 × 25 mm", 40, 25),
    MediaProfile("32x25", "32 × 25 mm", 32, 25),
    MediaProfile("57x43", "57 × 43 mm", 57, 43),
    MediaProfile("50x30", "50 × 30 mm", 50, 30),
)
MEDIA_BY_ID = {media.identifier: media for media in MEDIA_PROFILES}
MEDIA_SCHEMA_VERSION = 1
MAX_CUSTOM_MEDIA = 100
MAX_MEDIA_FILE_BYTES = 64 * 1024
MAX_MEDIA_DOTS = 24_000_000
_MEDIA_ID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("Invalid JSON number")


class MediaCatalog:
    """Versioned private storage for custom media sizes, plus immutable built-ins."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._custom: list[MediaProfile] = []
        self._failed = False
        try:
            self._custom = self._read()
        except (OSError, TypeError, ValueError, LocalizedValueError):
            self._failed = True

    def _read(self) -> list[MediaProfile]:
        try:
            descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return []
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size > MAX_MEDIA_FILE_BYTES
            ):
                raise ValueError("Invalid media catalog file")
            content = bytearray()
            while len(content) <= MAX_MEDIA_FILE_BYTES:
                block = os.read(descriptor, min(8192, MAX_MEDIA_FILE_BYTES + 1 - len(content)))
                if not block:
                    break
                content.extend(block)
            if len(content) > MAX_MEDIA_FILE_BYTES:
                raise ValueError("Media catalog file is too large")
        finally:
            os.close(descriptor)
        data = json.loads(content, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if (
            not isinstance(data, dict)
            or set(data) != {"schema_version", "media"}
            or type(data.get("schema_version")) is not int
            or data["schema_version"] != MEDIA_SCHEMA_VERSION
            or not isinstance(data.get("media"), list)
            or len(data["media"]) > MAX_CUSTOM_MEDIA
        ):
            raise ValueError("Invalid media catalog schema")
        records: list[MediaProfile] = []
        identifiers: set[str] = set()
        names = {media.name.casefold() for media in MEDIA_PROFILES}
        dimensions = {(media.width_mm, media.height_mm) for media in MEDIA_PROFILES}
        for raw in data["media"]:
            if not isinstance(raw, dict) or set(raw) != {"id", "name", "width_mm", "height_mm"}:
                raise ValueError("Invalid media record")
            identifier = raw.get("id")
            if (
                not isinstance(identifier, str)
                or not _MEDIA_ID_PATTERN.fullmatch(identifier)
                or identifier in identifiers
            ):
                raise ValueError("Invalid media identifier")
            media = self._validated_media(
                {key: raw[key] for key in ("name", "width_mm", "height_mm")}
            )
            if media.name.casefold() in names or (media.width_mm, media.height_mm) in dimensions:
                raise ValueError("Duplicate media name or size")
            identifiers.add(identifier)
            names.add(media.name.casefold())
            dimensions.add((media.width_mm, media.height_mm))
            records.append(MediaProfile(identifier, media.name, media.width_mm, media.height_mm))
        return records

    @staticmethod
    def _validated_media(data: object) -> MediaProfile:
        if not isinstance(data, dict) or set(data) != {"name", "width_mm", "height_mm"}:
            raise LocalizedValueError("error.media_invalid")
        name = data.get("name")
        width = data.get("width_mm")
        height = data.get("height_mm")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name.strip()) > 80
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or isinstance(width, bool)
            or not isinstance(width, int)
            or isinstance(height, bool)
            or not isinstance(height, int)
            or not 1 <= width <= 999
            or not 1 <= height <= 999
            or width * height * 12 * 12 > MAX_MEDIA_DOTS
        ):
            raise LocalizedValueError("error.media_invalid")
        try:
            clean_name = name.strip()
            clean_name.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise LocalizedValueError("error.media_invalid") from exc
        return MediaProfile("", clean_name, width, height)

    def ensure_healthy(self) -> None:
        if self._failed:
            raise LocalizedValueError("error.media_storage_failed")

    def display(self) -> list[MediaProfile]:
        with self._lock:
            return [*MEDIA_PROFILES, *self._custom]

    def list(self) -> list[MediaProfile]:
        with self._lock:
            self.ensure_healthy()
            return [*MEDIA_PROFILES, *self._custom]

    def resolve(self, identifier: str) -> MediaProfile | None:
        if not isinstance(identifier, str):
            return None
        with self._lock:
            media = MEDIA_BY_ID.get(identifier)
            if media is not None:
                return media
            if self._failed:
                return None
            return next((item for item in self._custom if item.identifier == identifier), None)

    def _validate_unique(self, media: MediaProfile, *, exclude_id: str | None = None) -> None:
        for existing in [*MEDIA_PROFILES, *self._custom]:
            if existing.identifier == exclude_id:
                continue
            if (
                existing.name.casefold() == media.name.casefold()
                or (existing.width_mm, existing.height_mm) == (media.width_mm, media.height_mm)
            ):
                raise LocalizedValueError("error.media_invalid")

    def _write(self, records: list[MediaProfile]) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        document = {
            "schema_version": MEDIA_SCHEMA_VERSION,
            "media": [
                {"id": item.identifier, "name": item.name, "width_mm": item.width_mm, "height_mm": item.height_mm}
                for item in records
            ],
        }
        contents = (json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(contents) > MAX_MEDIA_FILE_BYTES:
            raise LocalizedValueError("error.media_limit", {"max": MAX_CUSTOM_MEDIA})
        descriptor, temporary_name = tempfile.mkstemp(prefix=".media-", suffix=".tmp", dir=self.path.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                descriptor = -1
                output.write(contents)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_name, self.path)
            try:
                directory_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
        except BaseException:
            if descriptor >= 0:
                os.close(descriptor)
            Path(temporary_name).unlink(missing_ok=True)
            raise

    def create(self, data: object) -> MediaProfile:
        media = self._validated_media(data)
        with self._lock:
            self.ensure_healthy()
            if len(self._custom) >= MAX_CUSTOM_MEDIA:
                raise LocalizedValueError("error.media_limit", {"max": MAX_CUSTOM_MEDIA})
            self._validate_unique(media)
            created = MediaProfile(str(uuid.uuid4()), media.name, media.width_mm, media.height_mm)
            records = [*self._custom, created]
            self._write(records)
            self._custom = records
            return created

    def update(
        self, identifier: str, data: object, *, is_in_use: Callable[[str], bool] | None = None,
    ) -> MediaProfile:
        media = self._validated_media(data)
        with self._lock:
            self.ensure_healthy()
            if identifier in MEDIA_BY_ID:
                raise LocalizedValueError("error.media_readonly")
            existing = next((item for item in self._custom if item.identifier == identifier), None)
            if existing is None:
                raise LocalizedValueError("error.media_not_found")
            geometry_changed = (existing.width_mm, existing.height_mm) != (media.width_mm, media.height_mm)
            if geometry_changed and is_in_use and is_in_use(identifier):
                raise LocalizedValueError("error.media_in_use")
            self._validate_unique(media, exclude_id=identifier)
            updated = MediaProfile(identifier, media.name, media.width_mm, media.height_mm)
            records = [updated if item.identifier == identifier else item for item in self._custom]
            self._write(records)
            self._custom = records
            return updated

    def delete(self, identifier: str, *, is_in_use: Callable[[str], bool] | None = None) -> bool:
        with self._lock:
            self.ensure_healthy()
            if identifier in MEDIA_BY_ID:
                raise LocalizedValueError("error.media_readonly")
            existing = next((item for item in self._custom if item.identifier == identifier), None)
            if existing is None:
                raise LocalizedValueError("error.media_not_found")
            if is_in_use and is_in_use(identifier):
                raise LocalizedValueError("error.media_in_use")
            records = [item for item in self._custom if item.identifier != identifier]
            self._write(records)
            self._custom = records
            return True


@dataclass(frozen=True)
class PrinterProfile:
    identifier: str
    name: str
    host: str
    port: int
    dpi: int
    media_id: str
    media_width_mm: int
    media_height_mm: int
    width_dots: int
    height_dots: int

    @property
    def media_orientation(self) -> str:
        return "landscape" if self.media_width_mm > self.media_height_mm else "portrait"


def validate_host(value: str) -> str:
    host = value.strip()
    if not host or len(host) > 253 or any(char.isspace() for char in host):
        raise LocalizedValueError("error.printer_address_invalid")
    if any(char in host for char in "/\\@?#%"):
        raise LocalizedValueError("error.printer_host_only")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        if host.startswith("[") and host.endswith("]"):
            try:
                return f"[{ipaddress.IPv6Address(host[1:-1])}]"
            except ipaddress.AddressValueError as exc:
                raise LocalizedValueError("error.printer_ipv6_invalid") from exc
        hostname = host[:-1] if host.endswith(".") else host
        if not hostname or any(
            not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in hostname.split(".")
        ):
            raise LocalizedValueError("error.printer_address_invalid")
        return hostname


def profile_from_data(
    data: dict[str, object], media_resolver: Callable[[str], MediaProfile | None] | None = None,
) -> PrinterProfile:
    dpi = data.get("dpi")
    if dpi not in (203, 300):
        raise LocalizedValueError("error.printer_dpi_invalid")
    media_id = data.get("media_id", "100x150")
    if not isinstance(media_id, str):
        raise LocalizedValueError("error.printer_media_invalid")
    media = (media_resolver or MEDIA_BY_ID.get)(media_id)
    if media is None:
        raise LocalizedValueError("error.printer_media_invalid")
    host = validate_host(str(data.get("host", "")))
    name = str(data.get("name", "")).strip()[:80] or "Zebra"
    port = data.get("port", 9100)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise LocalizedValueError("error.printer_port_invalid")
    dots_per_mm = 8 if dpi == 203 else 12
    return PrinterProfile(
        identifier="default",
        name=name,
        host=host,
        port=port,
        dpi=dpi,
        media_id=media.identifier,
        media_width_mm=media.width_mm,
        media_height_mm=media.height_mm,
        width_dots=media.width_mm * dots_per_mm,
        height_dots=media.height_mm * dots_per_mm,
    )


def config_path() -> Path:
    configured = os.environ.get("ZEBRA_PRINT_CONFIG")
    if configured:
        return Path(configured).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "zebra-print" / "printer.json"


def save_profile(path: Path, profile: PrinterProfile) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    contents = {
        "name": profile.name,
        "host": profile.host,
        "port": profile.port,
        "dpi": profile.dpi,
        "media_id": profile.media_id,
    }
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".printer-", suffix=".tmp", dir=path.parent, text=True
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(contents, output, ensure_ascii=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_name, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        Path(temporary_name).unlink(missing_ok=True)
        raise


def load_profile(
    path: Path, media_resolver: Callable[[str], MediaProfile | None] | None = None,
) -> PrinterProfile | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return profile_from_data(data, media_resolver)
    except (ValueError, TypeError):
        return None

