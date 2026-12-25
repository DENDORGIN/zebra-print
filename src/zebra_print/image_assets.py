"""Validation and bounded SVG rasterization for private label image assets."""

from __future__ import annotations

import base64
import io
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable

from defusedxml import ElementTree
from PIL import Image, UnidentifiedImageError

from zebra_print.i18n import LocalizedValueError

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_DIMENSION = 8192
MAX_IMAGE_PIXELS = 4_000_000
MAX_SVG_NODES = 1000
MAX_SVG_PATH_DATA = 64 * 1024
MAX_SVG_BATCH_BYTES = 4 * 1024 * 1024
MAX_SVG_BATCH_PIXELS = 4_000_000
MAX_SVG_RENDER_SECONDS = 3
MAX_SVG_RENDER_OUTPUT_BYTES = 20 * 1024 * 1024

_SVG_NAMESPACE = "http://www.w3.org/2000/svg"
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_NUMBER_RE = re.compile(_NUMBER)
_DIMENSION_RE = re.compile(rf"^({_NUMBER})(px|pt|pc|mm|cm|in)?$")
_NUMBER_LIST_WITH_UNITS_RE = re.compile(
    rf"^{_NUMBER}(?:px|pt|pc|mm|cm|in)?(?:[, ]+{_NUMBER}(?:px|pt|pc|mm|cm|in)?)*$"
)
_PATH_COMMANDS = frozenset("MmZzLlHhVvCcSsQqTtAa")
_PATH_VALUE_RE = re.compile(r"^[MmZzLlHhVvCcSsQqTtAa0-9eE.,+\-\s]*$")
_NUMBER_LIST_RE = re.compile(r"^[0-9eE.,+\-\s]*$")
_TRANSFORM_RE = re.compile(
    r"^(?:\s*(?:translate|scale|rotate|skewX|skewY|matrix)\s*\([0-9eE.,+\-\s]+\)\s*)+$"
)
_COLOR_RE = re.compile(r"^(?:none|currentColor|#[0-9a-fA-F]{3,8}|[a-zA-Z]{1,20})$")
_SVG_TAGS = {
    "svg", "g", "rect", "circle", "ellipse", "line", "polygon", "polyline", "path",
}
_COMMON_ATTRIBUTES = {
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset", "stroke-opacity",
    "opacity", "transform",
}
_SVG_ATTRIBUTES = {
    "svg": _COMMON_ATTRIBUTES | {"width", "height", "viewBox", "preserveAspectRatio", "version"},
    "g": _COMMON_ATTRIBUTES,
    "rect": _COMMON_ATTRIBUTES | {"x", "y", "width", "height", "rx", "ry"},
    "circle": _COMMON_ATTRIBUTES | {"cx", "cy", "r"},
    "ellipse": _COMMON_ATTRIBUTES | {"cx", "cy", "rx", "ry"},
    "line": _COMMON_ATTRIBUTES | {"x1", "y1", "x2", "y2"},
    "polygon": _COMMON_ATTRIBUTES | {"points"},
    "polyline": _COMMON_ATTRIBUTES | {"points"},
    "path": _COMMON_ATTRIBUTES | {"d"},
}


def _invalid_image(key: str = "error.image_invalid") -> LocalizedValueError:
    return LocalizedValueError(key)


def _check_numeric_bounds(value: str) -> None:
    for token in _NUMBER_RE.findall(value):
        number = float(token)
        if not math.isfinite(number) or abs(number) > 1_000_000:
            raise _invalid_image("error.image_svg_unsafe")


def _check_numeric_values(value: str) -> None:
    if value == "none":
        return
    if not _NUMBER_LIST_WITH_UNITS_RE.fullmatch(value):
        raise _invalid_image("error.image_svg_unsafe")
    _check_numeric_bounds(value)


def _dimension(value: str) -> float:
    match = _DIMENSION_RE.fullmatch(value)
    if not match:
        raise _invalid_image("error.image_svg_unsafe")
    number = float(match.group(1))
    scale = {None: 1.0, "px": 1.0, "pt": 96 / 72, "pc": 16.0,
             "mm": 96 / 25.4, "cm": 96 / 2.54, "in": 96.0}[match.group(2)]
    pixels = number * scale
    if not math.isfinite(pixels) or pixels <= 0 or pixels > MAX_IMAGE_DIMENSION:
        raise _invalid_image("error.image_svg_unsafe")
    return pixels


