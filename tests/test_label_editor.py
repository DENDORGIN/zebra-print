from __future__ import annotations

import io
import hashlib
import re

import pytest
import zxingcpp
from barcode import Code128
from PIL import Image

from zebra_print.image_assets import validate_image
from zebra_print.label_editor import preview_bytes, render_label
from zebra_print.profiles import MEDIA_PROFILES, MediaCatalog, profile_from_data


def _element(element_type: str, value: str, **geometry: float) -> dict[str, object]:
    return {
        "type": element_type,
        "value": value,
        "x_mm": geometry.get("x_mm", 4),
        "y_mm": geometry.get("y_mm", 4),
        "width_mm": geometry.get("width_mm", 30),
        "height_mm": geometry.get("height_mm", 20),
    }


def _decoded_texts(image: Image.Image) -> list[str]:
    return sorted(result.text for result in zxingcpp.read_barcodes(image.convert("RGB")))


def _rebuild_zpl_image(zpl: bytes, size: tuple[int, int]) -> Image.Image:
    fields = re.findall(rb"\^FO0,(\d+)\^GFA,(\d+),(\d+),(\d+),([0-9A-F]+)\^FS", zpl)
    assert fields
    rebuilt = bytearray()
    for row, sent_size, raw_size, width, payload in fields:
        assert int(row) * int(width) == len(rebuilt)
        decoded = bytes.fromhex(payload.decode())
        assert len(decoded) == int(sent_size) == int(raw_size)
        rebuilt.extend(byte ^ 0xFF for byte in decoded)
    return Image.frombytes("1", size, bytes(rebuilt))


def _image_element(contents: bytes, image_format: str) -> dict[str, object]:
    element = _element("image", "synthetic-image", x_mm=4, y_mm=4, width_mm=12, height_mm=12)
    element.update({
        "asset_id": "a3b7c84a-6127-4a2c-9b43-b9b5503b4e14",
        "asset_sha256": hashlib.sha256(contents).hexdigest(),
        "asset_format": image_format,
    })
    return element


@pytest.mark.parametrize("dpi,expected_size", [(203, (800, 1200)), (300, (1200, 1800))])
def test_text_qr_and_code128_share_one_preview_and_zpl_raster(dpi, expected_size):
    profile = profile_from_data({"host": "localhost", "dpi": dpi, "media_id": "100x150"})
    image, zpl = render_label(
        [
            _element("text", "Synthetic label", width_mm=50, height_mm=10),
            _element("qr", "fixture-qr-123", x_mm=4, y_mm=20, width_mm=28, height_mm=28),
            _element("code128", "BOX-2048", x_mm=40, y_mm=22, width_mm=50, height_mm=16),
        ],
        profile,
    )

    assert image.size == expected_size
    with Image.open(io.BytesIO(preview_bytes(image))) as preview:
        assert preview.mode == "1"
        assert preview.size == expected_size
        assert preview.tobytes() == image.tobytes()
        assert _decoded_texts(preview) == ["BOX-2048", "fixture-qr-123"]
    assert zpl.startswith(f"^XA\n^PW{expected_size[0]}\n^LL{expected_size[1]}".encode())
    rebuilt = _rebuild_zpl_image(zpl, expected_size)
    assert rebuilt.tobytes() == image.tobytes()
    assert _decoded_texts(rebuilt) == ["BOX-2048", "fixture-qr-123"]


@pytest.mark.parametrize("media", MEDIA_PROFILES, ids=lambda media: media.identifier)
@pytest.mark.parametrize("dpi", [203, 300])
def test_qr_and_code128_decode_for_each_media_in_preview_and_zpl(media, dpi):
    profile = profile_from_data({"host": "localhost", "dpi": dpi, "media_id": media.identifier})
    image, zpl = render_label(
        [
            _element("qr", "QR-42", x_mm=1, y_mm=1, width_mm=16, height_mm=16),
            _element(
                "code128", "BOX-2048", x_mm=1, y_mm=16.5,
                width_mm=min(30, media.width_mm - 2), height_mm=8,
            ),
        ],
        profile,
    )
    expected = ["BOX-2048", "QR-42"]

    assert _decoded_texts(image) == expected
    assert _decoded_texts(_rebuild_zpl_image(zpl, image.size)) == expected


@pytest.mark.parametrize("dpi,dots_per_mm", [(203, 8), (300, 12)])
def test_custom_media_geometry_renders_text_qr_and_code128_in_preview_and_zpl(tmp_path, dpi, dots_per_mm):
    catalog = MediaCatalog(tmp_path / "media.json")
    media = catalog.create({"name": "Synthetic custom", "width_mm": 60, "height_mm": 40})
    profile = profile_from_data({"host": "localhost", "dpi": dpi, "media_id": media.identifier}, catalog.resolve)
    image, zpl = render_label(
        [
            _element("qr", "CUSTOM-QR-42", x_mm=1, y_mm=1, width_mm=18, height_mm=18),
            _element("code128", "CUSTOM-128", x_mm=2, y_mm=21, width_mm=48, height_mm=11),
            _element("text", "CUSTOM LABEL", x_mm=2, y_mm=34, width_mm=40, height_mm=5),
        ],
        profile,
    )
    expected_size = (60 * dots_per_mm, 40 * dots_per_mm)
    expected_codes = ["CUSTOM-128", "CUSTOM-QR-42"]

    assert profile.width_dots == expected_size[0]
    assert profile.height_dots == expected_size[1]
    assert image.size == expected_size
    assert _decoded_texts(image) == expected_codes
    assert _decoded_texts(_rebuild_zpl_image(zpl, expected_size)) == expected_codes
    with Image.open(io.BytesIO(preview_bytes(image))) as preview:
        assert preview.size == expected_size
        assert _decoded_texts(preview) == expected_codes


