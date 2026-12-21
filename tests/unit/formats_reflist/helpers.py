"""Shared inputs for the reference-list tests."""

from __future__ import annotations

import io
import zipfile
from functools import cache
from xml.sax.saxutils import escape

from citeproof.adapters.data import read_bytes
from citeproof.core.refparse.join import DEFAULT_WORDLIST, WordList

APA = [
    "Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N., Kaiser, L., & "
    "Polosukhin, I. (2017). Attention is all you need. Advances in Neural Information Processing "
    "Systems, 30, 5998-6008.",
    "He, K., Zhang, X., Ren, S., & Sun, J. (2016). Deep residual learning for image recognition. "
    "In Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition (pp. "
    "770-778). https://doi.org/10.1109/CVPR.2016.90",
    "LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature, 521(7553), 436-444. "
    "https://doi.org/10.1038/nature14539",
]

IEEE = (
    '[1] A. Vaswani, N. Shazeer, N. Parmar et al., "Attention is all you need," in Proc. NeurIPS, '
    "vol. 30, 2017, pp. 5998-6008.\n"
    '[2] K. He, X. Zhang, S. Ren, and J. Sun, "Deep residual learning for image\n'
    'recognition," in Proc. IEEE CVPR, 2016, pp. 770-778, doi: 10.1109/CVPR.\n'
    "2016.90.\n"
)


@cache
def words() -> WordList:
    return WordList.from_bytes(read_bytes(DEFAULT_WORDLIST), DEFAULT_WORDLIST)


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
#: Every member of a test document gets this time stamp, so the bytes never depend on the clock.
FIXED_TIME = (2020, 1, 1, 0, 0, 0)


def docx_xml(*paragraphs: str, extra: str = "") -> bytes:
    body = "".join(f"<w:p><w:r><w:t xml:space='preserve'>{escape(p)}</w:t></w:r></w:p>" for p in paragraphs)
    return word_document(body + extra)


def word_document(body: str) -> bytes:
    """``word/document.xml`` with ``body`` (paragraph markup) inside ``w:body``."""
    return (
        f"<?xml version='1.0' encoding='UTF-8'?><w:document xmlns:w='{W}' "
        f"xmlns:mc='http://schemas.openxmlformats.org/markup-compatibility/2006'>"
        f"<w:body>{body}</w:body></w:document>"
    ).encode()


def run(text: str, *, italic: bool = False) -> str:
    """One Word run."""
    props = "<w:rPr><w:i/></w:rPr>" if italic else ""
    return f"<w:r>{props}<w:t xml:space='preserve'>{escape(text)}</w:t></w:r>"


def para(*runs: str, num: tuple[int, int] | None = None) -> str:
    """One Word paragraph of ``runs``; ``num`` = (numId, ilvl) for direct list numbering."""
    props = ""
    if num is not None:
        props = f"<w:pPr><w:numPr><w:ilvl w:val='{num[1]}'/><w:numId w:val='{num[0]}'/></w:numPr></w:pPr>"
    return f"<w:p>{props}{''.join(runs)}</w:p>"


def numbering_xml(
    levels: dict[int, list[tuple[str, str, int]]], nums: dict[int, int], extra: str = ""
) -> bytes:
    """``word/numbering.xml``: ``levels`` maps an abstract list id to its levels (numFmt,
    lvlText, start); ``nums`` maps a numId to its abstract list id; ``extra`` is added inside
    the root (for ``w:num`` elements with overrides)."""
    out = [f"<?xml version='1.0' encoding='UTF-8'?><w:numbering xmlns:w='{W}'>"]
    for aid, lvls in levels.items():
        out.append(f"<w:abstractNum w:abstractNumId='{aid}'>")
        for ilvl, (fmt, text, start) in enumerate(lvls):
            out.append(
                f"<w:lvl w:ilvl='{ilvl}'><w:start w:val='{start}'/><w:numFmt w:val='{fmt}'/>"
                f"<w:lvlText w:val='{text}'/></w:lvl>"
            )
        out.append("</w:abstractNum>")
    for nid, aid in nums.items():
        out.append(f"<w:num w:numId='{nid}'><w:abstractNumId w:val='{aid}'/></w:num>")
    out.append(extra + "</w:numbering>")
    return "".join(out).encode()


def zip_bytes(members: dict[str, bytes], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    """A zip of ``members`` in the given order, every member with :data:`FIXED_TIME`."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_STORED if name == "mimetype" else compress
            z.writestr(info, data)
    return buf.getvalue()


def docx_package(document: bytes, numbering: bytes | None = None) -> bytes:
    members = {"[Content_Types].xml": b"<Types/>", "word/document.xml": document}
    if numbering is not None:
        members["word/numbering.xml"] = numbering
    return zip_bytes(members)


def docx(*paragraphs: str) -> bytes:
    return docx_package(docx_xml(*paragraphs))


ODT_NS = (
    "xmlns:office='urn:oasis:names:tc:opendocument:xmlns:office:1.0' "
    "xmlns:text='urn:oasis:names:tc:opendocument:xmlns:text:1.0' "
    "xmlns:style='urn:oasis:names:tc:opendocument:xmlns:style:1.0' "
    "xmlns:fo='urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0' "
    "xmlns:draw='urn:oasis:names:tc:opendocument:xmlns:drawing:1.0'"
)


def odt_content(body: str, styles: str = "") -> bytes:
    """``content.xml`` with ``body`` inside ``office:text`` and ``styles`` as automatic styles."""
    return (
        f"<?xml version='1.0' encoding='UTF-8'?><office:document-content {ODT_NS}>"
        f"<office:automatic-styles>{styles}</office:automatic-styles>"
        f"<office:body><office:text>{body}</office:text></office:body></office:document-content>"
    ).encode()


def odt_package(content: bytes) -> bytes:
    return zip_bytes({"mimetype": b"application/vnd.oasis.opendocument.text", "content.xml": content})


def odt(*paragraphs: str) -> bytes:
    return odt_package(odt_content("".join(f"<text:p>{escape(p)}</text:p>" for p in paragraphs)))