def sanitize_svg(contents: bytes) -> bytes:
    """Return a serialized static SVG subset, rejecting references and active content."""
    if not isinstance(contents, bytes) or not 1 <= len(contents) <= MAX_IMAGE_BYTES:
        raise _invalid_image("error.image_too_large")
    try:
        root = ElementTree.fromstring(
            contents, forbid_dtd=True, forbid_entities=True, forbid_external=True,
        )
    except Exception as exc:
        raise _invalid_image("error.image_svg_unsafe") from exc

    node_count = 0
    path_data_size = 0
    for element in root.iter():
        node_count += 1
        if node_count > MAX_SVG_NODES:
            raise _invalid_image("error.image_svg_unsafe")
        tag = element.tag
        if not isinstance(tag, str):
            raise _invalid_image("error.image_svg_unsafe")
        if tag.startswith("{"):
            namespace, _, tag = tag[1:].partition("}")
            if namespace != _SVG_NAMESPACE:
                raise _invalid_image("error.image_svg_unsafe")
        if tag not in _SVG_TAGS or (node_count == 1 and tag != "svg"):
            raise _invalid_image("error.image_svg_unsafe")
        if element.text and element.text.strip() or element.tail and element.tail.strip():
            raise _invalid_image("error.image_svg_unsafe")
        for attribute, value in element.attrib.items():
            if attribute.startswith("{") or attribute not in _SVG_ATTRIBUTES[tag]:
                raise _invalid_image("error.image_svg_unsafe")
            if len(value) > MAX_SVG_PATH_DATA:
                raise _invalid_image("error.image_svg_unsafe")
            lowered = value.lower()
            if any(marker in lowered for marker in ("url(", "javascript:", "data:", "http:", "https:", "file:")):
                raise _invalid_image("error.image_svg_unsafe")
            if attribute in {"fill", "stroke"}:
                if not _COLOR_RE.fullmatch(value):
                    raise _invalid_image("error.image_svg_unsafe")
            elif attribute == "fill-rule":
                if value not in {"nonzero", "evenodd"}:
                    raise _invalid_image("error.image_svg_unsafe")
            elif attribute in {"stroke-linecap", "stroke-linejoin"}:
                allowed = {"butt", "round", "square"} if attribute == "stroke-linecap" else {"miter", "round", "bevel"}
                if value not in allowed:
                    raise _invalid_image("error.image_svg_unsafe")
            elif attribute == "preserveAspectRatio":
                if not re.fullmatch(r"x(?:Min|Mid|Max)Y(?:Min|Mid|Max)(?: meet)?", value):
                    raise _invalid_image("error.image_svg_unsafe")
            elif attribute in {"width", "height"} and tag == "svg":
                _dimension(value)
            elif attribute == "viewBox":
                parts = re.split(r"[ ,]+", value.strip())
                if len(parts) != 4:
                    raise _invalid_image("error.image_svg_unsafe")
                try:
                    numbers = [float(part) for part in parts]
                except ValueError as exc:
                    raise _invalid_image("error.image_svg_unsafe") from exc
                if (
                    not all(math.isfinite(number) and abs(number) <= 1_000_000 for number in numbers)
                    or numbers[2] <= 0 or numbers[3] <= 0
                    or numbers[2] > MAX_IMAGE_DIMENSION or numbers[3] > MAX_IMAGE_DIMENSION
                ):
                    raise _invalid_image("error.image_svg_unsafe")
            elif attribute == "version":
                if value not in {"1.0", "1.1"}:
                    raise _invalid_image("error.image_svg_unsafe")
            elif attribute == "d":
                path_data_size += len(value)
                if (
                    path_data_size > MAX_SVG_PATH_DATA
                    or not _PATH_VALUE_RE.fullmatch(value)
                    or sum(char in _PATH_COMMANDS for char in value) > 10_000
                ):
                    raise _invalid_image("error.image_svg_unsafe")
                _check_numeric_bounds(value)
            elif attribute == "points":
                if not _NUMBER_LIST_RE.fullmatch(value):
                    raise _invalid_image("error.image_svg_unsafe")
                _check_numeric_bounds(value)
            elif attribute == "transform":
                if not _TRANSFORM_RE.fullmatch(value):
                    raise _invalid_image("error.image_svg_unsafe")
                _check_numeric_values(value)
            elif attribute in {"opacity", "fill-opacity", "stroke-opacity"}:
                try:
                    number = float(value)
                except ValueError as exc:
                    raise _invalid_image("error.image_svg_unsafe") from exc
                if not math.isfinite(number) or not 0 <= number <= 1:
                    raise _invalid_image("error.image_svg_unsafe")
            else:
                _check_numeric_values(value)

    if node_count < 1:
        raise _invalid_image("error.image_svg_unsafe")
    root_attributes = {attribute.rsplit("}", 1)[-1]: value for attribute, value in root.attrib.items()}
    if not ("viewBox" in root_attributes or {"width", "height"}.issubset(root_attributes)):
        raise _invalid_image("error.image_svg_unsafe")
    return ElementTree.tostring(root, encoding="utf-8")


