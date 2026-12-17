"""Title capitalization issues: unprotected acronyms/proper nouns lost by sentence-casing styles,
inconsistent title case.

**Brace protection** (rule CP-CONS-003). A style that sentence-cases titles (bibtex's
``change.case$`` with ``"t"``, used by ``plain``, ``unsrt``, ``abbrv``, ``alpha`` and many
others) lower-cases every letter at brace depth 0 except the first character of the title (and,
in bibtex, the first character after a colon followed by a space). Letters inside a brace group
are kept, unless the group starts with a control sequence (``{\\"O}``), which bibtex treats as
a special character and case-converts. :func:`unprotected_tokens` finds the tokens such a style
will damage. A word is split at hyphens and dashes (``-``, U+2010 to U+2014) and each part is
judged on its letters outside protecting braces:

* an upper-case letter after the first letter (acronyms ``BERT``, ``GPUs``, mixed case
  ``ResNet``, ``iPhone``, ``LaTeX``, chemical formulas ``CO2``, ``NaCl``, digits before a capital
  ``3D``);
* a proper noun from the packaged word list :data:`PROPER_NOUNS` (eponyms and adjectives formed
  from names, ``Bayesian``, ``Gaussian``, ``Markov``; languages, nationalities, continents,
  countries; months and weekdays), written capitalized;
* a chemical element symbol (``Fe``, ``Cu``, ``Fe-based``), except symbols that are also common
  English words (``As``, ``In``, ``No``, ...); before a hyphen, the symbols that are also
  English prefixes (``Bi``, ``Co``, ``Re``) are not judged (``Bi-directional`` and
  ``Co-operative`` are prefixes that Title Case capitalizes, ``Co-based`` is cobalt: the
  form does not tell them apart);
* a single capital letter other than ``A`` (``Vitamin D``, ``the C language``);
* inline mathematics with an upper-case letter (``$O(n)$``);
* the first word after a colon, when the style does not keep it (any engine other than bibtex).

The first word of the title is judged only by the first rule (its first letter is kept). The
expected value wraps every damaged part in braces (``{BERT}``, ``{Bayesian}``).

**Over-protection** (CP-CONS-006): the whole title is wrapped in one extra brace pair
(:func:`overprotected_inner`), so the style cannot apply its capitalization.

**Title case mix** (stage finding ``consistency.title_case_mix``, CP-CONS-005): each title of
the bibliography is classified by its content words (stop words, the first word, the first
word after a colon, protected, acronym and proper-noun tokens excluded) as Title Case (all
capitalized), sentence case (all lower case) or undetermined (fewer than two content words, or
a mix). When both forms occur, the less common one is reported per entry; on a tie no form
prevails and nothing is reported.
"""

from __future__ import annotations

import itertools
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.consistency.coverage import display_key
from citeproof.core.normalize.latex import brace_groups, latex_to_text, outer_group_span
from citeproof.model.record import BibRecord
from citeproof.model.rules_context import SubFinding

__all__ = [
    "ELEMENT_SYMBOLS",
    "PROPER_NOUNS",
    "TITLE_CASE_MIX",
    "TitleCase",
    "UnprotectedToken",
    "classify_title_case",
    "overprotected_inner",
    "protect",
    "title_case_mix",
    "unprotected_tokens",
]

#: Stage-finding code of CP-CONS-005.
TITLE_CASE_MIX: Final = "consistency.title_case_mix"

