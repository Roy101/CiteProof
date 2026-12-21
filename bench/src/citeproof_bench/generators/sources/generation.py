"""Pool generations: which source items a sourcing run asks for, and which it must leave out.

Pool generation 1 is the pool set of benchmark v1 (``bench/data/pools``). Generation 2 draws
**new** source items for the held-out test release of benchmark v2 (``bench/data/pools-v2``):

* other queries: other PMC subjects, other arXiv categories and submission years, later years
  of the humanities journals and open-access book prefixes, other DataCite subjects, other NIST
  years;
* other sampling ranks: every SHA-256 rank salt is prefixed with ``g2/``, so the DBLP strata
  and every ranked choice select other records;
* an exclusion of generation 1 by work identity (:class:`Exclusion`): a candidate whose work
  id, DOI, arXiv id, DBLP key, PMID or normalized title is already in a generation-1 pool, or
  that is related (preprint, published or extended version) to such a work, is skipped with
  the reason ``in pool generation 1``.

Generation 3 draws the source items of the held-out test release of benchmark v3
(``bench/data/pools-v3``) the same way: other queries and date windows again, rank salts
prefixed with ``g3/``, and an exclusion of **every** earlier generation (``--exclude`` names
each earlier pool folder: generations 1 and 2).

A generation changes only what is asked for; the pool builders, the field mapping and the
pool format are the same.
"""

from __future__ import annotations

import pathlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final

from citeproof_bench.generators.text import title_key
from citeproof_bench.pools import PoolWork, load_works

__all__ = ["GENERATIONS", "Exclusion", "Generation", "generation", "identity_keys"]

#: Titles shorter than this many tokens are not used as an identity key on their own
#: ("Introduction", "Preface"): they name many different works.
MIN_TITLE_TOKENS: Final = 3


def identity_keys(work: PoolWork) -> set[str]:
    """Every identity key of a pool work: work id, identifiers, normalized title, relations."""
    keys = {work.work_id}
    for scheme, value in work.identifiers.items():
        if scheme in ("doi", "arxiv", "dblp", "pmid", "rfc"):
            keys.add(f"{scheme}:{value.lower()}")
    f = work.fields
    if f.doi:
        keys.add(f"doi:{f.doi.lower()}")
    if f.arxiv:
        keys.add(f"arxiv:{f.arxiv.lower()}")
    if f.pmid:
        keys.add(f"pmid:{f.pmid}")
    tk = title_key(f.title or "")
    if len(tk.split()) >= MIN_TITLE_TOKENS:
        keys.add(f"title:{tk}")
    for r in work.relations:
        keys.add(r.work_id)
    return keys


@dataclass
class Exclusion:
    """Identity keys of earlier pool generations; a work touching one of them is left out."""

    keys: set[str] = field(default_factory=set)
    label: str = "in pool generation 1"

    @classmethod
    def from_pools(cls, *genuine_dirs: pathlib.Path) -> Exclusion:
        """The identities of the pool works in ``genuine_dirs`` (one ``genuine`` folder per
        earlier generation)."""
        out = cls()
        for genuine_dir in genuine_dirs:
            for w in load_works(sorted(genuine_dir.glob("*.jsonl"))):
                out.keys |= identity_keys(w)
        if len(genuine_dirs) > 1:
            out.label = "in an earlier pool generation"
        return out

    def hits(self, work: PoolWork) -> bool:
        return bool(self.keys & identity_keys(work))

    def hits_any(self, values: Iterable[str]) -> bool:
        return any(v in self.keys for v in values)


@dataclass(frozen=True)
class Generation:
    """The queries, quotas and rank salts of one pool generation."""

    number: int
    pmc_queries: tuple[str, ...]
    physics_queries: tuple[str, ...]
    collaboration_query: str
    humanities_years: tuple[int, int]
    book_years: tuple[int, int]
    non_english_queries: tuple[tuple[str, str, str], ...]
    non_english_years: tuple[int, int]
    datacite_queries: tuple[tuple[str, str, int], ...]
    rfc_years: tuple[int, int]
    nist_years: tuple[int, int]
    #: Multiplier of every quota of the pool builders and of the DBLP strata.
    scale: float = 1.0
    #: Multiplier of the DBLP pass-1 keep fractions (more candidates after the exclusion).
    dblp_fraction_factor: float = 1.0

    def salt(self, s: str) -> str:
        """The rank salt ``s`` of this generation (generation 1 keeps the original salts)."""
        return s if self.number == 1 else f"g{self.number}/{s}"

    def quota(self, n: int) -> int:
        return n if self.number == 1 else round(n * self.scale)


GENERATION_1: Final = Generation(
    number=1,
    pmc_queries=(
        "cardiology",
        "oncology",
        "infectious disease",
        "neuroscience",
        "epidemiology",
        "genetics",
        "public health",
        "immunology",
        "pharmacology",
        "pediatrics",
    ),
    physics_queries=(
        "cat:hep-ph AND submittedDate:[201401010000 TO 201412312359]",
        "cat:hep-th AND submittedDate:[201201010000 TO 201212312359]",
        "cat:cond-mat.str-el AND submittedDate:[201501010000 TO 201512312359]",
        "cat:astro-ph.GA AND submittedDate:[201601010000 TO 201612312359]",
        "cat:quant-ph AND submittedDate:[201301010000 TO 201312312359]",
        "cat:gr-qc AND submittedDate:[201701010000 TO 201712312359]",
        "cat:math.AP AND submittedDate:[201401010000 TO 201412312359]",
        "cat:math.CO AND submittedDate:[201601010000 TO 201612312359]",
        "cat:physics.optics AND submittedDate:[201501010000 TO 201512312359]",
        "cat:nucl-th AND submittedDate:[201801010000 TO 201812312359]",
    ),
    collaboration_query='au:"ATLAS Collaboration" AND submittedDate:[201601010000 TO 201612312359]',
    humanities_years=(2016, 2022),
    book_years=(2012, 2022),
    non_english_queries=(
        ("10.1590", "historia literatura", "es"),
        ("10.4000", "histoire philosophie", "fr"),
    ),
    non_english_years=(2010, 2020),
    datacite_queries=(
        ("types.resourceTypeGeneral:Dissertation AND subjects.subject:History", "humanities", 12),
        ("types.resourceTypeGeneral:Software AND publicationYear:[2016 TO 2022]", "cs", 12),
        ("types.resourceTypeGeneral:Dataset AND subjects.subject:Medicine", "biomed", 10),
        ("types.resourceTypeGeneral:Report AND subjects.subject:Physics", "physics", 6),
    ),
    rfc_years=(2000, 2022),
    nist_years=(2012, 2022),
)

