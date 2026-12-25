from __future__ import annotations

import re
import shutil

import pytest
from PIL import Image

from pdf_helpers import write_pdf
from zebra_print.pdf import convert_pdf, image_to_zpl, label_bitmap, pdf_page_count
from zebra_print.profiles import profile_from_data

PDFINFO = shutil.which("pdfinfo")
PDFTOPPM = shutil.which("pdftoppm")
pytestmark = pytest.mark.skipif(not PDFINFO or not PDFTOPPM, reason="Poppler is not installed")


@pytest.mark.parametrize(
    ("dpi", "expected_size", "page_count"),
    [
        (203, (800, 1200), 1),
        (203, (800, 1200), 2),
        (203, (800, 1200), 12),
        (300, (1200, 1800), 2),
    ],
)
def test_conversion_keeps_page_order_and_exact_label_size(tmp_path, dpi, expected_size, page_count):
    source = tmp_path / "portrait-and-landscape.pdf"
    destination = tmp_path / "job"
    write_pdf(source, page_count)
    profile = profile_from_data({"host": "localhost", "dpi": dpi})

    assert convert_pdf(source, destination, profile, PDFINFO, PDFTOPPM) == page_count
    pages = [destination / f"page-{number:03}.zpl" for number in range(1, page_count + 1)]
    assert all(path.is_file() for path in pages)
    assert all(
        (destination / f"page-{number:03}.png").is_file()
        for number in range(1, page_count + 1)
    )
    for path in pages:
        content = path.read_bytes()
        assert f"^PW{expected_size[0]}".encode() in content
        assert f"^LL{expected_size[1]}".encode() in content
        assert content.startswith(b"^XA\n")
        assert content.endswith(b"^XZ\n")
    if page_count > 1:
        assert pages[0].read_bytes() != pages[1].read_bytes()


def test_page_count_rejects_too_many_pages(tmp_path):
    source = tmp_path / "too-many.pdf"
    write_pdf(source, 26)
    with pytest.raises(ValueError, match="25"):
        pdf_page_count(source, PDFINFO)


def test_gfa_fields_split_before_old_printer_limit():
    image = Image.new("L", (812, 1218), 0)
    payload = image_to_zpl(image).decode()
    fields = re.findall(r"\^FO0,(\d+)\^GFA,(\d+),(\d+),(\d+),([0-9A-F]+)\^FS", payload)
    assert [(row, length, row_bytes) for row, length, _, row_bytes, _ in fields] == [
        ("0", "99960", "102"),
        ("980", "24276", "102"),
    ]


def test_preview_matches_every_zpl_field_and_uses_printer_media_settings(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    write_pdf(source)
    profile = profile_from_data({"host": "127.0.0.1", "dpi": 203})
    gray = Image.new("L", (profile.width_dots, profile.height_dots), 160)
    gray.paste(159, (31, 980, 101, 1050))
    monkeypatch.setattr("zebra_print.pdf.fit_page", lambda *_: gray)
    destination = tmp_path / "output"
    convert_pdf(source, destination, profile, PDFINFO, PDFTOPPM)
    zpl = (destination / "page-001.zpl").read_text()

    rebuilt = bytearray()
    fields = re.findall(r"\^FO0,(\d+)\^GFA,(\d+),(\d+),(\d+),([0-9A-F]+)\^FS", zpl)
    assert len(fields) == 2
    for row, sent_size, raw_size, width, hex_bytes in fields:
        assert int(row) * int(width) == len(rebuilt)
        decoded = bytes.fromhex(hex_bytes)
        assert int(sent_size) == int(raw_size) == len(decoded)
        rebuilt.extend(byte ^ 0xFF for byte in decoded)

    with Image.open(destination / "page-001.png") as preview:
        assert preview.mode == "1"
        assert preview.getpixel((0, 0)) == 255
        assert preview.getpixel((50, 1000)) == 0
        assert preview.tobytes() == bytes(rebuilt) == label_bitmap(gray).tobytes()
    assert "^MN" not in zpl and "^MT" not in zpl


def test_fit_page_preserves_landscape_media_orientation(tmp_path):
    from zebra_print.pdf import fit_page

    source = Image.new("L", (400, 200), 255)
    profile = profile_from_data({"host": "localhost", "dpi": 203, "media_id": "40x25"})

    source_path = tmp_path / "landscape.png"
    source.save(source_path)
    fitted = fit_page(source_path, profile)

    assert fitted.size == (320, 200)
