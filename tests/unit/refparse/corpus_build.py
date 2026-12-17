"""Build the rendered reference corpus used by the grammar acceptance tests.

``corpus/corpus.bib`` is rendered with each BibTeX style of :data:`STYLES` (``bibtex`` from
TeX Live, ``\\citation{*}``), every ``\\bibitem`` / ``\\harvarditem`` of the resulting ``.bbl``
is decoded to plain Unicode text, and the printed label a typeset document would show is
prepended (``[n]`` or ``n.`` for numeric styles, the ``alpha`` label for alphabetic styles,
nothing for author-year styles). The result is ``corpus/rendered.json``.

Regenerate with ``.venv/bin/python -m tests.unit.refparse.corpus_build`` (needs ``bibtex``).
``test_corpus.py::test_rendered_corpus_is_reproducible`` (marker ``tex``) checks that the
committed file equals a fresh build.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from citeproof.core.normalize.latex import LatexMacro, LatexProfile, decode_latex

CORPUS = Path(__file__).resolve().parent / "corpus"
BIB = CORPUS / "corpus.bib"
RENDERED = CORPUS / "rendered.json"


@dataclass(frozen=True, slots=True)
class StyleSpec:
    """A BibTeX style of the corpus and the label its typeset list prints."""

    name: str
    family: str  # expected detection family: numeric-bracket, numeric-dot, alphabetic, author-year
    label: str  # "bracket" ([n]), "dot" (n.), "alpha" ([Abc17]) or "none"


STYLES: tuple[StyleSpec, ...] = (
    StyleSpec("ACM-Reference-Format", "numeric-bracket", "bracket"),
    StyleSpec("IEEEtran", "numeric-bracket", "bracket"),
    StyleSpec("abbrv", "numeric-bracket", "bracket"),
    StyleSpec("abbrvnat", "author-year", "none"),
    StyleSpec("agsm", "author-year", "none"),
    StyleSpec("alpha", "alphabetic", "alpha"),
    StyleSpec("apalike", "author-year", "none"),
    StyleSpec("chicago", "author-year", "none"),
    StyleSpec("dcu", "author-year", "none"),
    StyleSpec("elsarticle-harv", "author-year", "none"),
    StyleSpec("elsarticle-num", "numeric-bracket", "bracket"),
    StyleSpec("ieeetr", "numeric-bracket", "bracket"),
    StyleSpec("plain", "numeric-bracket", "bracket"),
    StyleSpec("plainnat", "author-year", "none"),
    StyleSpec("siam", "numeric-bracket", "bracket"),
    StyleSpec("splncs04", "numeric-dot", "dot"),
    StyleSpec("unsrt", "numeric-bracket", "bracket"),
    StyleSpec("unsrtnat", "author-year", "none"),
    StyleSpec("vancouver", "numeric-dot", "dot"),
)

# Macros emitted by the corpus styles, with the text a typeset document shows for them.
_BST_MACROS: tuple[LatexMacro, ...] = (
    LatexMacro("bibinfo", "{{", "%(2)s"),
    LatexMacro("bibfield", "{{", "%(2)s"),
    LatexMacro("showarticletitle", "{", "%(1)s"),
    LatexMacro("showDOI", "{", "%(1)s"),
    LatexMacro("showURL", "{", "%(1)s"),
    LatexMacro("showeprint", "[{", "arXiv:%(2)s"),
    LatexMacro("natexlab", "{", "%(1)s"),
    LatexMacro("BIBforeignlanguage", "{{", "%(2)s"),
    LatexMacro("BIBentryALTinterwordspacing", "", ""),
    LatexMacro("BIBentrySTDinterwordspacing", "", ""),
    LatexMacro("urlprefix", "", "URL "),
    LatexMacro("urldef", "", ""),
    LatexMacro("tempurl", "", ""),
    LatexMacro("DOIprefix", "", ""),
    LatexMacro("doiprefix", "", ""),
    LatexMacro("bibrangedash", "", "\u2013"),
    LatexMacro("BIBand", "", " and "),
    LatexMacro("harvardand", "", "&"),
    LatexMacro("harvardyearleft", "", "("),
    LatexMacro("harvardyearright", "", ")"),
    LatexMacro("harvardurl", "{", "URL: %(1)s"),
    LatexMacro("Pubmed", "{", ""),
    LatexMacro("PrintBackRefs", "{", ""),
    LatexMacro("CurrentBib", "", ""),
    LatexMacro("citeauthoryear", "{{{", ""),
    LatexMacro("APACyear", "{", "%(1)s"),
    LatexMacro("eprint", "{", "%(1)s"),
)

_COMMENT_RE = re.compile(r"(?<!\\)%[^\n]*\n[ \t]*")
_ITEM_RE = re.compile(r"\\(bibitem|harvarditem)\s*")


def _read_group(text: str, i: int, open_: str, close: str) -> tuple[str, int]:
    """Balanced group starting at ``text[i] == open_``: (inner text, index after the group)."""
    depth = 0
    j = i
    while j < len(text):
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{" and open_ != "{":
            _, j = _read_group(text, j, "{", "}")
            continue
        if ch == open_:
            depth += 1
        elif ch == close:
            depth -= 1
            if depth == 0:
                return text[i + 1 : j], j + 1
        j += 1
    raise ValueError("unbalanced group in .bbl")


def _skip_space(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def split_items(bbl: str) -> list[tuple[str, str | None, str]]:
    """``(key, optional label, body)`` for every item of a ``thebibliography`` environment."""
    text = _COMMENT_RE.sub("", bbl)
    begin = re.search(r"\\begin\{thebibliography\}\s*\{", text)
    if begin is None:
        raise ValueError("no thebibliography environment")
    _, start = _read_group(text, begin.end() - 1, "{", "}")
    end = text.find(r"\end{thebibliography}", start)
    body = text[start : end if end >= 0 else len(text)]
    starts = [m.start() for m in _ITEM_RE.finditer(body)]
    items: list[tuple[str, str | None, str]] = []
    for n, pos in enumerate(starts):
        stop = starts[n + 1] if n + 1 < len(starts) else len(body)
        match = _ITEM_RE.match(body, pos)
        assert match is not None
        i = match.end()
        label: str | None = None
        if match.group(1) == "harvarditem":
            if body[i] == "[":
                _, i = _read_group(body, i, "[", "]")
                i = _skip_space(body, i)
            _, i = _read_group(body, i, "{", "}")
            i = _skip_space(body, i)
            _, i = _read_group(body, i, "{", "}")
            i = _skip_space(body, i)
        elif body[i] == "[":
            label, i = _read_group(body, i, "[", "]")
            i = _skip_space(body, i)
        key, i = _read_group(body, i, "{", "}")
        items.append((key.strip(), label, body[i:stop].strip()))
    return items


# The rule some styles print instead of repeated author names ("same authors as above").
_RULE_RE = re.compile(r"\\vrule\s+height\s*[\d.]+pt\s+depth\s*-?[\d.]+pt\s+width\s*[\d.]+pt")


def _decode(latex: str) -> str:
    latex = _RULE_RE.sub("\u2014\u2014\u2014", latex)
    text = decode_latex(latex, profile=LatexProfile.RENDERED, extra_macros=_BST_MACROS).text
    # LaTeX quotes that pylatexenc keeps as ASCII.
    text = text.replace("``", "\u201c").replace("''", "\u201d").replace("`", "\u2018")
    return re.sub(r"\s+", " ", text).strip()


def run_bibtex(style: str, workdir: Path) -> str:
    """Render the corpus with ``style``; returns the ``.bbl`` text."""
    shutil.copyfile(BIB, workdir / "corpus.bib")
    (workdir / "job.aux").write_text(
        f"\\relax\n\\citation{{*}}\n\\bibstyle{{{style}}}\n\\bibdata{{corpus}}\n", encoding="utf-8"
    )
    bibtex = shutil.which("bibtex")
    if bibtex is None:
        raise RuntimeError("bibtex is not installed")
    tex_bin = str(Path(bibtex).parent)
    subprocess.run(  # fixed argument list, test-only tool
        [bibtex, "-terse", "job"],
        cwd=workdir,
        env={"PATH": f"{tex_bin}:/usr/bin:/bin", "SOURCE_DATE_EPOCH": "0"},
        capture_output=True,
        check=False,
        timeout=60,
    )
    return (workdir / "job.bbl").read_text(encoding="utf-8")


def render_style(spec: StyleSpec, bbl: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for n, (key, label, body) in enumerate(split_items(bbl), start=1):
        text = _decode(body)
        if spec.label == "bracket":
            text = f"[{n}] {text}"
        elif spec.label == "dot":
            text = f"{n}. {text}"
        elif spec.label == "alpha":
            assert label is not None
            text = f"[{_decode(label)}] {text}"
        out.append({"key": key, "text": text})
    return out


def build() -> dict[str, dict[str, object]]:
    result: dict[str, dict[str, object]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for spec in STYLES:
            workdir = Path(tmp) / spec.name
            workdir.mkdir()
            bbl = run_bibtex(spec.name, workdir)
            result[spec.name] = {"family": spec.family, "items": render_style(spec, bbl)}
    return result


def dump(data: dict[str, dict[str, object]]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main() -> None:
    RENDERED.write_text(dump(build()), encoding="utf-8")


if __name__ == "__main__":
    main()