#: Proper nouns that sentence-casing styles must not lower-case (lower-case forms). Eponyms
#: and adjectives formed from names that are common in scholarly titles, languages and
#: nationalities, continents and large countries, months and weekdays.
PROPER_NOUNS: Final[frozenset[str]] = frozenset(
    {
        # eponyms and adjectives formed from names
        "abelian", "airy", "alzheimer", "alzheimer's", "ampere", "archimedean", "arrhenius",
        "avogadro", "banach", "bayes", "bayesian", "bellman", "bernoulli", "bessel", "bezier",
        "boltzmann", "boolean", "bose", "brownian", "cartesian", "cauchy", "chebyshev",
        "cholesky", "clifford", "coulomb", "darwin", "darwinian", "debye", "dijkstra",
        "dirac", "dirichlet", "doppler", "einstein", "erdos", "euclid", "euclidean", "euler",
        "eulerian", "fermi", "feynman", "fibonacci", "fisher", "fokker", "fourier", "fredholm",
        "frobenius", "galerkin", "galois", "gauss", "gaussian", "gibbs", "godel", "gram",
        "green's", "hadamard", "hamilton", "hamiltonian", "hankel", "hausdorff", "heisenberg",
        "hermite", "hermitian", "hessian", "hilbert", "hopf", "hubbard", "huntington",
        "huntington's", "ising", "jacobi", "jacobian", "kalman", "kepler", "kirchhoff",
        "kolmogorov", "krylov", "kullback", "lagrange", "lagrangian", "laplace", "laplacian",
        "langevin", "legendre", "leibler", "levenberg", "lie", "lipschitz", "lorentz",
        "lyapunov", "markov", "markovian", "maxwell", "maxwellian", "mendel", "mendelian",
        "minkowski", "monte", "navier", "nash", "newton", "newtonian", "noether", "nyquist",
        "ohm", "parkinson", "parkinson's", "pareto", "pauli", "pearson", "planck", "poincare",
        "poisson", "rayleigh", "riccati", "riemann", "riemannian", "ritz", "runge", "kutta",
        "schrodinger", "schur", "schwarz", "shannon", "sobolev", "stokes", "sturm", "taylor",
        "toeplitz", "turing", "voronoi", "wasserstein", "weibull", "weierstrass", "wiener",
        "wigner", "wilcoxon", "wishart", "zipf",
        # languages, nationalities and peoples
        "african", "american", "arabic", "asian", "australian", "austrian", "belgian",
        "brazilian", "british", "canadian", "chinese", "danish", "dutch", "egyptian",
        "english", "european", "finnish", "french", "german", "greek", "hebrew", "hindi",
        "hungarian", "indian", "indonesian", "iranian", "irish", "israeli", "italian",
        "japanese", "korean", "latin", "mexican", "norwegian", "persian", "polish",
        "portuguese", "russian", "scandinavian", "scottish", "spanish", "swedish", "swiss",
        "thai", "turkish", "ukrainian", "vietnamese", "welsh",
        # continents, regions and countries
        "africa", "america", "antarctica", "arctic", "asia", "atlantic", "australia",
        "austria", "belgium", "brazil", "canada", "china", "denmark", "egypt", "england",
        "europe", "finland", "france", "germany", "greece", "hungary", "india", "indonesia",
        "iran", "ireland", "israel", "italy", "japan", "kenya", "korea", "mediterranean",
        "mexico", "netherlands", "nigeria", "norway", "pacific", "pakistan", "poland",
        "portugal", "russia", "scotland", "spain", "sweden", "switzerland", "taiwan",
        "turkey", "uganda", "ukraine", "vietnam", "wales",
        # months and weekdays
        "january", "february", "april", "june", "july", "august", "september", "october",
        "november", "december", "monday", "tuesday", "wednesday", "thursday", "friday",
        "saturday", "sunday",
        # other proper nouns frequent in titles
        "internet", "wikipedia", "twitter", "facebook", "google", "android", "linux", "unix",
        "windows", "python", "java", "javascript", "fortran", "haskell", "prolog", "matlab",
        "ethernet", "bluetooth", "covid",
    }
)  # fmt: skip

#: Chemical element symbols of two letters, except those that are common English words.
ELEMENT_SYMBOLS: Final[frozenset[str]] = frozenset(
    {
        "Ac", "Ag", "Al", "Ar", "Au", "Ba", "Bi", "Bk", "Br", "Ca", "Cd", "Ce", "Cf", "Cl",
        "Cm", "Co", "Cr", "Cs", "Cu", "Dy", "Er", "Es", "Eu", "Fe", "Fm", "Fr", "Ga", "Gd",
        "Ge", "Hf", "Hg", "Ho", "Ir", "Kr", "La", "Li", "Lr", "Lu", "Md", "Mg", "Mn", "Mo",
        "Na", "Nb", "Nd", "Ne", "Ni", "Np", "Os", "Pa", "Pb", "Pd", "Pm", "Po", "Pr", "Pt",
        "Pu", "Ra", "Rb", "Re", "Rh", "Rn", "Ru", "Sb", "Sc", "Se", "Si", "Sm", "Sn", "Sr",
        "Ta", "Tb", "Tc", "Te", "Th", "Ti", "Tl", "Tm", "Xe", "Yb", "Zn", "Zr",
    }
)  # fmt: skip

#: Element symbols that are also English prefixes before a hyphen (``Bi-``, ``Co-``, ``Re-``).
_PREFIX_SYMBOLS: Final[frozenset[str]] = frozenset({"Bi", "Co", "Re"})

#: Words left in lower case by Title Case conventions (never counted as content words).
_STOP_WORDS: Final[frozenset[str]] = frozenset(
    {
        "a", "an", "and", "as", "at", "but", "by", "en", "for", "from", "if", "in", "into",
        "nor", "of", "off", "on", "onto", "or", "out", "over", "per", "so", "than", "the",
        "to", "up", "upon", "via", "vs", "with", "within", "without", "yet", "is", "are",
        "be", "its", "it", "we", "do", "not", "how", "why", "what", "when",
    }
)  # fmt: skip

