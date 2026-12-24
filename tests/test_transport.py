from __future__ import annotations

import socket
import threading

from zebra_print.profiles import profile_from_data
from zebra_print.transport import ConnectionFailed, send_file


def test_transport_sends_file_bytes_unchanged(tmp_path):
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
    file_path = tmp_path / "fixture.zpl"
    file_path.write_bytes(payload)
    profile = profile_from_data({"host": "127.0.0.1", "port": port, "dpi": 203})

    assert send_file(file_path, profile) == len(payload)
    receiver.join(timeout=2)
    assert bytes(received) == payload


def test_connection_failure_is_distinguished_from_send(tmp_path):
    file_path = tmp_path / "fixture.zpl"
    file_path.write_bytes(b"^XA^XZ")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    profile = profile_from_data({"host": "127.0.0.1", "port": port, "dpi": 203})

    try:
        send_file(file_path, profile)
    except ConnectionFailed:
        pass
    else:
        raise AssertionError("Expected the closed local port to reject the connection")
