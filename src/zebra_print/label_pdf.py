"""In-memory PDF generation for label editor rasters using cairocffi."""

from __future__ import annotations

import io
import math

import cairocffi
from PIL import Image

from zebra_print.i18n import LocalizedValueError

# 72 points per inch; 25.4 mm per inch.
_POINTS_PER_MM = 72 / 25.4

# Maximum PDF output size (20 MiB).
MAX_PDF_BYTES = 20 * 1024 * 1024


def _dots_to_mm(dots: int, dpi: int) -> float:
    """Convert whole dots to millimetres at the given DPI."""
    return dots * 25.4 / dpi


def _mm_to_points(mm: float) -> int:
    """Convert millimetres to PDF points, rounded to nearest integer."""
    return round(mm * _POINTS_PER_MM)


def build_label_pdf(
    canvas: Image.Image,
    media_width_mm: int,
    media_height_mm: int,
    dpi: int,
) -> bytes:
    """Render a monochrome raster canvas to an in-memory PDF.

    The canvas pixels map 1:1 to PDF points. When the canvas
    exceeds the media size it is down-scaled; otherwise the
    page matches the canvas exactly so raster fills the page.

    Parameters
    ----------
    canvas : PIL.Image.Image
        A monochrome ("L" mode) raster produced by
        :func:`zebra_print.label_editor.build_label_raster`.
    media_width_mm : int
        Label media width in millimetres.
    media_height_mm : int
        Label media height in millimetres.
    dpi : int
        Printer DPI (203 or 300). Used only for the media-size
        upper-bound so the PDF raster matches the label's
        physical dimensions.

    Returns
    -------
    bytes
        PDF binary data.

    Raises
    ------
    LocalizedValueError
        If the canvas dimensions exceed the media size.
    """
    width_dots, height_dots = canvas.size

    # Validate against media (12 dots/mm is 300 DPI — hard upper bound).
    if width_dots > media_width_mm * 12 or height_dots > media_height_mm * 12:
        raise LocalizedValueError("error.raster_too_large")

    # Decide page dimensions: canvas pixels = PDF points (1:1).
    # If canvas is smaller than the expected media size, keep
    # canvas size as page (no upscaling).
    page_width_pts = width_dots
    page_height_pts = height_dots

    # Down-scale canvas if it exceeds media dimensions.
    max_w_pts = _mm_to_points(media_width_mm)
    max_h_pts = _mm_to_points(media_height_mm)
    if width_dots > max_w_pts or height_dots > max_h_pts:
        scale = min(max_w_pts / width_dots, max_h_pts / height_dots)
        new_w = max(1, round(width_dots * scale))
        new_h = max(1, round(height_dots * scale))
        canvas = canvas.resize((new_w, new_h), Image.Resampling.NEAREST)
        width_dots, height_dots = canvas.size
        page_width_pts = width_dots
        page_height_pts = height_dots

    # Convert to RGBA so bytes per pixel match cairocffi's 32-bit format.
    # "L" uses 1 byte/pixel, but cairocffi.FORMAT_ARGB32 needs 4.
    # Grayscale → RGBA: grey in R, G, B; alpha=255 (opaque).
    canvas = canvas.convert("RGBA")

    # Build PDF with cairocffi.
    data = io.BytesIO()
    surface = cairocffi.PDFSurface(data, page_width_pts, page_height_pts)

    ctx = cairocffi.Context(surface)

    # White background.
    ctx.set_source_rgb(1, 1, 1)
    ctx.paint()

    # Draw raster as RGBA image (stride = width * 4, matches RGBA).
    image_surface = cairocffi.ImageSurface.create_for_data(
        bytearray(canvas.tobytes("raw", "RGBA")),
        cairocffi.FORMAT_ARGB32,
        width_dots,
        height_dots,
        width_dots * 4,
    )

    pattern = cairocffi.SurfacePattern(image_surface)
    ctx.set_source(pattern)
    ctx.paint()

    surface.finish()

    pdf_bytes = data.getvalue()
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise LocalizedValueError("error.pdf_too_large")

    return pdf_bytes