GENERATION_2: Final = Generation(
    number=2,
    pmc_queries=(
        "dermatology",
        "nephrology",
        "psychiatry",
        "endocrinology",
        "gastroenterology",
        "ophthalmology",
        "rheumatology",
        "nutrition",
        "obstetrics",
        "radiology",
    ),
    physics_queries=(
        "cat:hep-ex AND submittedDate:[201501010000 TO 201512312359]",
        "cat:astro-ph.CO AND submittedDate:[201301010000 TO 201312312359]",
        "cat:cond-mat.mtrl-sci AND submittedDate:[201701010000 TO 201712312359]",
        "cat:math.NT AND submittedDate:[201501010000 TO 201512312359]",
        "cat:math.PR AND submittedDate:[201301010000 TO 201312312359]",
        "cat:physics.flu-dyn AND submittedDate:[201601010000 TO 201612312359]",
        "cat:nucl-ex AND submittedDate:[201401010000 TO 201412312359]",
        "cat:cond-mat.stat-mech AND submittedDate:[201201010000 TO 201212312359]",
        "cat:astro-ph.SR AND submittedDate:[201801010000 TO 201812312359]",
        "cat:quant-ph AND submittedDate:[201901010000 TO 201912312359]",
    ),
    collaboration_query='au:"CMS Collaboration" AND submittedDate:[201701010000 TO 201712312359]',
    humanities_years=(2023, 2025),
    book_years=(2023, 2025),
    non_english_queries=(
        ("10.1590", "poesia romance", "es"),
        ("10.4000", "litterature histoire", "fr"),
    ),
    non_english_years=(2021, 2025),
    datacite_queries=(
        ("types.resourceTypeGeneral:Dissertation AND subjects.subject:Philosophy", "humanities", 12),
        ("types.resourceTypeGeneral:Software AND publicationYear:[2023 TO 2025]", "cs", 12),
        ("types.resourceTypeGeneral:Dataset AND subjects.subject:Biology", "biomed", 10),
        ("types.resourceTypeGeneral:Report AND subjects.subject:Astronomy", "physics", 6),
    ),
    rfc_years=(2000, 2025),
    nist_years=(2005, 2011),
    scale=1.15,
    dblp_fraction_factor=3.0,
)

GENERATION_3: Final = Generation(
    number=3,
    pmc_queries=(
        "urology",
        "hematology",
        "geriatrics",
        "anesthesiology",
        "otolaryngology",
        "dentistry",
        "toxicology",
        "microbiology",
        "orthopedics",
        "sports medicine",
    ),
    physics_queries=(
        "cat:hep-lat AND submittedDate:[201601010000 TO 201612312359]",
        "cat:astro-ph.HE AND submittedDate:[201401010000 TO 201412312359]",
        "cat:cond-mat.supr-con AND submittedDate:[201501010000 TO 201512312359]",
        "cat:math.DG AND submittedDate:[201701010000 TO 201712312359]",
        "cat:math.CA AND submittedDate:[201801010000 TO 201812312359]",
        "cat:physics.atom-ph AND submittedDate:[201301010000 TO 201312312359]",
        "cat:physics.plasm-ph AND submittedDate:[201901010000 TO 201912312359]",
        "cat:cond-mat.soft AND submittedDate:[201401010000 TO 201412312359]",
        "cat:astro-ph.EP AND submittedDate:[201601010000 TO 201612312359]",
        "cat:nlin.CD AND submittedDate:[201501010000 TO 201512312359]",
    ),
    collaboration_query='au:"LHCb Collaboration" AND submittedDate:[201801010000 TO 201812312359]',
    humanities_years=(2020, 2022),
    book_years=(2019, 2022),
    non_english_queries=(
        ("10.1590", "teatro memoria", "es"),
        ("10.4000", "art societe", "fr"),
    ),
    non_english_years=(2005, 2009),
    datacite_queries=(
        ("types.resourceTypeGeneral:Dissertation AND subjects.subject:Linguistics", "humanities", 12),
        ("types.resourceTypeGeneral:Software AND publicationYear:[2010 TO 2015]", "cs", 12),
        ("types.resourceTypeGeneral:Dataset AND subjects.subject:Neuroscience", "biomed", 10),
        ("types.resourceTypeGeneral:Report AND subjects.subject:Geophysics", "physics", 6),
    ),
    rfc_years=(1995, 2025),
    nist_years=(2023, 2026),
    scale=1.15,
    dblp_fraction_factor=5.0,
)

GENERATIONS: Final[dict[int, Generation]] = {1: GENERATION_1, 2: GENERATION_2, 3: GENERATION_3}


def generation(number: int) -> Generation:
    if number not in GENERATIONS:
        raise ValueError(f"unknown pool generation {number}; expected one of {sorted(GENERATIONS)}")
    return GENERATIONS[number]
