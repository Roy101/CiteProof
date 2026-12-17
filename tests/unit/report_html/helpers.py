"""Shared helpers for the HTML report tests: rendering entry points and a strict HTML checker."""

from __future__ import annotations

import base64
import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path

from citeproof.adapters.templates import load_stylesheet, template_environment
from citeproof.model.manifest import Report
from citeproof.report.html_report import render_html
from tests.unit.report_html.sample import sample_report

__all__ = [
    "CSS_PATH",
    "TEMPLATE_DIR",
    "WEB_DIR",
    "HtmlCheck",
    "check_html",
    "render",
    "render_sample",
    "template_files",
]

ROOT = Path(__file__).resolve().parents[3]
WEB_DIR = ROOT / "src" / "citeproof" / "web"
TEMPLATE_DIR = WEB_DIR / "templates"
CSS_PATH = WEB_DIR / "static" / "css" / "citeproof.css"

#: HTML void elements (no end tag).
VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
)


def render(report: Report, **kwargs: object) -> bytes:
    return render_html(report, template_environment(), stylesheet=load_stylesheet(), **kwargs)  # type: ignore[arg-type]


def render_sample() -> bytes:
    """Entry point for the fresh-interpreter determinism test."""
    return render(sample_report())


def template_files() -> list[Path]:
    """Templates owned by the report: base, macros and report pages."""
    files = [TEMPLATE_DIR / "base.html.j2"]
    files += sorted((TEMPLATE_DIR / "_macros").rglob("*.j2"))
    files += sorted((TEMPLATE_DIR / "report").rglob("*.j2"))
    return files


class HtmlCheck(HTMLParser):
    """Collects structure while parsing; problems are appended to ``errors``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.errors: list[str] = []
        self.stack: list[str] = []
        self.ids: list[str] = []
        self.hrefs: list[str] = []
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.headings: list[int] = []
        self.style_text: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        amap = dict(attrs)
        self.tags.append((tag, amap))
        if "id" in amap and amap["id"] is not None:
            self.ids.append(amap["id"])
        if tag == "a" and amap.get("href") is not None:
            self.hrefs.append(str(amap["href"]))
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))
        if tag == "style":
            self._in_style = True
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in VOID:
            self.errors.append(f"self-closing non-void element <{tag}/>")
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            self.errors.append(f"end tag for void element </{tag}>")
            return
        if not self.stack:
            self.errors.append(f"unexpected </{tag}> at top level")
            return
        top = self.stack.pop()
        if top != tag:
            self.errors.append(f"</{tag}> closes <{top}> (line {self.getpos()[0]})")
        if tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self.style_text.append(data)


def check_html(data: bytes) -> HtmlCheck:
    """Parse ``data`` and record well-formedness errors (unclosed or misnested elements)."""
    text = data.decode("utf-8")
    checker = HtmlCheck()
    checker.feed(text)
    checker.close()
    if checker.stack:
        checker.errors.append(f"unclosed elements at end of document: {checker.stack}")
    return checker


def csp_style_hash(style: str) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(style.encode("utf-8")).digest()).decode("ascii")
