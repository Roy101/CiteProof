# ruff: noqa: RUF001, E501
"""House-styles set: reference strings rendered by hand-written rules in about forty house and
journal styles that the list grammars do not name (Nature, Science, Cell, PNAS, AMA, NLM, ACS,
RSC, APS, IOP, MNRAS, Oxford, MHRA, DIN 1505, ISO 690, ASA, CSE, LNCS, Elsevier numbered, Taylor
& Francis, Wiley, BibTeX plain, alpha and abbrvnat, APSA) and in damaged or unusual shapes (typing
slips, names glued together, mixed languages, Vancouver with et al., humanities books with
editions, reprints, reports and theses).

``python -m citeproof_bench.devtools.house_styles --out DIR [--seed N ...] [--per-style N]``
(no network, reader only)

Every work is made up and every DOI uses the test prefix ``10.9999``. Books and chapters are
mixed with articles, author lists hold group authors, name particles (von, van der, dos),
one-letter family prefixes (Ó Briain) and undotted initials, and titles end with part numerals,
volume notes and imprints. The gold of each string is what it prints: title, family names, year
and DOI. Reading and scoring are those of :mod:`citeproof_bench.stress` (``core_wrong``: read
``readable`` with title, authors, year or DOI asserted and wrong). Output: ``cells.json`` (one
cell per style, part ``house-styles``, noise ``line``, in the format of the stress set's cells)
and ``findings.jsonl``.

The set is held to T-P4 (``core_wrong`` <= 0.1% of the references read ``readable``, in every
style) and to the merged and silent-DOI counts; unreadable counts are reported only, as several
styles print no article title or are outside the list grammars by design. A fix found through
this set gets a regression test written from the general rule with its own strings, never from
a string of the set. The default seeds are development data; a new seed measures the reader on
lists it has not been developed on. Deterministic (seeded).
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

GIVEN = [
    "Klara",
    "Pablo",
    "Hiro",
    "Laura T.",
    "Rafael",
    "Anna",
    "Owen",
    "Fatima",
    "Jean-Luc",
    "Mei",
    "Tomasz",
    "Ingrid",
    "Kwame",
    "Sofía",
    "Dmitri",
    "Aiko",
    "Ruth",
    "Emeka",
    "Lucía",
    "Henrik",
    "Priya",
    "Yusuf",
    "Margit",
    "Thanh",
    "Olu",
    "Beatriz",
    "Niamh",
    "Matthias",
    "Chloé",
    "Arvid",
]
FAMILY = [
    "Albrecht",
    "Moreno",
    "Sato",
    "Brennan",
    "Ochoa",
    "Lindqvist",
    "Pritchard",
    "Haddad",
    "van der Berg",
    "de la Fuente",
    "O'Connor",
    "Müller-Schmidt",
    "Nguyen",
    "Le",
    "Li",
    "Ng",
    "dos Santos",
    "Al-Farsi",
    "Kowalczyk",
    "MacLeod",
    "Okafor",
    "Ferreira",
    "Vasquez",
    "Ibrahim",
    "Kaur",
    "Björklund",
    "Dvořák",
    "Takahashi",
    "Mensah",
    "Rossi",
    "von Hagen",
    "Da Silva",
    "Ó Briain",
    "Abu Bakar",
    "Petrov",
    "Hughes",
    "Castellanos",
    "Ito",
    "Yilmaz",
    "Novak",
]
GROUPS = [
    "Lowland Hydrology Consortium",
    "Northern Sea Monitoring Group",
    "Working Group on Island Dialects",
    "Global Lichen Survey Collaborators",
]

TITLES = [
    "Sediment transport in braided river channels",
    "Thermal tolerance of intertidal limpets under repeated heat waves",
    "Phonological drift in isolated island dialects: evidence from three archipelagos",
    "Why do coastal wetlands store so much carbon?",
    "Grain boundary diffusion in sintered ceramics. II. Temperature dependence",
    "Spectral models of cool dwarf atmospheres. I",
    "Trade policy in the U.S. after 1945: a reassessment",
    "The 1918 influenza in rural parishes",
    "In search of lost rivers: mapping buried streams in old cities",
    "CO2 uptake by C4 grasses in semi-arid savannas",
    "Die Entwicklung der Flurnamen im Hochmittelalter",
    "La mémoire des crues dans les vallées alpines",
    "Notes on St. Petersburg printing houses, 1760-1800",
    "A note on the Journal of a Voyage to the Northern Isles",
    "Formula I and the economics of racing teams",
    "Groundwater recharge beneath irrigated orchards",
    "Measuring trust in local government, vol. 2 of a panel study",
    "Bayesian inference for sparse sensor networks",
    "Variation in vowel length among Frisian speakers",
    "On the stability of thin elastic shells",
    "Acoustic signatures of collapsing glacier caves",
    "Machine-readable registers and the 'quiet' archive",
    "Dr. Lindqvist's herbarium and the flora of Gotland",
    "Children's reading habits, 2001-2011",
    "Ecology of urban foxes: Part III, diet",
    "Estudio de la erosión costera en Galicia",
    "Proceedings of a forgotten synod: the acts of 1312",
    "Lignin degradation by white-rot fungi (Basidiomycota)",
    "Pp. 45-60 and other marginalia in early printed books",
    "Rates of soil formation on volcanic islands",
    "An improved estimator for ratio data",
    "Gender and authorship in Victorian periodicals",
    "Ice-sheet sensitivity to ocean warming. Part 1: Observations",
    "Tokenisation of medieval Latin charters",
    "Do bees prefer blue? A field experiment",
    "Mapping the 'third space' in museum education",
    "Low-cost spectroscopy for classroom use",
    "Kinship terms in Austronesian languages",
    "Sleep duration and academic performance in adolescents",
    "Fault-tolerant scheduling on heterogeneous clusters",
]
JOURNALS = [
    ("Journal of Fluvial Dynamics", "J. Fluv. Dyn."),
    ("Marine Ecology Letters", "Mar. Ecol. Lett."),
    ("Journal of Language Variation", "J. Lang. Var."),
    ("Annals of Applied Geomorphology", "Ann. Appl. Geomorphol."),
    ("Zeitschrift für Sprachwandel", "Z. Sprachwandel"),
    ("Revue d'histoire rurale", "Rev. Hist. Rur."),
    ("Proceedings of the Society for Lowland Studies B", "Proc. Soc. Lowl. Stud. B"),
    ("Acta Botanica Borealis", "Acta Bot. Bor."),
    ("Review of Quantitative Economics", "Rev. Quant. Econ."),
    ("Astrophysical Letters of the North", "Astrophys. Lett. North"),
    ("Studies in Book History", "Stud. Book Hist."),
    ("Journal of Adolescent Health Research", "J. Adolesc. Health Res."),
    ("Computing and Systems", "Comput. Syst."),
    ("Bulletin of the Museum Education Society", "Bull. Mus. Educ. Soc."),
]
PUBLISHERS = [
    ("Saur", "Munich"),
    ("Lowland University Press", "Leiden"),
    ("Harbour Books", "London"),
    ("Éditions du Lac", "Paris"),
    ("North Shore Press", "Boston"),
    ("Ediciones Ría", "Madrid"),
]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@dataclass
class Work:
    wid: str
    kind: str  # article | book | chapter
    authors: list[tuple[str, str]]  # (given, family); given "" = group author
    title: str
    year: int
    journal: str = ""
    abbrev: str = ""
    volume: str = ""
    issue: str = ""
    pages: str = ""
    doi: str | None = None
    publisher: str = ""
    place: str = ""
    edition: str = ""
    editors: list[tuple[str, str]] = field(default_factory=list)
    booktitle: str = ""
    month: int = 1


def make_works(rng: random.Random, n: int = 96) -> list[Work]:
    works: list[Work] = []
    for i in range(n):
        kind = "article" if i % 6 not in (4, 5) else ("book" if i % 6 == 4 else "chapter")
        na = [1, 2, 2, 3, 3, 4, 5, 7, 12][i % 9]
        fams = rng.sample(FAMILY, na)
        auth = [(rng.choice(GIVEN), f) for f in fams]
        if i % 13 == 7:
            auth.insert(min(2, len(auth)), ("", GROUPS[i % len(GROUPS)]))
        if i % 17 == 3:
            auth = [("", GROUPS[(i // 17) % len(GROUPS)])]
        title = TITLES[i % len(TITLES)]
        if i >= len(TITLES):
            title = TITLES[(i * 7) % len(TITLES)]
        j = JOURNALS[i % len(JOURNALS)]
        vol = str(rng.randint(2, 140))
        iss = str(rng.randint(1, 12))
        p1 = rng.randint(1, 900)
        pages = f"{p1}-{p1 + rng.randint(4, 40)}"
        year = rng.randint(1968, 2025)
        doi = f"10.9999/syn.{year}.{i:04d}" if i % 3 != 2 else None
        w = Work(
            f"w{i:03d}", kind, auth, title, year, j[0], j[1], vol, iss, pages, doi, month=rng.randint(1, 12)
        )
        if kind != "article":
            pub = PUBLISHERS[i % len(PUBLISHERS)]
            w.publisher, w.place = pub
            w.edition = ["", "2nd", "3rd", "10th"][i % 4]
            w.volume = w.issue = ""
            if kind == "chapter":
                w.editors = [(rng.choice(GIVEN), rng.choice(FAMILY)) for _ in range(1 + i % 2)]
                w.booktitle = [
                    "Handbook of Coastal Change",
                    "Essays on Rural Memory",
                    "Readings in Applied Statistics",
                    "The Cambridge-like Companion to Lexicography",
                ][i % 4]
            else:
                w.pages = ""
        works.append(w)
    return works


# -- name helpers ---------------------------------------------------------------------------------


def initials(given: str, dots: bool = True, space: bool = True) -> str:
    parts = []
    for tok in given.replace(".", " ").split():
        if "-" in tok:
            sub = [s[0] for s in tok.split("-") if s]
            parts.append(("-".join(s + "." for s in sub)) if dots else "".join(sub))
        else:
            parts.append(tok[0] + ("." if dots else ""))
    return (" " if space and dots else "").join(parts)


def is_group(a: tuple[str, str]) -> bool:
    return a[0] == ""


def fam_init(a, dots=True, comma=True, space=True):
    if is_group(a):
        return a[1]
    return f"{a[1]}{',' if comma else ''} {initials(a[0], dots, space)}"


def init_fam(a, dots=True):
    if is_group(a):
        return a[1]
    return f"{initials(a[0], dots)} {a[1]}"


def full_inv(a):
    return a[1] if is_group(a) else f"{a[1]}, {a[0]}"


def full(a):
    return a[1] if is_group(a) else f"{a[0]} {a[1]}"


def join(names, sep=", ", last=" and ", oxford=False):
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return names[0] + last + names[1]
    return sep.join(names[:-1]) + ((sep.rstrip() if oxford else "") + last) + names[-1]


def cut(auths, keep, limit):
    """(shown, et_al): the first ``keep`` when there are more than ``limit``."""
    if len(auths) > limit:
        return auths[:keep], True
    return auths, False


def gold_fams(auths):
    return [a[1] for a in auths]


def dash(pages, ch="–"):
    return pages.replace("-", ch)


def short_pages(pages):
    a, b = pages.split("-")
    if len(a) == len(b):
        i = 0
        while i < len(a) - 1 and a[i] == b[i]:
            i += 1
        return f"{a}-{b[i:]}"
    return pages


def ttl(t):  # title case for styles that capitalise words
    small = {
        "a",
        "an",
        "the",
        "of",
        "in",
        "on",
        "and",
        "by",
        "for",
        "to",
        "at",
        "from",
        "after",
        "der",
        "la",
        "de",
        "des",
        "les",
        "dans",
    }
    out = []
    for k, w in enumerate(t.split(" ")):
        if k and w.lower() in small:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out)


def end(t: str, ch: str = ".") -> str:
    return t if t[-1:] in "?!." else t + ch


# -- styles ---------------------------------------------------------------------------------------
# each returns (text, gold dict, numbered flag), or None when the style does not render the kind


def g(w, title, auths, year=True, doi=False, extra=None):
    d = {
        "title": title,
        "authors": gold_fams(auths),
        "year": w.year if year else None,
        "doi": w.doi if doi else None,
    }
    if extra:
        d.update(extra)
    return d


def s_nature(w, wd):
    a, etal = cut(w.authors, 5, 5)
    names = join([fam_init(x) for x in a], last=" & ") + (" et al." if etal else "")
    if w.kind == "article":
        t = f"{names} {end(w.title)} {w.journal} {w.volume}, {dash(w.pages)} ({w.year})."
    elif w.kind == "book":
        t = f"{names} {w.title} ({w.publisher}, {w.year})."
    else:
        return None
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, g(w, w.title, a, doi=wd)


def s_science(w, wd):
    a, etal = cut(w.authors, 1, 10)
    names = ", ".join(init_fam(x) for x in a) + (", et al." if etal else "")
    if w.kind != "article":
        return None
    t = f"{names}, {w.title}. {w.abbrev} {w.volume}, {dash(w.pages)} ({w.year})."
    if wd and w.doi:
        t = t[:-1] + f". doi:{w.doi}"
    return t, g(w, w.title, a, doi=wd)


def s_cell(w, wd):
    a, etal = cut(w.authors, 10, 10)
    names = join([fam_init(x) for x in a], last=", and ", sep=", ") + (", et al." if etal else "")
    if w.kind == "article":
        t = f"{names} ({w.year}). {end(w.title)} {w.journal} {w.volume}, {dash(w.pages)}."
    elif w.kind == "chapter":
        eds = join([init_fam(e) for e in w.editors], last=" and ")
        t = f"{names} ({w.year}). {end(w.title)} In {w.booktitle}, {eds}, ed{'s' if len(w.editors) > 1 else ''}. ({w.publisher}), pp. {dash(w.pages)}."
    else:
        t = f"{names} ({w.year}). {w.title} ({w.publisher})."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}."
    return t, g(w, w.title, a, doi=wd)


def s_pnas(w, wd):
    a, etal = cut(w.authors, 5, 5)
    names = ", ".join(init_fam(x, dots=False) for x in a) + (", et al." if etal else "")
    if w.kind != "article":
        return None
    t = f"{names}, {w.title}. {w.abbrev.replace('.', '')} {w.volume}, {dash(w.pages)} ({w.year})."
    return t, g(w, w.title, a)


def s_ama(w, wd):
    a, etal = cut(w.authors, 3, 6)
    names = ", ".join(fam_init(x, dots=False, comma=False, space=False).replace(" ", " ", 1) for x in a) + (
        ", et al" if etal else ""
    )
    if w.kind == "article":
        t = f"{names}. {end(w.title)} {w.abbrev.replace('.', '')}. {w.year};{w.volume}({w.issue}):{w.pages}."
        if wd and w.doi:
            t += f" doi:{w.doi}"
    elif w.kind == "book":
        t = f"{names}. {w.title}. {w.edition + ' ed. ' if w.edition else ''}{w.publisher}; {w.year}."
    else:
        eds = ", ".join(fam_init(e, dots=False, comma=False, space=False) for e in w.editors)
        t = f"{names}. {end(w.title)} In: {eds}, ed{'s' if len(w.editors) > 1 else ''}. {w.booktitle}. {w.publisher}; {w.year}:{w.pages}."
    return t, g(w, w.title, a, doi=wd and w.kind == "article")


def s_nlm(w, wd):
    a, etal = cut(w.authors, 6, 6)
    names = ", ".join(fam_init(x, dots=False, comma=False, space=False) for x in a) + (
        ", et al" if etal else ""
    )
    if w.kind != "article":
        return None
    t = f"{names}. {end(w.title)} {w.abbrev.replace('.', '')}. {w.year} {MONTHS[w.month - 1]};{w.volume}({w.issue}):{short_pages(w.pages)}."
    if wd and w.doi:
        t += f" doi: {w.doi}. PMID: {30000000 + int(w.wid[1:]) * 17}."
    return t, g(w, w.title, a, doi=wd)


def s_acs(w, wd):
    a, etal = cut(w.authors, 10, 10)
    names = "; ".join(fam_init(x) for x in a) + ("; et al." if etal else "")
    if w.kind == "article":
        t = f"{names} {end(w.title)} {w.abbrev} {w.year}, {w.volume} ({w.issue}), {dash(w.pages)}."
        if wd and w.doi:
            t += f" https://doi.org/{w.doi}."
    elif w.kind == "book":
        t = f"{names} {ttl(w.title)}, {w.edition + ' ed.; ' if w.edition else ''}{w.publisher}: {w.place}, {w.year}."
        return t, g(w, ttl(w.title), a)
    else:
        eds = "; ".join(fam_init(e) for e in w.editors)
        t = f"{names} {end(w.title)} In {ttl(w.booktitle)}; {eds}, Ed{'s' if len(w.editors) > 1 else ''}.; {w.publisher}: {w.place}, {w.year}; pp {dash(w.pages)}."
    return t, g(w, w.title, a, doi=wd and w.kind == "article")


def s_rsc(w, wd):  # no article title printed
    a, etal = cut(w.authors, 10, 10)
    names = join([init_fam(x) for x in a], last=" and ") + (" et al." if etal else "")
    if w.kind != "article":
        return None
    t = f"{names}, {w.abbrev}, {w.year}, {w.volume}, {w.pages.split('-')[0]}."
    return t, g(w, None, a)


def s_aps(w, wd):
    a, etal = cut(w.authors, 1, 9)
    names = (
        join([init_fam(x) for x in a], last=", and ", sep=", ") if not etal else init_fam(a[0]) + " et al."
    )
    if len(a) == 2 and not etal:
        names = join([init_fam(x) for x in a], last=" and ")
    if w.kind != "article":
        return None
    t = f"{names}, {w.title}, {w.abbrev} {w.volume}, {w.pages.split('-')[0]} ({w.year})."
    return t, g(w, w.title, a)


def s_iop(w, wd):
    a, etal = cut(w.authors, 3, 6)
    names = join([fam_init(x, comma=False, dots=False, space=False) for x in a], last=" and ") + (
        " et al" if etal else ""
    )
    if w.kind != "article":
        return None
    t = f"{names} {w.year} {w.title} {w.abbrev} {w.volume} {dash(short_pages(w.pages))}"
    if wd and w.doi:
        t += f" (https://doi.org/{w.doi})"
    return t, g(w, w.title, a, doi=wd)


def s_mnras(w, wd):
    a, etal = cut(w.authors, 3, 4)
    names = ", ".join(f"{x[1]} {initials(x[0])}" if not is_group(x) else x[1] for x in a) + (
        ", et al." if etal else ""
    )
    if w.kind != "article":
        return None
    t = f"{names}, {w.year}, {w.abbrev.replace(' ', '')}, {w.volume}, {w.pages.split('-')[0]}"
    return t, g(w, None, a)


def s_oxford(w, wd):
    a, etal = cut(w.authors, 3, 3)
    ns = [full_inv(a[0])] + [full(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else " and ") + (", et al." if etal else "")
    if w.kind == "article":
        t = f"{names}. ‘{w.title}’. {w.journal} {w.volume}, no. {w.issue} ({w.year}): {dash(short_pages(w.pages))}."
    elif w.kind == "book":
        t = f"{names}. {ttl(w.title)}. {w.place}: {w.publisher}, {w.year}."
        return t, g(w, ttl(w.title), a)
    else:
        eds = join([full(e) for e in w.editors])
        t = f"{names}. ‘{w.title}’. In {w.booktitle}, edited by {eds}, {dash(w.pages)}. {w.place}: {w.publisher}, {w.year}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}."
    return t, g(w, w.title, a, doi=wd)


def s_mhra(w, wd):
    a, etal = cut(w.authors, 3, 3)
    ns = [full(x) for x in a]
    names = join(ns) + (" and others" if etal else "")
    if w.kind == "article":
        t = f"{names}, ‘{w.title}’, {w.journal}, {w.volume} ({w.year}), {dash(short_pages(w.pages))}"
    elif w.kind == "book":
        ed = f", {w.edition} edn" if w.edition else ""
        t = f"{names}, {ttl(w.title)}{ed} ({w.place}: {w.publisher}, {w.year})"
        return t, g(w, ttl(w.title), a)
    else:
        eds = join([full(e) for e in w.editors])
        t = f"{names}, ‘{w.title}’, in {w.booktitle}, ed. by {eds} ({w.place}: {w.publisher}, {w.year}), pp. {dash(w.pages)}"
    if wd and w.doi:
        t += f" <https://doi.org/{w.doi}>"
    return t, g(w, w.title, a, doi=wd)


def s_din(w, wd):
    a, etal = cut(w.authors, 3, 3)
    names = " ; ".join(f"{x[1].upper()}, {x[0]}" if not is_group(x) else x[1] for x in a) + (
        " ; u. a." if etal else ""
    )
    if w.kind == "article":
        t = f"{names}: {w.title}. In: {w.journal} {w.volume} ({w.year}), Nr. {w.issue}, S. {dash(w.pages)}"
    elif w.kind == "book":
        ed = f" {w.edition[0]}. Aufl." if w.edition else ""
        t = f"{names}: {w.title}.{ed} {w.place} : {w.publisher}, {w.year}"
    else:
        eds = " ; ".join(f"{e[1].upper()}, {e[0]}" for e in w.editors)
        t = f"{names}: {w.title}. In: {eds} (Hrsg.): {w.booktitle}. {w.place} : {w.publisher}, {w.year}, S. {dash(w.pages)}"
    gold = g(w, w.title, a, doi=wd)
    if wd and w.doi:
        t += f". – DOI {w.doi}"
    return t, gold


def s_germ(w, wd):
    a, etal = cut(w.authors, 3, 3)
    names = "/".join(full_inv(x) for x in a) + (" et al." if etal else "")
    if w.kind == "article":
        t = f"{names} ({w.year}): {w.title}. In: {w.journal} {w.volume} ({w.issue}), {dash(w.pages)}."
    elif w.kind == "book":
        t = f"{names} ({w.year}): {w.title}. {w.place}: {w.publisher}."
    else:
        eds = "/".join(full_inv(e) for e in w.editors)
        t = f"{names} ({w.year}): {w.title}. In: {eds} (Hg.): {w.booktitle}. {w.place}: {w.publisher}, {dash(w.pages)}."
    return t, g(w, w.title, a)


def s_iso690fr(w, wd):
    a, etal = cut(w.authors, 3, 3)
    ns = [f"{x[1].upper()}, {x[0]}" if not is_group(x) else x[1].upper() for x in a]
    names = join(ns, last=" et ") + (" et al." if etal else "")
    if w.kind == "article":
        t = f"{names}. {w.title}. {w.journal}. {w.year}, vol. {w.volume}, n° {w.issue}, p. {w.pages}."
    elif w.kind == "book":
        ed = f" {w.edition[0]}e éd." if w.edition else ""
        t = f"{names}. {w.title}.{ed} {w.place} : {w.publisher}, {w.year}."
    else:
        return None
    if wd and w.doi:
        t += f" DOI {w.doi}."
    gold = g(w, w.title, a, doi=wd)
    gold["authors"] = [x[1].upper() if is_group(x) else x[1] for x in a]
    return t, gold


def s_apa_es(w, wd):
    a, _etal = cut(w.authors, 19, 20)
    ns = [fam_init(x) for x in a]
    names = join(ns, sep=", ", last=" y ", oxford=False) if len(ns) > 1 else ns[0]
    if w.kind == "article":
        t = f"{names} ({w.year}). {end(w.title)} {w.journal}, {w.volume}({w.issue}), {w.pages}."
    elif w.kind == "book":
        ed = f" ({w.edition[:-2]}.ª ed.)" if w.edition else ""
        t = f"{names} ({w.year}). {w.title}{ed}. {w.publisher}."
    else:
        eds = join([init_fam(e) for e in w.editors], last=" y ")
        t = f"{names} ({w.year}). {end(w.title)} En {eds} (Ed{'s' if len(w.editors) > 1 else ''}.), {w.booktitle} (pp. {w.pages}). {w.publisher}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, g(w, w.title, a, doi=wd)


def s_old(w, wd):  # older printed habit: roman volume, "pp.", "and" lists, no DOI
    roman = [
        "",
        "i",
        "ii",
        "iii",
        "iv",
        "v",
        "vi",
        "vii",
        "viii",
        "ix",
        "x",
        "xi",
        "xii",
        "xiii",
        "xiv",
        "xv",
        "xvi",
        "xvii",
        "xviii",
        "xix",
        "xx",
    ]
    a, etal = cut(w.authors, 3, 3)
    names = join([fam_init(x) for x in a]) + (" and others" if etal else "")
    if w.kind != "article":
        return None
    vol = roman[int(w.volume) % 20 or 1]
    t = f"{names}, {w.year}. {w.title}. {w.journal}, vol. {vol}, pp. {w.pages}."
    return t, g(w, w.title, a)


def s_asa(w, wd):
    a, _etal = cut(w.authors, 99, 99)
    ns = [full_inv(a[0])] + [full(x) for x in a[1:]]
    names = join(ns, last=", and ")
    if w.kind == "article":
        t = f"{names}. {w.year}. “{end(w.title)}” {w.journal} {w.volume}({w.issue}):{dash(short_pages(w.pages))}."
    elif w.kind == "book":
        t = f"{names}. {w.year}. {ttl(w.title)}. {w.place}: {w.publisher}."
        return t, g(w, ttl(w.title), a)
    else:
        eds = join([full(e) for e in w.editors])
        t = f"{names}. {w.year}. “{end(w.title)}” Pp. {dash(w.pages)} in {w.booktitle}, edited by {eds}. {w.place}: {w.publisher}."
    if wd and w.doi:
        t += f" doi:{w.doi}."
    return t, g(w, w.title, a, doi=wd)


def s_unified(w, wd):  # linguistics unified style sheet
    ns = [full_inv(w.authors[0])] + [full(x) for x in w.authors[1:]]
    names = join(ns, last=" & ")
    if w.kind == "article":
        t = f"{names}. {w.year}. {end(w.title)} {w.journal} {w.volume}({w.issue}). {dash(w.pages)}."
    elif w.kind == "book":
        t = f"{names}. {w.year}. {end(w.title)} {w.place}: {w.publisher}."
    else:
        eds = join([full(e) for e in w.editors], last=" & ")
        t = f"{names}. {w.year}. {end(w.title)} In {eds} (ed{'s' if len(w.editors) > 1 else ''}.), {w.booktitle}, {dash(w.pages)}. {w.place}: {w.publisher}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}."
    return t, g(w, w.title, w.authors, doi=wd)


def s_cse(w, wd):
    a, etal = cut(w.authors, 10, 10)
    names = ", ".join(fam_init(x, dots=False, comma=False, space=False) for x in a) + (
        ", et al" if etal else ""
    )
    if w.kind != "article":
        return None
    t = f"{names}. {w.year}. {end(w.title)} {w.abbrev.replace('.', '')}. {w.volume}({w.issue}):{dash(w.pages)}."
    if wd and w.doi:
        t += f" doi:{w.doi}."
    return t, g(w, w.title, a, doi=wd)


def s_ieee_q(w, wd):
    a, etal = cut(w.authors, 1, 6)
    names = (
        join([init_fam(x) for x in a], last=", and " if len(a) > 2 else " and ")
        if not etal
        else init_fam(a[0]) + " et al."
    )
    if w.kind == "article":
        t = f"{names}, “{w.title},” {w.abbrev}, vol. {w.volume}, no. {w.issue}, pp. {dash(w.pages)}, {MONTHS[w.month - 1]}. {w.year}"
    elif w.kind == "book":
        t = f"{names}, {ttl(w.title)}, {w.edition + ' ed. ' if w.edition else ''}{w.place}: {w.publisher}, {w.year}"
        t += "." if not (wd and w.doi) else ""
        return (t, g(w, ttl(w.title), a)) if not (wd and w.doi) else (t + ".", g(w, ttl(w.title), a))
    else:
        eds = join([init_fam(e) for e in w.editors])
        t = f"{names}, “{w.title},” in {w.booktitle}, {eds}, Ed{'s' if len(w.editors) > 1 else ''}. {w.place}: {w.publisher}, {w.year}, pp. {dash(w.pages)}"
    t += f", doi: {w.doi}." if wd and w.doi else "."
    return t, g(w, w.title, a, doi=wd)


def s_acm(w, wd):
    names = join([full(x) for x in w.authors], last=", and " if len(w.authors) > 2 else " and ")
    if w.kind != "article":
        return None
    t = f"{names}. {w.year}. {ttl(w.title)}. {w.abbrev} {w.volume}, {w.issue} ({MONTHS[w.month - 1]}. {w.year}), {dash(w.pages)}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, g(w, ttl(w.title), w.authors, doi=wd)


def s_lncs(w, wd):
    a, etal = cut(w.authors, 3, 4)
    names = ", ".join(fam_init(x) for x in a) + (", et al." if etal else "")
    if w.kind == "article":
        t = f"{names}: {w.title}. {w.abbrev} {w.volume}({w.issue}), {dash(w.pages)} ({w.year})"
    elif w.kind == "book":
        t = f"{names}: {ttl(w.title)}, {w.edition + ' edn. ' if w.edition else ''}{w.publisher}, {w.place} ({w.year})"
        return t, g(w, ttl(w.title), a)
    else:
        eds = ", ".join(fam_init(e) for e in w.editors)
        t = f"{names}: {w.title}. In: {eds} (ed{'s' if len(w.editors) > 1 else ''}.) {w.booktitle}, pp. {dash(w.pages)}. {w.publisher}, {w.place} ({w.year})"
    if wd and w.doi:
        t += f". https://doi.org/{w.doi}"
    return t, g(w, w.title, a, doi=wd)


def s_elsnum(w, wd):
    a, _etal = cut(w.authors, 99, 99)
    names = ", ".join(init_fam(x) for x in a)
    if w.kind != "article":
        return None
    t = f"{names}, {w.title}, {w.abbrev} {w.volume} ({w.year}) {dash(w.pages)}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}."
    return t, g(w, w.title, a, doi=wd)


def s_tf(w, wd):
    a, _etal = cut(w.authors, 99, 99)
    names = ", ".join(fam_init(x, dots=False, comma=False, space=False) for x in a)
    if w.kind != "article":
        return None
    t = f"{names}. {w.year}. {end(w.title)} {w.journal}. {w.volume}({w.issue}):{dash(w.pages)}."
    if wd and w.doi:
        t += f" doi:{w.doi}"
    return t, g(w, w.title, a, doi=wd)


def s_wiley(w, wd):  # no title
    a, _etal = cut(w.authors, 99, 99)
    names = ", ".join(init_fam(x) for x in a)
    if w.kind != "article":
        return None
    t = f"{names}, {w.abbrev} {w.year}, {w.volume}, {w.pages.split('-')[0]}."
    return t, g(w, None, a)


def s_bibplain(w, wd):
    names = join([full(x) for x in w.authors], sep=", ", last=", and " if len(w.authors) > 2 else " and ")
    if w.kind == "article":
        t = f"{names}. {end(w.title)} {w.journal}, {w.volume}({w.issue}):{dash(w.pages, '--')}, {w.year}."
    elif w.kind == "book":
        t = f"{names}. {ttl(w.title)}. {w.publisher}, {w.place}, {w.edition + ' edition, ' if w.edition else ''}{w.year}."
        return t, g(w, ttl(w.title), w.authors)
    else:
        eds = join([full(e) for e in w.editors])
        t = f"{names}. {end(w.title)} In {eds}, editor{'s' if len(w.editors) > 1 else ''}, {ttl(w.booktitle)}, pages {dash(w.pages, '--')}. {w.publisher}, {w.place}, {w.year}."
    return t, g(w, w.title, w.authors)


def s_abbrvnat(w, wd):
    names = join([init_fam(x) for x in w.authors], sep=", ", last=", and " if len(w.authors) > 2 else " and ")
    if w.kind != "article":
        return None
    t = f"{names}. {end(w.title)} {w.abbrev}, {w.volume}({w.issue}):{dash(w.pages, '--')}, {w.year}."
    if wd and w.doi:
        t += f" doi: {w.doi}."
    return t, g(w, w.title, w.authors, doi=wd)


def s_alpha(w, wd):
    fams = [x[1] for x in w.authors]
    lab = "".join(f.replace(" ", "")[0].upper() for f in fams[:3]) + str(w.year)[2:]
    names = join([full(x) for x in w.authors], sep=", ", last=", and " if len(w.authors) > 2 else " and ")
    if w.kind != "article":
        return None
    t = f"[{lab}] {names}. {end(w.title)} {w.journal}, {w.volume}({w.issue}):{dash(w.pages, '--')}, {w.year}."
    return t, g(w, w.title, w.authors)


def s_apsa(w, wd):
    ns = [full_inv(w.authors[0])] + [full(x) for x in w.authors[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else " and ")
    if w.kind != "article":
        return None
    t = f"{names}. {w.year}. “{ttl(w.title)}.” {w.journal} {w.volume} ({w.issue}): {dash(short_pages(w.pages))}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}."
    return t, g(w, ttl(w.title), w.authors, doi=wd)


def s_harv_nopunct(w, wd):  # typos: missing punctuation, doubled spaces
    a, etal = cut(w.authors, 3, 3)
    names = join([fam_init(x) for x in a], last=" and ") + (" et al." if etal else "")
    if w.kind != "article":
        return None
    t = f"{names} ({w.year}) {w.title}, {w.journal}  {w.volume}({w.issue}) pp {w.pages}"
    return t, g(w, w.title, a)


def s_apa_typo(w, wd):  # APA with typing slips: missing space after a stop, missing stop after year
    ns = [fam_init(x) for x in w.authors[:20]]
    names = join(ns, sep=", ", last=", & ") if len(ns) > 1 else ns[0]
    if w.kind != "article":
        return None
    k = int(w.wid[1:]) % 3
    if k == 0:
        t = f"{names} ({w.year}) {end(w.title)} {w.journal}, {w.volume}({w.issue}), {dash(w.pages)}."
    elif k == 1:
        t = f"{names} ({w.year}).{end(w.title)} {w.journal}, {w.volume}({w.issue}), {dash(w.pages)}."
    else:
        t = f"{names} ({w.year}). {w.title} {w.journal}, {w.volume}({w.issue}), {dash(w.pages)}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, g(w, w.title, w.authors[:20], doi=wd)


def s_glued(w, wd):  # author names glued without separators (copy from a web page)
    if w.kind != "article" or len(w.authors) < 2:
        return None
    a = w.authors[:4]
    names = "".join(full(x) for x in a)
    t = f"{names} ({w.year}). {end(w.title)} {w.journal}, {w.volume}({w.issue}), {dash(w.pages)}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, g(w, w.title, a, doi=wd)


def s_mixedlang(w, wd):  # non-English title with an English translation in brackets
    a, etal = cut(w.authors, 6, 7)
    names = join([fam_init(x) for x in a], sep=", ", last=", & ")
    if w.kind != "article":
        return None
    tr = f" [{'Translated' if w.title[0] < 'M' else 'English'} title of the study {w.wid}]"
    t = f"{names}{', ... ' if etal else ''} ({w.year}). {w.title}{tr}. {w.journal}, {w.volume}({w.issue}), {dash(w.pages)}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, g(w, w.title + tr, a, doi=wd)


def s_vanc_ital(w, wd):  # Vancouver with "et al." after 3 and month day dates
    a, etal = cut(w.authors, 3, 3)
    names = ", ".join(fam_init(x, dots=False, comma=False, space=False) for x in a) + (
        ", et al." if etal else ""
    )
    if w.kind == "article":
        t = f"{names}. {end(w.title)} {w.abbrev.replace('.', '')} {w.year};{w.volume}:{short_pages(w.pages)}."
    elif w.kind == "book":
        ed = f" {w.edition} ed." if w.edition else ""
        t = f"{names}. {w.title}.{ed} {w.place}: {w.publisher}; {w.year}."
    else:
        eds = ", ".join(fam_init(e, dots=False, comma=False, space=False) for e in w.editors)
        t = f"{names}. {end(w.title)} In: {eds}, editor{'s' if len(w.editors) > 1 else ''}. {w.booktitle}. {w.place}: {w.publisher}; {w.year}. p. {short_pages(w.pages)}."
    return t, g(w, w.title, a)


def s_chicago_notes_bib_book(w, wd):  # humanities bibliography with editions and series
    ns = [full_inv(w.authors[0])] + [full(x) for x in w.authors[1:3]]
    etal = len(w.authors) > 3
    names = join(ns, last=", and " if len(ns) > 2 else " and ") + (", et al." if etal else "")
    if w.kind == "book":
        ed = f" {w.edition} ed." if w.edition else ""
        t = f"{names}. {ttl(w.title)}.{ed} Studies in Regional History {int(w.wid[1:]) % 9 + 1}. {w.place}: {w.publisher}, {w.year}."
        return t, g(w, ttl(w.title), w.authors[:3])
    if w.kind == "chapter":
        eds = join([full(e) for e in w.editors])
        t = f"{names}. “{ttl(w.title)}.” In {w.booktitle}, edited by {eds}, {dash(w.pages)}. {w.place}: {w.publisher}, {w.year}."
        return t, g(w, ttl(w.title), w.authors[:3])
    return None


def s_reprint(w, wd):  # older book habit: reprint and original year in brackets
    if w.kind != "book":
        return None
    a = w.authors[:2]
    names = join([fam_init(x) for x in a], last=" & ")
    orig = w.year - 40
    t = f"{names} ({w.year}). {w.title} ({w.edition + ' ed.' if w.edition else 'Rev. ed.'}). {w.publisher}. (Original work published {orig})"
    return t, g(w, w.title, a)


def s_report(w, wd):  # technical report / working paper
    if w.kind != "article":
        return None
    a, etal = cut(w.authors, 6, 7)
    names = join([fam_init(x) for x in a], sep=", ", last=", & ") + (", et al." if etal else "")
    t = f"{names} ({w.year}). {w.title} (Report No. {w.volume}-{w.issue}). {w.journal.replace('Journal of', 'Institute of')}."
    return t, g(w, w.title, a)


def s_thesis(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:1]
    t = f"{fam_init(a[0])} ({w.year}). {w.title} [Doctoral dissertation, University of {w.journal.split()[-1]}]. Lowland Theses Repository."
    return t, g(w, w.title, a)


STYLES = {
    "nature": s_nature,
    "science": s_science,
    "cell": s_cell,
    "pnas": s_pnas,
    "ama": s_ama,
    "nlm-month": s_nlm,
    "acs": s_acs,
    "rsc-notitle": s_rsc,
    "aps": s_aps,
    "iop": s_iop,
    "mnras-notitle": s_mnras,
    "oxford-hum": s_oxford,
    "mhra": s_mhra,
    "din1505": s_din,
    "german-slash": s_germ,
    "iso690-fr": s_iso690fr,
    "apa-es": s_apa_es,
    "old-roman": s_old,
    "asa": s_asa,
    "unified-ling": s_unified,
    "cse-ny": s_cse,
    "ieee-quotes": s_ieee_q,
    "acm-titlecase": s_acm,
    "lncs": s_lncs,
    "elsevier-num": s_elsnum,
    "tandf": s_tf,
    "wiley-notitle": s_wiley,
    "bibtex-plain": s_bibplain,
    "abbrvnat": s_abbrvnat,
    "bibtex-alpha": s_alpha,
    "apsa": s_apsa,
    "harv-nopunct": s_harv_nopunct,
    "apa-typo": s_apa_typo,
    "glued-names": s_glued,
    "mixed-lang": s_mixedlang,
    "vancouver-etal3": s_vanc_ital,
    "hum-books": s_chicago_notes_bib_book,
    "apa-reprint": s_reprint,
    "report": s_report,
    "thesis": s_thesis,
}
NUMBERED = {
    "nature": "{}.",
    "science": "{}.",
    "pnas": "{}.",
    "ama": "{}.",
    "nlm-month": "{}.",
    "acs": "({})",
    "rsc-notitle": "{}",
    "aps": "[{}]",
    "ieee-quotes": "[{}]",
    "lncs": "{}.",
    "elsevier-num": "[{}]",
    "wiley-notitle": "[{}]",
    "vancouver-etal3": "{}.",
}


NUMBERED = {
    "nature": "{}.",
    "science": "{}.",
    "pnas": "{}.",
    "ama": "{}.",
    "nlm-month": "{}.",
    "acs": "({})",
    "rsc-notitle": "{}",
    "aps": "[{}]",
    "ieee-quotes": "[{}]",
    "lncs": "{}.",
    "elsevier-num": "[{}]",
    "wiley-notitle": "[{}]",
    "vancouver-etal3": "{}.",
}
DEFAULT_SEEDS = (20261222, 7, 11)


def build_lists(seed: int, per_style: int = 40) -> list[dict[str, Any]]:
    """One list per style: ``{"style", "lines", "gold"}``."""
    works = make_works(random.Random(seed))  # noqa: S311 (a seeded generator of test strings)
    out: list[dict[str, Any]] = []
    for si, (sid, fn) in enumerate(STYLES.items()):
        lines: list[str] = []
        gold: list[dict[str, Any]] = []
        shift = (si * 5) % len(works)
        order = works[shift:] + works[:shift]
        for k, w in enumerate(order):
            r = fn(w, (k + si) % 2 == 0)
            if r is None:
                continue
            text, gd = r
            if sid in NUMBERED:
                text = NUMBERED[sid].format(len(lines) + 1) + " " + text
            lines.append(text)
            gold.append({"key": w.wid, "fields": gd, "doi_input": bool(gd.get("doi"))})
            if len(lines) >= per_style:
                break
        out.append({"style": sid, "lines": lines, "gold": gold})
    return out


def _entries(lst: dict[str, Any]) -> list[dict[str, Any]]:
    entries = []
    for i, gl in enumerate(lst["gold"], 1):
        f = dict(gl["fields"])
        f["authors"] = [{"family": x} for x in f["authors"]]
        entries.append(
            {
                "order": i,
                "key": gl["key"],
                "line": i,
                "end_line": i,
                "fields": f,
                "doi_input": gl["doi_input"],
                "damaged": False,
            }
        )
    return entries


def build(
    seeds: Sequence[int] = DEFAULT_SEEDS, per_style: int = 40
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(cells, findings) of the whole set: one cell per style, summed over the seeds."""
    from citeproof_bench.stress import read_list, score_list

    totals: dict[str, Counter[str]] = {}
    findings: list[dict[str, Any]] = []
    for seed in seeds:
        for lst in build_lists(seed, per_style):
            text = "\n".join(lst["lines"]) + "\n"
            _, records = read_list(text)
            counts, found = score_list(_entries(lst), records)
            totals.setdefault(lst["style"], Counter()).update(
                {k: v for k, v in counts.items() if isinstance(v, int)}
            )
            lines = {gl["key"]: line for gl, line in zip(lst["gold"], lst["lines"], strict=True)}
            for f in found:
                findings.append({"style": lst["style"], "seed": seed, "string": lines.get(f["key"]), **f})
    cells = [
        {"part": "house-styles", "style": style, "noise": "line", "lists": len(seeds), **total}
        for style, total in totals.items()
    ]
    return cells, findings


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, action="append", help="list seed (repeatable)")
    ap.add_argument("--per-style", type=int, default=40)
    a = ap.parse_args(argv)
    cells, findings = build(tuple(a.seed or DEFAULT_SEEDS), a.per_style)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "cells.json").write_text(json.dumps(cells, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    with (a.out / "findings.jsonl").open("w", encoding="utf-8") as fh:
        for f in findings:
            fh.write(json.dumps(f, ensure_ascii=False, sort_keys=True, default=list) + "\n")
    readable = sum(c.get("readable", 0) for c in cells)
    wrong = sum(c.get("core_wrong", 0) for c in cells)
    entries = sum(c.get("entries", 0) for c in cells)
    unread = sum(c.get("unreadable_all", 0) for c in cells)
    print(f"house-styles: {entries} references, {readable} readable, {wrong} core-wrong, {unread} unreadable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
