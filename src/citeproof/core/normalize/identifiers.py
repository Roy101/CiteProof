# Unicode dashes and invisible characters are the subject matter here.
"""Parse/validate/normalize identifiers from free text and fields: DOI (resolver prefixes, case,
trailing punctuation), arXiv (old/new style, version, 10.48550 DOI form, CoRR abs/), ISBN-10/13
checksums, ISSN checksum, PMID/PMCID, DBLP keys, OpenAlex/S2 ids. Produces IdentifierSet.

Implements VERIFICATION_PROTOCOL.md section 8.4 (``normalize.doi@1``, including the DOI
*readings* of section 2.1) and section 8.5 (``normalize.arxiv@1``), plus the checksum rules
used by ``identifiers.checksum`` (CP-INT-009) and ``identifiers.arxiv_syntax`` (CP-INT-013).

Every normalizer is a pure function that never raises on any input and is idempotent: the
canonical value of a canonical value is itself. A value that cannot be normalized is ``None``
together with the reason code ``identifier_unparseable``; nothing is ever guessed.

Refinements of the section 8.4 wording, needed so that the canonical form is a fixed point
(the property tests check ``normalize(normalize(x)) == normalize(x)``):

* steps 2 to 7 are repeated until the value stops changing, so ``doi:https://doi.org/10...``
  and a percent escape of a percent escape (``%252F``) reach the same form as a single
  escape. For every DOI that does not contain a literal ``%XX`` sequence this equals one pass;
* the resolver prefix also accepts ``www.doi.org`` and ``doi.org`` without a scheme, which
  appear in PDF text.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final, Literal
from urllib.parse import unquote

from citeproof.core.normalize.text import fixpoint, scrub_surrogates
from citeproof.model.enums import IdentifierType
from citeproof.model.fields import Alternative
from citeproof.model.identifiers import PATTERNS, IdentifierSet

__all__ = [
    "ARXIV",
    "ARXIV_DOI_PREFIX",
    "ARXIV_TEXT_FIELDS",
    "DBLP",
    "DOI",
    "DOI_TEXT_FIELDS",
    "DOI_VALID_RE",
    "ISBN",
    "ISSN",
    "LINE_BREAK_IN_IDENTIFIER",
    "MAX_IDENTIFIER_READINGS",
    "OPENALEX",
    "PMCID",
    "PMID",
    "S2",
    "TRANSFORM_IDS",
    "ArxivId",
    "DoiOccurrence",
    "DoiResult",
    "IdentifierExtraction",
    "InvalidIdentifier",
    "IsbnResult",
    "IssnResult",
    "arxiv_doi",
    "arxiv_from_corr",
    "arxiv_from_doi",
    "clean_doi",
    "extract_arxiv_ids",
    "extract_dois",
    "extract_identifiers",
    "isbn10_check_digit",
    "isbn10_to_13",
    "isbn13_check_digit",
    "issn_check_digit",
    "normalize_arxiv",
    "normalize_dblp",
    "normalize_doi",
    "normalize_isbn",
    "normalize_issn",
    "normalize_openalex",
    "normalize_pmcid",
    "normalize_pmid",
    "normalize_s2",
    "normalize_s2_corpus",
    "split_isbn_field",
    "split_issn_field",
]

# -- transform ids and policy constants ------------------------------------------------------

DOI: Final = "normalize.doi@1"
ARXIV: Final = "normalize.arxiv@1"
ISBN: Final = "normalize.isbn@1"
ISSN: Final = "normalize.issn@1"
PMID: Final = "normalize.pmid@1"
PMCID: Final = "normalize.pmcid@1"
DBLP: Final = "normalize.dblp@1"
OPENALEX: Final = "normalize.openalex@1"
S2: Final = "normalize.s2@1"

#: Every transform id defined by this module, sorted.
TRANSFORM_IDS: Final[tuple[str, ...]] = tuple(
    sorted((DOI, ARXIV, ISBN, ISSN, PMID, PMCID, DBLP, OPENALEX, S2))
)

#: VERIFICATION_PROTOCOL.md section 2.1: at most this many readings of one identifier are
#: looked up; an identifier with more readings can only support MEDIUM-confidence signals.
MAX_IDENTIFIER_READINGS: Final = 4

#: Input reason (set by the PDF extractor on the field's ``Uncertainty``): the identifier was
#: broken across lines, so its internal whitespace is a line break and is removed.
LINE_BREAK_IN_IDENTIFIER: Final = "line_break_in_identifier"
_DEHYPHENATION_AMBIGUOUS: Final = "dehyphenation_ambiguous"
_UNPARSEABLE: Final = "identifier_unparseable"
_DOI_ALTERNATIVES: Final = "doi_reading_alternatives"

ARXIV_DOI_PREFIX: Final = "10.48550/arxiv."

# -- DOI (section 8.4) -----------------------------------------------------------------------

#: Step 8 of section 8.4 (the syntactic validity test, before lower-casing is checked).
DOI_VALID_RE: Final = re.compile(r"^10\.[0-9]{4,9}/[^\s\"<>]+$")
_MODEL_DOI_RE: Final = re.compile(PATTERNS[IdentifierType.DOI])

_LATEX_ESCAPES: Final = re.compile(r"\\textunderscore(?:\{\}|\s+|(?![A-Za-z]))|\\([_%#&])")
_INVISIBLE: Final = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\ufeff"))
_DOI_DASHES: Final = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2212"), "-")
_DOI_PREFIX_RE: Final = re.compile(
    r"^(?:(?:https?://)?(?:dx\.|www\.)?doi\.org/|info:doi/|doi:\s*|doi\s*:?\s*)", re.IGNORECASE
)
_TRAILING_PUNCT: Final = ".,;:\"'"
# The angle-bracket segment of a SICI-based DOI (Wiley: ``...36:3<281::AID-JBM1>3.0.CO;2-L``).
# It is the only place '<' or '>' may occur in a DOI; anything else (HTML debris such as
# ``</a>``) still makes the value invalid.
_SICI_SEGMENT: Final = re.compile(r"<[^<>\s/\"]*::[^<>\s/\"]*>")
# A resolver URL: its query string and fragment are not part of the DOI.
_RESOLVER_URL_RE: Final = re.compile(r"^(?:https?://)?(?:dx\.|www\.)?doi\.org/", re.IGNORECASE)
_URL_TAIL_RE: Final = re.compile(r"[?#].*\Z", re.DOTALL)
_CLOSERS: Final = {")": "(", "]": "[", "}": "{"}
_PERCENT_RE: Final = re.compile(r"%[0-9A-Fa-f]{2}")

#: DOIs in free text (url/note/howpublished fields, PDF text): a resolver URL or ``doi:``.
_DOI_IN_TEXT_RE: Final = re.compile(
    r"(?:https?://(?:dx\.|www\.)?doi\.org/|\bdoi:\s*|\bdoi\s+)(10\.[0-9]{4,9}/\S+)", re.IGNORECASE
)


def _latex_unescape(text: str) -> str:
    """Step 2: undo only ``\\_ \\% \\# \\&``, ``\\textunderscore`` and grouping braces."""
    text = _LATEX_ESCAPES.sub(lambda m: m.group(1) or "_", text)
    return text.replace("{", "").replace("}", "")