@pytest.mark.parametrize("dpi", [203, 300])
@pytest.mark.parametrize("value", ["1234567890123", "BOX-2048-ALPHA"])
def test_code128_uses_available_width_with_quiet_zones_and_decodes_in_preview_and_zpl(dpi, value):
    profile = profile_from_data({"host": "localhost", "dpi": dpi, "media_id": "57x43"})
    image, zpl = render_label(
        [_element("code128", value, x_mm=3, y_mm=3, width_mm=47, height_mm=37)],
        profile,
    )
    dots_per_mm = 8 if dpi == 203 else 12
    x = 3 * dots_per_mm
    y = 3 * dots_per_mm
    width = 47 * dots_per_mm
    height = 37 * dots_per_mm
    readable_height = max(16, round(2.5 * dpi / 25.4))
    bars_height = height - readable_height - 20
    bars = image.crop((x, y, x + width, y + bars_height)).convert("L")
    barcode_bounds = bars.point(lambda pixel: 255 if pixel < 128 else 0).getbbox()
    label_bars = image.crop((0, y, image.width, y + bars_height)).convert("L")
    label_barcode_bounds = label_bars.point(lambda pixel: 255 if pixel < 128 else 0).getbbox()

    assert barcode_bounds is not None
    assert label_barcode_bounds is not None
    assert label_barcode_bounds[0] >= x
    assert label_barcode_bounds[2] <= x + width
    left_quiet_zone = barcode_bounds[0]
    right_quiet_zone = width - barcode_bounds[2]
    module_count = sum(len(pattern) for pattern in Code128(value).build()) + 20
    minimum_quiet_zone = 10 * width // module_count
    assert left_quiet_zone >= minimum_quiet_zone
    assert right_quiet_zone >= minimum_quiet_zone
    outer_padding = max(0, left_quiet_zone - minimum_quiet_zone) + max(
        0, right_quiet_zone - minimum_quiet_zone
    )
    assert width - outer_padding >= round(width * 0.90)

    with Image.open(io.BytesIO(preview_bytes(image))) as preview:
        assert _decoded_texts(preview) == [value]
    rebuilt = _rebuild_zpl_image(zpl, image.size)
    assert _decoded_texts(rebuilt) == [value]


def test_code128_rejects_value_that_cannot_fit_minimum_module_width():
    profile = profile_from_data({"host": "localhost", "dpi": 203, "media_id": "57x43"})

    with pytest.raises(ValueError):
        render_label(
            [_element("code128", "X" * 80, x_mm=3, y_mm=3, width_mm=3, height_mm=20)],
            profile,
        )


def test_layout_rejects_out_of_bounds_and_oversized_qr():
    profile = profile_from_data({"host": "localhost", "dpi": 203, "media_id": "32x25"})

    with pytest.raises(ValueError):
        render_label([_element("text", "x", x_mm=20, width_mm=13)], profile)
    with pytest.raises(ValueError):
        render_label([_element("qr", "x" * 2000, width_mm=20, height_mm=20)], profile)


def test_code128_rejects_non_printable_and_long_values():
    profile = profile_from_data({"host": "localhost", "dpi": 203})

    with pytest.raises(ValueError):
        render_label([_element("code128", "tab\tvalue")], profile)
    with pytest.raises(ValueError):
        render_label([_element("code128", "X" * 81)], profile)


@pytest.mark.parametrize("dpi", [203, 300])
@pytest.mark.parametrize("image_format", ["png", "svg"])
def test_image_preserves_aspect_ratio_and_has_same_preview_and_zpl_raster(dpi, image_format):
    profile = profile_from_data({"host": "localhost", "dpi": dpi, "media_id": "32x25"})
    if image_format == "png":
        output = io.BytesIO()
        Image.new("RGBA", (4, 2), (0, 0, 0, 255)).save(output, format="PNG")
        contents = output.getvalue()
    else:
        contents = (
            b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="2" viewBox="0 0 4 2">'
            b'<rect width="4" height="2" fill="#000"/></svg>'
        )
        _, contents, _, _ = validate_image(contents)
    element = _image_element(contents, image_format)
    image, zpl = render_label(
        [element], profile,
        lambda asset_id, digest, selected_format: contents,
    )
    dots_per_mm = 8 if dpi == 203 else 12
    x = 4 * dots_per_mm
    y = 4 * dots_per_mm
    width = 12 * dots_per_mm
    expected_bounds = (x, y + width // 4, x + width, y + 3 * width // 4)

    assert image.point(lambda pixel: 255 if pixel == 0 else 0).getbbox() == expected_bounds
    with Image.open(io.BytesIO(preview_bytes(image))) as preview:
        assert preview.tobytes() == image.tobytes()
    rebuilt = _rebuild_zpl_image(zpl, image.size)
    assert rebuilt.tobytes() == image.tobytes()


def test_image_element_requires_a_validated_asset_loader():
    profile = profile_from_data({"host": "localhost", "dpi": 203, "media_id": "32x25"})
    with pytest.raises(ValueError):
        render_label([_element("image", "missing-asset")], profile)

