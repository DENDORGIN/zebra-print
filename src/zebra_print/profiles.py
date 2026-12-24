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
class PrinterProfile:
    identifier: str
    name: str
    host: str
    port: int
    dpi: int
    width_dots: int
    height_dots: int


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
        width_dots=100 * dots_per_mm,
        height_dots=150 * dots_per_mm,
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