_TRIM: Final = "\"'`([{<.,:;!?)]}>*"
#: Characters a compound word is split at: the hyphen-minus and the Unicode hyphens and dashes
#: (``Flow Cytometry--Based`` written with U+2013, ``Non--Small-Cell``): each part is judged
#: on its own.
_DASHES: Final = frozenset("-\u2010\u2011\u2012\u2013\u2014")


@dataclass(frozen=True, slots=True)
class UnprotectedToken:
    """A token a sentence-casing style will damage: ``start``/``end`` index the raw title (the
    part as written, punctuation trimmed), ``text`` is the decoded token, ``reason`` names the
    rule that found it."""

    start: int
    end: int
    text: str
    reason: str


@dataclass(frozen=True, slots=True)
class _Part:
    start: int
    end: int
    visible: str  # decoded letters outside protecting braces
    word_index: int
    after_colon: bool
    math: bool
    leading: bool = False  # the first part of the first word: its first letter is kept
    before_dash: bool = False  # a part of a word followed by a hyphen or dash


def _groups(raw: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Protecting and special-character brace groups (offsets ``[start, end)`` in ``raw``)."""
    protecting: list[tuple[int, int]] = []
    special: list[tuple[int, int]] = []
    for g in brace_groups(raw):
        (special if g.is_special else protecting).append((g.start, g.end))
    return protecting, special


def _visible(raw: str, start: int, end: int, protecting: Sequence[tuple[int, int]]) -> str:
    """Decoded text of ``raw[start:end]`` with protecting groups removed."""
    pieces: list[str] = []
    i = start
    for gs, ge in protecting:
        if ge <= start or gs >= end:
            continue
        if gs > i:
            pieces.append(raw[i:gs])
        i = max(i, ge)
    if i < end:
        pieces.append(raw[i:end])
    text = "".join(pieces)
    if not text.strip():
        return ""
    return unicodedata.normalize("NFC", latex_to_text(text))


def _parts(raw: str) -> list[_Part]:
    protecting, special = _groups(raw)
    blocked = sorted([*protecting, *special])
    parts: list[_Part] = []
    word_index = -1
    after_colon = False
    i, n = 0, len(raw)
    while i < n:
        while i < n and raw[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        while i < n and not raw[i].isspace():
            group = next(((gs, ge) for gs, ge in blocked if gs == i), None)
            if group is not None:
                i = group[1]
                continue
            if raw[i] == "$":
                close = raw.find("$", i + 1)
                i = n if close < 0 else close + 1
                continue
            i += 1
        word_index += 1
        word = raw[start:i]
        # split at depth-0 hyphens (outside groups and maths)
        cuts = [start]
        j = start
        while j < i:
            group = next(((gs, ge) for gs, ge in blocked if gs == j), None)
            if group is not None:
                j = group[1]
                continue
            if raw[j] == "$":
                close = raw.find("$", j + 1)
                j = i if close < 0 else close + 1
                continue
            if raw[j] in _DASHES:
                cuts.append(j)
            j += 1
        cuts.append(i)
        for a, b in itertools.pairwise(cuts):
            a = a + 1 if raw[a : a + 1] in _DASHES else a
            while a < b and raw[a] in _TRIM and raw[a] != "{":
                a += 1
            while b > a and raw[b - 1] in _TRIM and raw[b - 1] != "}":
                b -= 1
            if b <= a:
                continue
            is_math = raw[a] == "$"
            parts.append(
                _Part(
                    start=a,
                    end=b,
                    visible=raw[a:b] if is_math else _visible(raw, a, b, protecting),
                    word_index=word_index,
                    after_colon=after_colon,
                    math=is_math,
                    leading=not parts,
                    before_dash=b < i and raw[b : b + 1] in _DASHES,
                )
            )
        stripped = word.rstrip("\"')]}")
        after_colon = stripped.endswith(":")
    return parts


def _reason(part: _Part, *, keeps_after_colon: bool) -> str | None:
    text = part.visible
    if part.math:
        return "math" if any(c.isupper() for c in text) else None
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return None
    first_alpha = next(k for k, c in enumerate(text) if c.isalpha())
    if any(c.isupper() for c in text[first_alpha + 1 :]) or (
        first_alpha > 0 and text[first_alpha].isupper() and any(c.isdigit() for c in text[:first_alpha])
    ):
        return "mixed_case"
    if part.leading or not text[first_alpha].isupper():
        return None
    if part.after_colon and keeps_after_colon:
        return None
    word = text.strip(_TRIM)
    folded = word.casefold()
    plain = "".join(c for c in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(c))
    if folded in PROPER_NOUNS or plain in PROPER_NOUNS:
        return "proper_noun"
    if word in ELEMENT_SYMBOLS and not (part.before_dash and word in _PREFIX_SYMBOLS):
        return "element"
    if len(word) == 1 and word != "A":
        return "single_letter"
    if part.after_colon:
        return "after_colon"
    return None


def unprotected_tokens(raw: str, *, keeps_after_colon: bool = True) -> tuple[UnprotectedToken, ...]:
    """Tokens of a raw ``.bib`` title (field delimiters removed) that a sentence-casing style
    will lower-case. ``keeps_after_colon`` is true for bibtex, which keeps the case of the
    first character after ``": "``. A wholly brace-protected title has none."""
    if outer_group_span(raw) is not None:
        return ()
    out: list[UnprotectedToken] = []
    for part in _parts(raw):
        reason = _reason(part, keeps_after_colon=keeps_after_colon)
        if reason is not None:
            text = part.visible.strip(_TRIM) if not part.math else part.visible
            out.append(UnprotectedToken(start=part.start, end=part.end, text=text, reason=reason))
    return tuple(out)


def protect(raw: str, tokens: Sequence[UnprotectedToken]) -> str:
    """``raw`` with every token wrapped in braces."""
    out = raw
    for tok in sorted(tokens, key=lambda t: t.start, reverse=True):
        out = out[: tok.start] + "{" + out[tok.start : tok.end] + "}" + out[tok.end :]
    return out


def overprotected_inner(raw: str) -> str | None:
    """The title without its extra outer brace pair when the whole raw title is one brace group
    (``{{Title}}`` in the ``.bib`` file); ``None`` otherwise."""
    span = outer_group_span(raw)
    if span is None:
        return None
    inner = raw[span[0] : span[1]]
    return inner if inner.strip() else None


# -- title case mix ----------------------------------------------------------------------------------

TitleCase = Literal["title", "sentence"]
_FORM_TEXT: Final[dict[str, str]] = {"title": "Title Case", "sentence": "sentence case"}


def classify_title_case(raw: str) -> TitleCase | None:
    """``title`` when every content word is capitalized, ``sentence`` when every content word is
    lower case, ``None`` when undetermined (see the module docstring)."""
    if outer_group_span(raw) is not None:
        return None
    upper = lower = 0
    for part in _parts(raw):
        if part.math or part.word_index == 0 or part.after_colon:
            continue
        word = part.visible.strip(_TRIM)
        if not word or not word.isalpha() or len(word) < 3:
            continue
        if word.casefold() in _STOP_WORDS or word.casefold() in PROPER_NOUNS:
            continue
        if any(c.isupper() for c in word[1:]):
            continue  # acronym or mixed case: not evidence of either form
        if word[0].isupper():
            upper += 1
        else:
            lower += 1
    if upper + lower < 2:
        return None
    if lower == 0:
        return "title"
    if upper == 0:
        return "sentence"
    return None


def _title_raw(record: BibRecord) -> str | None:
    fv = record.fields.get("title") or record.inherited.get("title")
    if fv is None:
        return None
    if fv.delimiter in ("brace", "quote") and fv.raw is not None:
        raw = fv.raw.strip()
        if len(raw) >= 2 and raw[0] in '{"' and raw[-1] in '}"':
            return raw[1:-1]
    if fv.delimiter is None:
        return fv.raw if fv.raw is not None else fv.value
    return fv.value


def title_case_mix(records: Sequence[BibRecord]) -> tuple[SubFinding, ...]:
    """CP-CONS-005: entries whose title form differs from the prevailing one."""
    forms: list[tuple[BibRecord, TitleCase]] = []
    for r in records:
        raw = _title_raw(r)
        form = classify_title_case(raw) if raw else None
        if form is not None:
            forms.append((r, form))
    counts = {
        "title": sum(1 for _, f in forms if f == "title"),
        "sentence": sum(1 for _, f in forms if f == "sentence"),
    }
    if not counts["title"] or not counts["sentence"]:
        return ()
    if counts["title"] == counts["sentence"]:
        return ()  # no form prevails: neither side is the inconsistent one
    prevailing: TitleCase = "title" if counts["title"] > counts["sentence"] else "sentence"
    findings: dict[str, SubFinding] = {}
    for r, form in forms:
        if form == prevailing:
            continue
        lk = r.logical_key or r.record_id
        detail = (
            f"the title of '{display_key(r)}' is in {_FORM_TEXT[form]}, while {counts[prevailing]} of "
            f"{len(forms)} titles are in {_FORM_TEXT[prevailing]}"
        )
        findings.setdefault(
            lk,
            SubFinding(
                discriminator=lk,
                field="title",
                original=r.field_value("title"),
                message_args={"detail": detail},
                location=r.location,
            ),
        )
    return tuple(findings[k] for k in sorted(findings))
