from __future__ import annotations

import io
import http.client
import html
import json
import re
import socket
import threading
import time
import urllib.parse
import uuid
import zlib
from contextlib import contextmanager

from PIL import Image

from zebra_print import app as app_module
from zebra_print import jobs as jobs_module
from zebra_print.app import LocalPrintServer, PrintHandler
from zebra_print.i18n import LocalizedValueError
from zebra_print.jobs import JOB_TTL
from zebra_print.label_editor import render_label
from zebra_print.label_pdf import build_label_pdf
from zebra_print.profiles import MEDIA_PROFILES, profile_from_data
from zebra_print.transport import ConnectionFailed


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


def _save_printer(server, headers, name, port, media_id="100x150", dpi=203):
    status, body, _ = _http_request(
        server, "POST", "/settings/printer",
        json.dumps({
            "name": name, "host": "127.0.0.1", "port": port, "dpi": dpi, "media_id": media_id,
        }).encode(),
        {**headers, "Content-Type": "application/json"},
    )
    assert status == 200
    return json.loads(body)["printer"]


def _pdf_page_and_raster(pdf: bytes) -> tuple[tuple[float, ...], bytes]:
    """Return the page MediaBox (points) and decoded embedded raster.

    cairo embeds a ``CreationDate`` inside the compressed object stream,
    so two PDFs built from the same raster differ in raw bytes even though
    the encoded page geometry and image are identical.  Comparing the stable
    parts — the MediaBox and the Flate-compressed image stream (decoded) —
    makes the determinism check reliable instead of comparing full bytes.
    """
    media_box = None
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        try:
            text = zlib.decompress(match.group(1))
        except zlib.error:
            continue
        box = re.search(rb"MediaBox \[ ([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+) \]", text)
        if box:
            media_box = tuple(round(float(value), 6) for value in box.groups())
            break
    assert media_box is not None, "MediaBox not found in PDF"

    image_start = pdf.find(b"/Subtype /Image")
    assert image_start >= 0, "embedded image not found in PDF"
    stream_start = pdf.find(b"stream", image_start) + len(b"stream")
    stream_end = pdf.find(b"endstream", stream_start)
    assert stream_end > stream_start, "image stream not found in PDF"
    raster = zlib.decompress(pdf[stream_start:stream_end].strip(b"\r\n"))
    return media_box, raster


def _upload(server, headers, revision, payload=b"^XA^XZ"):
    status, body, _ = _http_request(
        server, "POST", "/jobs", payload,
        {**headers, "Content-Type": "application/octet-stream", "X-Filename": "fixture.zpl",
         "X-Printer-Revision": revision},
    )
    return status, json.loads(body)


def _prepare_label(server, headers, revision, elements):
    payload = elements if isinstance(elements, dict) and "template_id" in elements else {"elements": elements}
    status, body, _ = _http_request(
        server, "POST", "/labels", json.dumps(payload).encode(),
        {**headers, "Content-Type": "application/json", "X-Printer-Revision": revision},
    )
    return status, json.loads(body)


def _template_payload(name="Synthetic layout", media_id="40x25"):
    return {
        "name": name,
        "media_id": media_id,
        "elements": [
            {"type": "text", "value": "DEMO-42", "x_mm": 2, "y_mm": 2, "width_mm": 20, "height_mm": 8}
        ],
    }


def _png_bytes():
    output = io.BytesIO()
    Image.new("RGBA", (4, 2), (0, 0, 0, 255)).save(output, format="PNG")
    return output.getvalue()


