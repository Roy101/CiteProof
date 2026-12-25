"""A deterministic registry world for pasted reference lists (no network).

:class:`PasteWorld` answers doi.org/ra, Crossref and OpenAlex requests from a fixed table of
works (:data:`WORKS`): DOIs of the table are registered with Crossref, every other DOI does not
exist; lookups by DOI return the work; title searches return the works sharing enough title
words. The works use the unassigned prefix ``10.9999``, so nothing here names a real
publication.

:data:`PASTE_LIST` is an APA list over these works with one problem of each kind the reference
list outputs handle: a wrong year, wrong pages, a DOI of another work, a missing DOI, a
reference no registry knows, a reference that cannot be read, and an unchanged one.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import unquote

from citeproof.providers.transport import HttpRequest, HttpResponse

__all__ = ["PASTE_LIST", "T0", "WORKS", "PasteWorld", "Work"]

T0 = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Work:
    title: str
    authors: tuple[tuple[str, str], ...]
    year: int
    journal: str
    volume: str
    issue: str
    pages: str
    #: Crossref ``relation`` entries of the work: relation type -> DOIs (``has-version``,
    #: ``is-version-of``, ``is-preprint-of``, ...).
    relations: tuple[tuple[str, tuple[str, ...]], ...] = field(default=())
    #: Crossref ``type`` of the work (``journal-article``, ``book-chapter``, ``posted-content``, ...).
    kind: str = "journal-article"
    #: The publisher's name (Crossref ``publisher``), empty when not deposited.
    publisher: str = ""
    #: Crossref ``subtitle`` entries.
    subtitle: tuple[str, ...] = ()
    #: Crossref ``article-number``, empty when not deposited.
    article_number: str = ""
    #: The title OpenAlex gives, when it differs from :attr:`title`.
    openalex_title: str = ""
    #: Registries (``crossref``, ``openalex``, ``doi_ra``) that do not know the work.
    hidden: frozenset[str] = frozenset()
    #: Send an author with no given name (a group: ``("", "ATLAS Collaboration")``) to Crossref
    #: as a name literal (``{"name": ...}``) instead of a family name alone.
    groups_as_literals: bool = False


#: The works the registries know, by DOI (lower case).
WORKS: dict[str, Work] = {
    "10.9999/jfd.2019.0145": Work(
        "Sediment transport in braided river channels",
        (("Klara", "Albrecht"), ("Pablo", "Moreno")),
        2019,
        "Journal of Fluvial Dynamics",
        "12",
        "3",
        "145-167",
    ),
    "10.9999/mel.2020.0201": Work(
        "Thermal tolerance of intertidal limpets under repeated heat waves",
        (("Laura T.", "Brennan"), ("Rafael", "Ochoa"), ("Hiro", "Sato")),
        2020,
        "Marine Ecology Letters",
        "8",
        "2",
        "201-219",
    ),
    "10.9999/jlv.2018.0077": Work(
        "Phonological drift in isolated island dialects",
        (("Diego", "Castellanos"),),
        2018,
        "Journal of Language Variation",
        "30",
        "1",
        "77-98",
    ),
    "10.9999/miq.2021.0512": Work(
        "Grain boundary diffusion in sintered ceramics",
        (("Marek", "Dvorak"), ("Anna", "Lindqvist")),
        2021,
        "Materials Interfaces Quarterly",
        "45",
        "4",
        "512-530",
    ),
    "10.9999/jhe.2016.0033": Work(
        "Groundwater recharge beneath irrigated orchards",
        (("Fatima", "Haddad"), ("Owen", "Pritchard")),
        2016,
        "Journal of Hydrological Exchange",
        "21",
        "2",
        "33-51",
    ),
}

#: An APA list over :data:`WORKS` (see the module docstring), one reference per line.
PASTE_LIST = (
    "References\n"
    "1. Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of "
    "Fluvial Dynamics, 12(3), 145\u2013167. https://doi.org/10.9999/jfd.2019.0145\n"
    "2. Brennan, L. T., Ochoa, R., & Sato, H. (2020). Thermal tolerance of intertidal limpets under "
    "repeated heat waves. Marine Ecology Letters, 8(2), 201\u2013219. https://doi.org/10.9999/jfd.2019.0145\n"
    "3. Castellanos, D. (2017). Phonological drift in isolated island dialects. Journal of Language "
    "Variation, 30(1), 77\u201398. https://doi.org/10.9999/jlv.2018.0077\n"
    "4. Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion in sintered ceramics. Materials "
    "Interfaces Quarterly, 45(4), 512\u2013533. https://doi.org/10.9999/miq.2021.0512\n"
    "5. Haddad, F., & Pritchard, O. (2016). Groundwater recharge beneath irrigated orchards. Journal of "
    "Hydrological Exchange, 21(2), 33\u201351.\n"
    "6. Kowalczyk, J., & Ferreira, M. (2022). Acoustic signatures of collapsing glacier caves. Journal of "
    "Cryosphere Acoustics, 4(1), 1\u201319. https://doi.org/10.9999/jca.2022.0001\n"
    "7. see also the notes from the 2019 workshop and the slides\n"
)


def _words_of(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


class PasteWorld:
    """The fake network of :data:`WORKS` (module docstring). ``requests`` lists every request."""

    def __init__(self, works: dict[str, Work] | None = None, *, others_unavailable: bool = False) -> None:
        self.works = dict(WORKS if works is None else works)
        self.requests: list[HttpRequest] = []
        #: Answer registries other than doi.org/ra, Crossref and OpenAlex with 503 (instead of
        #: failing the test), for a run with the default registries enabled.
        self.others_unavailable = others_unavailable

    def send(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        status, ctype, body = self._answer(request)
        return HttpResponse(
            request_fingerprint=request.fingerprint(),
            status=status,
            headers=(("content-type", ctype),),
            body=body,
            retrieved_at=T0,
        )

    def _crossref(self, doi: str) -> dict[str, object]:
        w = self.works[doi]
        return {
            "DOI": doi,
            "type": w.kind,
            **({"subtype": "preprint"} if w.kind == "posted-content" else {}),
            "title": [w.title],
            **({"subtitle": list(w.subtitle)} if w.subtitle else {}),
            **({"publisher": w.publisher} if w.publisher else {}),
            **({"article-number": w.article_number} if w.article_number else {}),
            "author": [
                {"name": f, "sequence": "first" if i == 0 else "additional"}
                if not g and w.groups_as_literals
                else {
                    **({"given": g} if g else {}),
                    "family": f,
                    "sequence": "first" if i == 0 else "additional",
                }
                for i, (g, f) in enumerate(w.authors)
            ],
            "container-title": [w.journal] if w.journal else [],
            "volume": w.volume,
            "issue": w.issue,
            "page": w.pages,
            "issued": {"date-parts": [[w.year]]},
            "published": {"date-parts": [[w.year]]},
            **(
                {
                    "relation": {
                        kind: [{"id-type": "doi", "id": d, "asserted-by": "subject"} for d in dois]
                        for kind, dois in w.relations
                    }
                }
                if w.relations
                else {}
            ),
        }

    def _openalex(self, doi: str) -> dict[str, object]:
        w = self.works[doi]
        first, _, last = w.pages.partition("-")
        return {
            "id": "https://openalex.org/W" + str(sorted(self.works).index(doi) + 100),
            "doi": "https://doi.org/" + doi,
            "title": w.openalex_title or w.title,
            "display_name": w.openalex_title or w.title,
            "publication_year": w.year,
            "type": "preprint" if w.kind == "posted-content" else "article",
            "authorships": [
                {
                    "author_position": "first" if i == 0 else "middle",
                    "author": {"display_name": f"{g} {f}".strip()},
                    "raw_author_name": f"{g} {f}".strip(),
                }
                for i, (g, f) in enumerate(w.authors)
            ],
            "primary_location": {
                "source": {"display_name": w.journal, "type": "journal"} if w.journal else None
            },
            "biblio": {"volume": w.volume, "issue": w.issue, "first_page": first, "last_page": last or None},
            "ids": {"doi": "https://doi.org/" + doi},
        }

    def _knows(self, provider: str, doi: str) -> bool:
        w = self.works.get(doi)
        return w is not None and provider not in w.hidden

    def _search(self, query: str) -> list[str]:
        words = _words_of(query)
        return [
            doi
            for doi, w in sorted(self.works.items())
            if len(words & _words_of(w.title)) >= max(2, len(_words_of(w.title)) // 2)
        ]

    def _answer(self, request: HttpRequest) -> tuple[int, str, bytes]:
        url = request.url.rstrip("/")
        if request.provider == "doi_ra":
            dois = [q.identifier.value for q in request.queries if q.identifier is not None]
            body = [
                {"DOI": d, "RA": "Crossref"}
                if self._knows("doi_ra", d.casefold())
                else {"DOI": d, "status": "DOI does not exist"}
                for d in dois
            ]
            return 200, "application/json;charset=UTF-8", json.dumps(body).encode()
        if request.provider == "crossref":
            if url.endswith("/works"):
                query = " ".join(v for k, v in request.params if k.startswith("query"))
                items = [self._crossref(d) for d in self._search(query) if self._knows("crossref", d)]
                message = {"facets": {}, "total-results": len(items), "items": items, "items-per-page": 10}
                head = {"status": "ok", "message-type": "work-list", "message-version": "1.0.0"}
                return 200, "application/json", json.dumps({**head, "message": message}).encode()
            m = re.search(r"/works/(.+)$", url)
            doi = unquote(m.group(1)).casefold() if m else ""
            if self._knows("crossref", doi):
                head = {"status": "ok", "message-type": "work", "message-version": "1.0.0"}
                return 200, "application/json", json.dumps({**head, "message": self._crossref(doi)}).encode()
            return 404, "text/plain", b"Resource not found."
        if request.provider == "openalex":
            if url.endswith("/works"):
                params = dict(request.params)
                if "doi:" in params.get("filter", ""):
                    found = [d.casefold() for d in re.findall(r"10\.[^|,]+", params["filter"])]
                    dois = [d for d in found if self._knows("openalex", d)]
                else:
                    query = " ".join(v for k, v in request.params if k in ("search", "filter"))
                    dois = [d for d in self._search(query) if self._knows("openalex", d)]
                results = [self._openalex(d) for d in dois]
                meta = {
                    "count": len(results),
                    "db_response_time_ms": 1,
                    "page": 1,
                    "per_page": 10,
                    "groups_count": None,
                }
                body = {"meta": meta, "results": results, "group_by": []}
                return 200, "application/json", json.dumps(body).encode()
            m = re.search(r"/works/(?:https://doi.org/|doi:)(.+)$", url)
            doi = unquote(m.group(1)).casefold() if m else ""
            if self._knows("openalex", doi):
                return 200, "application/json", json.dumps(self._openalex(doi)).encode()
            return (
                404,
                "application/json",
                json.dumps({"error": "Not Found", "message": "not found"}).encode(),
            )
        if self.others_unavailable:
            return 503, "text/plain", b"Service unavailable."
        raise AssertionError(f"unexpected provider {request.provider}")
