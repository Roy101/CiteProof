"""Minimal hand-written PDF generator for reader edge cases.

The generator writes exact, tiny PDFs whose geometry and objects the tests control: offset
MediaBoxes, CropBoxes, ``/Rotate``, link annotations with every target kind, named
destinations, page labels, damaged content streams, form XObjects (with their ``/BBox``) and
the RC4 40-bit standard security handler (revision 2) for encrypted files. Output is
deterministic.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

__all__ = ["Link", "Page", "build_pdf"]

_PAD = bytes.fromhex("28bf4e5e4e758a4164004e56fffa01082e2e00b6d0683e802f0ca9fe6453697a")


@dataclass
class Link:
    """A link annotation. ``rect`` is in user space: (x0, y0, x1, y1).

    ``target`` is one of ``("named", name)``, ``("named_dest", name)`` (``/Dest`` instead of a
    GoTo action), ``("explicit", page_index, x, y)``, ``("fith", page_index, y)``,
    ``("uri", uri)``, ``("gotor", file)`` or ``("none",)``.
    """

    rect: tuple[float, float, float, float]
    target: tuple[object, ...]


@dataclass
class Page:
    """A page with lines of Helvetica text; each line is ``(x, y, size, text)`` in user space."""

    lines: list[tuple[float, float, float, str]] = field(default_factory=list)
    mediabox: tuple[float, float, float, float] = (0, 0, 612, 792)
    cropbox: tuple[float, float, float, float] | None = None
    rotate: int = 0
    links: list[Link] = field(default_factory=list)
    raw_content: bytes | None = None  # replaces the generated content stream
    #: form XObjects by resource name: (BBox in form space, content stream); draw with ``/Name Do``
    forms: dict[str, tuple[tuple[float, float, float, float], bytes]] = field(default_factory=dict)


def _rc4(key: bytes, data: bytes) -> bytes:
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    out = bytearray()
    i = j = 0
    for byte in data:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(byte ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


def _pad(pw: bytes) -> bytes:
    return (pw + _PAD)[:32]


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:.4f}".rstrip("0")


def _lit(s: bytes) -> bytes:
    return b"(" + s.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


def _content(page: Page) -> bytes:
    if page.raw_content is not None:
        return page.raw_content
    parts = []
    for x, y, size, text in page.lines:
        parts.append(
            b"BT /F1 "
            + _num(size).encode()
            + b" Tf "
            + f"{_num(x)} {_num(y)}".encode()
            + b" Td "
            + _lit(text.encode("latin-1"))
            + b" Tj ET"
        )
    return b"\n".join(parts)


def build_pdf(
    pages: list[Page],
    *,
    named_dests: dict[str, tuple[int, float, float]] | None = None,
    page_labels: list[tuple[int, str, str, int]] | None = None,
    user_password: bytes | None = None,
    owner_password: bytes = b"owner",
) -> bytes:
    """Build a PDF.

    ``named_dests`` maps a name to ``(page_index, x, y)`` (an ``/XYZ`` destination in the
    ``/Names`` dest tree). ``page_labels`` lists ``(start_index, style, prefix, first)`` ranges.
    ``user_password`` enables RC4 40-bit encryption (``b""`` opens without a password).
    """
    named_dests = named_dests or {}
    n_pages = len(pages)
    # Object numbers: 1 catalog, 2 pages, 3 font, then per page: page, content, annots...
    objs: dict[int, bytes] = {}
    streams: dict[int, bytes] = {}
    stream_dicts: dict[int, bytes] = {}  # extra stream dictionary entries
    page_ids = [4 + 2 * i for i in range(n_pages)]
    next_id = 4 + 2 * n_pages

    def ref(i: int) -> bytes:
        return f"{i} 0 R".encode()

    def dest_array(page_index: int, view: bytes) -> bytes:
        return b"[" + ref(page_ids[page_index]) + b" " + view + b"]"

    for i, page in enumerate(pages):
        pid, cid = page_ids[i], page_ids[i] + 1
        annot_ids = []
        for link in page.links:
            aid = next_id
            next_id += 1
            annot_ids.append(aid)
            kind = link.target[0]
            if kind == "named":
                target = b"/A << /S /GoTo /D " + _lit(str(link.target[1]).encode()) + b" >>"
            elif kind == "named_dest":
                target = b"/Dest " + _lit(str(link.target[1]).encode())
            elif kind == "explicit":
                _, pidx, x, y = link.target
                assert isinstance(pidx, int) and isinstance(x, (int, float)) and isinstance(y, (int, float))
                target = b"/Dest " + dest_array(pidx, f"/XYZ {_num(x)} {_num(y)} null".encode())
            elif kind == "fith":
                _, pidx, y = link.target
                assert isinstance(pidx, int) and isinstance(y, (int, float))
                target = b"/Dest " + dest_array(pidx, f"/FitH {_num(y)}".encode())
            elif kind == "uri":
                target = b"/A << /S /URI /URI " + _lit(str(link.target[1]).encode()) + b" >>"
            elif kind == "gotor":
                target = b"/A << /S /GoToR /F " + _lit(str(link.target[1]).encode()) + b" /D [0 /Fit] >>"
            else:
                target = b""
            rect = " ".join(_num(v) for v in link.rect).encode()
            objs[aid] = (
                b"<< /Type /Annot /Subtype /Link /Rect [" + rect + b"] /Border [0 0 0] " + target + b" >>"
            )
        mb = " ".join(_num(v) for v in page.mediabox).encode()
        d = b"<< /Type /Page /Parent 2 0 R /MediaBox [" + mb + b"]"
        if page.cropbox is not None:
            d += b" /CropBox [" + " ".join(_num(v) for v in page.cropbox).encode() + b"]"
        if page.rotate:
            d += f" /Rotate {page.rotate}".encode()
        xobjects = b""
        for name, (bbox, data) in sorted(page.forms.items()):
            fid = next_id
            next_id += 1
            streams[fid] = data
            stream_dicts[fid] = (
                b" /Type /XObject /Subtype /Form /BBox ["
                + " ".join(_num(v) for v in bbox).encode()
                + b"] /Resources << /Font << /F1 3 0 R >> >>"
            )
            xobjects += f"/{name} ".encode() + ref(fid) + b" "
        d += b" /Resources << /Font << /F1 3 0 R >>"
        if xobjects:
            d += b" /XObject << " + xobjects + b">>"
        d += b" >> /Contents " + ref(cid)
        if annot_ids:
            d += b" /Annots [" + b" ".join(ref(a) for a in annot_ids) + b"]"
        d += b" >>"
        objs[pid] = d
        streams[cid] = _content(page)

    catalog = b"<< /Type /Catalog /Pages 2 0 R"
    if named_dests:
        nid = next_id
        next_id += 1
        names = b" ".join(
            _lit(name.encode()) + b" " + dest_array(pidx, f"/XYZ {_num(x)} {_num(y)} null".encode())
            for name, (pidx, x, y) in sorted(named_dests.items())
        )
        objs[nid] = b"<< /Names [" + names + b"] >>"
        catalog += b" /Names << /Dests " + ref(nid) + b" >>"
    if page_labels:
        nums = b" ".join(
            f"{start} << /S /{style}".encode()
            + (b" /P " + _lit(prefix.encode()) if prefix else b"")
            + f" /St {first} >>".encode()
            for start, style, prefix, first in page_labels
        )
        catalog += b" /PageLabels << /Nums [" + nums + b"] >>"
    catalog += b" >>"
    objs[1] = catalog
    objs[2] = (
        b"<< /Type /Pages /Kids [" + b" ".join(ref(p) for p in page_ids) + f"] /Count {n_pages} >>".encode()
    )
    objs[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"

    file_id = hashlib.md5(b"citeproof-pdfgen" + str(len(pages)).encode(), usedforsecurity=False).digest()
    key: bytes | None = None
    encrypt_id: int | None = None
    if user_password is not None:
        p_value = -4
        o_key = hashlib.md5(_pad(owner_password), usedforsecurity=False).digest()[:5]
        o_entry = _rc4(o_key, _pad(user_password))
        key = hashlib.md5(
            _pad(user_password) + o_entry + p_value.to_bytes(4, "little", signed=True) + file_id,
            usedforsecurity=False,
        ).digest()[:5]
        u_entry = _rc4(key, _PAD)
        encrypt_id = next_id
        next_id += 1
        objs[encrypt_id] = (
            b"<< /Filter /Standard /V 1 /R 2 /O <"
            + o_entry.hex().encode()
            + b"> /U <"
            + u_entry.hex().encode()
            + b"> /P "
            + str(p_value).encode()
            + b" >>"
        )

    def obj_key(num: int) -> bytes:
        assert key is not None
        return hashlib.md5(
            key + num.to_bytes(3, "little") + (0).to_bytes(2, "little"), usedforsecurity=False
        ).digest()[:10]

    def encrypt_strings(num: int, body: bytes) -> bytes:
        # Literal strings in our generated dictionaries never contain nested parentheses.
        if key is None or num == encrypt_id:
            return body
        out = bytearray()
        i = 0
        while i < len(body):
            if body[i : i + 1] == b"(":
                j = i + 1
                raw = bytearray()
                while body[j : j + 1] != b")":
                    if body[j : j + 1] == b"\\":
                        j += 1
                    raw += body[j : j + 1]
                    j += 1
                out += b"<" + _rc4(obj_key(num), bytes(raw)).hex().encode() + b">"
                i = j + 1
            else:
                out += body[i : i + 1]
                i += 1
        return bytes(out)

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for num in sorted(set(objs) | set(streams)):
        offsets[num] = len(buf)
        buf += f"{num} 0 obj\n".encode()
        if num in streams:
            data = streams[num]
            if key is not None:
                data = _rc4(obj_key(num), data)
            extra = stream_dicts.get(num, b"")
            buf += f"<< /Length {len(data)}".encode() + extra + b" >>\nstream\n" + data + b"\nendstream"
        else:
            buf += encrypt_strings(num, objs[num])
        buf += b"\nendobj\n"
    size = max(offsets) + 1
    xref_at = len(buf)
    buf += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for num in range(1, size):
        if num in offsets:
            buf += f"{offsets[num]:010d} 00000 n \n".encode()
        else:
            buf += b"0000000000 65535 f \n"
    trailer = f"<< /Size {size} /Root 1 0 R".encode()
    trailer += b" /ID [<" + file_id.hex().encode() + b"> <" + file_id.hex().encode() + b">]"
    if encrypt_id is not None:
        trailer += b" /Encrypt " + ref(encrypt_id)
    trailer += b" >>"
    buf += b"trailer\n" + trailer + f"\nstartxref\n{xref_at}\n%%EOF\n".encode()
    return bytes(buf)
