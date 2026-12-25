"""Isolated stdin/stdout worker for sanitized SVG rasterization."""

from __future__ import annotations

import base64
import json
import resource
import sys

import cairosvg

MAX_REQUEST_BYTES = 6 * 1024 * 1024
MAX_SVG_PIXELS = 4_000_000
MAX_SVG_BYTES = 4 * 1024 * 1024


def main() -> int:
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    request = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(request) > MAX_REQUEST_BYTES:
        return 2
    try:
        data = json.loads(request)
        items = data["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            return 2
        sources = []
        total_bytes = 0
        total_pixels = 0
        for item in items:
            width, height = item["width"], item["height"]
            if type(width) is not int or type(height) is not int or not 1 <= width <= 8192 or not 1 <= height <= 8192:
                return 2
            source = base64.b64decode(item["svg"], validate=True)
            total_bytes += len(source)
            total_pixels += width * height
            if total_bytes > MAX_SVG_BYTES or total_pixels > MAX_SVG_PIXELS:
                return 2
            sources.append((source, width, height))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return 2
    output = sys.stdout.buffer
    output.write(len(sources).to_bytes(2, "big"))
    for source, width, height in sources:
        png = cairosvg.svg2png(
            bytestring=source,
            output_width=width,
            output_height=height,
            unsafe=False,
        )
        output.write(len(png).to_bytes(4, "big"))
        output.write(png)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(1)