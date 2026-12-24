"""Bounded TCP transport for trusted ZPL payloads."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time

from zebra_print.profiles import PrinterProfile

CONNECT_TIMEOUT = 4
SEND_TIMEOUT = 20
CHUNK_BYTES = 64 * 1024
MAX_RESOLVED_ADDRESSES = 64

_RESOLVE_SCRIPT = """
import json
import socket
import sys

addresses = socket.getaddrinfo(sys.argv[1], int(sys.argv[2]), type=socket.SOCK_STREAM)
print(json.dumps([
    [family, socktype, proto, canonname, sockaddr]
    for family, socktype, proto, canonname, sockaddr in addresses[:64]
]))
"""


class ConnectionFailed(Exception):
    """The TCP connection was not established."""


class SendOutcomeUnknown(Exception):
    """The TCP connection was made, but full delivery is unknown."""


def _resolve_addresses(host: str, port: int, timeout: float) -> list[tuple[int, int, int, str, tuple]]:
    try:
        result = subprocess.run(
            [sys.executable, "-c", _RESOLVE_SCRIPT, host, str(port)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
        )
        entries = json.loads(result.stdout)
        if not isinstance(entries, list):
            raise ValueError("Invalid address list")
        addresses = []
        for entry in entries[:MAX_RESOLVED_ADDRESSES]:
            if not isinstance(entry, list) or len(entry) != 5:
                raise ValueError("Invalid resolved address")
            family, socktype, proto, canonname, sockaddr = entry
            if family not in (socket.AF_INET, socket.AF_INET6) or socktype != socket.SOCK_STREAM:
                continue
            if not isinstance(sockaddr, list):
                raise ValueError("Invalid socket address")
            addresses.append((family, socktype, int(proto), str(canonname), tuple(sockaddr)))
        return addresses
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        raise ConnectionFailed from exc


def _connect(host: str, port: int) -> socket.socket:
    deadline = time.monotonic() + CONNECT_TIMEOUT
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ConnectionFailed
    addresses = _resolve_addresses(host, port, remaining)
    if time.monotonic() >= deadline:
        raise ConnectionFailed

    last_error: OSError | None = None
    for family, socktype, proto, _, sockaddr in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        stream: socket.socket | None = None
        try:
            stream = socket.socket(family, socktype, proto)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stream.close()
                break
            stream.settimeout(remaining)
            stream.connect(sockaddr)
            if time.monotonic() >= deadline:
                raise socket.timeout("TCP connection deadline exceeded")
            return stream
        except OSError as exc:
            last_error = exc
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
    if last_error is not None:
        raise ConnectionFailed from last_error
    raise ConnectionFailed


def send_payload(payload: bytes, profile: PrinterProfile) -> int:
    stream = _connect(profile.host.strip("[]"), profile.port)

    try:
        with stream:
            deadline = time.monotonic() + SEND_TIMEOUT
            view = memoryview(payload)
            for offset in range(0, len(view), CHUNK_BYTES):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("ZPL send deadline exceeded")
                stream.settimeout(remaining)
                stream.sendall(view[offset : offset + CHUNK_BYTES])
            if time.monotonic() >= deadline:
                raise TimeoutError("ZPL send deadline exceeded")
            stream.shutdown(socket.SHUT_WR)
    except OSError as exc:
        raise SendOutcomeUnknown from exc
    return len(payload)
