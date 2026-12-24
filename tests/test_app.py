from __future__ import annotations

import http.client
import html
import json
import re
import socket
import threading
from contextlib import contextmanager

from zebra_print import app as app_module
from zebra_print.app import LocalPrintServer
from zebra_print.i18n import LocalizedValueError


def _http_request(server, method, path, body=b"", headers=None):
    connection = http.client.HTTPConnection(*server.server_address, timeout=5)
    connection.request(method, path, body=body, headers=headers or {})
    response = connection.getresponse()
    result = response.status, response.read(), dict(response.getheaders())
    connection.close()
    return result


@contextmanager
def _running_server(tmp_path):
    server = LocalPrintServer(("127.0.0.1", 0), tmp_path / "settings.json", tmp_path / "jobs")
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        serving.join(timeout=2)


def _session_headers(server):
    status, page, headers = _http_request(server, "GET", "/")
    assert status == 200
    cookie = headers["Set-Cookie"].split(";", 1)[0]
    csrf = re.search(rb'<meta name="csrf-token" content="([^"]+)"', page).group(1).decode()
    return {"Cookie": cookie, "Origin": f"http://127.0.0.1:{server.server_port}", "X-CSRF-Token": csrf}


def _save_printer(server, headers, name, port):
    status, body, _ = _http_request(
        server, "POST", "/settings/printer",
        json.dumps({"name": name, "host": "127.0.0.1", "port": port, "dpi": 203}).encode(),
        {**headers, "Content-Type": "application/json"},
    )
    assert status == 200
    return json.loads(body)["printer"]


def _upload(server, headers, revision, payload=b"^XA^XZ"):
    status, body, _ = _http_request(
        server, "POST", "/jobs", payload,
        {**headers, "Content-Type": "application/octet-stream", "X-Filename": "fixture.zpl",
         "X-Printer-Revision": revision},
    )
    return status, json.loads(body)


