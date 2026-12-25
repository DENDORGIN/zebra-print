"""Bounded PDF raster conversion to one ZPL label per page."""

from __future__ import annotations

import re
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageOps

from zebra_print.i18n import LocalizedValueError
from zebra_print.profiles import PrinterProfile

MAX_PAGES = 25
MAX_RENDER_PIXELS = 24_000_000
BLACK_THRESHOLD = 160
MAX_FIELD_BYTES = 99_999
PDFINFO_TIMEOUT = 5
RENDER_TIMEOUT = 30
CONVERSION_TIMEOUT = 30


def pdf_page_count(pdf_path: Path, pdfinfo: str) -> int:
    try:
        completed = subprocess.run(
            [pdfinfo, str(pdf_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=PDFINFO_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise LocalizedValueError("error.pdf_info_timeout") from exc
    if completed.returncode != 0:
        raise LocalizedValueError("error.pdf_unreadable")
    pages = re.search(r"^Pages:\s+(\d+)\s*$", completed.stdout, re.MULTILINE)
    encrypted = re.search(r"^Encrypted:\s+yes", completed.stdout, re.MULTILINE)
    if not pages or encrypted:
        raise LocalizedValueError("error.pdf_invalid")
    count = int(pages.group(1))
    if not 1 <= count <= MAX_PAGES:
        raise LocalizedValueError("error.pdf_pages_range", {"max": MAX_PAGES})
    return count


def _render_page(
    pdf_path: Path, page_number: int, dpi: int, prefix: Path, pdftoppm: str, timeout: float
) -> Path:
    try:
        completed = subprocess.run(
            [
                pdftoppm,
                "-f",
                str(page_number),
                "-l",
                str(page_number),
                "-singlefile",
                "-scale-to",
                str(2400 if dpi == 203 else 3600),
                "-png",
                str(pdf_path),
                str(prefix),
            ],
            capture_output=True,
            check=False,
            timeout=max(0.1, min(RENDER_TIMEOUT, timeout)),
        )
    except subprocess.TimeoutExpired as exc:
        raise LocalizedValueError("error.pdf_render_timeout") from exc
    if completed.returncode != 0:
        raise LocalizedValueError("error.pdf_render_failed")
    result = prefix.with_suffix(".png")
    if not result.is_file() or result.stat().st_size > 32 * 1024 * 1024:
        result.unlink(missing_ok=True)
        raise LocalizedValueError("error.page_too_large")
    return result


def fit_page(source: Path, profile: PrinterProfile) -> Image.Image:
    with Image.open(source) as opened:
        if opened.width * opened.height > MAX_RENDER_PIXELS:
            raise LocalizedValueError("error.raster_too_large")
        page = ImageOps.exif_transpose(opened).convert("L")
    page_is_landscape = page.width > page.height
    label_is_landscape = profile.width_dots > profile.height_dots
    if page_is_landscape != label_is_landscape:
        page = page.rotate(90, expand=True)
    label_size = (profile.width_dots, profile.height_dots)
    page.thumbnail(label_size, Image.Resampling.LANCZOS)
    canvas = Image.new("L", label_size, 255)
    canvas.paste(
        page,
        ((profile.width_dots - page.width) // 2, (profile.height_dots - page.height) // 2),
    )
    return canvas


def label_bitmap(image: Image.Image) -> Image.Image:
    return image.point([0 if value < BLACK_THRESHOLD else 255 for value in range(256)], mode="1")


def image_to_zpl(image: Image.Image) -> bytes:
    if image.mode != "1":
        image = label_bitmap(image)
    width, height = image.size
    bytes_per_row = (width + 7) // 8
    # Pillow packs white as 1, while ZPL packs black as 1.
    raster = bytearray(value ^ 0xFF for value in image.tobytes())
    if width % 8:
        last_byte_mask = 0xFF << (8 - width % 8)
        for end_of_row in range(bytes_per_row - 1, len(raster), bytes_per_row):
            raster[end_of_row] &= last_byte_mask
    max_rows = MAX_FIELD_BYTES // bytes_per_row
    fields: list[str] = []
    for start_row in range(0, height, max_rows):
        row_count = min(max_rows, height - start_row)
        start = start_row * bytes_per_row
        byte_count = row_count * bytes_per_row
        chunk = raster[start : start + byte_count]
        fields.append(
            f"^FO0,{start_row}^GFA,{byte_count},{byte_count},{bytes_per_row},"
            f"{chunk.hex().upper()}^FS"
        )
    commands = [
        "^XA",
        f"^PW{width}",
        f"^LL{height}",
        *fields,
        "^PQ1",
        "^XZ",
    ]
    return ("\n".join(commands) + "\n").encode("ascii")


def convert_pdf(
    pdf_path: Path, destination: Path, profile: PrinterProfile, pdfinfo: str, pdftoppm: str
) -> int:
    deadline = time.monotonic() + CONVERSION_TIMEOUT
    count = pdf_page_count(pdf_path, pdfinfo)
    if time.monotonic() >= deadline:
        raise LocalizedValueError("error.pdf_conversion_timeout")
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="render-", dir=destination) as temporary:
            temp_path = Path(temporary)
            for page_number in range(1, count + 1):
                prefix = temp_path / "page"
                rendered = _render_page(
                    pdf_path,
                    page_number,
                    profile.dpi,
                    prefix,
                    pdftoppm,
                    deadline - time.monotonic(),
                )
                try:
                    image = label_bitmap(fit_page(rendered, profile))
                    if time.monotonic() >= deadline:
                        raise LocalizedValueError("error.pdf_conversion_timeout")
                    image.save(destination / f"page-{page_number:03}.png", format="PNG")
                    (destination / f"page-{page_number:03}.zpl").write_bytes(image_to_zpl(image))
                finally:
                    rendered.unlink(missing_ok=True)
    except BaseException:
        for artifact in destination.glob("page-*"):
            artifact.unlink(missing_ok=True)
        raise
    return count