def test_custom_media_api_profile_preview_and_reference_protection(tmp_path):
    with _running_server(tmp_path) as server:
        assert _http_request(server, "GET", "/media")[0] == 403
        headers = _session_headers(server)
        assert _http_request(
            server, "POST", "/media", json.dumps({"name": "Custom 60", "width_mm": 60, "height_mm": 40}).encode(),
            {"Content-Type": "application/json"},
        )[0] == 403

        payload = {"name": "Custom 60", "width_mm": 60, "height_mm": 40}
        status, body, _ = _http_request(
            server, "POST", "/media", json.dumps(payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        media = json.loads(body)
        identifier = media["id"]
        assert media["builtin"] is False

        status, body, _ = _http_request(server, "GET", "/media", headers=headers)
        assert status == 200
        listed = next(item for item in json.loads(body)["media"] if item["id"] == identifier)
        assert listed["in_use"] is False

        printer = _save_printer(server, headers, "Custom media printer", 9100, identifier, dpi=300)
        assert printer["media_width_mm"] == 60
        assert printer["media_height_mm"] == 40
        status, preview, response_headers = _http_request(
            server, "POST", "/labels/preview",
            json.dumps({"media_id": identifier, "elements": [
                {"type": "text", "value": "CUSTOM", "x_mm": 1, "y_mm": 1, "width_mm": 30, "height_mm": 10},
            ]}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert response_headers["Content-Type"].startswith("image/png")
        with Image.open(io.BytesIO(preview)) as image:
            assert image.size == (720, 480)

        status, prepared = _prepare_label(
            server, headers, printer["revision"],
            [{"type": "text", "value": "CUSTOM", "x_mm": 1, "y_mm": 1, "width_mm": 30, "height_mm": 10}],
        )
        assert status == 201
        assert prepared["printer"]["media_id"] == identifier
        assert prepared["width_dots"] == 720
        assert prepared["height_dots"] == 480

        template_payload = _template_payload(media_id=identifier)
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(template_payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        template = json.loads(body)
        status, template_job = _prepare_label(
            server, headers, printer["revision"], {"template_id": template["id"]},
        )
        assert status == 201
        assert template_job["printer"]["media_id"] == identifier
        assert template_job["width_dots"] == 720

        status, error, _ = _http_request(
            server, "PUT", f"/media/{identifier}",
            json.dumps({"name": "Changed", "width_mm": 61, "height_mm": 40}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 409
        assert json.loads(error)["error_code"] == "error.media_in_use"
        status, _, _ = _http_request(
            server, "PUT", f"/media/{identifier}",
            json.dumps({"name": "Renamed custom", "width_mm": 60, "height_mm": 40}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        status, error, _ = _http_request(server, "DELETE", f"/media/{identifier}", headers=headers)
        assert status == 409
        assert json.loads(error)["error_code"] == "error.media_in_use"

        _save_printer(server, headers, "Built-in media printer", 9100, "40x25")
        status, error, _ = _http_request(server, "DELETE", f"/media/{identifier}", headers=headers)
        assert status == 409
        assert json.loads(error)["error_code"] == "error.media_in_use"
        status, _, _ = _http_request(server, "DELETE", f"/templates/{template['id']}", headers=headers)
        assert status == 200
        status, result, _ = _http_request(server, "DELETE", f"/media/{identifier}", headers=headers)
        assert status == 200
        assert json.loads(result) == {"deleted": True}


def test_corrupt_template_with_legacy_media_id_does_not_block_unrelated_custom_media(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, body, _ = _http_request(
            server, "POST", "/media", json.dumps({"name": "Custom 60", "width_mm": 60, "height_mm": 40}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        identifier = json.loads(body)["id"]

        broken_id = str(uuid.uuid4())
        broken_path = server.template_store.root / f"{broken_id}.json"
        original = json.dumps({
            "schema_version": 1,
            "id": broken_id,
            "name": 42,
            "media_id": "58x43",
            "elements": [],
            "created_at": "2026-12-25T00:00:00Z",
            "updated_at": "2026-12-25T00:00:00Z",
        }).encode()
        broken_path.write_bytes(original)

        status, body, _ = _http_request(server, "GET", "/media", headers=headers)
        assert status == 200
        listed = next(item for item in json.loads(body)["media"] if item["id"] == identifier)
        assert listed["in_use"] is False

        status, body, _ = _http_request(
            server, "PUT", f"/media/{identifier}",
            json.dumps({"name": "Updated custom", "width_mm": 61, "height_mm": 40}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        status, body, _ = _http_request(server, "DELETE", f"/media/{identifier}", headers=headers)
        assert status == 200
        assert json.loads(body) == {"deleted": True}
        assert broken_path.read_bytes() == original


def test_corrupt_and_valid_template_references_block_only_their_custom_media(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        custom_media = []
        for name, width in (("Profile media", 60), ("Template media", 62), ("Free media", 64)):
            status, body, _ = _http_request(
                server, "POST", "/media", json.dumps({
                    "name": name, "width_mm": width, "height_mm": 40,
                }).encode(),
                {**headers, "Content-Type": "application/json"},
            )
            assert status == 201
            custom_media.append(json.loads(body)["id"])
        profile_media, template_media, free_media = custom_media

        _save_printer(server, headers, "Custom media printer", 9100, profile_media)
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(
                _template_payload(media_id=template_media),
            ).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201

        corrupt_id = str(uuid.uuid4())
        corrupt_path = server.template_store.root / f"{corrupt_id}.json"
        corrupt_path.write_text(json.dumps({
            "schema_version": 1,
            "id": corrupt_id,
            "name": 42,
            "media_id": profile_media,
            "elements": [],
            "created_at": "2026-12-25T00:00:00Z",
            "updated_at": "2026-12-25T00:00:00Z",
        }), encoding="utf-8")

        status, body, _ = _http_request(server, "GET", "/media", headers=headers)
        assert status == 200
        listed = {item["id"]: item["in_use"] for item in json.loads(body)["media"]}
        assert listed[profile_media] is True
        assert listed[template_media] is True
        assert listed[free_media] is False

        for identifier in (profile_media, template_media):
            status, body, _ = _http_request(
                server, "PUT", f"/media/{identifier}",
                json.dumps({"name": "Updated custom", "width_mm": 61, "height_mm": 40}).encode(),
                {**headers, "Content-Type": "application/json"},
            )
            assert status == 409
            assert json.loads(body)["error_code"] == "error.media_in_use"
            status, body, _ = _http_request(
                server, "DELETE", f"/media/{identifier}", headers=headers,
            )
            assert status == 409
            assert json.loads(body)["error_code"] == "error.media_in_use"
        status, body, _ = _http_request(server, "DELETE", f"/media/{free_media}", headers=headers)
        assert status == 200
        assert json.loads(body) == {"deleted": True}
        assert corrupt_path.exists()


def test_unparseable_template_fails_closed_for_custom_media_update_and_delete(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        identifiers = []
        for name, width in (("Custom 60", 60), ("Custom 62", 62)):
            status, body, _ = _http_request(
                server, "POST", "/media", json.dumps({
                    "name": name, "width_mm": width, "height_mm": 40,
                }).encode(),
                {**headers, "Content-Type": "application/json"},
            )
            assert status == 201
            identifiers.append(json.loads(body)["id"])
        corrupt_id = str(uuid.uuid4())
        corrupt_path = server.template_store.root / f"{corrupt_id}.json"
        corrupt_path.write_bytes(b"{broken")

        status, body, _ = _http_request(server, "GET", "/media", headers=headers)
        assert status == 200
        listed = {item["id"]: item["in_use"] for item in json.loads(body)["media"]}
        assert all(listed[identifier] is True for identifier in identifiers)

        for identifier in identifiers:
            status, body, _ = _http_request(
                server, "PUT", f"/media/{identifier}",
                json.dumps({"name": "Updated custom", "width_mm": 66, "height_mm": 40}).encode(),
                {**headers, "Content-Type": "application/json"},
            )
            assert status == 409
            assert json.loads(body)["error_code"] == "error.media_in_use"
            status, body, _ = _http_request(server, "DELETE", f"/media/{identifier}", headers=headers)
            assert status == 409
            assert json.loads(body)["error_code"] == "error.media_in_use"
        assert corrupt_path.read_bytes() == b"{broken"


def test_custom_media_profile_survives_server_restart(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, body, _ = _http_request(
            server, "POST", "/media", json.dumps({"name": "Persistent 72", "width_mm": 72, "height_mm": 36}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        media_id = json.loads(body)["id"]
        _save_printer(server, headers, "Persistent printer", 9100, media_id, dpi=203)

    with _running_server(tmp_path) as restarted:
        assert restarted.profile is not None
        assert restarted.profile.media_id == media_id
        assert (restarted.profile.media_width_mm, restarted.profile.media_height_mm) == (72, 36)
        assert (restarted.profile.width_dots, restarted.profile.height_dots) == (576, 288)


def test_template_library_api_requires_csrf_and_supports_crud(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        payload = _template_payload()
        status, _, _ = _http_request(
            server, "POST", "/templates", json.dumps(payload).encode(),
            {"Content-Type": "application/json"},
        )
        assert status == 403
        assert _http_request(server, "GET", "/templates")[0] == 403
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        created = json.loads(body)
        assert created["name"] == payload["name"]
        assert server.template_store.root == tmp_path / "templates"
        assert not (tmp_path / "jobs" / "templates").exists()
        assert server.profile_snapshot()[0] is None
        assert not any(path.is_dir() for path in (tmp_path / "jobs").iterdir())

        status, body, _ = _http_request(server, "GET", "/templates", headers=headers)
        assert status == 200
        assert json.loads(body)["templates"] == [{
            "id": created["id"], "name": payload["name"], "media_id": "40x25",
            "updated_at": created["updated_at"], "printable": True,
        }]

        status, body, _ = _http_request(server, "GET", f"/templates/{created['id']}", headers=headers)
        assert status == 200
        assert json.loads(body) == created

        updated_payload = _template_payload("Renamed layout")
        status, body, _ = _http_request(
            server, "PUT", f"/templates/{created['id']}", json.dumps(updated_payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        updated = json.loads(body)
        assert updated["id"] == created["id"]
        assert updated["name"] == "Renamed layout"

        status, body, _ = _http_request(
            server, "DELETE", f"/templates/{created['id']}", headers={**headers, "X-CSRF-Token": "wrong"},
        )
        assert status == 403
        status, body, _ = _http_request(server, "DELETE", f"/templates/{created['id']}", headers=headers)
        assert status == 200
        assert json.loads(body) == {"deleted": True}


def test_image_asset_upload_is_csrf_protected_and_session_owned(tmp_path):
    with _running_server(tmp_path) as server:
        contents = _png_bytes()
        status, body, _ = _http_request(
            server, "POST", "/templates/assets", contents,
            {"Content-Type": "image/svg+xml"},
        )
        assert status == 403

        headers = _session_headers(server)
        status, body, response_headers = _http_request(
            server, "POST", "/templates/assets", contents,
            {**headers, "Content-Type": "image/svg+xml"},
        )
        assert status == 201
        assert response_headers["Cache-Control"] == "no-store"
        asset = json.loads(body)
        assert asset["asset_format"] == "png"
        assert asset["width"] == 4
        assert asset["height"] == 2

        payload = _template_payload("Image template")
        payload["elements"] = [{
            "type": "image",
            "value": "synthetic-logo.png",
            "x_mm": 4,
            "y_mm": 4,
            "width_mm": 24,
            "height_mm": 10,
            "asset_id": asset["asset_id"],
            "asset_sha256": asset["asset_sha256"],
            "asset_format": asset["asset_format"],
        }]
        other_session = _session_headers(server)
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(payload).encode(),
            {**other_session, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.template_invalid"
        permanent_path = server.template_store.root / "assets" / f"{asset['asset_id']}.png"
        assert not permanent_path.exists()

        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        saved = json.loads(body)
        assert saved["elements"][0]["asset_sha256"] == asset["asset_sha256"]
        assert permanent_path.read_bytes() == contents
        assert _http_request(server, "GET", f"/templates/assets/{asset['asset_id']}", headers=headers)[0] == 404


def test_image_asset_upload_rejects_non_image_bytes_without_staging(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, body, _ = _http_request(
            server, "POST", "/templates/assets", b"not an image",
            {**headers, "Content-Type": "image/png"},
        )

        assert status == 400
        assert json.loads(body)["error_code"] == "error.image_invalid"
        assert list((server.template_store.root / "assets" / "staged").iterdir()) == []


def test_image_asset_flows_through_preview_template_and_prepared_zpl(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Synthetic receiver", 19010, "40x25", 203)
        contents = _png_bytes()
        status, body, _ = _http_request(
            server, "POST", "/templates/assets", contents,
            {**headers, "Content-Type": "application/octet-stream"},
        )
        assert status == 201
        asset = json.loads(body)
        payload = _template_payload("Image pipeline")
        payload["elements"] = [{
            "type": "image",
            "value": "synthetic.png",
            "x_mm": 2,
            "y_mm": 2,
            "width_mm": 20,
            "height_mm": 10,
            "asset_id": asset["asset_id"],
            "asset_sha256": asset["asset_sha256"],
            "asset_format": asset["asset_format"],
        }]
        preview_request = {"media_id": "40x25", "elements": payload["elements"]}
        initial_job_count = len(server.job_store.jobs)
        status, preview_png, preview_headers = _http_request(
            server, "POST", "/labels/preview", json.dumps(preview_request).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert preview_headers["Content-Type"] == "image/png"
        assert len(server.job_store.jobs) == initial_job_count
        with Image.open(io.BytesIO(preview_png)) as preview:
            preview.load()
            assert preview.getbbox() is not None

        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        template = json.loads(body)
        status, job = _prepare_label(
            server, headers, printer["revision"],
            {"template_id": template["id"], "template_revision": app_module.template_content_revision(template)},
        )
        assert status == 201
        stored_job = server.job_store.jobs[job["id"]]
        assert (stored_job.directory / "print.zpl").read_bytes().startswith(b"^XA\n^PW320\n^LL200")
        status, prepared_preview, _ = _http_request(
            server, "GET", f"/jobs/{job['id']}/preview/1", headers=headers,
        )
        assert status == 200
        assert prepared_preview == preview_png


def test_template_api_rejects_empty_models_and_keeps_legacy_drafts_non_printable(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Fixture", 9100, "40x25")
        payload = _template_payload()
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        template = json.loads(body)

        empty = {**payload, "elements": []}
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(empty).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        error = json.loads(body)
        assert error["error_code"] == "error.layout_invalid"
        status, body, _ = _http_request(
            server, "PUT", f"/templates/{template['id']}", json.dumps(empty).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        error = json.loads(body)
        assert error["error_code"] == "error.layout_invalid"

        legacy = {**template, "elements": []}
        (server.template_store.root / f"{template['id']}.json").write_text(json.dumps(legacy), encoding="utf-8")
        status, body, _ = _http_request(server, "GET", "/templates", headers=headers)
        assert status == 200
        assert json.loads(body)["templates"] == [{
            "id": template["id"], "name": template["name"], "media_id": "40x25",
            "updated_at": template["updated_at"], "printable": False,
        }]
        status, opened, _ = _http_request(server, "GET", f"/templates/{template['id']}", headers=headers)
        assert status == 200
        assert json.loads(opened)["elements"] == []

        status, error = _prepare_label(server, headers, printer["revision"], {"template_id": template["id"]})
        assert status == 400
        assert error["error_code"] == "error.layout_invalid"


def test_template_api_rejects_overlaps_on_create_and_update(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        payload = _template_payload()
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        template = json.loads(body)

        overlapping = _template_payload("Overlapping layout")
        overlapping["elements"].append({
            "type": "text", "value": "SECOND", "x_mm": 21, "y_mm": 2,
            "width_mm": 10, "height_mm": 8,
        })
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(overlapping).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.layout_overlap"

        status, body, _ = _http_request(
            server, "PUT", f"/templates/{template['id']}", json.dumps(overlapping).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.layout_overlap"
        assert server.template_store.get(template["id"]) == template


def test_legacy_overlapping_template_remains_printable(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        template = server.template_store.create(_template_payload())
        path = server.template_store.root / f"{template['id']}.json"
        legacy = json.loads(path.read_text(encoding="utf-8"))
        legacy["elements"].append({
            "type": "text", "value": "SECOND", "x_mm": 3, "y_mm": 3,
            "width_mm": 10, "height_mm": 6,
        })
        path.write_text(json.dumps(legacy), encoding="utf-8")
        printer = _save_printer(server, headers, "Fixture", 9100, "40x25")

        status, opened, _ = _http_request(
            server, "GET", f"/templates/{template['id']}", headers=headers,
        )
        assert status == 200
        assert len(json.loads(opened)["elements"]) == 2
        status, job = _prepare_label(server, headers, printer["revision"], {"template_id": template["id"]})
        assert status == 201
        assert job["type"] == "label"


def test_saved_template_preparation_checks_media_and_returns_normal_preview_job(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(_template_payload()).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        template = json.loads(body)
        printer = _save_printer(server, headers, "Fixture", 9100, "32x25")

        status, body = _prepare_label(server, headers, printer["revision"], {"template_id": template["id"]})
        assert status == 409
        assert body["error_code"] == "error.template_media_mismatch"

        printer = _save_printer(server, headers, "Fixture", 9100, "40x25")
        status, job = _prepare_label(server, headers, printer["revision"], {"template_id": template["id"]})
        assert status == 201
        assert job["type"] == "label"
        assert job["printer"]["media_id"] == "40x25"
        assert (job["width_dots"], job["height_dots"]) == (320, 200)
        preview_status, preview, response_headers = _http_request(
            server, "GET", f"/jobs/{job['id']}/preview/1", headers=headers
        )
        assert preview_status == 200
        assert response_headers["Content-Type"] == "image/png"
        assert Image.open(io.BytesIO(preview)).size == (320, 200)


def test_live_label_preview_is_csrf_protected_and_has_no_job_side_effects(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        elements = [{
            "type": "text", "value": "PREVIEW-42", "x_mm": 2, "y_mm": 2,
            "width_mm": 20, "height_mm": 8,
        }]
        payload = {"media_id": "40x25", "elements": elements}
        body = json.dumps(payload).encode()
        status, _, _ = _http_request(
            server, "POST", "/labels/preview", body, {"Content-Type": "application/json"},
        )
        assert status == 403

        status, preview, response_headers = _http_request(
            server, "POST", "/labels/preview", body,
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert response_headers["Content-Type"] == "image/png"
        assert response_headers["Cache-Control"] == "no-store"
        assert "img-src 'self' data: blob:" in response_headers["Content-Security-Policy"]
        assert Image.open(io.BytesIO(preview)).size == (320, 200)
        assert server.profile_snapshot()[0] is None
        assert server.job_store.jobs == {}
        assert server.template_store.list_templates() == ([], [])

        _save_printer(server, headers, "Fixture", 9100, "57x43", dpi=300)
        profile_before, _ = server.profile_snapshot()
        status, preview, _ = _http_request(
            server, "POST", "/labels/preview", body,
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        actual = Image.open(io.BytesIO(preview))
        expected_profile = profile_from_data({
            "name": "Fixture", "host": "127.0.0.1", "port": 9100,
            "dpi": 300, "media_id": "40x25",
        })
        expected, _ = render_label(elements, expected_profile)
        assert actual.size == (480, 300)
        assert actual.convert("1").tobytes() == expected.convert("1").tobytes()
        assert server.profile_snapshot()[0] == profile_before
        assert server.job_store.jobs == {}
        assert server.template_store.list_templates() == ([], [])

        assert server.upload_lock.acquire(blocking=False)
        try:
            status, body, _ = _http_request(
                server, "POST", "/labels/preview", json.dumps(payload).encode(),
                {**headers, "Content-Type": "application/json"},
            )
        finally:
            server.upload_lock.release()
        assert status == 429
        assert json.loads(body)["error_code"] == "error.concurrent_job"
        assert server.job_store.jobs == {}

        outside = [{**elements[0], "x_mm": 25}]
        status, body, _ = _http_request(
            server, "POST", "/labels/preview",
            json.dumps({"media_id": "40x25", "elements": outside}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.layout_bounds"
        assert server.job_store.jobs == {}


def test_live_label_pdf_download_is_csrf_protected_and_has_no_job_side_effects(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        elements = [{
            "type": "text", "value": "PDF-42", "x_mm": 2, "y_mm": 2,
            "width_mm": 20, "height_mm": 8,
        }]
        payload = {"media_id": "40x25", "elements": elements}
        body = json.dumps(payload).encode()
        status, _, _ = _http_request(
            server, "POST", "/labels/pdf", body, {"Content-Type": "application/json"},
        )
        assert status == 403

        status, pdf_data, response_headers = _http_request(
            server, "POST", "/labels/pdf", body,
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert response_headers["Content-Type"] == "application/pdf"
        assert response_headers["Cache-Control"] == "no-store"
        assert pdf_data.startswith(b"%PDF-")
        assert server.profile_snapshot()[0] is None
        assert server.job_store.jobs == {}
        assert server.template_store.list_templates() == ([], [])

        _save_printer(server, headers, "Fixture", 9100, "57x43", dpi=300)
        profile_before, _ = server.profile_snapshot()
        status, pdf_data, _ = _http_request(
            server, "POST", "/labels/pdf", body,
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert pdf_data.startswith(b"%PDF-")
        # Verify PDF raster matches the canvas that would be used by preview
        expected_profile = profile_from_data({
            "name": "Fixture", "host": "127.0.0.1", "port": 9100,
            "dpi": 300, "media_id": "40x25",
        })
        canvas, _ = render_label(elements, expected_profile)
        expected_pdf = build_label_pdf(canvas, 40, 25, 300)
        # Compare the stable PDF structure (page size + embedded raster)
        # rather than full bytes: cairo embeds a CreationDate timestamp in
        # the compressed object stream, so raw bytes differ between builds
        # even when the encoded label is identical.
        assert _pdf_page_and_raster(pdf_data) == _pdf_page_and_raster(expected_pdf)
        assert server.profile_snapshot()[0] == profile_before
        assert server.job_store.jobs == {}
        assert server.template_store.list_templates() == ([], [])

        assert server.upload_lock.acquire(blocking=False)
        try:
            status, body, _ = _http_request(
                server, "POST", "/labels/pdf", json.dumps(payload).encode(),
                {**headers, "Content-Type": "application/json"},
            )
        finally:
            server.upload_lock.release()
        assert status == 429
        assert json.loads(body)["error_code"] == "error.concurrent_job"
        assert server.job_store.jobs == {}

        outside = [{**elements[0], "x_mm": 25}]
        status, body, _ = _http_request(
            server, "POST", "/labels/pdf",
            json.dumps({"media_id": "40x25", "elements": outside}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.layout_bounds"
        assert server.job_store.jobs == {}


def test_live_label_pdf_returns_400_for_invalid_media(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, body, _ = _http_request(
            server, "POST", "/labels/pdf",
            json.dumps({"media_id": "nonexistent", "elements": []}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.printer_media_invalid"


def test_live_label_pdf_returns_400_for_bad_request_body(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, body, _ = _http_request(
            server, "POST", "/labels/pdf",
            json.dumps({"bad_key": "value"}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.layout_invalid"


def test_live_label_pdf_exports_beyond_zpl_limit_without_job_side_effects(tmp_path):
    # REV-002: /labels/pdf and /labels/preview both build from the shared
    # monochrome raster and must not go through render_label()'s 2 MiB ZPL
    # limit, while the job-preparation path keeps enforcing it.
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, body, _ = _http_request(
            server, "POST", "/media",
            json.dumps({"name": "Large export", "width_mm": 400, "height_mm": 350}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        media_id = json.loads(body)["id"]

        elements = [{
            "type": "text", "value": "BIG-42", "x_mm": 2, "y_mm": 2,
            "width_mm": 30, "height_mm": 10,
        }]
        payload = json.dumps({"media_id": media_id, "elements": elements}).encode()

        printer = _save_printer(server, headers, "Large exporter", 9100, media_id, dpi=300)
        status, error = _prepare_label(server, headers, printer["revision"], elements)
        assert status == 400
        assert error["error_code"] == "error.prepared_job_too_large"

        status, pdf_data, response_headers = _http_request(
            server, "POST", "/labels/pdf", payload,
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert response_headers["Content-Type"] == "application/pdf"
        assert response_headers["Cache-Control"] == "no-store"
        assert pdf_data.startswith(b"%PDF-")
        media_box, raster = _pdf_page_and_raster(pdf_data)
        width_pt, height_pt = 400 * 72 / 25.4, 350 * 72 / 25.4
        assert abs((media_box[2] - media_box[0]) - width_pt) < 1e-3
        assert abs((media_box[3] - media_box[1]) - height_pt) < 1e-3
        assert len(raster) == (400 * 12) * (350 * 12) // 8
        status, preview_data, preview_headers = _http_request(
            server, "POST", "/labels/preview", payload,
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert preview_headers["Content-Type"] == "image/png"
        assert preview_headers["Cache-Control"] == "no-store"
        with Image.open(io.BytesIO(preview_data)) as preview_image:
            assert preview_image.size == (400 * 12, 350 * 12)
        assert server.job_store.jobs == {}
        assert server.template_store.list_templates() == ([], [])


def test_live_label_pdf_content_disposition_uses_sanitized_name(tmp_path):
    # REV-003: the optional name travels to the response as an RFC 5987
    # filename after server-side sanitization; the browser fallback stays local.
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        elements = [{
            "type": "text", "value": "PDF-42", "x_mm": 2, "y_mm": 2,
            "width_mm": 20, "height_mm": 8,
        }]

        def _request(name, expected):
            payload = {"media_id": "40x25", "elements": elements}
            if name is not None:
                payload["name"] = name
            status, pdf_data, response_headers = _http_request(
                server, "POST", "/labels/pdf", json.dumps(payload).encode(),
                {**headers, "Content-Type": "application/json"},
            )
            assert status == 200
            assert pdf_data.startswith(b"%PDF-")
            disposition = response_headers["Content-Disposition"]
            assert 'filename="label.pdf"' in disposition
            extended = re.search(r"filename\*=UTF-8''([^;]+)", disposition)
            assert extended is not None
            assert urllib.parse.unquote(extended.group(1)) == expected

        _request("Звіт #1 / a\\b.txt", "Звіт #1  ab.txt.pdf")
        _request("///", "label.pdf")
        _request("   ...   ", "label.pdf")
        _request("x" * 150, "x" * 120 + ".pdf")


def test_live_label_pdf_rejects_overlaps_and_accepts_adjacent_elements(tmp_path):
    # REV-004: /labels/pdf shares the template overlap rule, and invalid
    # geometry still surfaces the localized raster error instead of a crash.
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        overlapping = [
            {"type": "text", "value": "A", "x_mm": 2, "y_mm": 2, "width_mm": 20, "height_mm": 8},
            {"type": "text", "value": "B", "x_mm": 12, "y_mm": 5, "width_mm": 20, "height_mm": 8},
        ]
        status, body, _ = _http_request(
            server, "POST", "/labels/pdf",
            json.dumps({"media_id": "40x25", "elements": overlapping}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.layout_overlap"

        adjacent = [
            {"type": "text", "value": "A", "x_mm": 2, "y_mm": 2, "width_mm": 20, "height_mm": 8},
            {"type": "text", "value": "B", "x_mm": 22, "y_mm": 2, "width_mm": 16, "height_mm": 8},
        ]
        status, pdf_data, _ = _http_request(
            server, "POST", "/labels/pdf",
            json.dumps({"media_id": "40x25", "elements": adjacent}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        assert pdf_data.startswith(b"%PDF-")

        malformed = [
            {"type": "text", "value": "A", "x_mm": "abc", "y_mm": 2, "width_mm": 20, "height_mm": 8},
        ]
        status, body, _ = _http_request(
            server, "POST", "/labels/pdf",
            json.dumps({"media_id": "40x25", "elements": malformed}).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 400
        assert json.loads(body)["error_code"] == "error.layout_bounds"


def test_label_routes_release_locks_before_sending_responses(tmp_path, monkeypatch):
    # REV-005: response bodies are computed under the locks and sent after
    # release. Assert this at the actual HTTP-write boundary.
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        elements = [{
            "type": "text", "value": "PDF-42", "x_mm": 2, "y_mm": 2,
            "width_mm": 20, "height_mm": 8,
        }]
        preview_payload = json.dumps({"media_id": "40x25", "elements": elements}).encode()
        pdf_payload = json.dumps({"media_id": "40x25", "elements": elements}).encode()
        sent_responses = []
        original_send = PrintHandler._send

        def verify_locks_released(handler, status, body, content_type, extra=None):
            if content_type in {"image/png", "application/pdf"}:
                sent_responses.append((
                    content_type,
                    server.upload_lock.locked(),
                    server.media_lock._is_owned(),
                ))
            original_send(handler, status, body, content_type, extra)

        monkeypatch.setattr(PrintHandler, "_send", verify_locks_released)

        assert _http_request(server, "POST", "/labels/preview", preview_payload, {**headers, "Content-Type": "application/json"})[0] == 200
        assert server.upload_lock.acquire(blocking=False)
        server.upload_lock.release()
        with server.media_lock:
            pass

        assert _http_request(server, "POST", "/labels/pdf", pdf_payload, {**headers, "Content-Type": "application/json"})[0] == 200
        assert server.upload_lock.acquire(blocking=False)
        server.upload_lock.release()
        assert sent_responses == [
            ("image/png", False, False),
            ("application/pdf", False, False),
        ]

        assert _http_request(
            server, "POST", "/labels/pdf",
            json.dumps({"media_id": "nonexistent", "elements": []}).encode(),
            {**headers, "Content-Type": "application/json"},
        )[0] == 400
        assert server.upload_lock.acquire(blocking=False)
        server.upload_lock.release()

        assert _http_request(
            server, "POST", "/labels/preview",
            json.dumps({"media_id": "nonexistent", "elements": []}).encode(),
            {**headers, "Content-Type": "application/json"},
        )[0] == 400
        assert server.upload_lock.acquire(blocking=False)
        server.upload_lock.release()


def test_saved_template_batch_transfers_generated_bytes_to_tcp_emulator(tmp_path):
    with _running_server(tmp_path) as server, socket.socket() as receiver:
        receiver.bind(("127.0.0.1", 0))
        receiver.listen()
        receiver.settimeout(3)
        captured = bytearray()

        def collect():
            connection, _ = receiver.accept()
            with connection:
                while chunk := connection.recv(4096):
                    captured.extend(chunk)

        receiving = threading.Thread(target=collect)
        receiving.start()
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Synthetic receiver", receiver.getsockname()[1], "40x25")
        payload = _template_payload()
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        template = json.loads(body)

        status, job = _prepare_label(server, headers, printer["revision"], {"template_id": template["id"]})
        assert status == 201
        expected_image, expected_zpl = render_label(payload["elements"], server.profile_snapshot()[0])
        assert job["type"] == "label"
        assert job["width_dots"] == expected_image.width

        status, batch = _create_batch(server, headers, [{"job_id": job["id"], "copies": 1}])
        assert status == 201
        assert batch["state"] == "ready"
        assert batch["items"][0]["template_id"] == template["id"]
        assert batch["items"][0]["printer"]["media_id"] == "40x25"
        status, result = _batch_action(server, headers, batch["id"], "start", {"attempt": 1})
        assert status == 200
        assert result["state"] == "sent"
        assert result["items"][0]["sent"] == 1
        assert result["items"][0]["template_id"] == template["id"]
        receiving.join(timeout=3)
        assert not receiving.is_alive()
        assert bytes(captured) == expected_zpl


def test_batch_preserves_template_source_and_printer_after_profile_change(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Fixture", 9100, "40x25")
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(_template_payload()).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        template = json.loads(body)
        status, job = _prepare_label(server, headers, printer["revision"], {"template_id": template["id"]})
        assert status == 201
        status, batch = _create_batch(server, headers, [{"job_id": job["id"], "copies": 2}])
        assert status == 201

        changed_printer = _save_printer(server, headers, "Changed fixture", 9100, "40x25")
        status, _ = _batch_action(server, headers, batch["id"], "start", {"attempt": 1})
        assert status == 409
        status, body, _ = _http_request(server, "GET", f"/batches/{batch['id']}", headers=headers)
        assert status == 200
        changed = json.loads(body)
        assert changed["state"] == "profile_changed"
        assert changed["items"][0]["template_id"] == template["id"]
        assert changed["items"][0]["printer"]["media_id"] == "40x25"

        status, replacement_job = _prepare_label(
            server, headers, changed_printer["revision"], {"template_id": template["id"]},
        )
        assert status == 201
        status, replaced = _batch_action(server, headers, batch["id"], "replace", {
            "items": [{"index": 0, "job_id": replacement_job["id"]}],
        })
        assert status == 200
        assert replaced["items"][0]["template_id"] == template["id"]
        assert replaced["items"][0]["printer"]["media_id"] == "40x25"


def test_resuming_template_batch_rejects_changed_source_content(tmp_path, monkeypatch):
    sends = 0

    def send_first_copy_then_fail(_payload, _profile):
        nonlocal sends
        sends += 1
        if sends == 2:
            raise ConnectionFailed()

    monkeypatch.setattr(jobs_module, "send_payload", send_first_copy_then_fail)
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Fixture", 9100, "40x25")
        status, body, _ = _http_request(
            server, "POST", "/templates", json.dumps(_template_payload()).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 201
        template = json.loads(body)
        status, job = _prepare_label(server, headers, printer["revision"], {"template_id": template["id"]})
        assert status == 201
        status, batch = _create_batch(server, headers, [{"job_id": job["id"], "copies": 2}])
        assert status == 201
        source_revision = batch["items"][0]["template_revision"]
        assert re.fullmatch(r"[0-9a-f]{64}", source_revision)

        status, partial = _batch_action(server, headers, batch["id"], "start", {"attempt": 1})
        assert status == 503
        assert partial["state"] == "connection_failed"
        assert partial["batch"]["items"][0]["sent"] == 1

        changed_printer = _save_printer(server, headers, "Changed fixture", 9100, "40x25")
        status, changed = _batch_action(server, headers, batch["id"], "start", {"attempt": 2})
        assert status == 409
        assert changed["state"] == "profile_changed"

        updated_payload = _template_payload()
        updated_payload["elements"][0]["value"] = "EDITED-42"
        status, _, _ = _http_request(
            server, "PUT", f"/templates/{template['id']}", json.dumps(updated_payload).encode(),
            {**headers, "Content-Type": "application/json"},
        )
        assert status == 200
        existing_jobs = set(server.job_store.jobs)
        status, error = _prepare_label(server, headers, changed_printer["revision"], {
            "template_id": template["id"], "template_revision": source_revision,
        })
        assert status == 409
        assert error["error_code"] == "error.template_changed"
        assert set(server.job_store.jobs) == existing_jobs

        status, current_job = _prepare_label(server, headers, changed_printer["revision"], {
            "template_id": template["id"],
        })
        assert status == 201
        status, error = _batch_action(server, headers, batch["id"], "replace", {
            "items": [{"index": 0, "job_id": current_job["id"]}],
        })
        assert status == 409
        assert error["error_code"] == "error.template_changed"
        assert server.job_store.batches[batch["id"]].items[0].job_id == job["id"]
        assert current_job["id"] not in server.job_store.reserved_jobs


def test_media_options_and_saved_profile_include_selected_geometry(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        status, page, _ = _http_request(server, "GET", "/", headers=headers)
        assert status == 200
        assert b'<option value="50x30" data-width-mm="50" data-height-mm="30">50 \xc3\x97 30 mm</option>' in page
        for media in MEDIA_PROFILES:
            option = (
                f'<option value="{media.identifier}" data-width-mm="{media.width_mm}" '
                f'data-height-mm="{media.height_mm}"'
            ).encode()
            assert option in page

        printer = _save_printer(server, headers, "Fixture", 9100, "40x25", dpi=300)

        assert printer["media_id"] == "40x25"
        assert (printer["media_width_mm"], printer["media_height_mm"]) == (40, 25)


def test_designed_label_uses_session_job_preview_and_selected_media(tmp_path):
    elements = [
        {"type": "text", "value": "Synthetic label", "x_mm": 4, "y_mm": 4, "width_mm": 45, "height_mm": 10},
        {"type": "qr", "value": "demo-qr-123", "x_mm": 4, "y_mm": 20, "width_mm": 28, "height_mm": 28},
        {"type": "code128", "value": "BOX-2048", "x_mm": 40, "y_mm": 22, "width_mm": 50, "height_mm": 16},
    ]
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Fixture", 9100, "100x150", dpi=203)
        status, job = _prepare_label(server, headers, printer["revision"], elements)

        assert status == 201
        assert job["type"] == "label"
        assert job["printer"]["media_id"] == "100x150"
        assert (job["width_dots"], job["height_dots"]) == (800, 1200)
        preview_status, preview, response_headers = _http_request(
            server, "GET", f"/jobs/{job['id']}/preview/1", headers=headers
        )
        assert preview_status == 200
        assert response_headers["Content-Type"] == "image/png"
        assert Image.open(io.BytesIO(preview)).size == (800, 1200)
        zpl = (tmp_path / "jobs" / job["id"] / "print.zpl").read_bytes()
        assert b"^PW800" in zpl and b"^LL1200" in zpl
        assert zpl.startswith(b"^XA\n") and zpl.endswith(b"^XZ\n")


def test_media_change_rejects_stale_designed_label_before_tcp(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        old_printer = _save_printer(server, headers, "Fixture", 9100, "100x150")
        status, job = _prepare_label(server, headers, old_printer["revision"], [
            {"type": "text", "value": "Synthetic", "x_mm": 2, "y_mm": 2, "width_mm": 20, "height_mm": 8},
        ])
        assert status == 201

        current_printer = _save_printer(server, headers, "Fixture", 9100, "40x25")
        status, rejected = _job_action(server, headers, job["id"])

        assert current_printer["revision"] != old_printer["revision"]
        assert status == 409
        assert rejected["state"] == "profile_changed"
        assert rejected["printer"]["media_id"] == "40x25"
        assert not (tmp_path / "jobs" / job["id"]).exists()


def test_designed_label_rejects_elements_outside_media(tmp_path):
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Fixture", 9100, "32x25")
        status, error = _prepare_label(server, headers, printer["revision"], [
            {"type": "text", "value": "Synthetic", "x_mm": 20, "y_mm": 2, "width_mm": 13, "height_mm": 8},
        ])

        assert status == 400
        assert error["error_code"] == "error.layout_bounds"


def _job_action(server, headers, job_id, action="print"):
    status, body, _ = _http_request(
        server, "POST", f"/jobs/{job_id}/{action}", b"{}",
        {**headers, "Content-Type": "application/json"},
    )
    return status, json.loads(body)


def _create_batch(server, headers, items, batch_id=None):
    payload = {"items": items}
    if batch_id is not None:
        payload["id"] = batch_id
    status, body, _ = _http_request(
        server, "POST", "/batches", json.dumps(payload).encode(),
        {**headers, "Content-Type": "application/json"},
    )
    return status, json.loads(body)


def _batch_action(server, headers, batch_id, action, data=None):
    status, body, _ = _http_request(
        server, "POST", f"/batches/{batch_id}/{action}", json.dumps(data or {}).encode(),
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


def test_batch_routes_are_session_owned_and_reserve_prepared_jobs(tmp_path):
    with _running_server(tmp_path) as server:
        owner, other = _session_headers(server), _session_headers(server)
        printer = _save_printer(server, owner, "Fixture", 9100)
        first_status, first = _upload(server, owner, printer["revision"], b"^XA^FDone^FS^XZ")
        second_status, second = _upload(server, owner, printer["revision"], b"^XA^FDtwo^FS^XZ")
        assert first_status == second_status == 201

        status, batch = _create_batch(server, owner, [
            {"job_id": first["id"], "copies": 2},
            {"job_id": second["id"]},
        ])
        assert status == 201
        assert [item["copies"] for item in batch["items"]] == [2, 1]
        assert [item["sent"] for item in batch["items"]] == [0, 0]
        assert _http_request(server, "GET", f"/batches/{batch['id']}", headers=owner)[0] == 200
        assert _http_request(server, "GET", f"/batches/{batch['id']}", headers=other)[0] == 404
        reserved_status, reserved = _job_action(server, owner, first["id"])
        assert reserved_status == 409
        assert reserved["error_code"] == "error.batch_job_reserved"
        assert _batch_action(server, other, batch["id"], "discard")[0] == 404

        assert _batch_action(server, owner, batch["id"], "discard")[0] == 200
        assert _http_request(server, "GET", f"/jobs/{first['id']}")[0] == 404
        assert _http_request(server, "GET", f"/jobs/{second['id']}")[0] == 404


def test_batch_http_validates_position_count_copies_ownership_and_revision(tmp_path):
    with _running_server(tmp_path) as server:
        owner, other = _session_headers(server), _session_headers(server)
        printer = _save_printer(server, owner, "Fixture", 9100)
        job_ids = []
        for index in range(11):
            status, job = _upload(server, owner, printer["revision"], f"^XA^FD{index}^FS^XZ".encode())
            assert status == 201
            job_ids.append(job["id"])

        assert _create_batch(server, owner, [])[0] == 400
        assert _create_batch(server, owner, [{"job_id": job_id} for job_id in job_ids])[0] == 400
        assert _create_batch(server, owner, [{"job_id": job_ids[0]}, {"job_id": job_ids[0]}])[0] == 400
        for copies in (0, -1, 1.5, 11, True):
            status, error = _create_batch(server, owner, [{"job_id": job_ids[10], "copies": copies}])
            assert status == 400
            assert error["error_code"] == "error.batch_invalid"

        foreign_status, foreign = _upload(server, other, printer["revision"])
        assert foreign_status == 201
        assert _create_batch(server, owner, [{"job_id": foreign["id"]}])[0] == 404

        status, batch = _create_batch(server, owner, [
            {"job_id": job_id, "copies": (index % 10) + 1}
            for index, job_id in enumerate(job_ids[:10])
        ])
        assert status == 201
        assert len(batch["items"]) == 10
        assert [item["copies"] for item in batch["items"]] == list(range(1, 11))
        assert _batch_action(server, owner, batch["id"], "discard")[0] == 200

        changed_printer = _save_printer(server, owner, "Changed fixture", 9100)
        assert changed_printer["revision"] != printer["revision"]
        status, stale = _create_batch(server, owner, [{"job_id": job_ids[10]}])
        assert status == 409
        assert stale["error_code"] == "error.profile_changed"


def test_batch_start_repeats_are_idempotent_and_status_is_pollable(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr("zebra_print.jobs.send_payload", lambda payload, _profile: sent.append(payload))
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Fixture", 9100)
        status, job = _upload(server, headers, printer["revision"], b"^XA^XZ")
        assert status == 201
        status, batch = _create_batch(server, headers, [{"job_id": job["id"], "copies": 2}])
        assert status == 201

        status, result = _batch_action(server, headers, batch["id"], "start", {"attempt": 1})
        assert status == 200
        assert result["state"] == "sent"
        assert result["items"][0]["sent"] == 2
        status, repeated = _batch_action(server, headers, batch["id"], "start", {"attempt": 1})
        assert status == 200
        assert repeated["state"] == "sent"
        assert sent == [b"^XA^XZ", b"^XA^XZ"]


def test_expired_job_batch_start_preserves_progress_for_replacement(tmp_path, monkeypatch):
    calls = 0
    transferred = []
    original = b"^XA^FDoriginal^FS^XZ"
    replacement_payload = b"^XA^FDreplacement^FS^XZ"

    def fail_second_connection(payload, _profile):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionFailed
        transferred.append(payload)

    monkeypatch.setattr("zebra_print.jobs.send_payload", fail_second_connection)
    with _running_server(tmp_path) as server:
        headers = _session_headers(server)
        printer = _save_printer(server, headers, "Fixture", 9100)
        status, job = _upload(server, headers, printer["revision"], original)
        assert status == 201
        status, batch = _create_batch(server, headers, [{"job_id": job["id"], "copies": 2}])
        assert status == 201

        status, failed = _batch_action(server, headers, batch["id"], "start", {"attempt": 1})
        assert status == 503
        assert failed["batch"]["sent_copies"] == 1
        assert failed["batch"]["items"][0]["sent"] == 1

        server.job_store.jobs[job["id"]].created = time.monotonic() - JOB_TTL - 1
        status, expired = _batch_action(server, headers, batch["id"], "start", {"attempt": 2})
        assert status == 404
        assert expired["state"] == "expired"
        assert expired["batch"]["id"] == batch["id"]
        assert expired["batch"]["sent_copies"] == 1
        assert expired["batch"]["items"][0]["sent"] == 1

        status, fresh = _upload(server, headers, printer["revision"], replacement_payload)
        assert status == 201
        status, replaced = _batch_action(server, headers, batch["id"], "replace", {
            "items": [{"index": 0, "job_id": fresh["id"]}],
        })
        assert status == 200
        assert replaced["sent_copies"] == 1
        assert replaced["items"][0]["sent"] == 1

        status, resumed = _batch_action(server, headers, batch["id"], "start", {"attempt": 2})
        assert status == 200
        assert resumed["state"] == "sent"
        assert resumed["sent_copies"] == 2
        assert transferred == [original, replacement_payload]


def test_batch_creation_is_idempotent_only_for_same_session_and_items(tmp_path):
    with _running_server(tmp_path) as server:
        owner, other = _session_headers(server), _session_headers(server)
        printer = _save_printer(server, owner, "Fixture", 9100)
        status, job = _upload(server, owner, printer["revision"])
        assert status == 201
        batch_id = "b7e5b3cf-5285-4e31-9483-e29d9a2c8091"
        items = [{"job_id": job["id"], "copies": 2}]

        status, created = _create_batch(server, owner, items, batch_id)
        assert status == 201
        status, repeated = _create_batch(server, owner, items, batch_id)
        assert status == 201
        assert repeated["id"] == created["id"] == batch_id
        assert repeated["state"] == "ready"
        assert _create_batch(server, other, items, batch_id)[0] == 409
        status, conflict = _create_batch(server, owner, [{"job_id": job["id"], "copies": 3}], batch_id)
        assert status == 409
        assert conflict["error_code"] == "error.batch_id_conflict"


def test_healthz_returns_service_marker_without_cookie_or_printer_data(tmp_path):
    with _running_server(tmp_path) as server:
        status, body, headers = _http_request(server, "GET", "/healthz")
        assert status == 200
        assert "set-cookie" not in {name.lower() for name in headers}
        payload = json.loads(body)
        assert payload == {"service": "Zebra Print", "ready": True}


def test_healthz_rejects_disallowed_host(tmp_path):
    server = LocalPrintServer(("127.0.0.1", 0), tmp_path / "settings.json", tmp_path / "jobs")
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        status, _, _ = _http_request(server, "GET", "/healthz", headers={"Host": "attacker.example"})
        assert status == 400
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