def _unicode_step(text: str) -> str:
    """Step 3 (without whitespace handling): NFKC, invisible characters, dashes."""
    text = unicodedata.normalize("NFKC", text).translate(_INVISIBLE)
    return text.translate(_DOI_DASHES)


def _strip_prefixes(text: str) -> str:
    """Step 4: remove resolver prefixes, case-insensitively, until none is left. After a
    resolver URL (``https://doi.org/``), a ``?query`` or ``#fragment`` is dropped: the
    resolver ignores it and it is not part of the DOI."""
    while True:
        url = _RESOLVER_URL_RE.match(text) is not None
        stripped = _DOI_PREFIX_RE.sub("", text, count=1).strip()
        if url:
            stripped = _URL_TAIL_RE.sub("", stripped)
        if stripped == text:
            return text
        text = stripped


def _percent_decode(text: str) -> str:
    """Step 5: decode ``%XX`` escapes (UTF-8). Invalid UTF-8 leaves the value unchanged."""
    if not _PERCENT_RE.search(text):
        return text
    try:
        return unquote(text, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return text


def _strip_trailing(text: str) -> str:
    """Step 6: trailing punctuation, and closing brackets only while unbalanced."""
    while text:
        last = text[-1]
        if last in _TRAILING_PUNCT:
            text = text[:-1]
            continue
        if last == ">":
            tail = _SICI_SEGMENT.search(text)
            if tail is not None and tail.end() == len(text):
                break
            text = text[:-1]
            continue
        opener = _CLOSERS.get(last)
        if opener is not None and text.count(last) > text.count(opener):
            text = text[:-1]
            continue
        break
    return text


def _doi_round(text: str) -> str:
    text = _latex_unescape(text)
    text = _unicode_step(text).strip()
    text = _strip_prefixes(text)
    text = _percent_decode(text)
    text = _strip_trailing(text.strip())
    return text.lower()


def _doi_core(raw: str, *, join_lines: bool) -> str | None:
    """Steps 2-8 on one string. Internal whitespace is removed only when ``join_lines``."""
    text = fixpoint(_doi_round, scrub_surrogates(raw))
    if join_lines:
        text = fixpoint(_doi_round, "".join(text.split()))
    if DOI_VALID_RE.fullmatch(_SICI_SEGMENT.sub("", text)) and _MODEL_DOI_RE.fullmatch(text):
        return text
    return None


def clean_doi(raw: str, *, line_break: bool = False) -> str | None:
    """The canonical form of one DOI (section 8.4 steps 2-8), or ``None`` if the value is not
    a syntactically valid DOI. ``line_break`` corresponds to the uncertainty reason
    ``line_break_in_identifier``: internal whitespace is then a line break and is removed;
    otherwise it makes the DOI invalid."""
    return _doi_core(raw, join_lines=line_break)


#: At most this many line-end hyphens are read both ways (2**8 = 256 readings are tried);
#: a value with more has its readings truncated instead of an exponential enumeration.
MAX_AMBIGUOUS_HYPHENS: Final = 8


def _dehyphenation_variants(raw: str) -> tuple[tuple[str, ...], bool]:
    """Readings of a value with ambiguous line-end hyphens (``-`` followed by whitespace):
    each such hyphen is either kept or dropped. The first variant keeps every hyphen. Only
    the first :data:`MAX_AMBIGUOUS_HYPHENS` such hyphens vary (later ones are kept); the
    flag says that readings were left out."""
    parts = re.split(r"-(?=\s)", raw)
    if len(parts) == 1:
        return (raw,), False
    ambiguous = len(parts) - 1
    varied = min(ambiguous, MAX_AMBIGUOUS_HYPHENS)
    variants: list[str] = []
    for choice in itertools.product(("-", ""), repeat=varied):
        seps = choice + ("-",) * (ambiguous - varied)
        out = [parts[0]]
        for sep, part in zip(seps, parts[1:], strict=True):
            out.append(sep)
            out.append(part)
        variants.append("".join(out))
    return tuple(variants), ambiguous > varied


@dataclass(frozen=True, slots=True)
class DoiResult:
    """The normalized DOI of one source value (section 8.4, section 2.1).

    ``doi`` is the base reading (``None`` = syntactically invalid, CP-INT-008). ``readings``
    holds the base reading first and the other readings sorted, capped at
    :data:`MAX_IDENTIFIER_READINGS`; ``readings_truncated`` says that more readings existed (any
    signal about this identifier is then at most MEDIUM). ``arxiv`` and ``arxiv_version`` are
    set for ``10.48550/arxiv.<id>`` DOIs (step 10)."""

    raw: str
    doi: str | None
    readings: tuple[str, ...] = ()
    readings_truncated: bool = False
    arxiv: str | None = None
    arxiv_version: int | None = None
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = (DOI,)

    @property
    def valid(self) -> bool:
        return self.doi is not None


def normalize_doi(
    raw: str,
    *,
    reasons: Iterable[str] = (),
    alternatives: Iterable[Alternative | str] = (),
) -> DoiResult:
    """Normalize one DOI value and compute its readings (section 8.4, steps 2-10).

    ``reasons`` are the uncertainty reasons of the source field: ``line_break_in_identifier``
    allows internal whitespace (removed as a line break); ``dehyphenation_ambiguous`` makes
    every hyphen at a line break (``-`` followed by whitespace) ambiguous, giving a reading
    with and one without it. ``alternatives`` are the field's ``Uncertainty.alternatives``
    (or plain strings); each valid alternative is another reading."""
    reason_set = frozenset(reasons)
    join = LINE_BREAK_IN_IDENTIFIER in reason_set or _DEHYPHENATION_AMBIGUOUS in reason_set
    base = _doi_core(raw, join_lines=join)
    others: set[str] = set()
    omitted = False
    if _DEHYPHENATION_AMBIGUOUS in reason_set:
        variants, omitted = _dehyphenation_variants(scrub_surrogates(raw))
        for variant in variants:
            reading = _doi_core(variant, join_lines=True)
            if reading is not None:
                others.add(reading)
    for alt in alternatives:
        text = alt if isinstance(alt, str) else alt.reading
        if text is None:
            continue
        reading = _doi_core(text, join_lines=join)
        if reading is not None:
            others.add(reading)
    if base is None and others:
        # the value as written is invalid, but a reading is valid: the readings stand alone
        ordered = sorted(others)
    else:
        ordered = ([base] if base is not None else []) + sorted(others - {base} if base else others)
    readings = tuple(ordered[:MAX_IDENTIFIER_READINGS])
    out_reasons: list[str] = []
    if base is None:
        out_reasons.append(_UNPARSEABLE)
    if len(ordered) > 1:
        out_reasons.append(_DOI_ALTERNATIVES)
    arxiv = arxiv_from_doi(base) if base is not None else None
    return DoiResult(
        raw=raw,
        doi=base,
        readings=readings,
        readings_truncated=omitted or len(ordered) > MAX_IDENTIFIER_READINGS,
        arxiv=arxiv.base if arxiv else None,
        arxiv_version=arxiv.version if arxiv else None,
        reasons=tuple(sorted(out_reasons)),
    )


def extract_dois(text: str) -> tuple[str, ...]:
    """Raw DOI occurrences in free text (section 8.4 step 1): after a resolver URL
    (``https://doi.org/``, ``dx.doi.org``) or after ``doi:``. Each occurrence is returned as
    written (trailing punctuation included; :func:`clean_doi` removes it), in text order,
    de-duplicated by canonical form."""
    seen: set[str] = set()
    out: list[str] = []
    for match in _DOI_IN_TEXT_RE.finditer(scrub_surrogates(text)):
        candidate = match.group(1)
        key = clean_doi(candidate) or candidate
        if key not in seen:
            seen.add(key)
            out.append(candidate)
    return tuple(out)


# -- arXiv (section 8.5) ---------------------------------------------------------------------

_ARXIV_PREFIX_RE: Final = re.compile(
    r"^(?:(?:https?://)?(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|ps|format)/"
    r"|(?:https?://(?:dx\.|www\.)?doi\.org/|doi:\s*)?10\.48550/arxiv\."
    r"|arxiv\s*:\s*|arxiv\s+|abs/)",
    re.IGNORECASE,
)
_ARXIV_SUFFIX_RE: Final = re.compile(r"(?:\.pdf|/)$", re.IGNORECASE)
_ARXIV_VERSION_RE: Final = re.compile(r"^(.*?)v([1-9][0-9]*)$")
_ARXIV_NEW_RE: Final = re.compile(r"^([0-9]{2})([0-9]{2})\.([0-9]{4,5})$")
_ARXIV_OLD_RE: Final = re.compile(
    r"^([A-Za-z]+(?:-[A-Za-z]+)*)(\.[A-Za-z]+(?:-[A-Za-z]+)*)?/([0-9]{2})([0-9]{2})([0-9]{3})$"
)
_ARXIV_IN_TEXT_RE: Final = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf)/|\barxiv\s*:\s*|\barxiv\s+(?:preprint\s+)?(?:arxiv\s*:\s*)?"
    r"|10\.48550/arxiv\.)"
    r"([A-Za-z]+(?:-[A-Za-z]+)*(?:\.[A-Za-z]+(?:-[A-Za-z]+)*)?/[0-9]{7}|[0-9]{4}\.[0-9]{4,5})(v[0-9]+)?(?![0-9])",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ArxivId:
    """A parsed arXiv identifier. ``base`` (without version) is the identifier used for
    identity and clustering (step 7); ``style`` is ``new`` (``1706.03762``) or ``old``
    (``hep-th/9901001``)."""

    base: str
    version: int | None
    style: Literal["new", "old"]

    @property
    def versioned(self) -> str:
        return self.base if self.version is None else f"{self.base}v{self.version}"


