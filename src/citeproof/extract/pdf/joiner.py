# Hyphens and dashes of several kinds are the subject matter of this module.
# ruff: noqa: RUF001, RUF002
"""Line joining and rule-based de-hyphenation with a pinned word list (hash recorded); every
decision logged.

:func:`join_lines` joins the text lines of one reference entry (or one run of body text)
into a single string (research note 08 section 2.7). Every line break is decided by a fixed
rule, and every break that is not a plain space join is recorded as a :class:`JoinDecision`:

* **Soft hyphen** (U+00AD) at the end of a line: the hyphen is a discretionary break, so it
  is dropped (``soft_hyphen``).
* **Letters + hyphen** at the end of a line, next line starting with a lower-case letter.
  ``L`` is the letter run before the hyphen, ``R`` the lower-case run after the break and
  ``J = L + R``. The word list decides:

  0. ``L`` is a single letter: the hyphen is kept (``dash_kept``): ``e-mails``, ``X-ray``,
     ``3D-printing``. Hyphenation never breaks a word after its first letter (TeX
     ``\\lefthyphenmin`` is 2), so the hyphen was typed.
  1. ``J`` is a word: the hyphen is dropped (``dictionary_joined``). When ``L`` is a
     compound prefix (``co``, ``re``, ``pre`` ...) and ``R`` is a word as well, both
     readings are real words (``co-operation`` / ``cooperation``), so the decision is
     ambiguous. It is ambiguous as well when ``L`` and ``R`` are both words of four or more
     letters (``waste-water`` / ``wastewater``): an open compound and one hyphenated word
     look the same at a line end. A right part that is a word ending (``genera-tors``,
     ``steward-ship``) is not such a word.
  2. ``L`` is a compound prefix: the hyphen is kept (``compound_prefix``): ``self-attention``,
     ``Pre-training``. Ambiguous (``micro-biome`` should be ``microbiome``).
  3. ``L`` and ``R`` are words but ``J`` is not: the hyphen is kept (``compound_words``):
     ``attention-based``. Ambiguous (``tree-bank`` should be ``treebank``).
  4. Otherwise the hyphen is dropped (``fallback_joined``). Ambiguous: ``Al-phaFold`` and
     names such as ``Ko-ray`` cannot be checked against the list.

* **Letters + hyphen, next line starting with a capital letter.** Both parts in capitals
  (``UNI-`` / ``VERSE`` in a title set in capitals): the word list decides as above, on the
  case-folded parts, except that a form the list cannot confirm keeps the hyphen
  (``dash_kept``, ambiguous) instead of being joined, so acronyms (``IEEE-CS``) stay intact.
  Any other pair of letter runs before a capital (``Ming-Wei``, ``Relation-Adapter``,
  ``RN-NPool``): the hyphen is kept (``dash_kept``) and the decision is ambiguous, because a
  typesetter also breaks one word with an inner capital (``RelationAdapter``, ``RNNPool``).
* **Hyphen or dash before a digit, another upper-case letter or a symbol** (``101–119``,
  ``0-201-52983-1``): the dash is kept and no space is inserted (``dash_kept``).
* **URLs and DOIs.** When the last token of a line is a URL or DOI (``https://``, ``doi:``,
  ``10.NNNN/``) and ends in a character after which a URL may continue (``/ . - _ : = & ? #
  ~``), the next line is appended without a space (``url_continued``). A break after ``/``
  is certain. A break after ``.`` or ``-`` is ambiguous and keeps the competing reading in
  :attr:`JoinDecision.alternative` (the identifier ends at the dot; the hyphen was inserted
  by hyphenation), from which DOI reading alternatives are built. A DOI also continues,
  ambiguously, after ``.`` before a capitalised word holding a digit (``10.4230/LIPIcs.`` +
  ``ESA.2020.27``) and after ``)`` before a digit (``10.1016/0092-8674(87)`` + ``90576-9``):
  publishers break long suffixes there, so the identifier is never read as certainly ended.
* Anything else is joined with one space and not recorded.

Word-list lookups are case-insensitive. The list is packaged data (``data/wordlists``); it is
read by the caller and handed in as a :class:`WordList`, whose SHA-256 is recorded in every
extraction so the output stays a deterministic function of the recorded inputs.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import Field

from citeproof.model.base import CPModel, Sha256Hex

__all__ = [
    "COMPOUND_PREFIXES",
    "DEFAULT_WORDLIST",
    "JoinDecision",
    "JoinKind",
    "JoinedText",
    "Segment",
    "WordList",
    "WordListRef",
    "join_lines",
    "strip_superscripts",
]

#: Packaged word list used by default (name relative to the ``citeproof.data`` package).
DEFAULT_WORDLIST: Final = "wordlists/scowl-american-english.txt"

#: Left parts after which a line-end hyphen is a compound hyphen (``self-attention``).
COMPOUND_PREFIXES: Final[frozenset[str]] = frozenset(
    {
        "anti", "auto", "bi", "co", "counter", "cross", "de", "di", "end", "extra", "few",
        "fine", "half", "high", "hyper", "inter", "intra", "large", "long", "low", "macro",
        "meta", "micro", "mid", "mini", "multi", "nano", "neo", "non", "off", "on", "one",
        "open", "out", "over", "para", "post", "pre", "pro", "pseudo", "quasi", "re", "real",
        "self", "semi", "short", "single", "small", "sub", "super", "trans", "tri", "two",
        "ultra", "un", "under", "well", "zero",
    }
)  # fmt: skip

JoinKind = Literal[
    "soft_hyphen",
    "dictionary_joined",
    "compound_prefix",
    "compound_words",
    "fallback_joined",
    "dash_kept",
    "url_continued",
]

#: Fewest letters a hyphenation break leaves before the hyphen (TeX ``\lefthyphenmin`` is 2
#: for English and most languages; word processors use the same minimum).
_LEFT_HYPHEN_MIN: Final = 2
#: Shortest part on each side of a line-end hyphen for the two parts to count as a possible
#: open compound of two words.
_COMPOUND_PART_MIN: Final = 4
#: Word endings that are also short words in the list ("tors", "ship") but never the second
#: part of an open compound.
_SUFFIX_PARTS: Final = frozenset(
    {
        "able",
        "ably",
        "ally",
        "hood",
        "ible",
        "ings",
        "ised",
        "ized",
        "ment",
        "ments",
        "ness",
        "ship",
        "ships",
        "sion",
        "sions",
        "ters",
        "tion",
        "tions",
        "tors",
    }
)
_HYPHENS: Final = "-‐‑"
_DASHES: Final = "-‐‑‒–—−"
_SOFT_HYPHEN: Final = "­"
_LEFT_WORD_RE: Final = re.compile(r"([^\W\d_]+)[-‐‑]$")
_RIGHT_WORD_RE: Final = re.compile(r"[^\W\d_]+")
_LAST_TOKEN_RE: Final = re.compile(r"(\S+)$")
_URL_TOKEN_RE: Final = re.compile(
    r"(?:^|[(<\[{\"'“‘])(?:[a-z][a-z0-9+.-]*://|www\.|doi:|urn:|10\.\d{4,9}/)",
    re.IGNORECASE,
)
_URL_CONTINUE: Final = "/.-_:=&?#~%+"
#: A DOI (not just a URL) in the last token of a line.
_DOI_IN_TOKEN_RE: Final = re.compile(r"10\.\d{4,9}/\S")
#: The start of a line that may carry on a DOI suffix after a dot: a capitalised word with
#: a digit (``ESA.2020.27.``, ``SoCG.2021.43.``, ``M607145200,``).
_DOI_TAIL_HEAD_RE: Final = re.compile(r"[A-Z][A-Za-z0-9.\-]*\d[A-Za-z0-9.\-]*[.,;]?$")
_SUPERSCRIPT_RE: Final = re.compile(r"\^\{([^{}]*)\}")


class WordListRef(CPModel):
    """Name and SHA-256 of the word list an extraction used."""

    name: str = Field(min_length=1)
    sha256: Sha256Hex
    words: int = Field(ge=0)


@dataclass(frozen=True, slots=True)
class WordList:
    """A pinned, case-insensitive word list (one word per line; ``'s`` forms are skipped)."""

    name: str
    sha256: str
    words: frozenset[str]

    @classmethod
    def from_bytes(cls, data: bytes, name: str) -> WordList:
        """Parse a UTF-8 word list; the hash is taken over the exact bytes."""
        text = data.decode("utf-8")
        words = frozenset(
            w.casefold() for w in (line.strip() for line in text.splitlines()) if w and "'" not in w
        )
        return cls(name=name, sha256=hashlib.sha256(data).hexdigest(), words=words)

    @classmethod
    def from_words(cls, words: Iterable[str], name: str = "inline") -> WordList:
        """A list from words in memory (tests); hashed over the sorted, newline-joined words."""
        ordered = sorted({w.casefold() for w in words if w})
        data = "".join(w + "\n" for w in ordered).encode("utf-8")
        return cls(name=name, sha256=hashlib.sha256(data).hexdigest(), words=frozenset(ordered))

    def __contains__(self, word: object) -> bool:
        return isinstance(word, str) and word.casefold() in self.words

    @property
    def ref(self) -> WordListRef:
        return WordListRef(name=self.name, sha256=self.sha256, words=len(self.words))


class JoinDecision(CPModel):
    """One logged line-break decision.

    ``offset`` is the code-point offset in the joined text where the second line's text
    begins; ``line`` is the 0-based index of that line in the input. ``left``/``right`` are
    the word fragments on both sides of the break (hyphen excluded), ``result`` is the token
    as joined and ``alternative`` the competing reading of that token, if any.
    """

    kind: JoinKind
    rule_id: str
    line: int = Field(ge=1)
    offset: int = Field(ge=0)
    left: str
    right: str
    result: str
    alternative: str | None = None
    ambiguous: bool = False


@dataclass(frozen=True, slots=True)
class Segment:
    """``text[start:end]`` of the joined text equals ``source[src_start:src_start + end - start]``."""

    source: int
    start: int
    end: int
    src_start: int


@dataclass(frozen=True, slots=True)
class JoinedText:
    """The joined text, the source segments it is made of, and the logged decisions."""

    text: str
    segments: tuple[Segment, ...]
    decisions: tuple[JoinDecision, ...]

    def source_spans(self, start: int, end: int) -> list[tuple[int, int, int]]:
        """``(source, src_start, src_end)`` pieces covering ``text[start:end]``, in order."""
        out: list[tuple[int, int, int]] = []
        for seg in self.segments:
            s = max(start, seg.start)
            e = min(end, seg.end)
            if s < e:
                out.append((seg.source, seg.src_start + s - seg.start, seg.src_start + e - seg.start))
        return out

    def source_at(self, offset: int) -> int | None:
        """Index of the source line holding ``text[offset]`` (the next one at a join space)."""
        for seg in self.segments:
            if offset < seg.end:
                return seg.source
        return self.segments[-1].source if self.segments else None


def strip_superscripts(text: str) -> tuple[str, tuple[int, ...]]:
    """Remove ``^{...}`` superscript markup from a line text, keeping the content.

    Returns the plain text and, for every code point of it, its offset in ``text``.
    """
    out: list[str] = []
    index: list[int] = []
    pos = 0
    for m in _SUPERSCRIPT_RE.finditer(text):
        for i in range(pos, m.start()):
            out.append(text[i])
            index.append(i)
        for i in range(m.start(1), m.end(1)):
            out.append(text[i])
            index.append(i)
        pos = m.end()
    for i in range(pos, len(text)):
        out.append(text[i])
        index.append(i)
    return "".join(out), tuple(index)


def _rule(name: str) -> str:
    return f"pdf.joiner.{name}@1"


@dataclass(frozen=True, slots=True)
class _Break:
    kind: JoinKind | None  # None: plain space join
    drop_hyphen: bool
    space: bool
    left: str = ""
    right: str = ""
    result: str = ""
    alternative: str | None = None
    ambiguous: bool = False


_SPACE_JOIN: Final = _Break(None, drop_hyphen=False, space=True)


def _url_break(prev: str, nxt: str) -> _Break | None:
    m = _LAST_TOKEN_RE.search(prev)
    if m is None or not nxt or nxt[0].isspace():
        return None
    token = m.group(1)
    if not _URL_TOKEN_RE.search(token):
        return None
    head = nxt.split(None, 1)[0]
    if _DOI_IN_TOKEN_RE.search(token) is not None:
        if token[-1] == "." and _DOI_TAIL_HEAD_RE.match(head) is not None:
            return _Break(
                "url_continued", False, False, token, head, token + head, token[:-1], ambiguous=True
            )
        if token[-1] == ")" and head[0].isdigit():
            return _Break("url_continued", False, False, token, head, token + head, token, ambiguous=True)
    if token[-1] not in _URL_CONTINUE:
        return None
    if token[-1] == "/":
        return _Break("url_continued", False, False, token, head, token + head)
    # A dot or hyphen at the end of an identifier: it continues on the next line unless the
    # next line starts a new sentence (upper-case word) or a bracket.
    if not (head[0].isdigit() or head[0].islower() or head[0] in "/_-.~%"):
        return None
    if token[-1] in _HYPHENS:
        return _Break(
            "url_continued", False, False, token, head, token + head, token[:-1] + head, ambiguous=True
        )
    if token[-1] == ".":
        return _Break("url_continued", False, False, token, head, token + head, token[:-1], ambiguous=True)
    return _Break("url_continued", False, False, token, head, token + head)


def _capital_break(prev: str, nxt: str, words: WordList) -> _Break | None:
    """A hyphen after letters at a line end, the next line starting with a capital letter.

    * Both parts in capitals (``UNI-`` / ``VERSE``, a title set in capitals): the word list
      decides as for lower-case words, on the case-folded parts. A joined form that is a word
      is joined; two words are kept hyphenated (ambiguous); anything else (acronyms such as
      ``IEEE-CS``) keeps the hyphen, ambiguous.
    * Any other pair of letter runs (``Relation-`` / ``Adapter``, ``Ablowitz-`` / ``Ladik``,
      ``RN-`` / ``NPool``): a compound or a name with a real hyphen, or one word with an
      inner capital that the typesetter hyphenated (``RelationAdapter``, ``RNNPool``). The
      hyphen is kept and the decision is ambiguous.

    Returns ``None`` for every other break (digits, symbols, single letters).
    """
    m = _LEFT_WORD_RE.search(prev)
    if m is None or not nxt[0].isupper():
        return None
    lw: str = m.group(1)
    rm = _RIGHT_WORD_RE.match(nxt)
    right = rm.group(0) if rm else ""
    if len(lw) < 2 or len(right) < 2:
        return None
    joined = lw + right
    hyphenated = f"{lw}-{right}"
    head = nxt.split(None, 1)[0]
    token_l = _LAST_TOKEN_RE.search(prev)
    token = token_l.group(1) if token_l else prev[-1]
    if lw.isupper() and right.isupper():
        if joined in words:
            ambiguous = lw.casefold() in COMPOUND_PREFIXES and right in words
            alt = hyphenated if ambiguous else None
            return _Break("dictionary_joined", True, False, lw, right, joined, alt, ambiguous)
        if lw in words and right in words:
            return _Break("compound_words", False, False, lw, right, hyphenated, joined, ambiguous=True)
        return _Break("dash_kept", False, False, token[:-1], head, token + head, token[:-1] + head, True)
    # any other pair of letter runs (``Relation-`` / ``Adapter``, ``RN-`` / ``NPool``)
    return _Break("dash_kept", False, False, token[:-1], head, token + head, token[:-1] + head, True)


def _decide(prev: str, nxt: str, words: WordList) -> _Break:
    """How the break between line texts ``prev`` and ``nxt`` (both stripped) is joined."""
    if not prev or not nxt:
        return _SPACE_JOIN
    if prev[-1] == _SOFT_HYPHEN:
        left = _LAST_TOKEN_RE.search(prev[:-1])
        head = nxt.split(None, 1)[0]
        lt = left.group(1) if left else ""
        return _Break("soft_hyphen", True, False, lt, head, lt + head)
    url = _url_break(prev, nxt)
    if url is not None:
        return url
    m = _LEFT_WORD_RE.search(prev)
    if m is not None and nxt[0].islower() and nxt[0].isalpha():
        lw: str = m.group(1)
        rm = _RIGHT_WORD_RE.match(nxt)
        right = rm.group(0) if rm else ""
        joined = lw + right
        hyphenated = f"{lw}-{right}"
        l_known = lw in words
        r_known = right in words
        prefix = lw.casefold() in COMPOUND_PREFIXES
        if len(lw) < _LEFT_HYPHEN_MIN:
            # hyphenation never leaves one letter before the break ("e-" / "mails", "X-" /
            # "ray", "3D-" / "printing"): the hyphen is part of the text
            return _Break("dash_kept", False, False, lw, right, hyphenated, joined)
        if joined in words:
            # Two words of four or more letters each ("waste-" / "water", "wave-" /
            # "length") are as likely an open compound as one word broken by hyphenation,
            # unless the right part is a suffix that never stands alone after a hyphen
            # ("genera-" / "tors", "steward-" / "ship").
            ambiguous = (prefix and r_known) or (
                l_known
                and r_known
                and min(len(lw), len(right)) >= _COMPOUND_PART_MIN
                and right.casefold() not in _SUFFIX_PARTS
            )
            alt = hyphenated if ambiguous else None
            return _Break("dictionary_joined", True, False, lw, right, joined, alt, ambiguous)
        if prefix:
            # "self-attention" and "micro-biome" (microbiome) look the same at a line end
            return _Break("compound_prefix", False, False, lw, right, hyphenated, joined, ambiguous=True)
        if l_known and r_known:
            return _Break("compound_words", False, False, lw, right, hyphenated, joined, ambiguous=True)
        return _Break("fallback_joined", True, False, lw, right, joined, hyphenated, ambiguous=True)
    capital = _capital_break(prev, nxt, words)
    if capital is not None:
        return capital
    if prev[-1] in _DASHES:
        lt = _LAST_TOKEN_RE.search(prev)
        token = lt.group(1) if lt else prev[-1]
        head = nxt.split(None, 1)[0]
        if len(token) == 1:
            # A free-standing dash (``Title -`` / ``pp. 1 -``) is followed by a space.
            return _SPACE_JOIN
        return _Break("dash_kept", False, False, token[:-1], head, token + head)
    return _SPACE_JOIN


def join_lines(texts: Sequence[str], words: WordList) -> JoinedText:
    """Join line texts with rule-based de-hyphenation; see the module docstring.

    Leading and trailing whitespace of every line is ignored. Empty lines contribute nothing.
    """
    out = ""
    segments: list[Segment] = []
    decisions: list[JoinDecision] = []
    for i, raw in enumerate(texts):
        lead = len(raw) - len(raw.lstrip())
        t = raw.strip()
        if not t:
            continue
        if not out:
            out = t
            segments.append(Segment(i, 0, len(t), lead))
            continue
        b = _decide(out, t, words)
        if b.drop_hyphen:
            out = out[:-1]
            last = segments[-1]
            segments[-1] = Segment(last.source, last.start, last.end - 1, last.src_start)
        if b.space:
            out += " "
        start = len(out)
        out += t
        segments.append(Segment(i, start, len(out), lead))
        if b.kind is not None:
            decisions.append(
                JoinDecision(
                    kind=b.kind,
                    rule_id=_rule(b.kind),
                    line=i,
                    offset=start,
                    left=b.left,
                    right=b.right,
                    result=b.result,
                    alternative=b.alternative,
                    ambiguous=b.ambiguous,
                )
            )
    return JoinedText(out, tuple(segments), tuple(decisions))
