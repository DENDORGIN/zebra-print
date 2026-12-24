"""Bounded TCP transport for trusted ZPL payloads."""

from __future__ import annotations

import socket
from pathlib import Path

from zebra_print.profiles import PrinterProfile

CONNECT_TIMEOUT = 4
SEND_TIMEOUT = 20


class ConnectionFailed(Exception):
    """The TCP connection was not established."""


class SendOutcomeUnknown(Exception):
    """The TCP connection was made, but full delivery is unknown."""


def send_file(path: Path, profile: PrinterProfile) -> int:
    connected = False
    try:
        with socket.create_connection((profile.host.strip("[]"), profile.port), CONNECT_TIMEOUT) as stream:
            connected = True
            stream.settimeout(SEND_TIMEOUT)
            sent = 0
            with path.open("rb") as source:
                while chunk := source.read(64 * 1024):
                    stream.sendall(chunk)
                    sent += len(chunk)
            stream.shutdown(socket.SHUT_WR)
            return sent
    except OSError as exc:
        if connected:
            raise SendOutcomeUnknown from exc
        raise ConnectionFailed from exc

