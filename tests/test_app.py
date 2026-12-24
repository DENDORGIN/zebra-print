from __future__ import annotations

import http.client
import json
import re
import socket
import threading

from zebra_print.app import LocalPrintServer


def _http_request(server, method, path, body=b"", headers=None):
    connection = http.client.HTTPConnection(*server.server_address, timeout=5)
    connection.request(method, path, body=body, headers=headers or {})
    response = connection.getresponse()
    result = response.status, response.read(), dict(response.getheaders())
    connection.close()
    return result


def test_http_session_settings_and_zpl_print(tmp_path):
    printer = socket.socket()
    printer.bind(("127.0.0.1", 0))
    printer.listen()
    printer_port = printer.getsockname()[1]
    captured = bytearray()

    def collect():
        connection, _ = printer.accept()
        with connection:
            while chunk := connection.recv(4096):
                captured.extend(chunk)
        printer.close()

    receiving = threading.Thread(target=collect)
    receiving.start()
    server = LocalPrintServer(("127.0.0.1", 0), tmp_path / "settings.json", tmp_path / "jobs")
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        status, _, headers = _http_request(server, "GET", "/")
        assert status == 200
        cookie = next(value for name, value in headers.items() if name.lower() == "set-cookie").split(";", 1)[0]
        _, body, _ = _http_request(server, "GET", "/", headers={"Cookie": cookie})
        csrf = re.search(rb'<meta name="csrf-token" content="([^"]+)"', body).group(1).decode()
        profile_data = json.dumps(
            {"name": "Fixture", "host": "127.0.0.1", "port": printer_port, "dpi": 203}
        ).encode()
        common = {"Cookie": cookie, "Origin": f"http://127.0.0.1:{server.server_address[1]}", "X-CSRF-Token": csrf}
        status, _, _ = _http_request(
            server,
            "POST",
            "/settings/printer",
            profile_data,
            {**common, "Content-Type": "application/json"},
        )
        assert status == 200
        payload = b"^XA\ntrusted synthetic label\n^XZ\n"
        status, created, _ = _http_request(
            server,
            "POST",
            "/jobs",
            payload,
            {**common, "Content-Type": "application/octet-stream", "X-Filename": "fixture.zpl"},
        )
        assert status == 201
        job_id = json.loads(created)["id"]
        status, printed, _ = _http_request(
            server,
            "POST",
            f"/jobs/{job_id}/print",
            b"{}",
            {**common, "Content-Type": "application/json"},
        )
        assert status == 200
        assert json.loads(printed)["state"] == "sent"
        receiving.join(timeout=3)
        assert bytes(captured) == payload
        assert _http_request(server, "GET", f"/jobs/{job_id}")[0] == 404
    finally:
        server.shutdown()
        server.server_close()
        serving.join(timeout=2)


def test_rejects_bad_host_and_cross_origin_mutation(tmp_path):
    server = LocalPrintServer(("127.0.0.1", 0), tmp_path / "settings.json", tmp_path / "jobs")
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        status, _, _ = _http_request(server, "GET", "/", headers={"Host": "attacker.example"})
        assert status == 400
        status, _, _ = _http_request(
            server,
            "POST",
            "/settings/printer",
            b'{"name":"test","host":"127.0.0.1","port":9100,"dpi":203}',
            {"Host": f"127.0.0.1:{server.server_address[1]}", "Origin": "http://attacker.example", "Content-Type": "application/json"},
        )
        assert status == 403
    finally:
        server.shutdown()
        server.server_close()
        serving.join(timeout=2)


def test_rejected_post_closes_request_body_before_next_request(tmp_path):
    server = LocalPrintServer(("127.0.0.1", 0), tmp_path / "settings.json", tmp_path / "jobs")
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        _, _, response_headers = _http_request(server, "GET", "/")
        cookie = next(
            value for name, value in response_headers.items() if name.lower() == "set-cookie"
        ).split(";", 1)[0]
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        connection.request(
            "POST",
            "/settings/printer",
            body=b'{"name":"fixture"}',
            headers={
                "Cookie": cookie,
                "Origin": f"http://127.0.0.1:{server.server_address[1]}",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        assert response.status == 403
        response.read()
        connection.request("GET", "/", headers={"Cookie": cookie})
        assert connection.getresponse().status == 200
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        serving.join(timeout=2)


def test_upload_rejected_before_body_read_closes_connection(tmp_path):
    server = LocalPrintServer(("127.0.0.1", 0), tmp_path / "settings.json", tmp_path / "jobs")
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        _, _, response_headers = _http_request(server, "GET", "/")
        cookie = next(
            value for name, value in response_headers.items() if name.lower() == "set-cookie"
        ).split(";", 1)[0]
        _, page, _ = _http_request(server, "GET", "/", headers={"Cookie": cookie})
        csrf = re.search(rb'<meta name="csrf-token" content="([^"]+)"', page).group(1).decode()
        origin = f"http://127.0.0.1:{server.server_address[1]}"
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        connection.request(
            "POST",
            "/jobs",
            body=b"^XA^XZ",
            headers={
                "Cookie": cookie,
                "Origin": origin,
                "X-CSRF-Token": csrf,
                "X-Filename": "fixture.zpl",
                "Content-Type": "application/octet-stream",
            },
        )
        rejected = connection.getresponse()
        assert rejected.status == 409
        assert rejected.will_close
        rejected.read()

        profile_data = json.dumps(
            {"name": "Fixture", "host": "127.0.0.1", "port": 9100, "dpi": 203}
        ).encode()
        connection.request(
            "POST",
            "/settings/printer",
            body=profile_data,
            headers={
                "Cookie": cookie,
                "Origin": origin,
                "X-CSRF-Token": csrf,
                "Content-Type": "application/json",
            },
        )
        assert connection.getresponse().status == 200
        connection.close()
    finally:
        server.shutdown()
        server.server_close()
        serving.join(timeout=2)
