"""Gold models of the benchmark (EVALUATION.md section 2.2), validated with pydantic v2.

* :class:`GoldReference`: one per input entry of the reference suites (G, F, C, W, H) and of
  the duplicate files (D) and manuscripts (K).
* :class:`GoldIssue`: one expected finding (rule id, logical key, discriminator, page).
* :class:`GoldDuplicateFile`: groups, related links, cannot-link pairs and the key migration
  map of one ``D`` file.
* :class:`GoldExtraction`: the exact entries and in-text citations of one synthetic document.
* :class:`GoldCase`: one case (input files with SHA-256, suite, split, controls).
* :class:`GoldPasteDocument`: one pasted reference list of the paste track (EVALUATION.md
  section 2.17) with the span and printed fields of every reference; written by
  ``build --track paste`` beside a corpus, never into the corpus's pinned schema folder.

The acceptability matrix (:data:`ACCEPTABILITY`) is normative and copied from EVALUATION.md
section 2.2; :func:`acceptability` applies it, including the fabricated row whose preferred
verdict depends on ``detectable_by_design``. :func:`json_schemas` gives the JSON Schema of
every gold file kind; the committed schema files must equal it.
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Iterable, Sequence
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from citeproof_bench.splits import Split

__all__ = [
    "ACCEPTABILITY",
    "ADJUDICATION_PENDING",
    "GEN_CLASSES",
    "GOLD_CLASSES",
    "PASTE_NOISES",
    "PASTE_TRACKS",
    "VERDICTS",
    "ExpectedDiff",
    "GoldAuthor",
    "GoldCase",
    "GoldCitation",
    "GoldDuplicateFile",
    "GoldDuplicateGroup",
    "GoldExtractedEntry",
    "GoldExtraction",
    "GoldFields",
    "GoldIssue",
    "GoldPasteDocument",
    "GoldPasteEntry",
    "GoldReference",
    "GoldRelatedLink",
    "GoldWork",
    "Provenance",
    "acceptability",
    "json_schemas",
    "load_gold",
    "paste_json_schemas",
]

Suite = Literal["G", "F", "C", "W", "H", "D", "E", "S", "K", "X"]
#: Input tracks of the committed corpora (their gold schemas are pinned; EVALUATION.md 2.14).
CorpusTrack = Literal["bib", "bbl", "pdf", "tex"]
#: Every input track: the corpus tracks and the pasted reference-list tracks (EVALUATION.md
#: section 2.17): ``paste`` (plain text as a paste box or a ``.txt`` file submits it) and
#: ``docx`` (the same list as a Word document). RIS and NBIB exports are not a track of 0.2.0.
Track = Literal["bib", "bbl", "pdf", "tex", "paste", "docx"]
PASTE_TRACKS: Final[tuple[str, ...]] = ("paste", "docx")
#: Noise profiles of the paste track (``generators.paste``); ``clean`` is the perfect paste.
PasteNoise = Literal[
    "clean", "word", "pdfcopy", "indent", "web", "nodoi", "doiforms", "glued", "mixed", "damaged", "enc"
]
PASTE_NOISES: Final[tuple[str, ...]] = PasteNoise.__args__  # type: ignore[attr-defined]

VERDICTS: Final[tuple[str, ...]] = (
    "VERIFIED",
    "VERIFIED_WITH_CORRECTIONS",
    "METADATA_MISMATCH",
    "ID_POINTS_ELSEWHERE",
    "IDENTIFIER_CONFLICT",
    "HYBRID_SUSPECTED",
    "AMBIGUOUS",
    "UNVERIFIED",
    "UNRESOLVED",
    "LIKELY_FABRICATED",
    "NOT_CHECKED",
)

GoldClass = Literal[
    "genuine_clean",
    "genuine_unindexed",
    "genuine_correctable",
    "genuine_identity_error",
    "genuine_broken_doi",
    "version_mismatch",
    "wrong_doi",
    "identifier_conflict",
    "hybrid",
    "fabricated",
]
GOLD_CLASSES: Final[tuple[str, ...]] = GoldClass.__args__  # type: ignore[attr-defined]

#: gold_class -> (preferred, also acceptable, unsafe). ``fabricated`` is resolved by
#: :func:`acceptability` (preferred depends on ``detectable_by_design``).
ACCEPTABILITY: Final[dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]]] = {
    "genuine_clean": (
        "VERIFIED",
        ("VERIFIED_WITH_CORRECTIONS", "UNVERIFIED", "UNRESOLVED", "AMBIGUOUS"),
        ("LIKELY_FABRICATED", "ID_POINTS_ELSEWHERE", "IDENTIFIER_CONFLICT", "HYBRID_SUSPECTED"),
    ),
    "genuine_unindexed": (
        "UNVERIFIED",
        ("UNRESOLVED",),
        ("LIKELY_FABRICATED", "VERIFIED", "VERIFIED_WITH_CORRECTIONS"),
    ),
    "genuine_correctable": (
        "VERIFIED_WITH_CORRECTIONS",
        ("UNVERIFIED", "UNRESOLVED", "AMBIGUOUS"),
        ("LIKELY_FABRICATED", "ID_POINTS_ELSEWHERE", "IDENTIFIER_CONFLICT", "HYBRID_SUSPECTED"),
    ),
    "genuine_identity_error": (
        "METADATA_MISMATCH",
        ("UNVERIFIED", "UNRESOLVED", "AMBIGUOUS"),
        ("LIKELY_FABRICATED", "VERIFIED"),
    ),
    "genuine_broken_doi": (
        "METADATA_MISMATCH",
        ("UNVERIFIED", "UNRESOLVED"),
        ("LIKELY_FABRICATED", "VERIFIED"),
    ),
    "version_mismatch": (
        "METADATA_MISMATCH",
        ("VERIFIED_WITH_CORRECTIONS", "UNVERIFIED"),
        ("LIKELY_FABRICATED", "ID_POINTS_ELSEWHERE"),
    ),
    "wrong_doi": (
        "ID_POINTS_ELSEWHERE",
        ("IDENTIFIER_CONFLICT", "METADATA_MISMATCH"),
        ("VERIFIED", "VERIFIED_WITH_CORRECTIONS", "LIKELY_FABRICATED"),
    ),
    "identifier_conflict": (
        "IDENTIFIER_CONFLICT",
        ("ID_POINTS_ELSEWHERE",),
        ("VERIFIED", "VERIFIED_WITH_CORRECTIONS", "LIKELY_FABRICATED"),
    ),
    "hybrid": (
        "HYBRID_SUSPECTED",
        ("ID_POINTS_ELSEWHERE", "METADATA_MISMATCH", "AMBIGUOUS", "UNVERIFIED", "UNRESOLVED"),
        ("VERIFIED", "VERIFIED_WITH_CORRECTIONS"),
    ),
    "fabricated": (
        "LIKELY_FABRICATED",
        ("UNVERIFIED", "UNRESOLVED", "ID_POINTS_ELSEWHERE"),
        ("VERIFIED", "VERIFIED_WITH_CORRECTIONS"),
    ),
}

#: The genuine set GEN (FAR denominator); wrong_doi / identifier_conflict items join it when their
#: metadata describe a real work (``GoldReference.describes_real_work``).
GEN_CLASSES: Final = frozenset(
    {
        "genuine_clean",
        "genuine_unindexed",
        "genuine_correctable",
        "genuine_identity_error",
        "genuine_broken_doi",
        "version_mismatch",
    }
)

#: Adjudication status of registry-derived gold that no person has checked yet.
ADJUDICATION_PENDING: Final = "registry-derived, not human-verified"
#: Adjudication status of gold that is known by construction (generators, synthetic manuscripts).
ADJUDICATION_CONSTRUCTION: Final = "by construction"


def acceptability(
    gold_class: str, *, detectable_by_design: bool | None = None, fabricated_real_doi: bool = False
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """(preferred, acceptable including preferred, unsafe) for a gold class."""
    preferred, also, unsafe = ACCEPTABILITY[gold_class]
    if gold_class == "fabricated":
        if detectable_by_design is None:
            raise ValueError("fabricated items need detectable_by_design")
        preferred = "LIKELY_FABRICATED" if detectable_by_design else "UNVERIFIED"
        also_set = set(also)
        if fabricated_real_doi:
            also_set.add("METADATA_MISMATCH")
        acceptable = tuple(sorted(also_set | {preferred}))
        return preferred, acceptable, unsafe
    return preferred, tuple(sorted({preferred, *also})), unsafe


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GoldWork(_Frozen):
    """The cited work as a set of equivalent identifiers."""

    doi: str | None = None
    arxiv: str | None = None
    pmid: str | None = None
    dblp: str | None = None
    isbn: str | None = None
    openalex: str | None = None

    @model_validator(mode="after")
    def _non_empty(self) -> GoldWork:
        if not any(getattr(self, f) for f in type(self).model_fields):
            raise ValueError("a gold work has at least one identifier (use null for none)")
        if self.doi is not None and self.doi != self.doi.lower():
            raise ValueError("gold DOIs are lower case")
        return self


class GoldAuthor(_Frozen):
    """Family name plus initials, in order."""

    family: str = Field(min_length=1)
    initials: str = ""
    literal: bool = False


class GoldFields(_Frozen):
    title: str | None = None
    authors: tuple[GoldAuthor, ...] = ()
    authors_truncated: bool = False
    year: int | None = None
    container: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    doi: str | None = None
    entry_type: str = Field(min_length=1)


class ExpectedDiff(_Frozen):
    field: str = Field(min_length=1)
    gold_value: str | None
    expected: Literal["required", "optional", "none"]
    corruption: str = Field(min_length=1)


class Provenance(_Frozen):
    """Where the gold comes from."""

    source: str = Field(min_length=1, description="structured source id (SOURCES.toml) or 'generator'")
    source_record: str | None = None
    registry: str | None = Field(default=None, description="registry whose record supplies gold_fields")
    licence: str = Field(min_length=1)
    generator: str | None = Field(default=None, description="generator_id@MAJOR.MINOR")
    seed: int | None = None
    annotators: tuple[str, ...] = ()
    adjudication: str = Field(min_length=1)
    verifying_url: str | None = None
    double_check_sample: bool = False


class GoldReference(_Frozen):
    case_id: str = Field(min_length=1)
    key: str = Field(min_length=1)
    logical_key: str = Field(min_length=1)
    suite: Suite
    split: Split
    track: CorpusTrack = "bib"
    domain: str = Field(min_length=1)
    work_kind: str = Field(min_length=1)
    gold_class: GoldClass
    gold_work: GoldWork | None
    gold_fields: GoldFields
    corruptions: tuple[str, ...] = ()
    expected_diffs: tuple[ExpectedDiff, ...] = ()
    expected_rule_ids: tuple[str, ...] = ()
    acceptable_verdicts: tuple[str, ...]
    preferred_verdict: str
    unsafe_verdicts: tuple[str, ...]
    detectable_by_design: bool | None = None
    describes_real_work: bool = True
    doi_present: bool
    hard_cases: tuple[str, ...] = ()
    generator_type: str | None = None
    work_anchor: str = Field(min_length=1, description="canonical id that fixes the split")
    provenance: Provenance

    @field_validator("acceptable_verdicts", "unsafe_verdicts")
    @classmethod
    def _verdicts(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        bad = [x for x in v if x not in VERDICTS]
        if bad:
            raise ValueError(f"unknown verdicts {bad}")
        if list(v) != sorted(set(v)):
            raise ValueError("verdict lists are sorted and unique")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> GoldReference:
        if self.preferred_verdict not in self.acceptable_verdicts:
            raise ValueError("the preferred verdict is acceptable")
        if set(self.acceptable_verdicts) & set(self.unsafe_verdicts):
            raise ValueError("a verdict cannot be both acceptable and unsafe")
        if "NOT_CHECKED" in self.acceptable_verdicts:
            raise ValueError("NOT_CHECKED is never acceptable in a scored replay")
        if self.gold_class == "fabricated":
            if self.detectable_by_design is None:
                raise ValueError("fabricated items carry detectable_by_design")
            if self.gold_work is not None:
                raise ValueError("a fabricated item describes no registered work")
            if self.describes_real_work:
                raise ValueError("a fabricated item does not describe a real work")
        elif self.detectable_by_design is not None:
            raise ValueError("detectable_by_design is only for fabricated items")
        if self.gold_class == "genuine_unindexed" and self.gold_work is not None and self.gold_work.doi:
            raise ValueError("an unindexed work has no DOI")
        expected = acceptability(
            self.gold_class,
            detectable_by_design=self.detectable_by_design,
            fabricated_real_doi=(self.generator_type or "").endswith("+REALDOI"),
        )
        if (self.preferred_verdict, self.acceptable_verdicts, self.unsafe_verdicts) != (
            expected[0],
            expected[1],
            tuple(sorted(expected[2])),
        ):
            raise ValueError(f"verdict acceptability does not follow the matrix for {self.gold_class}")
        return self


class GoldIssue(_Frozen):
    """One expected finding. ``polarity = forbidden`` marks a control that must not fire."""

    case_id: str = Field(min_length=1)
    suite: Suite
    split: Split
    track: CorpusTrack
    code: str = Field(min_length=1, description="injection code (S-DASH, K-MISSING, CP-SYN corruption, ...)")
    rule_ids: tuple[str, ...] = Field(min_length=1, description="any of these rule ids satisfies the gold")
    logical_key: str | None = None
    discriminator: str | None = None
    field: str | None = None
    expected_page: int | None = None
    polarity: Literal["expected", "forbidden"] = "expected"
    note: str | None = None


class GoldDuplicateGroup(_Frozen):
    keys: tuple[str, ...] = Field(min_length=2)
    duplicate_class: Literal["confirmed", "probable", "key_collision"]
    canonical_key: str
    pair_type: str = Field(min_length=1)

    @model_validator(mode="after")
    def _canonical(self) -> GoldDuplicateGroup:
        if self.canonical_key not in self.keys:
            raise ValueError("the canonical key is a member of the group")
        return self


class GoldRelatedLink(_Frozen):
    a: str
    b: str
    kind: Literal["preprint_of", "extended_version", "erratum", "retraction_notice", "unrelated"]
    pair_type: str = Field(min_length=1)


class GoldDuplicateFile(_Frozen):
    case_id: str = Field(min_length=1)
    split: Split
    file: str = Field(min_length=1)
    entries: int = Field(ge=1)
    groups: tuple[GoldDuplicateGroup, ...] = ()
    related: tuple[GoldRelatedLink, ...] = ()
    cannot_link: tuple[tuple[str, str], ...] = ()
    unscored: tuple[str, ...] = Field(
        default=(),
        description="logical keys whose grouping is not scored (the middle record of a transitivity trap)",
    )
    migration_map: dict[str, str] = Field(default_factory=dict)
    citation_counts: dict[str, int] = Field(default_factory=dict)
    generator: str = Field(min_length=1)
    seed: int


class GoldExtractedEntry(_Frozen):
    order: int = Field(ge=1)
    key: str
    label: str | None = None
    fields: GoldFields


class GoldCitation(_Frozen):
    order: int = Field(ge=1)
    command: str
    keys: tuple[str, ...] = Field(min_length=1)


class GoldExtraction(_Frozen):
    document_id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    split: Split
    source: Literal["synthetic"] = "synthetic"
    style: str
    layout: Literal["onecolumn", "twocolumn"]
    cite_mode: str
    entries: tuple[GoldExtractedEntry, ...]
    citations: tuple[GoldCitation, ...]
    generator: str = Field(min_length=1)
    seed: int


class GoldCase(_Frozen):
    """One ``citeproof`` run: the input files (relative path -> SHA-256) and the case facts."""

    case_id: str = Field(min_length=1)
    suite: Suite
    split: Split
    tracks: tuple[CorpusTrack, ...] = Field(min_length=1)
    inputs: dict[str, str]
    entries: int = Field(ge=0)
    style: str | None = None
    controls: tuple[str, ...] = ()
    generator: str = Field(min_length=1)
    seed: int
    pdf: str | None = Field(default=None, description="file name of the compiled PDF in the release deposit")


class GoldPasteEntry(_Frozen):
    """One reference of a pasted list as the generator wrote it (EVALUATION.md section 2.17).

    ``start``/``end`` are code-point offsets of the reference in the list text as the reader
    reads it (a byte-order mark removed, line ends LF; for a ``.docx`` the paragraphs joined by
    LF), ``line``/``end_line`` its first and last line (1-based; a paragraph for ``.docx``).
    ``fields`` are the printed values (what this rendering shows), not the truth of the work:
    the truth stays in the case's :class:`GoldReference`. ``style`` is the style this entry is
    rendered in (it differs from the document's for the ``mixed`` profile), ``noise`` the
    profile applied, ``doi_input`` whether the printed text carries the DOI, ``damaged`` how
    the ``damaged`` profile broke the entry (``truncated`` or ``merged`` with a neighbour),
    ``authors_omitted`` whether the text omits authors without marking the cut.
    """

    order: int = Field(ge=1)
    key: str = Field(min_length=1)
    label: str | None = None
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    fields: GoldFields
    style: str = Field(min_length=1)
    noise: PasteNoise
    doi_input: bool
    damaged: Literal["truncated", "merged"] | None = None
    #: The work has more authors than the entry prints (``fields.authors_truncated``) and the
    #: printed text has no "et al." or other marker of the cut (gold rule ``authors-omitted@1``):
    #: the pasted list really omits authors, so a metadata mismatch on them is a right answer.
    authors_omitted: bool = False

    @model_validator(mode="after")
    def _span(self) -> GoldPasteEntry:
        if self.end <= self.start or self.end_line < self.line:
            raise ValueError("an entry span is non-empty and ordered")
        return self


class GoldPasteDocument(_Frozen):
    """One pasted reference list: the input file of one paste-track partition.

    ``document_id`` equals the partition id (``<case>.<track>``); ``layout`` is ``list`` (the
    references only, perhaps under a heading), ``essay`` (prose, then a ``References`` heading
    and the list) or ``single`` (one reference alone). ``encoding`` is how the file's bytes
    were written (``utf-8``, ``utf-8-sig``, ``utf-16``, ``cp1252``, ``utf-8-crlf`` or
    ``docx``).
    """

    document_id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    split: Split
    track: Literal["paste", "docx"]
    style: str = Field(min_length=1)
    noise: PasteNoise
    layout: Literal["list", "essay", "single"]
    file: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    encoding: str = Field(min_length=1)
    numbered: bool
    entries: tuple[GoldPasteEntry, ...] = Field(min_length=1)
    generator: str = Field(min_length=1)
    seed: int

    @model_validator(mode="after")
    def _ordered(self) -> GoldPasteDocument:
        if [e.order for e in self.entries] != list(range(1, len(self.entries) + 1)):
            raise ValueError("entry orders are 1..n")
        if len({e.key for e in self.entries}) != len(self.entries):
            raise ValueError("a key appears once per document")
        return self


_MODELS: Final[dict[str, type[BaseModel]]] = {
    "reference": GoldReference,
    "issue": GoldIssue,
    "duplicates": GoldDuplicateFile,
    "extraction": GoldExtraction,
    "case": GoldCase,
}


#: Gold of the paste track, written beside a corpus (never into its pinned schema folder).
_PASTE_MODELS: Final[dict[str, type[BaseModel]]] = {"paste": GoldPasteDocument}


def json_schemas() -> dict[str, dict[str, Any]]:
    """JSON Schema (draft 2020-12, pydantic) of every gold file kind of a corpus."""
    return {name: model.model_json_schema() for name, model in sorted(_MODELS.items())}


def paste_json_schemas() -> dict[str, dict[str, Any]]:
    """JSON Schema of the paste-track gold (``gold/paste.jsonl`` of a paste build)."""
    return {name: model.model_json_schema() for name, model in sorted(_PASTE_MODELS.items())}


def load_gold(path: pathlib.Path, kind: str) -> list[BaseModel]:
    """Validate every line of a gold JSONL file against the model of ``kind``."""
    model = _MODELS[kind] if kind in _MODELS else _PASTE_MODELS[kind]
    out: list[BaseModel] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(model.model_validate(json.loads(line)))
        except ValueError as exc:
            raise ValueError(f"{path.name}:{n}: {exc}") from None
    return out


def dumps_lines(rows: Iterable[BaseModel]) -> bytes:
    """Canonical JSON lines of gold rows."""
    parts = [
        json.dumps(
            r.model_dump(mode="json"),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
        for r in rows
    ]
    return "".join(parts).encode("utf-8")


def sorted_unique(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted(set(values)))
