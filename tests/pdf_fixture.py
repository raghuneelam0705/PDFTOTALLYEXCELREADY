"""Build a tiny ruled-table PDF with made-up data, so tests need no real statement."""

import re
import struct
from hashlib import md5


def build_pdf(header_lines: list[str], table: list[list[str]], footer_lines: list[str]) -> bytes:
    widths = [70, 70, 150, 50, 70, 70, 70]
    left, row_height, y = 20, 20, 800
    ops: list[str] = []

    def text(x: float, baseline: float, value: str) -> None:
        escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"BT /F1 7 Tf {x} {baseline} Td ({escaped}) Tj ET")

    for line in header_lines:
        text(left, y, line)
        y -= 12

    top = y
    for row in table:
        x = left
        for width, value in zip(widths, row):
            ops.append(f"{x} {y - row_height} {width} {row_height} re S")
            text(x + 2, y - 13, value)
            x += width
        y -= row_height

    y = min(y, top) - 14
    for line in footer_lines:
        text(left, y, line)
        y -= 12

    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def encrypt_pdf(pdf: bytes, password: str) -> bytes:
    """Protect a build_pdf() file with the standard 40-bit PDF handler (tests only)."""
    padding = bytes.fromhex(
        "28bf4e5e4e758a4164004e56fffa01082e2e00b6d0683e802f0ca9fe6453697a"
    )

    def rc4(key: bytes, data: bytes) -> bytes:
        state, j = list(range(256)), 0
        for i in range(256):
            j = (j + state[i] + key[i % len(key)]) % 256
            state[i], state[j] = state[j], state[i]
        out, i, j = bytearray(), 0, 0
        for byte in data:
            i = (i + 1) % 256
            j = (j + state[i]) % 256
            state[i], state[j] = state[j], state[i]
            out.append(byte ^ state[(state[i] + state[j]) % 256])
        return bytes(out)

    padded = (password.encode("latin-1") + padding)[:32]
    file_id = b"0123456789abcdef"
    owner = rc4(md5(padded).digest()[:5], padded)
    key = md5(padded + owner + struct.pack("<i", -4) + file_id).digest()[:5]
    user = rc4(key, padding)

    objects = [match.group(2) for match in re.finditer(rb"(\d+) 0 obj\n(.*?)\nendobj\n", pdf, re.DOTALL)]
    for index, body in enumerate(objects):
        if b"stream\n" in body:
            head, rest = body.split(b"stream\n", 1)
            content = rest.rsplit(b"\nendstream", 1)[0]
            object_key = md5(key + struct.pack("<i", index + 1)[:3] + b"\0\0").digest()[:10]
            objects[index] = head + b"stream\n" + rc4(object_key, content) + b"\nendstream"
    objects.append(
        b"<< /Filter /Standard /V 1 /R 2 /P -4 /O <%s> /U <%s> >>"
        % (owner.hex().encode(), user.hex().encode())
    )

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    hex_id = file_id.hex().encode()
    out += b"trailer\n<< /Size %d /Root 1 0 R /Encrypt %d 0 R /ID [<%s> <%s>] >>\n" % (
        len(objects) + 1, len(objects), hex_id, hex_id,
    )
    out += b"startxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)
