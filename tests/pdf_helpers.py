from __future__ import annotations

from pathlib import Path


def write_pdf(path: Path, page_count: int = 1) -> None:
    content = b"0 0 0 rg 10 15 36 42 re f\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count " + str(page_count).encode() + b" /Kids ["
        + b" ".join(f"{page + 3} 0 R".encode() for page in range(page_count))
        + b"] >>",
    ]
    for page in range(page_count):
        width, height = (288, 432) if page % 2 == 0 else (432, 288)
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 "
            + f"{width} {height}".encode()
            + b"] /Contents "
            + str(page_count + 3).encode()
            + b" 0 R >>"
        )
    objects.append(
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream"
    )
    data = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += str(number).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref_offset = len(data)
    data += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n0000000000 65535 f \n"
    data += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    data += (
        b"trailer\n<< /Size "
        + str(len(objects) + 1).encode()
        + b" /Root 1 0 R >>\nstartxref\n"
        + str(xref_offset).encode()
        + b"\n%%EOF\n"
    )
    path.write_bytes(data)