def _strip_arxiv_prefixes(text: str) -> str:
    while True:
        stripped = _ARXIV_PREFIX_RE.sub("", text, count=1).strip()
        stripped = _ARXIV_SUFFIX_RE.sub("", stripped).strip()
        if stripped == text:
            return text
        text = stripped


def _parse_arxiv_core(text: str) -> ArxivId | None:
    version: int | None = None
    vmatch = _ARXIV_VERSION_RE.fullmatch(text)
    if vmatch is not None:
        text, version = vmatch.group(1), int(vmatch.group(2))
    new = _ARXIV_NEW_RE.fullmatch(text)
    if new is not None:
        yy, mm, number = new.group(1), new.group(2), new.group(3)
        yymm = int(yy + mm)
        if not 1 <= int(mm) <= 12 or yymm < 704:
            return None
        if (len(number) == 5) != (yymm >= 1501):
            return None
        return ArxivId(base=text, version=version, style="new")
    old = _ARXIV_OLD_RE.fullmatch(text)
    if old is not None:
        archive, yy, mm = old.group(1), old.group(3), old.group(4)
        yyyymm = (1900 if int(yy) >= 91 else 2000) * 100 + int(yy) * 100 + int(mm)
        if not 1 <= int(mm) <= 12 or not 199108 <= yyyymm <= 200703:
            return None
        # The subject class (``math.AG``, ``cond-mat.str-el``) is not part of the identifier:
        # ``archive/YYMMNNN`` is unique, and it is the form arXiv and DataCite use.
        base = f"{archive.lower()}/{yy}{mm}{old.group(5)}"
        return ArxivId(base=base, version=version, style="old")
    return None


