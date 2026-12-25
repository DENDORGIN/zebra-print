from __future__ import annotations

import io
import subprocess

import pytest
from PIL import Image

from zebra_print.i18n import LocalizedValueError
from zebra_print import image_assets
from zebra_print.image_assets import MAX_IMAGE_BYTES, rasterize_svgs, validate_image


def _expect_error(key, operation):
    with pytest.raises(LocalizedValueError) as error:
        operation()
    assert error.value.key == f"error.{key}"


def _svg(inner: bytes = b'<rect width="10" height="10" fill="black"/>') -> bytes:
    return b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">' + inner + b"</svg>"


def test_svg_is_sanitized_and_rasterized_to_requested_dot_dimensions():
    image_format, safe, width, height = validate_image(_svg())
    rendered = rasterize_svgs([(safe, 24, 12)])[0]

    assert image_format == "svg"
    assert (width, height) == (10, 10)
    assert rendered.size == (24, 12)
    assert rendered.getpixel((12, 6)) == (0, 0, 0, 255)


@pytest.mark.parametrize("inner", [
    b"<script>alert(1)</script>",
    b'<image href="https://example.invalid/x.png" width="10" height="10"/>',
    b'<rect width="10" height="10" style="fill:url(https://example.invalid/x)"/>',
])
def test_svg_rejects_active_content_and_external_references(inner):
    _expect_error("image_svg_unsafe", lambda: validate_image(_svg(inner)))


def test_svg_rejects_entities_and_excessive_decoded_dimensions():
    entity_svg = (
        b'<!DOCTYPE svg [<!ENTITY x "expanded">]>'
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><title>&x;</title></svg>'
    )
    huge_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8192 8192">'
        b'<rect width="1" height="1"/></svg>'
    )

    _expect_error("image_svg_unsafe", lambda: validate_image(entity_svg))
    _expect_error("image_too_large", lambda: validate_image(huge_svg))


def test_png_is_decoded_and_rejects_excessive_pixel_count():
    output = io.BytesIO()
    Image.new("RGBA", (2000, 2001), (255, 0, 0, 128)).save(output, format="PNG")

    _expect_error("image_too_large", lambda: validate_image(output.getvalue()))


def test_upload_byte_limit_is_checked_before_format_parsing():
    _expect_error("image_too_large", lambda: validate_image(b"x" * (MAX_IMAGE_BYTES + 1)))


def test_svg_batch_enforces_total_pixel_budget_before_starting_renderer():
    safe = validate_image(_svg())[1]

    _expect_error(
        "image_too_large",
        lambda: rasterize_svgs([(safe, 1600, 1500), (safe, 1600, 1500)]),
    )


def test_svg_worker_timeout_fails_closed(monkeypatch):
    safe = validate_image(_svg())[1]

    def timeout(*_args, **kwargs):
        assert kwargs["timeout"] == 3
        raise subprocess.TimeoutExpired("svg-renderer", kwargs["timeout"])

    monkeypatch.setattr(image_assets.subprocess, "run", timeout)
    _expect_error("image_render_failed", lambda: rasterize_svgs([(safe, 10, 10)]))