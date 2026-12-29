from __future__ import annotations

import re
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest
import zxingcpp
from PIL import Image

from zebra_print.i18n import LocalizedValueError
from zebra_print.label_editor import render_label
from zebra_print.label_pdf import build_label_pdf
from zebra_print.profiles import profile_from_data

PDFINFO = shutil.which("pdfinfo")
PDFIMAGES = shutil.which("pdfimages")
PDFTOPPM = shutil.which("pdftoppm")


def _media_box_mm(pdf: bytes) -> tuple[float, float]:
    """Parse the page MediaBox from a cairo PDF (points) and convert to mm."""
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        try:
            text = zlib.decompress(match.group(1)).decode("latin-1")
        except zlib.error:
            continue
        box = re.search(r"MediaBox \[ 0 0 ([\d.]+) ([\d.]+) \]", text)
        if box:
            width_pt, height_pt = float(box.group(1)), float(box.group(2))
            return width_pt * 25.4 / 72, height_pt * 25.4 / 72
    raise AssertionError("MediaBox not found in PDF")


def _profile(dpi: int, media_id: str = "40x25"):
    return profile_from_data({
        "name": "Fixture", "host": "127.0.0.1", "port": 9100,
        "dpi": dpi, "media_id": media_id,
    })


def _sample_elements():
    return [{
        "type": "text", "value": "PDF-42", "x_mm": 2, "y_mm": 2,
        "width_mm": 20, "height_mm": 8,
    }]


def test_page_matches_media_physical_size():
    """The PDF page must equal the media's physical size (mm × 72 / 25.4)."""
    for width_mm, height_mm, dpi in ((40, 25, 300), (57, 43, 203), (100, 150, 300)):
        dots_per_mm = 8 if dpi == 203 else 12
        canvas = Image.new("L", (width_mm * dots_per_mm, height_mm * dots_per_mm), 255)
        pdf = build_label_pdf(canvas, width_mm, height_mm, dpi)
        actual_mm = _media_box_mm(pdf)
        assert abs(actual_mm[0] - width_mm) <= 0.02, f"width {actual_mm[0]} != {width_mm}"
        assert abs(actual_mm[1] - height_mm) <= 0.02, f"height {actual_mm[1]} != {height_mm}"


def test_raster_is_embedded_at_full_resolution_without_interpolation():
    """The raster must not be decimated and the PDF must not smooth it."""
    canvas = Image.new("L", (480, 300), 255)
    pdf = build_label_pdf(canvas, 40, 25, 300)
    dims = re.search(rb"/Width\s+(\d+)\s*/Height\s+(\d+)", pdf)
    assert dims, "embedded image dimensions not found"
    assert int(dims.group(1)) == 480 and int(dims.group(2)) == 300
    assert b"/Interpolate true" not in pdf
    assert b"/Interpolate false" in pdf


def test_oversized_raster_is_rejected():
    canvas = Image.new("L", (40 * 12 + 1, 25 * 12), 255)
    with pytest.raises(LocalizedValueError) as excinfo:
        build_label_pdf(canvas, 40, 25, 300)
    assert excinfo.value.key == "error.raster_too_large"


@pytest.mark.skipif(not PDFIMAGES, reason="Poppler is not installed")
def test_extracted_raster_is_bit_identical_to_rendered_canvas(tmp_path):
    """AC-001: pdfimages extraction returns a raster identical to the preview."""
    canvas, _ = render_label(_sample_elements(), _profile(300))
    pdf = build_label_pdf(canvas, 40, 25, 300)
    path = tmp_path / "label.pdf"
    path.write_bytes(pdf)
    prefix = tmp_path / "raster"
    subprocess.run([PDFIMAGES, "-png", str(path), str(prefix)], check=True)
    extracted = Image.open(next(prefix.parent.glob(prefix.name + "-*.png"))).convert("L")
    assert extracted.size == canvas.size
    assert extracted.tobytes() == canvas.convert("L").tobytes()


@pytest.mark.skipif(not PDFTOPPM, reason="Poppler is not installed")
def test_rendered_page_is_crisp_without_blur(tmp_path):
    """Regression: the rendered page must stay monochrome (no blurred greys)."""
    canvas, _ = render_label(_sample_elements(), _profile(300))
    pdf = build_label_pdf(canvas, 40, 25, 300)
    path = tmp_path / "label.pdf"
    path.write_bytes(pdf)
    prefix = tmp_path / "render"
    subprocess.run([PDFTOPPM, "-png", "-r", "300", str(path), str(prefix)], check=True)
    rendered = Image.open(next(prefix.parent.glob(prefix.name + "-*.png"))).convert("L")
    data = (
        list(rendered.get_flattened_data())
        if hasattr(rendered, "get_flattened_data")
        else list(rendered.getdata())
    )
    non_binary = sum(1 for value in data if value not in (0, 255))
    # Poppler resamples at a non-integer scale, so a handful of edge
    # pixels may land on an intermediate grey. The old decimation bug
    # blurred the whole page, which would push this share far above
    # the threshold.
    assert non_binary / len(data) < 0.02, (
        f"page looks blurred: {non_binary} of {len(data)} pixels are intermediate greys"
    )
    assert 0 in data and 255 in data


@pytest.mark.skipif(not PDFIMAGES or not PDFTOPPM, reason="Poppler is not installed")
@pytest.mark.parametrize("dpi", [203, 300])
def test_barcodes_and_cyrillic_text_decode_from_pdf_raster(tmp_path, dpi):
    """AC-001: zxing-cpp decodes QR and Code 128 from the PDF raster."""
    profile = _profile(dpi, media_id="40x25")
    elements = [
        {"type": "text", "value": "Привіт Зві-т 42", "x_mm": 15, "y_mm": 2,
         "width_mm": 22, "height_mm": 6},
        {"type": "qr", "value": "QR-42", "x_mm": 1, "y_mm": 1,
         "width_mm": 12, "height_mm": 12},
        {"type": "code128", "value": "BOX-2048", "x_mm": 1, "y_mm": 14,
         "width_mm": 30, "height_mm": 8},
    ]
    canvas, _ = render_label(elements, profile)
    pdf = build_label_pdf(canvas, 40, 25, dpi)
    path = tmp_path / "label.pdf"
    path.write_bytes(pdf)
    prefix = tmp_path / "raster"
    subprocess.run([PDFIMAGES, "-png", str(path), str(prefix)], check=True)
    extracted = Image.open(next(prefix.parent.glob(prefix.name + "-*.png"))).convert("RGB")
    decoded = sorted(result.text for result in zxingcpp.read_barcodes(extracted))
    assert decoded == ["BOX-2048", "QR-42"]