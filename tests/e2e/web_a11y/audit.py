"""A static accessibility audit of one rendered HTML page (WCAG 2.1 AA, the parts a parser can check).

``audit_page(html)`` builds an element tree with the standard library parser and returns a sorted
list of problems, one string each. An empty list means the page passed. The checks:

* document: ``<html lang>``, a non-empty ``<title>``, a character set and a viewport;
* landmarks: one banner ``<header>``, at least one ``<nav>`` (several are told apart by distinct
  labels), one ``<main id="main">``;
* a skip link: the first link of the body points at ``#main``;
* headings: exactly one ``h1``, which is the first heading of ``main``; no level is skipped on the
  way down; no heading is empty;
* tables: every ``th`` has ``scope="col"`` or ``scope="row"``; every data table has a header cell;
* names: every form control has a label (``label for``, a wrapping ``label``, ``aria-label`` or
  ``aria-labelledby``); every button, link, ``progress``, ``summary`` and ``fieldset`` legend has
  text; images have ``alt``;
* references: ``id`` values are unique; ``for``, ``aria-labelledby``, ``aria-describedby``,
  ``aria-controls`` and ``list`` point at existing ids;
* keyboard: no positive ``tabindex``; a focus target that is not a native control has a role
  (``main tabindex="-1"``, the skip link's target, is the exception); nothing focusable is hidden
  from assistive technology;
* no colour-only signalling: every badge or toned element carries text;
* content security: no inline ``style``, script or event handler;
* wording: no "AI" wording, "magic" wording or emoji in the interface text (header, navigation,
  footer, buttons, labels, legends and the title; bibliographic data is left alone).
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

__all__ = ["Node", "audit_page", "parse", "text_of"]

VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
)
#: Elements a keyboard reaches by themselves.
NATIVE_FOCUSABLE = frozenset({"a", "button", "input", "select", "textarea", "summary"})
#: Controls that need a label.
LABELABLE = frozenset({"input", "select", "textarea"})
UNLABELLED_INPUT_TYPES = frozenset({"hidden", "submit", "button", "reset", "image"})
#: Roles the pages may use (the WAI-ARIA 1.2 roles that make sense in a document like these).
KNOWN_ROLES = frozenset(
    {
        "alert",
        "button",
        "dialog",
        "group",
        "link",
        "list",
        "listitem",
        "navigation",
        "note",
        "presentation",
        "none",
        "region",
        "row",
        "search",
        "status",
        "table",
        "tabpanel",
        "toolbar",
    }
)
SECTIONING = frozenset({"main", "section", "article", "aside", "nav"})
#: Elements whose text is the interface's own wording, never bibliographic data.
CHROME = frozenset({"header", "footer", "nav", "button", "label", "legend", "title"})
IDREF_ATTRS = ("for", "aria-labelledby", "aria-describedby", "aria-controls", "list", "form")
EMOJI = re.compile("[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f000-\U0001f2ff\U00002b50\U00002b55]")


@dataclass(eq=False)
class Node:
    """One element (``tag``) or a text run (``tag == "#text"``) of the parsed page."""

    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Node] = field(default_factory=list)
    parent: Node | None = None
    data: str = ""
    line: int = 0

    def has(self, name: str) -> bool:
        return name in self.attrs

    def get(self, name: str) -> str:
        return self.attrs.get(name, "")

    def classes(self) -> list[str]:
        return self.get("class").split()

    def elements(self) -> list[Node]:
        """Every element below this one, in document order."""
        out: list[Node] = []
        stack = [c for c in reversed(self.children) if c.tag != "#text"]
        while stack:
            node = stack.pop()
            out.append(node)
            stack.extend(c for c in reversed(node.children) if c.tag != "#text")
        return out

    def ancestors(self) -> list[Node]:
        out: list[Node] = []
        node = self.parent
        while node is not None:
            out.append(node)
            node = node.parent
        return out

    def where(self) -> str:
        ident = f"#{self.get('id')}" if self.has("id") else ""
        return f"<{self.tag}{ident}> (line {self.line})"


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.current = self.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(
            tag,
            {k: (v if v is not None else "") for k, v in attrs},
            parent=self.current,
            line=self.getpos()[0],
        )
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        node: Node | None = self.current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.current = node.parent

    def handle_data(self, data: str) -> None:
        self.current.children.append(Node("#text", parent=self.current, data=data))


def parse(html: str) -> Node:
    """The element tree of ``html``."""
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


def _hidden(node: Node) -> bool:
    return node.get("aria-hidden") == "true" or node.has("hidden")


def text_of(node: Node) -> str:
    """The text a reader gets from ``node``: its text runs and image alternatives, white space
    collapsed; scripts, styles and content hidden from assistive technology are left out."""
    parts: list[str] = []

    def walk(n: Node) -> None:
        for child in n.children:
            if child.tag == "#text":
                parts.append(child.data)
            elif child.tag in ("script", "style", "template") or _hidden(child):
                continue
            elif child.tag == "img":
                parts.append(child.get("alt"))
            else:
                walk(child)

    walk(node)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


class _Audit:
    def __init__(self, html: str) -> None:
        self.root = parse(html)
        self.all = self.root.elements()
        self.problems: list[str] = []
        self.by_id: dict[str, Node] = {}
        for node in self.all:
            if node.has("id"):
                ident = node.get("id")
                if ident in self.by_id:
                    self.fail(f"duplicate id {ident!r}: {node.where()}")
                else:
                    self.by_id[ident] = node

    def fail(self, problem: str) -> None:
        self.problems.append(problem)

    def find(self, tag: str) -> list[Node]:
        return [n for n in self.all if n.tag == tag]

    # ------------------------------------------------------------------ names
    def name_from_idrefs(self, node: Node, attr: str) -> str:
        names = [text_of(self.by_id[i]) for i in node.get(attr).split() if i in self.by_id]
        return " ".join(n for n in names if n).strip()

    def control_name(self, node: Node) -> str:
        """The accessible name of a form control (aria-labelledby, aria-label, label)."""
        if node.has("aria-labelledby"):
            name = self.name_from_idrefs(node, "aria-labelledby")
            if name:
                return name
        if node.get("aria-label").strip():
            return node.get("aria-label").strip()
        if node.has("id"):
            for label in self.find("label"):
                if label.get("for") == node.get("id") and text_of(label):
                    return text_of(label)
        for ancestor in node.ancestors():
            if ancestor.tag == "label" and text_of(ancestor):
                return text_of(ancestor)
        return ""

    def content_name(self, node: Node) -> str:
        """The accessible name of a button, link or summary (aria first, then the content)."""
        if node.has("aria-labelledby"):
            name = self.name_from_idrefs(node, "aria-labelledby")
            if name:
                return name
        if node.get("aria-label").strip():
            return node.get("aria-label").strip()
        if node.tag == "input":
            return node.get("value").strip() or self.control_name(node)
        return text_of(node)

    # ------------------------------------------------------------------ checks
    def document(self) -> None:
        html = self.find("html")
        if len(html) != 1 or not html[0].get("lang").strip():
            self.fail("the <html> element has no lang attribute")
        titles = self.find("title")
        if len(titles) != 1 or not text_of(titles[0]):
            self.fail("the page has no title")
        metas = self.find("meta")
        if not any(m.has("charset") for m in metas):
            self.fail("the page declares no character set")
        viewport = [m for m in metas if m.get("name") == "viewport"]
        if not viewport:
            self.fail("the page has no viewport meta element")
        elif re.search(r"user-scalable\s*=\s*no|maximum-scale\s*=\s*1(\.0)?\b", viewport[0].get("content")):
            self.fail("the viewport stops the user from zooming")

    def landmarks(self) -> None:
        banners = [h for h in self.find("header") if not any(a.tag in SECTIONING for a in h.ancestors())]
        if len(banners) != 1:
            self.fail(f"expected one banner <header>, found {len(banners)}")
        mains = [m for m in self.find("main") if not _hidden(m)]
        if len(mains) != 1:
            self.fail(f"expected one <main>, found {len(mains)}")
        elif mains[0].get("id") != "main":
            self.fail('<main> has no id="main" (the skip link target)')
        navs = self.find("nav")
        if not navs:
            self.fail("the page has no <nav> landmark")
        if len(navs) > 1:
            labels = []
            for nav in navs:
                label = nav.get("aria-label") or self.name_from_idrefs(nav, "aria-labelledby")
                if not label:
                    self.fail(f"several <nav> landmarks, and {nav.where()} has no label")
                labels.append(label)
            dupes = sorted({x for x in labels if x and labels.count(x) > 1})
            for label in dupes:
                self.fail(f"several <nav> landmarks share the label {label!r}")

    def skip_link(self) -> None:
        links = [a for a in self.find("a") if a.has("href")]
        if not links or links[0].get("href") != "#main":
            self.fail('the first link of the page is not a skip link to "#main"')
        elif not text_of(links[0]):
            self.fail("the skip link has no text")

    def headings(self) -> None:
        heads = [n for n in self.all if re.fullmatch(r"h[1-6]", n.tag) and not _hidden(n)]
        levels = [int(h.tag[1]) for h in heads]
        if levels.count(1) != 1:
            self.fail(f"expected one <h1>, found {levels.count(1)}")
        in_main = [h for h in heads if any(a.tag == "main" for a in h.ancestors())]
        if in_main and in_main[0].tag != "h1":
            self.fail(f"the first heading of <main> is {in_main[0].where()}, not the <h1>")
        for before, after in itertools.pairwise(heads):
            if int(after.tag[1]) > int(before.tag[1]) + 1:
                self.fail(f"heading level skipped: {before.where()} then {after.where()}")
        for h in heads:
            if not text_of(h):
                self.fail(f"empty heading {h.where()}")

    def tables(self) -> None:
        for table in self.find("table"):
            if table.get("role") in ("presentation", "none"):
                continue
            cells = [n for n in table.elements() if n.tag == "th"]
            rows = [n for n in table.elements() if n.tag == "tr"]
            data = [n for n in table.elements() if n.tag == "td"]
            # a table of one cell (a "nothing found" line under a caption) needs no header
            if not cells and (len(rows) > 1 or len(data) > 1):
                self.fail(f"data table without header cells: {table.where()}")
            for th in cells:
                if th.get("scope") not in ("col", "row", "colgroup", "rowgroup"):
                    self.fail(f"<th> without scope: {th.where()} {text_of(th)[:40]!r}")

    def forms(self) -> None:
        for node in self.all:
            if node.tag not in LABELABLE:
                continue
            if node.tag == "input" and node.get("type").lower() in UNLABELLED_INPUT_TYPES:
                if node.get("type").lower() in ("submit", "button", "reset") and not self.content_name(node):
                    self.fail(f"button without a name: {node.where()}")
                continue
            if not self.control_name(node):
                self.fail(f"form control without a label: {node.where()} name={node.get('name')!r}")
        for label in self.find("label"):
            target = label.get("for")
            if (
                target
                and target in self.by_id
                and self.by_id[target].tag not in LABELABLE | {"meter", "progress"}
            ):
                self.fail(f"<label for={target!r}> points at a {self.by_id[target].tag}, not a control")
        for fieldset in self.find("fieldset"):
            first = [c for c in fieldset.children if c.tag != "#text"]
            if not first or first[0].tag != "legend" or not text_of(first[0]):
                self.fail(f"<fieldset> without a leading <legend>: {fieldset.where()}")
        for form in self.find("form"):
            if form.get("method").lower() not in ("get", "post"):
                self.fail(f"<form> without an explicit method: {form.where()}")

    def names(self) -> None:
        for button in self.find("button"):
            if not self.content_name(button):
                self.fail(f"button without a name: {button.where()}")
        for link in self.find("a"):
            if not link.has("href"):
                self.fail(f"<a> without href (not keyboard reachable): {link.where()}")
            elif not self.content_name(link):
                self.fail(f"link without text: {link.where()} href={link.get('href')!r}")
        for summary in self.find("summary"):
            if not self.content_name(summary):
                self.fail(f"<summary> without text: {summary.where()}")
        for details in self.find("details"):
            first = [c for c in details.children if c.tag != "#text"]
            if not first or first[0].tag != "summary":
                self.fail(f"<details> without a leading <summary>: {details.where()}")
        for progress in self.find("progress"):
            if not self.control_name(progress):
                self.fail(f"<progress> without a label: {progress.where()}")
        for img in self.find("img"):
            if not img.has("alt"):
                self.fail(f"<img> without alt: {img.where()}")
        for svg in self.find("svg"):
            if svg.get("aria-hidden") != "true" and not (svg.get("role") == "img" and svg.get("aria-label")):
                self.fail(f"<svg> neither hidden nor labelled: {svg.where()}")
        for li in self.find("li"):
            if li.parent is None or li.parent.tag not in ("ul", "ol", "menu"):
                self.fail(f"<li> outside a list: {li.where()}")

    def references(self) -> None:
        for node in self.all:
            for attr in IDREF_ATTRS:
                if not node.has(attr) or (attr == "for" and node.tag != "label"):
                    continue
                for ident in node.get(attr).split():
                    if ident not in self.by_id:
                        self.fail(f"{attr}={ident!r} of {node.where()} points at no element")

    def keyboard(self) -> None:
        for node in self.all:
            if node.has("tabindex"):
                try:
                    value = int(node.get("tabindex"))
                except ValueError:
                    self.fail(f"invalid tabindex on {node.where()}")
                    continue
                if value > 0:
                    self.fail(f"positive tabindex on {node.where()}")
                skip_target = node.tag == "main" and value == -1
                if node.tag not in NATIVE_FOCUSABLE and not node.has("role") and not skip_target:
                    self.fail(f"focusable {node.where()} is not a control and has no role")
            if node.has("role") and node.get("role") not in KNOWN_ROLES:
                self.fail(f"unknown role {node.get('role')!r} on {node.where()}")
            if node.get("aria-hidden") == "true":
                for inner in [node, *node.elements()]:
                    if inner.tag in NATIVE_FOCUSABLE and not inner.has("disabled"):
                        if inner.tag == "input" and inner.get("type") == "hidden":
                            continue
                        self.fail(f"focusable {inner.where()} is hidden from assistive technology")
            if node.has("accesskey"):
                self.fail(f"accesskey on {node.where()} (it clashes with screen reader keys)")

    def colour(self) -> None:
        for node in self.all:
            toned = "badge" in node.classes() or any(c.startswith("tone-") for c in node.classes())
            if toned and not self.content_name(node):
                self.fail(f"colour without text: {node.where()} class={node.get('class')!r}")

    def security(self) -> None:
        for node in self.all:
            if node.has("style"):
                self.fail(f"inline style on {node.where()}")
            for attr in node.attrs:
                if attr.startswith("on"):
                    self.fail(f"inline event handler {attr} on {node.where()}")
            if node.tag == "script" and (not node.has("src") or text_of(node)):
                self.fail(f"inline script {node.where()}")
            if node.get("href").lower().startswith("javascript:"):
                self.fail(f"javascript: link {node.where()}")

    def wording(self) -> None:
        # only the text of the interface itself: titles, entries and evidence are user data
        chrome = [n for n in self.all if n.tag in CHROME]
        text = " ".join(text_of(n) for n in chrome)
        if re.search(r"\bAI\b", text):
            self.fail("the page uses 'AI' wording")
        if EMOJI.search(text):
            self.fail("the page shows an emoji")
        if re.search(r"\b(magic|sparkle)\b", text, flags=re.I):
            self.fail("the page uses 'magic' wording")

    def run(self) -> list[str]:
        self.document()
        self.landmarks()
        self.skip_link()
        self.headings()
        self.tables()
        self.forms()
        self.names()
        self.references()
        self.keyboard()
        self.colour()
        self.security()
        self.wording()
        return sorted(set(self.problems))


def audit_page(html: str) -> list[str]:
    """The accessibility problems of one rendered page (empty when it passes)."""
    return _Audit(html).run()