def validate_image(contents: bytes) -> tuple[str, bytes, int, int]:
    """Validate file bytes and return format, safe bytes, and source dimensions."""
    if not isinstance(contents, bytes) or not contents:
        raise _invalid_image()
    if len(contents) > MAX_IMAGE_BYTES:
        raise _invalid_image("error.image_too_large")
    if contents.startswith(b"\x89PNG\r\n\x1a\n"):
        try:
            with Image.open(io.BytesIO(contents)) as image:
                if image.format != "PNG" or getattr(image, "n_frames", 1) != 1:
                    raise _invalid_image()
                width, height = image.size
                if (
                    not 1 <= width <= MAX_IMAGE_DIMENSION
                    or not 1 <= height <= MAX_IMAGE_DIMENSION
                    or width * height > MAX_IMAGE_PIXELS
                ):
                    raise _invalid_image("error.image_too_large")
                image.load()
        except LocalizedValueError:
            raise
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise _invalid_image() from exc
        return "png", contents, width, height
    if contents.lstrip().startswith(b"<"):
        sanitized = sanitize_svg(contents)
        try:
            root = ElementTree.fromstring(sanitized, forbid_dtd=True, forbid_entities=True, forbid_external=True)
            attributes = {attribute.rsplit("}", 1)[-1]: value for attribute, value in root.attrib.items()}
            if "viewBox" in attributes:
                parts = re.split(r"[ ,]+", attributes["viewBox"].strip())
                width, height = math.ceil(float(parts[2])), math.ceil(float(parts[3]))
            else:
                width, height = math.ceil(_dimension(attributes["width"])), math.ceil(_dimension(attributes["height"]))
        except (KeyError, ValueError, IndexError) as exc:
            raise _invalid_image("error.image_svg_unsafe") from exc
        if width * height > MAX_IMAGE_PIXELS:
            raise _invalid_image("error.image_too_large")
        return "svg", sanitized, width, height
    raise _invalid_image()


def rasterize_svgs(items: Iterable[tuple[bytes, int, int]]) -> list[Image.Image]:
    """Rasterize a bounded SVG batch in a time-limited child process."""
    sanitized_items: list[dict[str, object]] = []
    source_bytes = 0
    pixel_count = 0
    for contents, width, height in items:
        svg = sanitize_svg(contents)
        source_bytes += len(svg)
        if type(width) is not int or type(height) is not int:
            raise _invalid_image("error.image_too_large")
        pixel_count += width * height
        if (
            len(sanitized_items) >= 20
            or source_bytes > MAX_SVG_BATCH_BYTES
            or pixel_count > MAX_SVG_BATCH_PIXELS
            or not 1 <= width <= MAX_IMAGE_DIMENSION
            or not 1 <= height <= MAX_IMAGE_DIMENSION
        ):
            raise _invalid_image("error.image_too_large")
        sanitized_items.append({
            "svg": base64.b64encode(svg).decode("ascii"), "width": width, "height": height,
        })
    if not sanitized_items:
        return []
    request = json.dumps({"items": sanitized_items}, separators=(",", ":")).encode("ascii")
    environment = {
        "PYTHONPATH": str(Path(__file__).resolve().parent.parent),
        "PYTHONNOUSERSITE": "1",
    }
    try:
        result = subprocess.run(
            [sys.executable, "-m", "zebra_print.svg_renderer"],
            input=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=MAX_SVG_RENDER_SECONDS,
            cwd=Path(__file__).resolve().parent.parent,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _invalid_image("error.image_render_failed") from exc
    if result.returncode != 0 or len(result.stdout) > MAX_SVG_RENDER_OUTPUT_BYTES:
        raise _invalid_image("error.image_render_failed")
    data = memoryview(result.stdout)
    if len(data) < 2 or int.from_bytes(data[:2], "big") != len(sanitized_items):
        raise _invalid_image("error.image_render_failed")
    offset = 2
    images: list[Image.Image] = []
    try:
        for _ in sanitized_items:
            if offset + 4 > len(data):
                raise ValueError
            size = int.from_bytes(data[offset:offset + 4], "big")
            offset += 4
            if size < 8 or offset + size > len(data):
                raise ValueError
            with Image.open(io.BytesIO(data[offset:offset + size])) as image:
                if image.format != "PNG" or image.size != (
                    sanitized_items[len(images)]["width"], sanitized_items[len(images)]["height"],
                ):
                    raise ValueError
                image.load()
                images.append(image.convert("RGBA"))
            offset += size
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise _invalid_image("error.image_render_failed") from exc
    if offset != len(data):
        raise _invalid_image("error.image_render_failed")
    return images