def normalize_arxiv(raw: str) -> ArxivId | None:
    """Parse one arXiv identifier (section 8.5 steps 2-6) from an ``eprint`` value, an
    ``arXiv:`` token, an ``arxiv.org/abs|pdf`` URL, a CoRR ``abs/<id>`` volume or a
    ``10.48550/arXiv.<id>`` DOI. ``None`` if the id fails both the new- and old-style rules."""
    text = unicodedata.normalize("NFKC", scrub_surrogates(raw)).translate(_INVISIBLE).strip()
    return _parse_arxiv_core(_strip_arxiv_prefixes(text))


def arxiv_from_doi(doi: str) -> ArxivId | None:
    """The arXiv id of a ``10.48550/arxiv.<id>`` DOI (section 8.4 step 10), else ``None``."""
    canonical = clean_doi(doi)
    if canonical is None or not canonical.startswith(ARXIV_DOI_PREFIX):
        return None
    return normalize_arxiv(canonical[len(ARXIV_DOI_PREFIX) :])


def arxiv_doi(arxiv_id: str) -> str | None:
    """The DataCite DOI ``10.48550/arxiv.<base id>`` of an arXiv id (lower-case)."""
    parsed = normalize_arxiv(arxiv_id)
    return None if parsed is None else f"{ARXIV_DOI_PREFIX}{parsed.base.lower()}"


