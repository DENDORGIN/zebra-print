from __future__ import annotations

import re
import shutil

import pytest
from PIL import Image

from pdf_helpers import write_pdf
from zebra_print.pdf import convert_pdf, image_to_zpl, pdf_page_count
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