def _job_action(server, headers, job_id, action="print"):
    status, body, _ = _http_request(
        server, "POST", f"/jobs/{job_id}/{action}", b"{}",
        {**headers, "Content-Type": "application/json"},
    )
    return status, json.loads(body)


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
        status, saved, _ = _http_request(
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
            {**common, "Content-Type": "application/octet-stream", "X-Filename": "fixture.zpl",
             "X-Printer-Revision": json.loads(saved)["printer"]["revision"]},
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
        assert _job_action(server, common, job_id)[1]["job"] == {"id": job_id, "state": "sent"}
        assert not (tmp_path / "jobs" / job_id).exists()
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


def test_stale_tab_neither_prepares_nor_prints_to_wrong_printer(tmp_path):
    with _running_server(tmp_path) as server, socket.socket() as a, socket.socket() as b:
        for sink in (a, b):
            sink.bind(("127.0.0.1", 0))
            sink.listen()
            sink.setblocking(False)

        tab_one, tab_two = _session_headers(server), _session_headers(server)
        printer_a = _save_printer(server, tab_one, "Fixture A", a.getsockname()[1])
        code, old_job = _upload(server, tab_one, printer_a["revision"])
        assert code == 201 and old_job["printer"] == printer_a

        printer_b = _save_printer(server, tab_two, "Fixture B", b.getsockname()[1])
        assert _save_printer(server, tab_two, "Fixture B", b.getsockname()[1]) == printer_b
        status, stale = _upload(server, tab_one, printer_a["revision"])
        assert status == 409 and stale["printer"] == printer_b
        assert _job_action(server, tab_two, old_job["id"])[0] == 404
        status, rejected = _job_action(server, tab_one, old_job["id"])
        assert status == 409 and rejected["printer"] == printer_b
        assert not (tmp_path / "jobs" / old_job["id"]).exists()
        for sink in (a, b):
            try:
                unexpected, _ = sink.accept()
            except BlockingIOError:
                continue
            unexpected.close()
            raise AssertionError("A stale job reached a TCP receiver")

        expected = b"^XA^FDsecond synthetic label^FS^XZ"
        status, fresh = _upload(server, tab_one, printer_b["revision"], expected)
        assert status == 201 and fresh["printer"] == printer_b
        assert _job_action(server, tab_one, fresh["id"])[1]["state"] == "sent"
        b.settimeout(2)
        connection, _ = b.accept()
        with connection, connection.makefile("rb") as stream:
            assert stream.read() == expected


def test_discard_is_scoped_to_owner_and_removes_ready_payload(tmp_path):
    with _running_server(tmp_path) as server:
        owner, other = _session_headers(server), _session_headers(server)
        printer = _save_printer(server, owner, "Fixture", 9100)
        status, job = _upload(server, owner, printer["revision"])
        assert status == 201
        assert _job_action(server, other, job["id"], "discard")[0] == 404
        assert _job_action(server, owner, job["id"], "discard")[0] == 200
        assert not (tmp_path / "jobs" / job["id"]).exists()
        assert _job_action(server, owner, job["id"])[0] == 404


def test_first_page_uses_supported_browser_language(tmp_path):
    titles = {
        "en": "Prepare for printing",
        "pl": "Przygotuj do drukowania",
        "de": "Zum Drucken vorbereiten",
        "fr": "Préparer l’impression",
        "es": "Preparar para imprimir",
        "uk": "Підготувати до друку",
    }
    with _running_server(tmp_path) as server:
        for language, title in titles.items():
            status, body, _ = _http_request(
                server, "GET", "/", headers={"Accept-Language": language}
            )
            assert status == 200
            page = html.unescape(body.decode())
            assert f'<html lang="{language}">' in page
            assert title in page


def test_language_negotiation_quality_order_and_invalid_preferences(tmp_path):
    cases = [
        ({"Accept-Language": "de-AT"}, "de"),
        ({"Accept-Language": "ja, pl;q=0.8"}, "pl"),
        ({"Accept-Language": "en;q=0.4, fr;q=0.9"}, "fr"),
        ({"Accept-Language": "fr;q=0, uk;q=0.7"}, "uk"),
        ({"Accept-Language": "xx, ??;q=1"}, "en"),
        ({}, "en"),
        ({"Cookie": "zp_language=not-a-locale", "Accept-Language": "uk"}, "uk"),
        ({"Cookie": "zp_language=pl", "Accept-Language": "de"}, "pl"),
    ]
    with _running_server(tmp_path) as server:
        for headers, expected in cases:
            status, body, _ = _http_request(server, "GET", "/", headers=headers)
            assert status == 200
            assert f'<html lang="{expected}">'.encode() in body


def test_language_catalog_route_is_allowlisted(tmp_path):
    with _running_server(tmp_path) as server:
        status, body, headers = _http_request(server, "GET", "/i18n/pl.json")
        assert status == 200
        assert headers["Content-Type"] == "application/json; charset=utf-8"
        assert json.loads(body)["page.title"] == "Przygotuj do drukowania"
        assert _http_request(server, "GET", "/i18n/../app.py")[0] == 404
        assert _http_request(server, "GET", "/i18n/xx.json")[0] == 404


def test_language_setting_requires_session_origin_and_supported_code(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, body, response_headers = _http_request(
            server,
            "POST",
            "/settings/language",
            b'{"language":"fr"}',
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert json.loads(body)["language"] == "fr"
        assert "zp_language=fr" in response_headers["Set-Cookie"]

        status, body, _ = _http_request(
            server,
            "POST",
            "/settings/language",
            b'{"language":"xx"}',
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error"]

        status, body, response_headers = _http_request(
            server,
            "POST",
            "/settings/language",
            b'{"language":null}',
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert json.loads(body)["language"] == "en"
        assert "Max-Age=0" in response_headers["Set-Cookie"]

        status, _, _ = _http_request(
            server,
            "POST",
            "/settings/language",
            b'{"language":"de"}',
            {**headers, "Origin": "http://attacker.example", "Content-Type": "application/json"},
        )
        assert status == 403


def test_profile_validation_error_has_localized_stable_code(tmp_path):
    with _running_server(tmp_path) as server:
        headers = {**_session_headers(server), "Accept-Language": "fr"}
        status, body, _ = _http_request(
            server,
            "POST",
            "/settings/printer",
            json.dumps({"name": "Fixture", "host": "127.0.0.1", "port": 9100, "dpi": 999}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        payload = json.loads(body)
        assert status == 400
        assert payload["error_code"] == "error.printer_dpi_invalid"
        assert payload["error_params"] == {}
        assert payload["error"] == "Choisissez une résolution d’impression de 203 ou 300 dpi."


def test_pdf_validation_error_preserves_localized_numeric_parameter(tmp_path, monkeypatch):
    def reject_page_count(*_args):
        raise LocalizedValueError("error.pdf_pages_range", {"max": 25})

    monkeypatch.setattr(app_module, "convert_pdf", reject_page_count)
    with _running_server(tmp_path) as server:
        headers = {**_session_headers(server), "Accept-Language": "de"}
        printer = _save_printer(server, headers, "Fixture", 9100)
        status, body, _ = _http_request(
            server,
            "POST",
            "/jobs",
            b"%PDF-1.4\nsynthetic fixture",
            {
                **headers,
                "Content-Type": "application/octet-stream",
                "X-Filename": "fixture.pdf",
                "X-Printer-Revision": printer["revision"],
            },
        )
        payload = json.loads(body)
        assert status == 400
        assert payload["error_code"] == "error.pdf_pages_range"
        assert payload["error_params"] == {"max": 25}
        assert payload["error"] == "Die PDF-Datei muss zwischen 1 und 25 Seiten enthalten."


def test_printer_transfer_state_error_is_localized_and_stable(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.JobStore, "print_job", lambda *_args: "connection_failed")
    with _running_server(tmp_path) as server:
        headers = {**_session_headers(server), "Accept-Language": "es"}
        printer = _save_printer(server, headers, "Fixture", 9100)
        status, job = _upload(server, headers, printer["revision"])
        assert status == 201
        status, body, _ = _http_request(
            server,
            "POST",
            f"/jobs/{job['id']}/print",
            b"{}",
            {**headers, "Content-Type": "application/json"},
        )
        payload = json.loads(body)
        assert status == 503
        assert payload["state"] == "connection_failed"
        assert payload["error_code"] == "error.connection_failed"
        assert payload["error_params"] == {}
        assert payload["error"] == (
            "No se pudo conectar. Compruebe la dirección y la disponibilidad de la impresora. "
            "Puede volver a intentarlo."
        )