def arxiv_from_corr(journal: str, volume: str) -> ArxivId | None:
    """CoRR entries (DBLP exports): ``journal = CoRR``, ``volume = abs/<id>``."""
    if journal.strip().casefold() != "corr":
        return None
    if not volume.strip().casefold().startswith("abs/"):
        return None
    return normalize_arxiv(volume)


def extract_arxiv_ids(text: str) -> tuple[ArxivId, ...]:
    """arXiv ids in free text (``journal = {arXiv preprint arXiv:1706.03762}``, notes, URLs,
    ``10.48550/arXiv.`` DOIs), in text order, de-duplicated by base id."""
    seen: set[str] = set()
    out: list[ArxivId] = []
    for match in _ARXIV_IN_TEXT_RE.finditer(scrub_surrogates(text)):
        parsed = _parse_arxiv_core(match.group(1) + (match.group(2) or "").lower())
        if parsed is not None and parsed.base not in seen:
            seen.add(parsed.base)
            out.append(parsed)
    return tuple(out)


# -- ISBN and ISSN ---------------------------------------------------------------------------

_ISBN_PREFIX_RE: Final = re.compile(r"^isbn(?:-1[03])?\s*:?\s*", re.IGNORECASE)
_ISBN_SPLIT_RE: Final = re.compile(r"[;,]|\s{2,}|\s+(?=isbn)", re.IGNORECASE)
_ISBN_SEPARATORS: Final = dict.fromkeys(map(ord, " -\u2010\u2011\u2012\u2013\u2212\u00a0"))


def isbn10_check_digit(first9: str) -> str:
    """Check digit of an ISBN-10 (mod 11, weights 10..2; ``X`` for 10)."""
    total = sum((10 - i) * int(d) for i, d in enumerate(first9))
    check = (11 - total % 11) % 11
    return "X" if check == 10 else str(check)


def isbn13_check_digit(first12: str) -> str:
    """Check digit of an ISBN-13 / EAN-13 (mod 10, weights 1,3,1,3,...)."""
    total = sum((3 if i % 2 else 1) * int(d) for i, d in enumerate(first12))
    return str((10 - total % 10) % 10)


def isbn10_to_13(isbn10: str) -> str:
    """Convert a 10-digit ISBN (digits plus optional ``X``) to its 978 ISBN-13."""
    core = "978" + isbn10[:9]
    return core + isbn13_check_digit(core)


@dataclass(frozen=True, slots=True)
class IsbnResult:
    """One ISBN value. ``isbn13`` is the canonical ISBN-13 when the value is well-formed and
    its check digit is valid. ``digits`` is the compact form as written (hyphens removed, ``x``
    upper-cased); ``checksum_valid`` is ``False`` for a well-formed value with a wrong check
    digit (CP-INT-009) and ``None`` when the value is not an ISBN at all."""

    raw: str
    digits: str
    isbn13: str | None
    checksum_valid: bool | None
    kind: Literal["isbn10", "isbn13"] | None


def normalize_isbn(raw: str) -> IsbnResult:
    """Normalize one ISBN-10 or ISBN-13 and check its check digit. An ISBN-10 is converted to
    the 978 ISBN-13 form; equality of ISBNs is equality of the ISBN-13."""
    text = unicodedata.normalize("NFKC", scrub_surrogates(raw)).strip()
    text = _ISBN_PREFIX_RE.sub("", text).translate(_ISBN_SEPARATORS).upper()
    if re.fullmatch(r"[0-9]{9}[0-9X]", text):
        valid = isbn10_check_digit(text[:9]) == text[9]
        return IsbnResult(raw, text, isbn10_to_13(text) if valid else None, valid, "isbn10")
    if re.fullmatch(r"97[89][0-9]{10}", text):
        valid = isbn13_check_digit(text[:12]) == text[12]
        return IsbnResult(raw, text, text if valid else None, valid, "isbn13")
    return IsbnResult(raw, text, None, None, None)


