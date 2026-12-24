from __future__ import annotations

import json
import socket
import subprocess
import threading
import time

import pytest

from zebra_print import transport
from zebra_print.profiles import profile_from_data
from zebra_print.transport import ConnectionFailed, SendOutcomeUnknown, send_payload


def test_transport_sends_file_bytes_unchanged():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    received = bytearray()

    def receive():
        connection, _ = listener.accept()
        with connection:
            while chunk := connection.recv(4096):
                received.extend(chunk)
        listener.close()

    receiver = threading.Thread(target=receive)
    receiver.start()
    payload = b"^XA\ntrusted fixture\x00\xff\n^XZ\n"
    profile = profile_from_data({"host": "127.0.0.1", "port": port, "dpi": 203})

    assert send_payload(payload, profile) == len(payload)
    receiver.join(timeout=2)
    assert bytes(received) == payload


def test_connection_failure_is_distinguished_from_send():
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    profile = profile_from_data({"host": "127.0.0.1", "port": port, "dpi": 203})

    try:
        send_payload(b"^XA^XZ", profile)
    except ConnectionFailed:
        pass
    else:
        raise AssertionError("Expected the closed local port to reject the connection")


def test_slow_tcp_receiver_has_one_deadline_for_all_chunks(monkeypatch):
    received = bytearray()
    stop = threading.Event()
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        profile = profile_from_data({"host": "127.0.0.1", "port": listener.getsockname()[1], "dpi": 203})
        original_connect = transport._connect

        def connect(host, port):
            stream = original_connect(host, port)
            stream.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            return stream

        def receive():
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(1)
                while not stop.is_set() and (data := peer.recv(4096)):
                    received.extend(data)
                    stop.wait(0.03)

        receiver = threading.Thread(target=receive, daemon=True)
        receiver.start()
        monkeypatch.setattr(transport, "_connect", connect)
        monkeypatch.setattr(transport, "SEND_TIMEOUT", 0.3)
        monkeypatch.setattr(transport, "CHUNK_BYTES", 4096)
        payload = b"Z" * (512 * 1024)
        start = time.monotonic()
        try:
            with pytest.raises(SendOutcomeUnknown):
                send_payload(payload, profile)
            assert time.monotonic() - start < 0.8
        finally:
            stop.set()
            receiver.join(timeout=2)
        assert 0 < len(received) < len(payload)


def test_second_chunk_uses_only_remaining_write_time(monkeypatch):
    class DelayedSocket:
        def __init__(self):
            self.clock = 0.0
            self.budgets = []
            self.written = []

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, seconds):
            self.budgets.append(seconds)

        def sendall(self, data):
            if self.budgets[-1] < 0.75:
                raise TimeoutError
            self.clock += 0.75
            self.written.append(bytes(data))

    stream = DelayedSocket()
    monkeypatch.setattr(transport, "_connect", lambda *_: stream)
    monkeypatch.setattr(transport.time, "monotonic", lambda: stream.clock)
    monkeypatch.setattr(transport, "SEND_TIMEOUT", 1.0)
    monkeypatch.setattr(transport, "CHUNK_BYTES", 4)
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    with pytest.raises(SendOutcomeUnknown):
        send_payload(b"first---", profile)
    assert stream.written == [b"firs"]
    assert stream.budgets == [1.0, 0.25]


def test_connection_deadline_is_shared_by_resolution_and_all_addresses(monkeypatch):
    class Clock:
        value = 100.0

    clock = Clock()
    timeouts = []
    address_rows = [
        [socket.AF_INET, socket.SOCK_STREAM, 6, "", ["192.0.2.1", 9100]],
        [socket.AF_INET, socket.SOCK_STREAM, 6, "", ["192.0.2.2", 9100]],
    ]

    def resolve(*args, timeout, **kwargs):
        timeouts.append(timeout)
        clock.value += 1.0
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(address_rows))

    socket_timeouts = []

    class RefusedSocket:
        def __init__(self):
            self.index = len(socket_timeouts)
            self.timeout = None

        def settimeout(self, value):
            self.timeout = value
            socket_timeouts.append(value)

        def connect(self, _address):
            if self.index == 0:
                clock.value += 2.5
            else:
                clock.value += 0.6
            raise OSError("fixture connection refused")

        def close(self):
            pass

    monkeypatch.setattr(transport.subprocess, "run", resolve)
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock.value)
    monkeypatch.setattr(transport.socket, "socket", lambda *_: RefusedSocket())

    with pytest.raises(ConnectionFailed):
        transport._connect("printer.example", 9100)

    assert timeouts == [4.0]
    assert socket_timeouts == [3.0, 0.5]


def test_slow_name_resolution_expires_with_connection_budget(monkeypatch):
    class Clock:
        value = 50.0

    clock = Clock()
    budgets = []
    created_sockets = []

    def hang_until_timeout(args, *, timeout, **kwargs):
        budgets.append(timeout)
        clock.value += timeout
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(transport.subprocess, "run", hang_until_timeout)
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock.value)
    monkeypatch.setattr(transport.socket, "socket", lambda *_: created_sockets.append(True))

    with pytest.raises(ConnectionFailed):
        transport._connect("printer.example", 9100)

    assert budgets == [4.0]
    assert created_sockets == []
