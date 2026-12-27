"""Bounded raster rendering for user-authored label layouts."""

from __future__ import annotations

import io
import math
from collections.abc import Callable

import qrcode
from barcode import Code128
from barcode.writer import ImageWriter
from PIL import Image, ImageDraw, ImageFont, ImageOps

from zebra_print.i18n import LocalizedValueError
from zebra_print.image_assets import MAX_IMAGE_PIXELS, rasterize_svgs, validate_image
from zebra_print.pdf import MAX_RENDER_PIXELS, image_to_zpl, label_bitmap
from zebra_print.profiles import PrinterProfile

MAX_ELEMENTS = 20
MAX_TEXT_LENGTH = 512
MAX_QR_BYTES = 512
MAX_CODE128_LENGTH = 80
MAX_LABEL_ZPL_BYTES = 2 * 1024 * 1024
_FONT_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "C:/Windows/Fonts/arial.ttf",
)


class _DotGridImageWriter(ImageWriter):
    """Keep Code 128 bar edges on whole printer dots."""

    def _paint_module(self, xpos: float, ypos: float, width: float, color: str) -> None:
        dots_per_mm = self.dpi / 25.4
        x0 = round(xpos * dots_per_mm)
        x1 = max(x0, round((xpos + width) * dots_per_mm) - 1)
        y0 = round(ypos * dots_per_mm)
        y1 = max(y0, round((ypos + self.module_height) * dots_per_mm) - 1)
        self._draw.rectangle((x0, y0, x1, y1), outline=color, fill=color)


def _number(value: object, element_number: int) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LocalizedValueError("error.layout_bounds", {"number": element_number})
    number = float(value)
    if not math.isfinite(number):
        raise LocalizedValueError("error.layout_bounds", {"number": element_number})
    return number


def _text(value: object, element_number: int) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT_LENGTH:
        raise LocalizedValueError("error.layout_value", {"number": element_number})
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise LocalizedValueError("error.layout_value", {"number": element_number})
    return value


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _FONT_PATHS:
        try:
            return ImageFont.truetype(candidate, size=max(1, size))
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_text(image: Image.Image, text: str, bounds: tuple[int, int, int, int], element_number: int) -> None:
    x, y, width, height = bounds
    draw = ImageDraw.Draw(image)
    size = max(1, int(height * 0.82))
    while size > 1:
        font = _font(size)
        text_bounds = draw.textbbox((0, 0), text, font=font)
        text_width = text_bounds[2] - text_bounds[0]
        text_height = text_bounds[3] - text_bounds[1]
        if text_width <= width and text_height <= height:
            break
        size -= 1
    else:
        font = _font(1)
        text_bounds = draw.textbbox((0, 0), text, font=font)
        text_width = text_bounds[2] - text_bounds[0]
        text_height = text_bounds[3] - text_bounds[1]
        if text_width > width or text_height > height:
            raise LocalizedValueError("error.element_does_not_fit", {"number": element_number})
    draw.text(
        (
            x + (width - text_width) // 2 - text_bounds[0],
            y + (height - text_height) // 2 - text_bounds[1],
        ),
        text,
        fill=0,
        font=font,
    )