def split_isbn_field(value: str) -> tuple[str, ...]:
    """Split an ``isbn`` field that lists several ISBNs (``;``/``,`` separated or repeated
    ``ISBN`` labels). Empty parts are dropped; order is kept."""
    return tuple(p.strip() for p in _ISBN_SPLIT_RE.split(scrub_surrogates(value)) if p.strip())


_ISSN_PREFIX_RE: Final = re.compile(r"^(?:e-?|p-?)?issn\s*:?\s*", re.IGNORECASE)


def issn_check_digit(first7: str) -> str:
    """Check digit of an ISSN (mod 11, weights 8..2; ``X`` for 10)."""
    total = sum((8 - i) * int(d) for i, d in enumerate(first7))
    check = (11 - total % 11) % 11
    return "X" if check == 10 else str(check)


@dataclass(frozen=True, slots=True)
class IssnResult:
    """One ISSN. ``issn`` is the canonical ``NNNN-NNNC`` form when the check digit is valid;
    ``checksum_valid`` is ``None`` when the value is not shaped like an ISSN."""

    raw: str
    digits: str
    issn: str | None
    checksum_valid: bool | None


def normalize_issn(raw: str) -> IssnResult:
    """Normalize one ISSN (``0028-0836``, ``00280836``, ``ISSN 0028-0836``) and check it."""
    text = unicodedata.normalize("NFKC", scrub_surrogates(raw)).strip()
    text = _ISSN_PREFIX_RE.sub("", text).translate(_ISBN_SEPARATORS).upper()
    if not re.fullmatch(r"[0-9]{7}[0-9X]", text):
        return IssnResult(raw, text, None, None)
    valid = issn_check_digit(text[:7]) == text[7]
    return IssnResult(raw, text, f"{text[:4]}-{text[4:]}" if valid else None, valid)


def split_issn_field(value: str) -> tuple[str, ...]:
    """Split an ``issn`` field listing several ISSNs (``;``/``,``/whitespace separated)."""
    text = scrub_surrogates(value)
    found = re.findall(r"[0-9]{4}\s?[-\u2010\u2011\u2013]?\s?[0-9]{3}[0-9Xx]", text)
    if found:
        return tuple(found)
    return tuple(p.strip() for p in re.split(r"[;,]", text) if p.strip())


# -- PMID, PMCID, DBLP, OpenAlex, Semantic Scholar -------------------------------------------

_PMID_RE: Final = re.compile(
    r"^(?:pmid\s*:?\s*|(?:https?://)?(?:www\.)?(?:pubmed\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pubmed)/)?"
    r"([0-9]{1,10})/?$",
    re.IGNORECASE,
)
_PMCID_RE: Final = re.compile(
    r"^(?:pmcid\s*:?\s*)?(?:(?:https?://)?(?:www\.)?(?:pmc\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pmc)"
    r"/articles/)?(?:pmc)?([0-9]{1,10})/?$",
    re.IGNORECASE,
)
_DBLP_RE: Final = re.compile(
    r"^(?:dblp\s*:\s*|(?:https?://)?(?:www\.)?dblp(?:\.uni-trier\.de|\.org|\.dagstuhl\.de)/rec/(?:bib[x12]?/)?)?"
    r"(.+?)(?:\.(?:html|bib|xml|ris|nt|ttl|rdf))?$",
    re.IGNORECASE,
)
_MODEL_DBLP_RE: Final = re.compile(PATTERNS[IdentifierType.DBLP])
_OPENALEX_RE: Final = re.compile(
    r"^(?:(?:https?://)?(?:api\.)?openalex\.org/(?:works/)?)?(w[0-9]+)$", re.IGNORECASE
)
_S2_RE: Final = re.compile(
    r"^(?:(?:https?://)?(?:www\.|api\.)?semanticscholar\.org/(?:paper/(?:[^/]+/)?|graph/v1/paper/))?"
    r"([0-9a-f]{40})$",
    re.IGNORECASE,
)
_S2_CORPUS_RE: Final = re.compile(r"^(?:corpus\s*id\s*:?\s*)?([0-9]{1,12})$", re.IGNORECASE)


def _compact(raw: str) -> str:
    return unicodedata.normalize("NFKC", scrub_surrogates(raw)).translate(_INVISIBLE).strip()


def normalize_pmid(raw: str) -> str | None:
    """A PubMed id (``PMID: 12345``, a PubMed URL or bare digits) without leading zeros."""
    match = _PMID_RE.fullmatch(_compact(raw))
    if match is None:
        return None
    digits = match.group(1).lstrip("0")
    return digits or None


def normalize_pmcid(raw: str) -> str | None:
    """A PubMed Central id in the canonical ``PMC<digits>`` form."""
    match = _PMCID_RE.fullmatch(_compact(raw))
    if match is None:
        return None
    digits = match.group(1).lstrip("0")
    return f"PMC{digits}" if digits else None


