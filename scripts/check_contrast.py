#!/usr/bin/env python3
"""Check the WCAG 2.1 AA contrast of every colour pair the stylesheets declare.

Usage::

    python scripts/check_contrast.py            # the report and the web UI cascades
    python scripts/check_contrast.py -v         # also list every pair that passes
    python scripts/check_contrast.py a.css b.css --controls

Without file arguments two cascades are checked, each in the order the pages load them:

* ``report``: ``citeproof.css`` alone (the static HTML report, which has no form controls);
* ``web``: ``citeproof.css`` then ``app.css`` (every page of the web UI).

Colours may be given as custom properties: ``var(--name)`` (and ``var(--name, fallback)``) is
replaced by the value the ``:root`` rules of the cascade give ``--name``, so the checked pairs
are the colours the tokens resolve to.

The declarations of each selector are merged in cascade order (a later declaration replaces an
earlier one; ``border`` and ``background`` shorthands set the colour), and then these pairs are
checked:

* text (1.4.3, 4.5:1): the ``color`` of a selector against its own background; a selector with
  a text colour and no background against its coloured field when it is a descendant of one (a
  selector such as ``.site-header .product`` whose ancestor ``.site-header`` declares both a
  text colour and a background), otherwise against every surface the text can sit on (the page
  backgrounds); a selector with a background and no text colour against the inherited text
  colours (the ``body`` colour and the muted colour);
* focus indicator (1.4.11 and 2.4.7, 3:1): every ``outline`` colour against the page
  backgrounds, or against the coloured field it sits in (as for text);
* form control boundaries (1.4.11, 3:1): the border colour of every ``input``, ``select`` and
  ``textarea`` selector against the page backgrounds (only for cascades that style controls).

Rules inside ``@media print`` are left out (paper is not a screen). The exit status is 0 when every
pair passes and 1 otherwise. The script uses the standard library only.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "CASCADES",
    "Pair",
    "check_cascade",
    "contrast",
    "custom_properties",
    "effective_rules",
    "luminance",
    "main",
    "parse_rules",
    "resolve_vars",
]

CSS_DIR = Path(__file__).resolve().parents[1] / "src" / "citeproof" / "web" / "static" / "css"
#: Cascade name -> (stylesheets in load order, whether the pages have form controls).
CASCADES: dict[str, tuple[tuple[str, ...], bool]] = {
    "report": (("citeproof.css",), False),
    "web": (("citeproof.css", "app.css"), True),
}
TEXT_AA = 4.5
NON_TEXT_AA = 3.0
HEX = re.compile(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")
VAR = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)")
CONTROL = re.compile(r"(?:^|[\s>+~(,])(input|select|textarea)\b(?![-\w])")
#: Input types drawn without a text box boundary of their own.
NO_BOUNDARY_INPUTS = re.compile(r'input\[type="(?:checkbox|radio|file|hidden|submit|button|reset)"\]')


@dataclass(frozen=True)
class Pair:
    """One checked colour pair."""

    cascade: str
    kind: str  # "text", "focus" or "control"
    selector: str
    foreground: str
    background: str
    ratio: float
    required: float

    @property
    def ok(self) -> bool:
        return self.ratio + 1e-9 >= self.required

    def line(self) -> str:
        mark = "ok  " if self.ok else "FAIL"
        return (
            f"{mark} {self.cascade:<6} {self.kind:<7} {self.ratio:6.2f}:1 (needs {self.required:.1f}) "
            f"{self.foreground} on {self.background}  {self.selector}"
        )


# ----------------------------------------------------------------------------- colour maths
def _expand(colour: str) -> str:
    h = colour.lower().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return "#" + h


def _channel(c: int) -> float:
    s = c / 255
    return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4


def luminance(colour: str) -> float:
    """Relative luminance (WCAG 2.1) of a ``#rgb`` or ``#rrggbb`` colour."""
    h = _expand(colour)[1:]
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(a: str, b: str) -> float:
    """Contrast ratio of two colours, from 1.0 to 21.0."""
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# ----------------------------------------------------------------------------- parsing
def _strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def parse_rules(text: str) -> list[tuple[str, str, dict[str, str]]]:
    """(media condition, selector group, declarations) of every rule, in source order.

    Rules at the top level have the media condition ``""``. Nested at-rules other than
    ``@media`` (``@supports``, ``@font-face`` ...) are read like ``@media`` blocks."""
    text = _strip_comments(text)
    out: list[tuple[str, str, dict[str, str]]] = []

    def walk(chunk: str, media: str) -> None:
        pos = 0
        while True:
            brace = chunk.find("{", pos)
            if brace < 0:
                return
            prelude = chunk[pos:brace].strip()
            depth, end = 1, brace + 1
            while depth and end < len(chunk):
                if chunk[end] == "{":
                    depth += 1
                elif chunk[end] == "}":
                    depth -= 1
                end += 1
            body = chunk[brace + 1 : end - 1]
            if prelude.startswith("@"):
                walk(body, prelude)
            else:
                decls: dict[str, str] = {}
                for decl in body.split(";"):
                    if ":" in decl:
                        prop, _, value = decl.partition(":")
                        decls[prop.strip().lower()] = value.replace("!important", "").strip().lower()
                out.append((media, " ".join(prelude.split()), decls))
            pos = end

    walk(text, "")
    return out


