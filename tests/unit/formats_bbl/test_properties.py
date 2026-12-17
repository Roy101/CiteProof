"""Property tests: the readers never raise, and TeX comments or indentation change nothing."""

from __future__ import annotations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from citeproof.formats.bbl.thebibliography import read_bbl
from tests.unit.formats_bbl.fixtures import ALL_STYLES, BIBLATEX, HANDWRITTEN, PDF_CORPUS, style_bbl

_FILES: dict[str, bytes] = {
    **{style: style_bbl(style) for style in ALL_STYLES},
    "handwritten": (HANDWRITTEN / "manual.bbl").read_bytes(),
    "biblatex": (BIBLATEX / "numeric.bbl").read_bytes(),
    "biblatex_authoryear": (PDF_CORPUS / "biblatex_authoryear.bbl").read_bytes(),
}

_TOKENS = [
    "\\bibitem",
    "\\harvarditem",
    "\\begin{thebibliography}",
    "\\end{thebibliography}",
    "{",
    "}",
    "[",
    "]",
    "%",
    "\n",
    " ",
    "\\",
    "\\newblock ",
    "\\bibinfo",
    "\\url{",
    "\\entry{k}{article}{}{}",
    "\\endentry",
    "\\field{title}",
    "\\name{author}{1}{}",
    "\\verb{doi}\n\\verb ",
    "\\endverb",
    "% $ biblatex bbl format version 3.3 $\n",
    "\\refsection{0}",
    "x",
    "\u00fc",
    "$",
    "~",
]


def _summary(data: bytes) -> list[tuple[object, ...]]:
    result = read_bbl(data)
    items = {item.key: item.text for item in result.items}
    return [
        (
            r.key,
            r.entry_type,
            items.get(r.key or ""),
            tuple((n, f.value) for n, f in sorted(r.fields.items())),
        )
        for r in result.records
    ]


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(st.sampled_from(_TOKENS), max_size=60))
def test_never_raises_on_token_soup(tokens: list[str]) -> None:
    for data in (
        "".join(tokens).encode(),
        ("\\begin{thebibliography}{9}\n\\bibitem{a}" + "".join(tokens)).encode(),
    ):
        result = read_bbl(data)
        for record in result.records:
            assert record.key


@settings(max_examples=100, deadline=None)
@given(st.binary(max_size=400))
def test_never_raises_on_bytes(data: bytes) -> None:
    read_bbl(data)


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    name=st.sampled_from(sorted(_FILES)),
    picks=st.lists(st.tuples(st.integers(min_value=0, max_value=10_000), st.booleans()), max_size=12),
)
def test_comment_lines_and_indentation_do_not_change_the_result(
    name: str, picks: list[tuple[int, bool]]
) -> None:
    original = _FILES[name].decode("utf-8")
    lines = original.split("\n")
    inserts: dict[int, list[str]] = {}
    for index, as_comment in picks:
        line = index % len(lines)
        inserts.setdefault(line, []).append(
            "% inserted comment {[\\bibitem \\entry{x}{article}{}{} }" if as_comment else "  \t"
        )
    out: list[str] = []
    for n, line in enumerate(lines):
        extra = inserts.get(n, [])
        comments = [e for e in extra if e.startswith("%")]
        indent = "".join(e for e in extra if not e.startswith("%"))
        out.extend(comments)
        # indentation only before lines that start with a control sequence or text, never
        # inside a verbatim value line
        out.append(indent + line if line.lstrip().startswith("\\") else line)
    changed = "\n".join(out).encode("utf-8")
    assert _summary(changed) == _summary(_FILES[name])