def normalize_dblp(raw: str) -> str | None:
    """A DBLP record key (``conf/nips/VaswaniSPUJGKP17``) from a key, a ``DBLP:`` citation
    key or a ``dblp.org/rec/`` URL. Case is significant and kept."""
    match = _DBLP_RE.fullmatch(_compact(raw))
    if match is None:
        return None
    key = match.group(1).strip().rstrip("/")
    return key if _MODEL_DBLP_RE.fullmatch(key) else None


def normalize_openalex(raw: str) -> str | None:
    """An OpenAlex work id ``W<digits>`` (from the id or an ``openalex.org`` URL)."""
    match = _OPENALEX_RE.fullmatch(_compact(raw))
    return None if match is None else match.group(1).upper()


def normalize_s2(raw: str) -> str | None:
    """A Semantic Scholar paper id (40 hex digits, lower-case), from the id or a URL."""
    match = _S2_RE.fullmatch(_compact(raw))
    return None if match is None else match.group(1).lower()


def normalize_s2_corpus(raw: str) -> str | None:
    """A Semantic Scholar CorpusId (``CorpusId:123`` or digits), without leading zeros."""
    match = _S2_CORPUS_RE.fullmatch(_compact(raw))
    if match is None:
        return None
    digits = match.group(1).lstrip("0")
    return digits or None


# -- building an IdentifierSet from entry fields ----------------------------------------------

#: Fields whose free text may contain a DOI resolver URL or ``doi:`` (section 8.4 step 1).
DOI_TEXT_FIELDS: Final = ("url", "howpublished", "note")
#: Fields whose free text may contain an ``arXiv:`` token or URL (section 8.5 step 1).
ARXIV_TEXT_FIELDS: Final = ("journal", "journaltitle", "note", "howpublished", "url")


@dataclass(frozen=True, slots=True)
class DoiOccurrence:
    """One DOI source of an entry (section 8.4 step 1): the field it came from and its
    normalization. Two occurrences with different ``doi`` are two identifiers (section 7.1
    row 2)."""

    field: str
    result: DoiResult


@dataclass(frozen=True, slots=True)
class InvalidIdentifier:
    """An identifier value that could not be normalized: a syntactically invalid DOI or arXiv
    id, or an ISBN/ISSN with a wrong check digit (``checksum_invalid``)."""

    type: IdentifierType
    field: str
    raw: str
    problem: Literal["syntax", "checksum_invalid"]


@dataclass(frozen=True, slots=True)
class IdentifierExtraction:
    """All identifiers of one entry. ``identifiers`` holds the first valid value of each type
    in field order (the ``doi`` field before DOIs found in ``url``/``note``; ISBNs and ISSNs are
    all kept). ``dois`` and ``arxiv_ids`` list every occurrence; ``invalid`` the values that
    failed; ``reasons`` are uncertainty reason codes for ``view_uncertainty``."""

    identifiers: IdentifierSet
    dois: tuple[DoiOccurrence, ...] = ()
    arxiv_ids: tuple[tuple[str, ArxivId], ...] = ()
    invalid: tuple[InvalidIdentifier, ...] = ()
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = field(default=())

    @property
    def distinct_dois(self) -> tuple[str, ...]:
        """The distinct valid base DOIs of the entry, sorted."""
        return tuple(sorted({o.result.doi for o in self.dois if o.result.doi is not None}))


def _is_arxiv_eprint(fields: Mapping[str, str]) -> bool:
    prefix = (fields.get("archiveprefix") or fields.get("eprinttype") or "").strip().casefold()
    return prefix == "arxiv"