def _colour_of(value: str) -> str | None:
    found = HEX.findall(value)
    return _expand(found[-1]) if found else None


def custom_properties(texts: Sequence[str]) -> dict[str, str]:
    """The custom properties (``--name``) the top-level ``:root`` rules of ``texts`` declare,
    later declarations replacing earlier ones, each with its ``var()`` references resolved."""
    raw: dict[str, str] = {}
    for text in texts:
        for media, group, decls in parse_rules(text):
            if media or ":root" not in (s.strip() for s in group.split(",")):
                continue
            raw.update({k: v for k, v in decls.items() if k.startswith("--")})
    return {name: resolve_vars(value, raw) for name, value in raw.items()}


def resolve_vars(value: str, props: dict[str, str]) -> str:
    """``value`` with every ``var(--name[, fallback])`` replaced (unknown names take the fallback)."""
    for _ in range(8):  # tokens may refer to tokens; eight levels are plenty
        replaced = VAR.sub(lambda m: props.get(m.group(1), m.group(2) or ""), value)
        if replaced == value:
            break
        value = replaced
    return value


def effective_rules(texts: Sequence[str]) -> dict[str, dict[str, str]]:
    """Per selector, the colours that apply after the cascade of ``texts`` (in load order).

    Keys of each entry: ``color``, ``background``, ``border``, ``outline`` (only those set).
    Shorthands without a colour (``background: none``, ``border: 0``) reset the colour.
    ``var()`` references are resolved against the ``:root`` custom properties."""
    props = custom_properties(texts)
    merged: dict[str, dict[str, str]] = {}
    for text in texts:
        for media, group, decls in parse_rules(text):
            if "print" in media:
                continue
            decls = {k: resolve_vars(v, props) for k, v in decls.items() if not k.startswith("--")}
            for selector in (s.strip() for s in group.split(",")):
                if not selector:
                    continue
                entry = merged.setdefault(selector, {})
                for prop, value in decls.items():
                    colour = _colour_of(value)
                    if prop == "color":
                        _set(entry, "color", colour)
                    elif prop in ("background", "background-color"):
                        _set(entry, "background", colour)
                    elif prop in ("border", "border-color"):
                        if colour is None and re.search(r"\b(none|0)\b", value):
                            entry.pop("border", None)
                        else:
                            _set(entry, "border", colour)
                    elif prop in ("outline", "outline-color"):
                        if colour is None and re.search(r"\b(none|0)\b", value):
                            entry["outline"] = "none"
                        else:
                            _set(entry, "outline", colour)
    return merged


def _set(entry: dict[str, str], key: str, colour: str | None) -> None:
    if colour is None:
        entry.pop(key, None)
    else:
        entry[key] = colour