def _draw_qr(image: Image.Image, value: str, bounds: tuple[int, int, int, int], element_number: int) -> None:
    x, y, width, height = bounds
    try:
        value_bytes = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise LocalizedValueError("error.layout_value", {"number": element_number}) from exc
    if len(value_bytes) > MAX_QR_BYTES:
        raise LocalizedValueError("error.qr_value_too_long", {"max": MAX_QR_BYTES})
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=1, border=4)
    try:
        code.add_data(value)
        code.make(fit=True)
        modules = code.get_matrix()
    except (ValueError, qrcode.exceptions.DataOverflowError) as exc:
        raise LocalizedValueError("error.qr_value_too_long", {"max": MAX_QR_BYTES}) from exc
    grid_size = len(modules)
    module_size = min(width, height) // grid_size
    if module_size < 1:
        raise LocalizedValueError("error.element_does_not_fit", {"number": element_number})
    matrix = Image.new("1", (grid_size, grid_size), 1)
    pixels = matrix.load()
    for row_number, row in enumerate(modules):
        for column_number, dark in enumerate(row):
            if dark:
                pixels[column_number, row_number] = 0
    size = grid_size * module_size
    matrix = matrix.resize((size, size), Image.Resampling.NEAREST)
    image.paste(matrix, (x + (width - size) // 2, y + (height - size) // 2))


def _draw_code128(
    image: Image.Image, value: str, bounds: tuple[int, int, int, int], dpi: int, element_number: int
) -> None:
    x, y, width, height = bounds
    if len(value) > MAX_CODE128_LENGTH or any(not 32 <= ord(char) <= 126 for char in value):
        raise LocalizedValueError("error.code128_value_invalid", {"max": MAX_CODE128_LENGTH})
    printer_dpi = 203 if dpi == 203 else 300
    pixel_mm = 25.4 / printer_dpi
    quiet_zone_modules = 10
    vertical_padding_dots = 20
    readable_height = max(16, round(2.5 * printer_dpi / 25.4))
    barcode_height = height - readable_height
    bar_height_mm = (barcode_height - vertical_padding_dots) * pixel_mm
    if bar_height_mm <= 0:
        raise LocalizedValueError("error.element_does_not_fit", {"number": element_number})
    writer = _DotGridImageWriter(dpi=printer_dpi)

    def render_at(module_width_dots: float) -> Image.Image:
        module_width_mm = module_width_dots * pixel_mm
        return barcode.render(
            {
                "module_width": module_width_mm,
                "module_height": bar_height_mm,
                "quiet_zone": math.ceil(quiet_zone_modules * module_width_dots) * pixel_mm,
                "write_text": False,
                "text_distance": 0,
                "margin_top": 0,
                "margin_bottom": 0,
            }
        ).convert("1")

    try:
        barcode = Code128(
            value,
            writer=writer,
        )
        minimum_render = render_at(1)
        module_count = sum(len(pattern) for pattern in barcode.build()) + quiet_zone_modules * 2
    except (ValueError, TypeError) as exc:
        raise LocalizedValueError("error.code128_value_invalid", {"max": MAX_CODE128_LENGTH}) from exc
    if minimum_render.width > width or minimum_render.height > barcode_height:
        raise LocalizedValueError("error.element_does_not_fit", {"number": element_number})

    rendered = minimum_render
    lowest_fit = 1.0
    highest_fit = width / module_count + 1.0
    for _ in range(24):
        module_width_dots = (lowest_fit + highest_fit) / 2
        try:
            candidate = render_at(module_width_dots)
        except (ValueError, TypeError) as exc:
            raise LocalizedValueError("error.code128_value_invalid", {"max": MAX_CODE128_LENGTH}) from exc
        if candidate.width <= width and candidate.height <= barcode_height:
            lowest_fit = module_width_dots
            rendered = candidate
        else:
            highest_fit = module_width_dots

    image.paste(rendered, (x + (width - rendered.width) // 2, y))
    text_y = y + rendered.height
    _draw_text(image, value, (x, text_y, width, y + height - text_y), element_number)


def _fit_image(source: Image.Image, bounds: tuple[int, int, int, int]) -> Image.Image:
    width, height = bounds[2:]
    rgba = source.convert("RGBA")
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    background.alpha_composite(rgba)
    fitted = ImageOps.grayscale(background)
    return ImageOps.contain(fitted, (width, height), method=Image.Resampling.LANCZOS)


def build_label_raster(
    elements: object,
    profile: PrinterProfile,
    asset_loader: Callable[[str, str, str], bytes] | None = None,
) -> Image.Image:
    """Render bounded elements to a monochrome raster canvas."""
    if not isinstance(elements, list) or not 1 <= len(elements) <= MAX_ELEMENTS:
        raise LocalizedValueError("error.layout_invalid", {"max": MAX_ELEMENTS})
    if profile.width_dots * profile.height_dots > MAX_RENDER_PIXELS:
        raise LocalizedValueError("error.raster_too_large")
    canvas = Image.new("L", (profile.width_dots, profile.height_dots), 255)
    dots_per_mm = 8 if profile.dpi == 203 else 12
    prepared_elements: list[tuple[int, str, str, tuple[int, int, int, int], Image.Image | None, int | None]] = []
    svg_jobs: list[tuple[bytes, int, int]] = []
    source_image_pixels = 0
    target_image_pixels = 0
    for index, element in enumerate(elements, start=1):
        if not isinstance(element, dict):
            raise LocalizedValueError("error.layout_invalid", {"max": MAX_ELEMENTS})
        element_type = element.get("type")
        if element_type not in {"text", "qr", "code128", "image"}:
            raise LocalizedValueError("error.layout_invalid", {"max": MAX_ELEMENTS})
        x_mm = _number(element.get("x_mm"), index)
        y_mm = _number(element.get("y_mm"), index)
        width_mm = _number(element.get("width_mm"), index)
        height_mm = _number(element.get("height_mm"), index)
        if (
            x_mm < 0
            or y_mm < 0
            or width_mm <= 0
            or height_mm <= 0
            or x_mm + width_mm > profile.media_width_mm
            or y_mm + height_mm > profile.media_height_mm
        ):
            raise LocalizedValueError("error.layout_bounds", {"number": index})
        bounds = (
            int(round(x_mm * dots_per_mm)),
            int(round(y_mm * dots_per_mm)),
            int(round(width_mm * dots_per_mm)),
            int(round(height_mm * dots_per_mm)),
        )
        if (
            min(bounds[2:]) < 1
            or bounds[0] + bounds[2] > profile.width_dots
            or bounds[1] + bounds[3] > profile.height_dots
        ):
            raise LocalizedValueError("error.layout_bounds", {"number": index})
        value = _text(element.get("value"), index)
        image_source = None
        svg_index = None
        if element_type == "image":
            asset_id = element.get("asset_id")
            asset_sha256 = element.get("asset_sha256")
            asset_format = element.get("asset_format")
            if (
                asset_loader is None
                or not isinstance(asset_id, str)
                or not isinstance(asset_sha256, str)
                or asset_format not in {"png", "svg"}
            ):
                raise LocalizedValueError("error.template_corrupt")
            contents = asset_loader(asset_id, asset_sha256, asset_format)
            actual_format, safe_contents, source_width, source_height = validate_image(contents)
            if actual_format != asset_format or safe_contents != contents:
                raise LocalizedValueError("error.template_corrupt")
            source_image_pixels += source_width * source_height
            target_image_pixels += bounds[2] * bounds[3]
            if source_image_pixels > MAX_IMAGE_PIXELS or target_image_pixels > MAX_IMAGE_PIXELS:
                raise LocalizedValueError("error.image_too_large")
            if asset_format == "svg":
                svg_index = len(svg_jobs)
                svg_jobs.append((safe_contents, bounds[2], bounds[3]))
            else:
                try:
                    with Image.open(io.BytesIO(safe_contents)) as source:
                        source.load()
                        image_source = _fit_image(source, bounds)
                except (OSError, ValueError) as exc:
                    raise LocalizedValueError("error.template_corrupt") from exc
        prepared_elements.append((index, element_type, value, bounds, image_source, svg_index))

    svg_images = rasterize_svgs(svg_jobs)
    for index, element_type, value, bounds, image_source, svg_index in prepared_elements:
        if element_type == "text":
            _draw_text(canvas, value, bounds, index)
        elif element_type == "qr":
            _draw_qr(canvas, value, bounds, index)
        elif element_type == "code128":
            _draw_code128(canvas, value, bounds, profile.dpi, index)
        else:
            if svg_index is not None:
                image_source = _fit_image(svg_images[svg_index], bounds)
            if image_source is None:
                raise LocalizedValueError("error.template_corrupt")
            x, y, width, height = bounds
            canvas.paste(
                image_source,
                (x + (width - image_source.width) // 2, y + (height - image_source.height) // 2),
            )
    return canvas


def render_label(
    elements: object,
    profile: PrinterProfile,
    asset_loader: Callable[[str, str, str], bytes] | None = None,
) -> tuple[Image.Image, bytes]:
    """Render a bounded element list to the exact preview and ZPL raster."""
    canvas = build_label_raster(elements, profile, asset_loader)
    raster = label_bitmap(canvas)
    zpl = image_to_zpl(raster)
    if len(zpl) > MAX_LABEL_ZPL_BYTES:
        raise LocalizedValueError("error.prepared_job_too_large")
    return raster, zpl


def preview_bytes(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()