def extract_identifiers(
    fields: Mapping[str, str],
    *,
    field_reasons: Mapping[str, Iterable[str]] | None = None,
    field_alternatives: Mapping[str, Iterable[Alternative | str]] | None = None,
) -> IdentifierExtraction:
    """Collect and normalize every identifier of one entry.

    ``fields`` maps lower-case field names to their values. DOI and URL fields must be the
    verbatim values (``latex.decode_field`` keeps them verbatim); the others decoded text.
    ``field_reasons`` / ``field_alternatives`` carry each field's ``Uncertainty.reasons`` and
    ``Uncertainty.alternatives`` (PDF input), which drive the DOI readings."""
    reasons_of = field_reasons or {}
    alts_of = field_alternatives or {}
    dois: list[DoiOccurrence] = []
    invalid: list[InvalidIdentifier] = []
    reasons: set[str] = set()
    transforms: set[str] = set()

    def add_doi(name: str, raw: str) -> None:
        result = normalize_doi(raw, reasons=reasons_of.get(name, ()), alternatives=alts_of.get(name, ()))
        transforms.add(DOI)
        if result.doi is None and not result.readings:
            invalid.append(InvalidIdentifier(IdentifierType.DOI, name, raw, "syntax"))
        reasons.update(result.reasons)
        dois.append(DoiOccurrence(name, result))

    if (value := fields.get("doi", "").strip()) != "":
        add_doi("doi", value)
    if (fields.get("eprinttype") or "").strip().casefold() == "doi" and fields.get("eprint", "").strip():
        add_doi("eprint", fields["eprint"])
    for name in DOI_TEXT_FIELDS:
        for occurrence in extract_dois(fields.get(name, "")):
            add_doi(name, occurrence)

    arxiv: list[tuple[str, ArxivId]] = []
    seen_arxiv: set[str] = set()

    def add_arxiv(name: str, parsed: ArxivId | None, raw: str) -> None:
        transforms.add(ARXIV)
        if parsed is None:
            invalid.append(InvalidIdentifier(IdentifierType.ARXIV, name, raw, "syntax"))
            reasons.add(_UNPARSEABLE)
        elif parsed.base not in seen_arxiv:
            seen_arxiv.add(parsed.base)
            arxiv.append((name, parsed))

    if _is_arxiv_eprint(fields) and fields.get("eprint", "").strip():
        add_arxiv("eprint", normalize_arxiv(fields["eprint"]), fields["eprint"])
    if fields.get("arxiv", "").strip():
        add_arxiv("arxiv", normalize_arxiv(fields["arxiv"]), fields["arxiv"])
    corr = arxiv_from_corr(fields.get("journal", ""), fields.get("volume", ""))
    if corr is not None:
        add_arxiv("volume", corr, fields["volume"])
    for name in ARXIV_TEXT_FIELDS:
        for parsed in extract_arxiv_ids(fields.get(name, "")):
            add_arxiv(name, parsed, parsed.versioned)
    for occ in dois:
        if occ.result.arxiv is not None:
            add_arxiv(occ.field, normalize_arxiv(occ.result.arxiv), occ.result.arxiv)

    isbns: list[str] = []
    for raw in split_isbn_field(fields.get("isbn", "")):
        transforms.add(ISBN)
        res = normalize_isbn(raw)
        if res.isbn13 is not None:
            isbns.append(res.isbn13)
        else:
            problem: Literal["syntax", "checksum_invalid"] = (
                "checksum_invalid" if res.checksum_valid is False else "syntax"
            )
            invalid.append(InvalidIdentifier(IdentifierType.ISBN, "isbn", raw, problem))
            reasons.add(_UNPARSEABLE)
    issns: list[str] = []
    for name in ("issn", "eissn"):
        for raw in split_issn_field(fields.get(name, "")):
            transforms.add(ISSN)
            issn = normalize_issn(raw)
            if issn.issn is not None:
                issns.append(issn.issn)
            else:
                problem = "checksum_invalid" if issn.checksum_valid is False else "syntax"
                invalid.append(InvalidIdentifier(IdentifierType.ISSN, name, raw, problem))
                reasons.add(_UNPARSEABLE)

    def single(name: str, fn: Callable[[str], str | None], itype: IdentifierType, tid: str) -> str | None:
        raw = fields.get(name, "").strip()
        if not raw:
            return None
        transforms.add(tid)
        value = fn(raw)
        if value is None:
            invalid.append(InvalidIdentifier(itype, name, raw, "syntax"))
            reasons.add(_UNPARSEABLE)
        return value

    pmid = single("pmid", normalize_pmid, IdentifierType.PMID, PMID)
    if pmid is None and (fields.get("eprinttype") or "").strip().casefold() == "pubmed":
        pmid = single("eprint", normalize_pmid, IdentifierType.PMID, PMID)
    pmcid = single("pmcid", normalize_pmcid, IdentifierType.PMCID, PMCID)
    dblp = single("dblp", normalize_dblp, IdentifierType.DBLP, DBLP)
    openalex = single("openalex", normalize_openalex, IdentifierType.OPENALEX, OPENALEX)
    s2 = single("s2", normalize_s2, IdentifierType.S2, S2)
    s2_corpus = single("s2_corpus", normalize_s2_corpus, IdentifierType.S2_CORPUS, S2)

    first_doi = next((o.result.doi for o in dois if o.result.doi is not None), None)
    first_arxiv = arxiv[0][1] if arxiv else None
    identifier_set = IdentifierSet(
        doi=first_doi,
        arxiv=first_arxiv.base if first_arxiv else None,
        arxiv_version=first_arxiv.version if first_arxiv else None,
        isbn=tuple(isbns),
        issn=tuple(issns),
        pmid=pmid,
        pmcid=pmcid,
        dblp=dblp,
        openalex=openalex,
        s2=s2,
        s2_corpus=s2_corpus,
    )
    return IdentifierExtraction(
        identifiers=identifier_set,
        dois=tuple(dois),
        arxiv_ids=tuple(arxiv),
        invalid=tuple(invalid),
        reasons=tuple(sorted(reasons)),
        transforms=tuple(sorted(transforms)),
    )