# ----------------------------------------------------------------------------- checking
def _page_backgrounds(rules: dict[str, dict[str, str]]) -> list[str]:
    """The surfaces text can sit on: the page and every background declared without its own text
    colour (the text there is inherited)."""
    found = {"#ffffff"}
    for selector, entry in rules.items():
        if "background" in entry and ("color" not in entry or selector in ("html", "body")):
            found.add(entry["background"])
    return sorted(found)


def _inherited_text(rules: dict[str, dict[str, str]]) -> list[str]:
    """The text colours that are inherited into a block: the body text and the muted text."""
    found = {rules.get("body", {}).get("color", "#1f2328")}
    for selector, entry in rules.items():
        if selector in (".muted", ".section-intro") and "color" in entry:
            found.add(entry["color"])
    return sorted(found)


def _field_of(selector: str, rules: dict[str, dict[str, str]]) -> str | None:
    """The background of the nearest coloured field ``selector`` sits in, if any.

    A field is an ancestor selector (a prefix of ``selector`` up to a descendant combinator)
    that declares both a text colour and a background, such as the app bar."""
    parts = selector.split()
    for end in range(len(parts) - 1, 0, -1):
        entry = rules.get(" ".join(parts[:end]), {})
        if "color" in entry and "background" in entry:
            return entry["background"]
    return None


def check_cascade(name: str, texts: Sequence[str], *, controls: bool) -> list[Pair]:
    """Every colour pair of one cascade, sorted by kind, selector and colours."""
    rules = effective_rules(texts)
    backgrounds = _page_backgrounds(rules)
    inherited = _inherited_text(rules)
    pairs: list[Pair] = []

    def add(kind: str, selector: str, fg: str, bg: str, required: float) -> None:
        pairs.append(Pair(name, kind, selector, fg, bg, round(contrast(fg, bg), 2), required))

    for selector, entry in sorted(rules.items()):
        fg, bg = entry.get("color"), entry.get("background")
        field = _field_of(selector, rules)
        surfaces = [field] if field else backgrounds
        if fg and bg:
            add("text", selector, fg, bg, TEXT_AA)
        elif fg:
            for surface in surfaces:
                add("text", selector, fg, surface, TEXT_AA)
        elif bg:
            for text in inherited:
                add("text", selector, text, bg, TEXT_AA)
        outline = entry.get("outline")
        if outline and outline != "none":
            for surface in sorted({*surfaces, *([bg] if bg else [])}):
                add("focus", selector, outline, surface, NON_TEXT_AA)
        border = entry.get("border")
        if (
            controls
            and border
            and CONTROL.search(selector)
            and not NO_BOUNDARY_INPUTS.search(selector)
            and ":disabled" not in selector
        ):
            for surface in sorted({*backgrounds, *([bg] if bg else [])}):
                add("control", selector, border, surface, NON_TEXT_AA)
    return sorted(pairs, key=lambda p: (p.kind, p.selector, p.foreground, p.background))


def default_pairs(css_dir: Path = CSS_DIR) -> list[Pair]:
    """The pairs of the report and the web UI cascades."""
    pairs: list[Pair] = []
    for name, (files, controls) in CASCADES.items():
        texts = [(css_dir / f).read_text(encoding="utf-8") for f in files]
        pairs += check_cascade(name, texts, controls=controls)
    return pairs


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check WCAG 2.1 AA contrast of stylesheet colour pairs.")
    parser.add_argument("files", nargs="*", type=Path, help="stylesheets of one cascade, in load order")
    parser.add_argument("--controls", action="store_true", help="the pages of these files have form controls")
    parser.add_argument("-v", "--verbose", action="store_true", help="list the pairs that pass too")
    args = parser.parse_args(argv)
    if args.files:
        texts = [p.read_text(encoding="utf-8") for p in args.files]
        pairs = check_cascade("files", texts, controls=args.controls)
    else:
        pairs = default_pairs()
    failures = [p for p in pairs if not p.ok]
    for pair in pairs if args.verbose else failures:
        print(pair.line())
    print(f"{len(pairs)} colour pairs checked, {len(failures)} below WCAG 2.1 AA.")
    return 1 if failures or not pairs else 0


if __name__ == "__main__":
    sys.exit(main())
