# ruff: noqa: RUF001, RUF034, E501
"""More-styles set: reference strings rendered by rule in 42 styles and shapes that neither the
list grammars nor the house-styles set (:mod:`citeproof_bench.devtools.house_styles`) are built
on: AGU, Copernicus, GSA, ESA, Annual Reviews, Royal Society, AER, Journal of Finance, AMS, SIAM,
Bluebook, OSCOLA, AAA, the old LSA style, ABNT, GOST, GB/T 7714, Italian and French humanities,
Wikipedia CS1, Zootaxa, botany, Mind, Lancet, BMJ, Physical Review; text copied from a PDF with
words broken at line ends and ligatures, all capitals, no punctuation, no spaces after
separators, group authors in the middle of a list, part numerals, named works in titles, Dutch
author-date, Chicago with translators, Harvard with editors, APA with the year after the title,
trailing notes, names glued together, Harvard with typing slips, ACS with titles and Turabian
chapters.

``python -m citeproof_bench.devtools.more_styles --out DIR [--seed N ...] [--per-style N]``
(no network, reader only)

The vocabulary (given and family names, groups, titles, journals and their abbreviations,
publishers and places) shares nothing with the house-styles set or the benchmark generators, and
every DOI uses the test prefix ``10.9999``. The gold of each string is what it prints: title,
family names, year and DOI. Reading and scoring are those of :mod:`citeproof_bench.stress`
(``core_wrong``: read ``readable`` with title, authors, year or DOI asserted and wrong). Output:
``cells.json`` (one cell per style, part ``more-styles``, noise ``line``) and ``findings.jsonl``.

The set is held to T-P4 (``core_wrong`` <= 0.1% of the references read ``readable``, in every
style); unreadable counts are reported only. The default seeds are development data: a fix found
through them gets a regression test written from the general rule with its own strings. Other
seeds measure the reader on lists it has not been developed on. Deterministic (seeded).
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
    "Agnieszka",
    "Bartholomew",
    "Céline",
    "Desmond",
    "Eero",
    "Faisal",
    "Gráinne",
    "Hamid",
    "Ines",
    "Jarkko",
    "Kalinda",
    "Leopold",
    "Marisol",
    "Nnamdi",
    "Orsolya",
    "Piotr",
    "Quentin",
    "Rasa",
    "Siobhan",
    "Teodor",
    "Ulrike",
    "Vikram",
    "Wanjiru",
    "Xiadani",
    "Yaroslav",
    "Zuzana",
    "Anne-Marie",
    "Kai-Uwe",
    "Mary Ellen",
    "José Luis",
]
FAMILY = [
    "Szymanowska",
    "Featherstone",
    "Lemaire",
    "Okonkwo",
    "Häkkinen",
    "Rahimi",
    "Ní Bhriain",
    "Tavakoli",
    "Vandersteen",
    "Lindgren-Holm",
    "Achterberg",
    "Ruiz de Alarcón",
    "ten Brink",
    "St. John",
    "Le Roux",
    "MacPherson",
    "DeLuca",
    "Wójcik",
    "Halvorsen",
    "Mutua",
    "Bianchetti",
    "Xu",
    "Ou",
    "Abara",
    "Van Damme",
    "Fitzgerald",
    "Kristiansen",
    "Moreira da Costa",
    "del Río",
    "Zielinski",
    "Papadopoulou",
    "Agarwal",
    "Chukwu",
    "Esposito",
    "Kim",
    "Park",
    "Tremblay",
    "Gauthier",
    "Bergström",
    "Novotná",
]
GROUPS = [
    "Royal Society of Coastal Engineers",
    "Committee on Alpine Soils",
    "Task Force on Urban Heat",
    "Northern Fen Restoration Initiative",
    "Pan-Andean Seed Bank Alliance",
    "European Registry of Rare Myopathies",
]
# Titles, grouped by the shape that makes them hard to bound.
TITLES = [
    "Shoreline retreat on soft-rock coasts: a fifty-year record",
    "Is grazing compatible with orchid conservation?",
    "Carabid beetles of upland pastures (Coleoptera: Carabidae)",
    "Frost heave in peat soils. III. Field measurements",
    "Turbulent mixing in stratified estuaries, Part II",
    "J. S. Bach and the organ builders of Thuringia",
    "Darwin, Wallace and the naming of island finches",
    "Vowel reduction in Lisbon Portuguese vs. Brazilian Portuguese",
    "Seasonal migration of hoverflies, e.g. Episyrphus balteatus, over the Pyrenees",
    "Mt. Etna lava flows and their vegetation, ca. 1600-1900",
    "The diary of a Hanseatic merchant, 1421-1437",
    "TiO2/SiO2 coatings for self-cleaning glass",
    "β-catenin signalling in regenerating zebrafish fins",
    "COVID-19 and the closure of rural schools",
    "In praise of slow science",
    "On the convergence of a damped Newton method",
    "An atlas of Neolithic quernstones",
    "Proceedings and the press: reporting on parliament, 1890-1914",
    "Journal-keeping among nineteenth-century whalers",
    "Paris: the making of a medieval capital",
    "'Not my job': responsibility in hospital teams",
    'The "quiet quitting" debate in labour economics',
    "Kinetics of CO2 hydration (I)",
    "Die Rolle der Kirchenbücher in der Bevölkerungsgeschichte",
    "Les registres paroissiaux et la démographie historique",
    "La sequía de 1949 en el valle del Ebro",
    "Il catasto onciario e la storia agraria",
    "A dinâmica das dunas costeiras no Ceará",
    "Effects of nitrogen deposition on heathland bryophytes",
    "Rare-earth elements in deep-sea muds of the central Pacific",
    "Gauge theory on a lattice with boundaries",
    "Children's play in post-war housing estates",
    "WHO guidelines and national malaria policy in East Africa",
    "St. Kilda revisited: island abandonment and memory",
    "Dr. Johnson's dictionary and its readers",
    "Volume and pitch in infant-directed speech",
    "Ethics of data reuse: consent and public archives",
    "100 years of seed banking",
    "Self-healing concrete with encapsulated bacteria",
    "Urban foxes, badgers and hedgehogs: who eats what?",
    "Notes on the genus Carex in Iceland. II",
    "ADHD diagnosis in adults: a review",
    "From the river to the sea: sediment budgets of small catchments",
    "Sparse regression for gene networks",
    "Tax morale and trust in Nordic welfare states",
    "Oral histories of the 1953 North Sea flood",
    "Quantum dots in photovoltaic windows",
    "Edited volumes and the economics of scholarly publishing",
    "Pharmacokinetics of oral vancomycin in children",
    "Social media use and sleep among university students",
]
JOURNALS = [  # (full, abbreviation)
    ("Coastal Processes", "Coast. Process."),
    ("Journal of Upland Ecology", "J. Upland Ecol."),
    ("Permafrost and Periglacial Studies", "Permafrost Periglac. Stud."),
    ("Estuarine Physics Letters", "Estuar. Phys. Lett."),
    ("Early Music Review", "Early Mus. Rev."),
    ("Brain", "Brain"),
    ("Lingua", "Lingua"),
    ("Insect Migration: An International Journal", "Insect Migr."),
    ("Annales de démographie rurale", "Ann. Démogr. Rur."),
    ("Revista de Historia Agraria", "Rev. Hist. Agrar."),
    ("Materials Letters B", "Mater. Lett. B"),
    ("Developmental Regeneration", "Dev. Regen."),
    ("Journal of Physics: Lattice Series", "J. Phys. Lattice Ser."),
    ("Medieval Towns", "Mediev. Towns"),
    ("Clinical Pediatric Pharmacology", "Clin. Pediatr. Pharmacol."),
    ("PLOS Hydrology", "PLOS Hydrol."),
    ("Proceedings of the Lowland Academy, Series A", "Proc. Lowl. Acad. A"),
]
PUBLISHERS = [
    ("Fennica Academic", "Tartu"),
    ("Ribeira Editores", "Coimbra"),
    ("Hollow Oak Press", "Bergen"),
    ("Presses du Rhône", "Lyon"),
    ("Wydawnictwo Wisła", "Kraków"),
    ("Savannah House", "Nairobi"),
    ("Clarendon-on-Tyne Books", "Newcastle"),
]
BOOKS = [
    "Coastal Change in Northern Europe",
    "Studies in Parish Demography",
    "Readings in Island Ecology",
    "A Companion to Agrarian History",
]


@dataclass
class W:
    wid: str
    kind: str
    authors: list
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
    editors: list = field(default_factory=list)
    booktitle: str = ""


def make_works(seed, n=110):
    rng = random.Random(seed)  # noqa: S311 (a seeded generator of test strings)
    out = []
    for i in range(n):
        kind = "article" if i % 7 not in (3, 6) else ("book" if i % 7 == 3 else "chapter")
        na = [1, 2, 3, 2, 4, 6, 1, 3, 8, 14, 2, 5][i % 12]
        auth = [(rng.choice(GIVEN), f) for f in rng.sample(FAMILY, na)]
        if i % 11 == 4 and na >= 3:
            auth.insert(2, ("", GROUPS[i % len(GROUPS)]))
        if i % 19 == 9:
            auth = [("", GROUPS[(i // 19) % len(GROUPS)])]
        title = TITLES[(i * 3 + seed) % len(TITLES)]
        j = JOURNALS[(i + seed) % len(JOURNALS)]
        year = rng.randint(1955, 2025)
        p1 = rng.randint(1, 1900)
        w = W(
            f"g{seed % 1000:03d}{i:03d}",
            kind,
            auth,
            title,
            year,
            j[0],
            j[1],
            str(rng.randint(1, 99)),
            str(rng.randint(1, 6)),
            f"{p1}-{p1 + rng.randint(3, 30)}",
            f"10.9999/gen.{seed % 1000}.{i:04d}" if i % 3 != 1 else None,
        )
        if kind != "article":
            w.publisher, w.place = PUBLISHERS[(i + seed) % len(PUBLISHERS)]
            w.edition = ["", "2nd", "", "4th"][i % 4]
            w.volume = w.issue = ""
            if kind == "chapter":
                w.editors = [(rng.choice(GIVEN), rng.choice(FAMILY)) for _ in range(1 + i % 2)]
                w.booktitle = BOOKS[i % len(BOOKS)]
            else:
                w.pages = ""
        out.append(w)
    return out


def grp(a):
    return a[0] == ""


def ini(given, dots=True, space=True):
    ps = []
    for t in given.replace(".", " ").split():
        if "-" in t:
            ps.append("-".join(s[0] + ("." if dots else "") for s in t.split("-")))
        else:
            ps.append(t[0] + ("." if dots else ""))
    return (" " if (space and dots) else "").join(ps)


def fi(a, dots=True, comma=True, space=True):
    return a[1] if grp(a) else f"{a[1]}{',' if comma else ''} {ini(a[0], dots, space)}"


def if_(a, dots=True, space=True):
    return a[1] if grp(a) else f"{ini(a[0], dots, space)} {a[1]}"


def full(a):
    return a[1] if grp(a) else f"{a[0]} {a[1]}"


def finv(a):
    return a[1] if grp(a) else f"{a[1]}, {a[0]}"


def up(a):  # family upper-case
    return a[1] if grp(a) else a[1].upper()


def join(ns, sep=", ", last=" and "):
    if len(ns) == 1:
        return ns[0]
    return sep.join(ns[:-1]) + last + ns[-1]


def cut(a, keep, limit):
    return (a[:keep], True) if len(a) > limit else (a, False)


def dash(p, ch="–"):
    return p.replace("-", ch)


def end(t, ch="."):
    return t if t[-1:] in "?!." else t + ch


def capsall(t):
    return t.upper()


def tcase(t):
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
        "vs.",
        "e.g.",
        "with",
        "its",
        "their",
    }
    out = []
    for k, x in enumerate(t.split(" ")):
        out.append(x.lower() if (k and x.lower() in small) else x[:1].upper() + x[1:])
    return " ".join(out)


def gold(w, title, auths, doi=False, container=None, year=True):
    return {
        "title": title,
        "authors": [a[1] for a in auths],
        "year": w.year if year else None,
        "doi": w.doi if (doi and w.doi) else None,
        **({"container": container} if container else {}),
    }


# Styles: (work, print the DOI) -> (text, gold) or None when the style has no form for the work.
def s_agu(w, wd):
    if w.kind != "article":
        return None
    a, e = cut(w.authors, 6, 6)
    ns = [fi(a[0])] + [if_(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else " and ") + (" et al." if e else "")
    t = f"{names} ({w.year}), {w.title}, {w.abbrev}, {w.volume}({w.issue}), {dash(w.pages)}"
    t += f", doi:{w.doi}." if wd and w.doi else "."
    return t, gold(w, w.title, a, wd, w.abbrev)


def s_copernicus(w, wd):
    if w.kind != "article":
        return None
    a = w.authors
    names = join([fi(x) for x in a], last=", and " if len(a) > 2 else ", and ")
    t = f"{names}: {w.title}, {w.abbrev}, {w.volume}, {dash(w.pages)}, "
    t += f"https://doi.org/{w.doi}, {w.year}." if wd and w.doi else f"{w.year}."
    return t, gold(w, w.title, a, wd, w.abbrev)


def s_gsa(w, wd):
    if w.kind == "book":
        a = w.authors
        t = f"{join([fi(x, space=False) for x in a], last=', and ')}, {w.year}, {w.title}: {w.place}, {w.publisher}, {50 + w.year % 300} p."
        return t, gold(w, w.title, a)
    if w.kind != "article":
        return None
    a = w.authors
    names = join([fi(x, space=False) for x in a], last=", and " if len(a) > 2 else ", and ")
    t = f"{names}, {w.year}, {w.title}: {w.journal}, v. {w.volume}, p. {dash(w.pages)}"
    t += f", https://doi.org/{w.doi}." if wd and w.doi else "."
    return t, gold(w, w.title, a, wd, w.journal)


def s_esa(w, wd):
    a = w.authors
    ns = [fi(a[0])] + [if_(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else " and ")
    if w.kind == "article":
        t = f"{names}. {w.year}. {end(w.title)} {w.journal} {w.volume}:{dash(w.pages)}."
        c = w.journal
    elif w.kind == "book":
        t = f"{names}. {w.year}. {end(w.title)} {w.publisher}, {w.place}."
        c = None
    else:
        eds = join([if_(x) for x in w.editors])
        t = f"{names}. {w.year}. {end(w.title)} Pages {dash(w.pages)} in {eds}, editor{'s' if len(w.editors) > 1 else ''}. {w.booktitle}. {w.publisher}, {w.place}."
        c = None
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, gold(w, w.title, a, wd, c)


def s_annurev(w, wd):
    if w.kind != "article":
        return None
    a, e = cut(w.authors, 5, 5)
    names = ", ".join(fi(x, False, False, False) for x in a) + (", et al" if e else "")
    t = f"{names}. {w.year}. {end(w.title)} {w.abbrev} {w.volume}:{dash(w.pages)}"
    return t, gold(w, w.title, a, False, w.abbrev)


def s_royalsoc(w, wd):
    if w.kind != "article":
        return None
    a, e = cut(w.authors, 10, 10)
    names = join([fi(x, False, False, False) for x in a], sep=", ", last=", ") + (" et al." if e else "")
    t = f"{names}. {w.year} {end(w.title)} {w.abbrev} {w.volume}, {dash(w.pages)}."
    if wd and w.doi:
        t += f" (doi:{w.doi})"
    return t, gold(w, w.title, a, wd, w.abbrev)


def s_aer(w, wd):
    a = w.authors
    ns = [finv(a[0])] + [full(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else ", and ")
    if w.kind == "article":
        t = f"{names}. {w.year}. “{end(w.title)}” {w.journal} {w.volume} ({w.issue}): {dash(w.pages)}."
        c = w.journal
    elif w.kind == "book":
        t = f"{names}. {w.year}. {w.title}. {w.place}: {w.publisher}."
        c = None
    else:
        return None
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}."
    return t, gold(w, w.title, a, wd, c)


def s_jfin(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:4]
    ns = [finv(a[0])] + [full(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else ", and ")
    t = f"{names}, {w.year}, {w.title}, {w.journal} {w.volume}, {dash(w.pages)}."
    return t, gold(w, w.title, a, False, w.journal)


def s_ams(w, wd):
    a = w.authors
    names = join([if_(x) for x in a], last=", and " if len(a) > 2 else " and ")
    if w.kind == "article":
        t = f"{names}, {w.title}, {w.abbrev} {w.volume} ({w.year}), no. {w.issue}, {dash(w.pages)}"
        c = w.abbrev
    elif w.kind == "book":
        t = f"{names}, {w.title}, {w.edition + ' ed., ' if w.edition else ''}{w.publisher}, {w.place}, {w.year}"
        c = None
    else:
        return None
    t += f", DOI {w.doi}." if wd and w.doi else "."
    return t, gold(w, w.title, a, wd, c)


def s_siam(w, wd):
    if w.kind != "article":
        return None
    a = w.authors
    names = join(
        [(x[1] if grp(x) else f"{ini(x[0])} {x[1].upper()}") for x in a],
        last=", AND " if len(a) > 2 else " AND ",
    )
    t = f"{names}, {w.title}, {w.abbrev}, {w.volume} ({w.year}), pp. {dash(w.pages)}"
    t += f", https://doi.org/{w.doi}." if wd and w.doi else "."
    return t, gold(w, w.title, a, wd, w.abbrev)


def s_bluebook(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:2] if len(w.authors) <= 2 else w.authors[:1]
    names = " & ".join(full(x) for x in a) + (" et al." if len(w.authors) > 2 else "")
    t = f"{names}, {tcase(w.title)}, {w.volume} {w.abbrev} {w.pages.split('-')[0]} ({w.year})."
    return t, gold(w, tcase(w.title), a, False)


def s_oscola(w, wd):
    a = w.authors[:3]
    names = join([full(x) for x in a], sep=", ", last=" and ") + (" and others" if len(w.authors) > 3 else "")
    if w.kind == "article":
        t = f"{names}, ‘{w.title}’ ({w.year}) {w.volume} {w.journal} {w.pages.split('-')[0]}"
        c = w.journal
    elif w.kind == "book":
        t = f"{names}, {tcase(w.title)} ({w.edition + ' edn, ' if w.edition else ''}{w.publisher} {w.year})"
        return t, gold(w, tcase(w.title), a)
    else:
        return None
    return t, gold(w, w.title, a, False, c)


def s_aaa(w, wd):
    a = w.authors[:4]
    ns = [finv(a[0])] + [full(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else ", and ")
    if w.kind == "article":
        t = f"{names} {w.year} {end(tcase(w.title))} {w.journal} {w.volume}({w.issue}):{dash(w.pages)}."
    elif w.kind == "book":
        t = f"{names} {w.year} {end(tcase(w.title))} {w.place}: {w.publisher}."
    else:
        return None
    return t, gold(w, tcase(w.title), a, False, w.journal if w.kind == "article" else None)


def s_lsa_old(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:3]
    ns = [finv(a[0])] + [full(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else " and ")
    t = f"{names}. {w.year}. {end(w.title)} {w.journal} {w.volume}.{dash(w.pages)}."
    return t, gold(w, w.title, a, False, w.journal)


def s_abnt(w, wd):
    a = w.authors if len(w.authors) <= 3 else w.authors[:1]
    names = "; ".join(x[1].upper() if grp(x) else f"{x[1].upper()}, {x[0]}" for x in a) + (
        " et al." if len(w.authors) > 3 else ""
    )
    if w.kind == "article":
        t = f"{names}. {w.title}. {w.journal}, {w.place or 'São Paulo'}, v. {w.volume}, n. {w.issue}, p. {w.pages}, {w.year}."
        c = w.journal
    elif w.kind == "book":
        t = f"{names}. {w.title}. {w.edition + ' ed. ' if w.edition else ''}{w.place}: {w.publisher}, {w.year}."
        c = None
    else:
        return None
    if wd and w.doi:
        t += f" DOI: {w.doi}."
    return t, gold(w, w.title, a, wd, c)


def s_gost(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:3]
    names = ", ".join(fi(x, comma=False) for x in a) + (" [et al.]" if len(w.authors) > 3 else "")
    t = f"{names} {w.title} // {w.journal}. {w.year}. Vol. {w.volume}, No. {w.issue}. P. {dash(w.pages)}."
    if wd and w.doi:
        t += f" DOI: {w.doi}."
    return t, gold(w, w.title, a, wd, w.journal)


def s_gbt(w, wd):
    a = w.authors[:3]
    names = ", ".join(x[1] if grp(x) else f"{x[1].upper()} {ini(x[0], False, False)}" for x in a) + (
        ", et al" if len(w.authors) > 3 else ""
    )
    if w.kind == "article":
        t = f"{names}. {w.title}[J]. {w.journal}, {w.year}, {w.volume}({w.issue}): {w.pages}."
        c = w.journal
    elif w.kind == "book":
        t = f"{names}. {w.title}[M]. {w.place}: {w.publisher}, {w.year}."
        c = None
    else:
        return None
    if wd and w.doi:
        t += f" DOI:{w.doi}."
    return t, gold(w, w.title, a, wd, c)


def s_italian(w, wd):
    if w.kind == "chapter":
        return None
    a = w.authors[:3]
    names = ", ".join(if_(x) for x in a) + (" et al." if len(w.authors) > 3 else "")
    if w.kind == "article":
        t = f"{names}, {w.title}, «{w.journal}», {w.volume} ({w.year}), pp. {w.pages}."
        c = w.journal
    else:
        t = f"{names}, {w.title}, {w.publisher}, {w.place} {w.year}."
        c = None
    return t, gold(w, w.title, a, False, c)


def s_frhum(w, wd):
    a = w.authors[:3]
    names = ", ".join(x[1] if grp(x) else f"{x[1].upper()} ({x[0]})" for x in a) + (
        " et al." if len(w.authors) > 3 else ""
    )
    if w.kind == "article":
        t = f"{names}, « {w.title} », {w.journal}, t. {w.volume}, {w.year}, p. {w.pages}."
        c = w.journal
    elif w.kind == "book":
        t = f"{names}, {w.title}, {w.place}, {w.publisher}, {w.year}."
        c = None
    else:
        return None
    return t, gold(w, w.title, a, False, c)


def s_cs1(w, wd):
    a = w.authors[:8]
    names = "; ".join(finv(x) for x in a) + ("; et al." if len(w.authors) > 8 else "")
    if w.kind == "article":
        t = f'{names} ({w.year}). "{w.title}". {w.journal}. {w.volume} ({w.issue}): {dash(w.pages)}.'
        c = w.journal
    elif w.kind == "book":
        t = f"{names} ({w.year}). {w.title}{' (' + w.edition + ' ed.)' if w.edition else ''}. {w.place}: {w.publisher}."
        c = None
    else:
        t = f'{names} ({w.year}). "{w.title}". In {join([full(x) for x in w.editors])} (ed.). {w.booktitle}. {w.place}: {w.publisher}. pp. {dash(w.pages)}.'
        c = None
    if wd and w.doi:
        t += f" doi:{w.doi}."
    return t, gold(w, w.title, a, wd, c)


def s_zootaxa(w, wd):
    a = w.authors
    names = join([fi(x, space=False) for x in a], sep=", ", last=" & ")
    if w.kind == "article":
        t = f"{names} ({w.year}) {end(w.title)} {w.journal}, {w.volume} ({w.issue}), {dash(w.pages)}."
        c = w.journal
    elif w.kind == "book":
        t = f"{names} ({w.year}) {end(w.title)} {w.publisher}, {w.place}, {80 + w.year % 200} pp."
        c = None
    else:
        t = f"{names} ({w.year}) {end(w.title)} In: {join([fi(x, space=False) for x in w.editors], last=' & ')} (Eds.), {w.booktitle}. {w.publisher}, {w.place}, pp. {dash(w.pages)}."
        c = None
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, gold(w, w.title, a, wd, c)


def s_botan(w, wd):
    if w.kind != "article":
        return None
    a = w.authors
    names = join([(x[1] if grp(x) else f"{x[1].upper()}, {ini(x[0])}") for x in a], sep=", ", last=" & ")
    t = f"{names} {w.year}: {end(w.title)} – {w.abbrev} {w.volume}: {dash(w.pages)}."
    if wd and w.doi:
        t += f" doi: {w.doi}"
    return t, gold(w, w.title, a, wd, w.abbrev)


def s_mind(w, wd):
    a = w.authors[:3]
    names = join([finv(a[0])] + [full(x) for x in a[1:]])
    if w.kind == "article":
        t = f"{names} {w.year}: ‘{w.title}’. {w.journal}, {w.volume}, pp. {dash(w.pages)}."
        c = w.journal
    elif w.kind == "book":
        t = f"{names} {w.year}: {tcase(w.title)}. {w.place}: {w.publisher}."
        return t, gold(w, tcase(w.title), a)
    else:
        t = f"{names} {w.year}: ‘{w.title}’. In {join([full(x) for x in w.editors])} (ed.), {w.booktitle}. {w.place}: {w.publisher}, pp. {dash(w.pages)}."
        c = None
    return t, gold(w, w.title, a, False, c)


def s_lancet(w, wd):
    if w.kind != "article":
        return None
    a, e = cut(w.authors, 3, 6)
    names = ", ".join(fi(x, False, False, False) for x in a) + (", et al" if e else "")
    t = f"{names}. {end(w.title)} {w.abbrev.replace('.', '')} {w.year}; {w.volume}: {dash(w.pages)}."
    return t, gold(w, w.title, a, False)


def s_bmj(w, wd):
    if w.kind != "article":
        return None
    a, e = cut(w.authors, 6, 6)
    names = ", ".join(fi(x, False, False, False) for x in a) + (", et al" if e else "")
    mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][w.year % 12]
    t = f"{names}. {end(w.title)} {w.abbrev.replace('.', '')} {w.year};{w.volume}:{w.pages}. [published Online First: {1 + w.year % 27} {mon} {w.year}]"
    if wd and w.doi:
        t += f" doi: {w.doi}"
    t += f" PMID: {30000000 + w.year * 7}"
    return t, gold(w, w.title, a, wd)


def s_physrev(w, wd):
    if w.kind != "article":
        return None
    a, e = cut(w.authors, 1, 3)
    names = join([if_(x) for x in a], sep=", ", last=", and " if len(a) > 2 else " and ") + (
        " et al." if e else ""
    )
    t = f"{names}, {w.title}, {w.abbrev} {w.volume}, {w.pages.split('-')[0]} ({w.year})."
    return t, gold(w, w.title, a, False, w.abbrev)


def s_ocr(w, wd):  # APA-like with ligatures, double spaces and hyphenation left from a PDF
    if w.kind != "article":
        return None
    a, _e = cut(w.authors, 20, 20)
    names = join([fi(x) for x in a], sep=", ", last=", & ")
    title = w.title.replace("fi", "ﬁ").replace("fl", "ﬂ")
    words = title.split(" ")
    if len(words) > 4 and len(words[3]) > 6:
        words[3] = words[3][:3] + "- " + words[3][3:]
    title2 = " ".join(words)
    t = f"{names} ({w.year}).  {title2}. {w.journal}, {w.volume}({w.issue}), {dash(w.pages)}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, gold(w, w.title, a, wd, w.journal)


def s_allcaps(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:6]
    names = ", ".join(fi(x).upper() if not grp(x) else x[1].upper() for x in a)
    t = f"{names} ({w.year}) {capsall(w.title)}. {w.journal.upper()} {w.volume}, {w.pages}."
    return t, gold(w, capsall(w.title), a, False, w.journal.upper())


def s_nopunct(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:4]
    names = " ".join(fi(x, False, False, False) for x in a)
    t = f"{names} {w.year} {w.title} {w.journal} {w.volume} {w.pages}"
    return t, gold(w, w.title, a, False, w.journal)


def s_tight(w, wd):  # no spaces after separators
    if w.kind != "article":
        return None
    a = w.authors[:5]
    names = ";".join(f"{x[1]} {ini(x[0], True, False)}" if not grp(x) else x[1] for x in a)
    t = f"{names}({w.year}).{end(w.title)}{w.journal},{w.volume}({w.issue}),{w.pages}."
    if wd and w.doi:
        t += f"doi:{w.doi}"
    return t, gold(w, w.title, a, wd, w.journal)


def s_groupmid(w, wd):
    if w.kind != "article" or len(w.authors) < 2:
        return None
    a = list(w.authors)
    if not any(grp(x) for x in a):
        a.insert(1, ("", GROUPS[len(w.title) % len(GROUPS)]))
    names = join([fi(x) for x in a], sep=", ", last=", & ")
    t = f"{names} ({w.year}). {end(w.title)} {w.journal}, {w.volume}({w.issue}), {dash(w.pages)}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, gold(w, w.title, a, wd, w.journal)


PARTS = [". II", ", Part 3", " (Part I)", ": III", ". Part IV", " – II", ". 2"]


def s_parts(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:4]
    title = w.title.rstrip(".?") + PARTS[len(w.wid + w.title) % len(PARTS)]
    names = join([fi(x) for x in a], sep=", ", last=" and ")
    t = f"{names} {w.year}. {title}. {w.journal} {w.volume}({w.issue}): {dash(w.pages)}."
    if wd and w.doi:
        t += f" doi:{w.doi}"
    return t, gold(w, title, a, wd, w.journal)


NAMED = [
    "J. S. Bach and his copyists",
    "Humboldt, Bonpland and the Orinoco",
    "A. von Humboldt's notebooks reconsidered",
    "Smith, Ricardo and the corn laws",
    "M. Curie's laboratory notebooks",
    "Linnaeus, C. and the sexual system of plants",
    "Brontë, Gaskell and the industrial novel",
    "E. O. Wilson and island biogeography",
]


def s_namedtitles(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:3]
    title = NAMED[int(w.wid[-3:]) % len(NAMED)]
    names = join([fi(x) for x in a], sep=", ", last=" and ")
    t = f"{names} ({w.year}) {title}. {w.journal}, {w.volume}, {dash(w.pages)}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, gold(w, title, a, wd, w.journal)


def s_dutch(w, wd):
    if w.kind == "chapter":
        return None
    a = w.authors[:4]
    ns = [fi(a[0])] + [if_(x) for x in a[1:]]
    names = join(ns, sep=", ", last=" & ")
    if w.kind == "article":
        t = f"{names} ({w.year}). {end(w.title)} {w.journal} {w.volume}: {w.pages}."
        c = w.journal
    else:
        t = f"{names} ({w.year}). {end(w.title)} {w.publisher}, {w.place}."
        c = None
    return t, gold(w, w.title, a, False, c)


def s_chitrans(w, wd):
    if w.kind != "book":
        return None
    a = w.authors[:3]
    ns = [finv(a[0])] + [full(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else " and ")
    tr = full((GIVEN[len(w.title) % 30], FAMILY[len(w.wid) * 3 % 40]))
    t = f"{names}. {tcase(w.title)}. Translated by {tr}. {w.edition + ' ed. ' if w.edition else ''}{w.place}: {w.publisher}, {w.year}."
    return t, gold(w, tcase(w.title), a)


def s_harveds(w, wd):
    if w.kind == "article":
        return None
    if w.kind == "book":
        eds = w.authors[:3]
        names = join([fi(x) for x in eds], sep=", ", last=" and ")
        t = f"{names} ({'eds' if len(eds) > 1 else 'ed.'}) ({w.year}) {w.title}. {w.edition + ' edn. ' if w.edition else ''}{w.place}: {w.publisher}."
        return t, gold(w, w.title, eds)
    a = w.authors[:3]
    names = join([fi(x) for x in a], sep=", ", last=" and ")
    t = f"{names} ({w.year}) '{w.title}', in {join([fi(x) for x in w.editors], last=' and ')} ({'eds' if len(w.editors) > 1 else 'ed.'}) {w.booktitle}. {w.place}: {w.publisher}, pp. {dash(w.pages)}."
    return t, gold(w, w.title, a)


def s_apay(w, wd):
    if w.kind != "article":
        return None
    a = w.authors[:5]
    names = join([fi(x) for x in a], sep=", ", last=" y ")
    t = f"{names} ({w.year}). {end(w.title)} {w.journal}, {w.volume}({w.issue}), {w.pages}."
    if wd and w.doi:
        t += f" https://doi.org/{w.doi}"
    return t, gold(w, w.title, a, wd, w.journal)


NOTES = [
    " [in Polish]",
    " (in press)",
    " Epub ahead of print.",
    " [Article in German]",
    " Erratum in: Brain 2001;3:4.",
]


def s_trail(w, wd):
    if w.kind != "article":
        return None
    a, e = cut(w.authors, 6, 6)
    names = ", ".join(fi(x, False, False, False) for x in a) + (", et al" if e else "")
    t = f"{names}. {end(w.title)} {w.abbrev} {w.year};{w.volume}({w.issue}):{w.pages}.{NOTES[len(w.wid + w.title) % len(NOTES)]}"
    return t, gold(w, w.title, a, False)


def s_glued2(w, wd):  # names copied from a web page with no separator, family first
    if w.kind != "article" or len(w.authors) < 2:
        return None
    a = w.authors[:3]
    names = "".join(finv(x) for x in a)
    t = f"{names} ({w.year}). {end(w.title)} {w.journal}, {w.volume}, {dash(w.pages)}."
    return t, gold(w, w.title, a, False, w.journal)


def s_harv_typo(
    w, wd
):  # Harvard with slips: missing comma between names, period inside year, no space after full stop
    if w.kind != "article":
        return None
    a = w.authors[:3]
    names = " and ".join(f"{x[1]} {ini(x[0])}" if not grp(x) else x[1] for x in a)
    t = f"{names} ({w.year}.) {end(w.title)}{w.journal}, {w.volume}({w.issue}), pp.{dash(w.pages)}"
    return t, gold(w, w.title, a, False, w.journal)


def s_acs2(w, wd):  # ACS with titles and bold year
    if w.kind != "article":
        return None
    a = w.authors
    names = "; ".join(fi(x) for x in a)
    t = f"{names} {end(w.title)} {w.abbrev} {w.year}, {w.volume} ({w.issue}), {dash(w.pages)}."
    if wd and w.doi:
        t += f" DOI: {w.doi}."
    return t, gold(w, w.title, a, wd, w.abbrev)


def s_turabian_ed(w, wd):  # chapters in edited books, notes-bibliography with "ed." and "vol."
    if w.kind != "chapter":
        return None
    a = w.authors[:3]
    ns = [finv(a[0])] + [full(x) for x in a[1:]]
    names = join(ns, last=", and " if len(ns) > 2 else " and ")
    t = f"{names}. “{tcase(w.title)}.” In {w.booktitle}, vol. 2, edited by {join([full(x) for x in w.editors])}, {dash(w.pages)}. {w.place}: {w.publisher}, {w.year}."
    return t, gold(w, tcase(w.title), a)


STYLES = {k[2:]: v for k, v in dict(globals()).items() if k.startswith("s_")}
NUMBERED = {
    "annurev": None,
    "royalsoc": "{}.",
    "lancet": "{}",
    "bmj": "{}.",
    "physrev": "[{}]",
    "siam": "[{}]",
    "ams": "[{}]",
    "gost": "{}.",
    "gbt": "[{}]",
    "trail": "{}.",
    "acs2": "({})",
    "bluebook": "{}.",
}


def build_lists(seed: int, per_style: int = 14) -> list[dict[str, Any]]:
    works = make_works(seed)
    out = []
    for si, (sid, fn) in enumerate(STYLES.items()):
        lines, gl = [], []
        sh = (si * 7) % len(works)
        for k, w in enumerate(works[sh:] + works[:sh]):
            r = fn(w, (k + si) % 3 != 0)
            if r is None:
                continue
            text, gd = r
            fmt = NUMBERED.get(sid)
            if fmt:
                text = fmt.format(len(lines) + 1) + " " + text
            lines.append(text)
            gl.append({"key": w.wid, "fields": gd, "doi_input": bool(gd.get("doi"))})
            if len(lines) >= per_style:
                break
        out.append({"style": sid, "lines": lines, "gold": gl})
    return out


DEFAULT_SEEDS = (5021, 733, 9187)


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
    seeds: Sequence[int] = DEFAULT_SEEDS, per_style: int = 14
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
        {"part": "more-styles", "style": style, "noise": "line", "lists": len(seeds), **total}
        for style, total in totals.items()
    ]
    return cells, findings


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, action="append", help="list seed (repeatable)")
    ap.add_argument("--per-style", type=int, default=14)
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
    print(f"more-styles: {entries} references, {readable} readable, {wrong} core-wrong, {unread} unreadable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
