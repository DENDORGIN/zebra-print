"""Printer profile validation and private configuration storage."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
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


def profile_from_data(data: dict[str, object]) -> PrinterProfile:
    dpi = data.get("dpi")
    if dpi not in (203, 300):
        raise LocalizedValueError("error.printer_dpi_invalid")
    media_id = data.get("media_id", "100x150")
    if not isinstance(media_id, str) or media_id not in MEDIA_BY_ID:
        raise LocalizedValueError("error.printer_media_invalid")
    media = MEDIA_BY_ID[media_id]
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


def load_profile(path: Path) -> PrinterProfile | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return profile_from_data(data)
    except (ValueError, TypeError):
        return None

