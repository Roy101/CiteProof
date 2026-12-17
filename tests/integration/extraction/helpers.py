"""Shared builders for the extraction integration tests: a run context, the front stages over
files on disk, the PDF fixture corpus and small synthetic records."""

from __future__ import annotations

import atexit
import json
import shutil
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.core.normalize.records import normalize_records
from citeproof.core.rules.checks import builtin_registry
from citeproof.model.document import Document
from citeproof.model.enums import Confidence, ProvenanceKind, RecordSourceFormat
from citeproof.model.fields import FieldValue, Provenance, Uncertainty
from citeproof.model.location import SourceLocation
from citeproof.model.record import BibRecord
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages import align, ingest, normalize, parse
from citeproof.pipeline.wiring import load_relevance_table
from citeproof.plugins import PluginSet

ROOT = Path(__file__).resolve().parents[3]
PDF_FIXTURES = ROOT / "tests" / "fixtures" / "pdf"
PDF_SOURCES = PDF_FIXTURES / "src"
AS_OF = "2026-12-11"

CORPUS: list[dict[str, Any]] = json.loads((PDF_FIXTURES / "corpus.json").read_text(encoding="utf-8"))[
    "fixtures"
]
WITH_REFERENCES = [f["name"] for f in CORPUS if f["references"] > 0]
HYPERREF = [f["name"] for f in CORPUS if f["hyperref"] and f["references"] > 0]
NO_HYPERREF = [f["name"] for f in CORPUS if not f["hyperref"] and f["references"] > 0]

SOURCE_FORMATS = (RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY)


def meta(name: str) -> dict[str, Any]:
    for f in CORPUS:
        if f["name"] == name:
            return f
    raise KeyError(name)


def run_context(config: CiteProofConfig | None = None, command: str = "check") -> RunContext:
    return RunContext(
        config=config or CiteProofConfig(),
        options=RunOptions(command=command, as_of=AS_OF),
        as_of_date=AS_OF,
        checks=builtin_registry(),
        plugins=PluginSet(),
        relevance=load_relevance_table(),
    )


@dataclass(frozen=True)
class Front:
    """The outputs of ingest, parse, normalize and align over one project."""

    parsed: parse.ParseOut
    normalized: Document
    aligned: align.AlignOut

    @property
    def document(self) -> Document:
        assert self.aligned.document is not None
        return self.aligned.document

    def by_id(self) -> dict[str, BibRecord]:
        return {r.record_id: r for r in self.document.records}

    def records(self, *formats: RecordSourceFormat) -> list[BibRecord]:
        return [r for r in self.document.records if r.source_format in formats]


def run_front(root: Path, paths: Sequence[str], config: CiteProofConfig | None = None) -> Front:
    ctx = run_context(config)
    ing = ingest.run(ctx, ingest.IngestIn(paths=tuple(paths), root=str(root)))
    parsed = parse.run(ctx, parse.ParseIn(ing.artifacts, ing.contents))
    doc = normalize.run(ctx, normalize.NormalizeIn(parsed.document)).document
    aligned = align.run(ctx, align.AlignIn(doc))
    return Front(parsed=parsed, normalized=doc, aligned=aligned)


def corpus_project(tmp: Path, name: str, extensions: Iterable[str], *, bib: str | None = None) -> list[str]:
    """Copy fixture ``name`` (``pdf``, ``bbl``, ``aux``, ``bcf``, ``tex``) and its ``.bib``
    into ``tmp``; return the project-relative paths."""
    paths: list[str] = []
    for ext in extensions:
        src = PDF_SOURCES / f"{name}.tex" if ext == "tex" else PDF_FIXTURES / f"{name}.{ext}"
        shutil.copy(src, tmp / src.name)
        paths.append(src.name)
    bib_name = bib if bib is not None else meta(name)["bib"]
    if bib_name:
        shutil.copy(PDF_SOURCES / bib_name, tmp / bib_name)
        paths.append(bib_name)
    return paths


def oracle_keys(name: str) -> list[str]:
    """The keys of the fixture's reference list in printed order: bibtex writes the ``.bbl``
    in the order the list is typeset, so item i of the ``.bbl`` is entry i of the PDF."""
    from citeproof.formats.bbl.thebibliography import read_bbl

    return [r.key or "" for r in read_bbl((PDF_FIXTURES / f"{name}.bbl").read_bytes()).records]


def pdf_to_source(front: Front) -> dict[int, tuple[str, str]]:
    """PDF entry ordinal -> (key of the linked ``.bib`` entry, link method)."""
    by_id = front.by_id()
    out: dict[int, tuple[str, str]] = {}
    for link in front.aligned.links:
        left, right = by_id[link.left_record_id], by_id[link.right_record_id]
        if right.source_format is RecordSourceFormat.PDF_REFERENCE and left.source_format in SOURCE_FORMATS:
            assert right.ordinal not in out, "two .bib links for one PDF reference"
            out[right.ordinal] = (left.key or "", link.method.value)
    return out


# -- synthetic records ----------------------------------------------------------------------------

BIB_ID = "b" * 64
PDF_ID = "d" * 64
BBL_ID = "c" * 64


def _fv(
    name: str, value: str, confidence: Confidence = Confidence.HIGH, reasons: Sequence[str] = ()
) -> FieldValue:
    kind = ProvenanceKind.EXTRACTED if confidence is not Confidence.EXACT else ProvenanceKind.INPUT
    return FieldValue(
        name=name,
        value=value,
        raw=value if kind is ProvenanceKind.INPUT else None,
        provenance=Provenance(kind=kind),
        uncertainty=Uncertainty(confidence=confidence, reasons=tuple(sorted(reasons))),
    )


def record(
    artifact: str,
    ordinal: int,
    fmt: RecordSourceFormat,
    *,
    key: str | None = None,
    label: str | None = None,
    anchor: str | None = None,
    fields: Mapping[str, str] | None = None,
    field_uncertainty: Mapping[str, tuple[Confidence, tuple[str, ...]]] | None = None,
    entry_type: str = "article",
    uncertainty: Uncertainty | None = None,
) -> BibRecord:
    exact = fmt in SOURCE_FORMATS
    fvs: dict[str, FieldValue] = {}
    for name, value in sorted((fields or {}).items()):
        conf, reasons = (field_uncertainty or {}).get(
            name, (Confidence.EXACT if exact else Confidence.HIGH, ())
        )
        fvs[name] = _fv(name, value, conf, reasons)
    return BibRecord(
        record_id=f"{artifact[:16]}:{ordinal}",
        artifact_id=artifact,
        ordinal=ordinal,
        source_format=fmt,
        key=key,
        label=label,
        entry_type=entry_type,
        original_entry_type=entry_type,
        fields=fvs,
        raw_text=" ".join(fvs[n].value or "" for n in fvs) or "x",
        location=SourceLocation(
            artifact_id=artifact,
            path="refs.bib"
            if exact
            else "paper.pdf"
            if fmt is RecordSourceFormat.PDF_REFERENCE
            else "paper.bbl",
            logical=f"cite.{anchor}" if anchor else None,
        ),
        uncertainty=uncertainty or Uncertainty(confidence=Confidence.EXACT if exact else Confidence.HIGH),
    )


def normalized(records: Iterable[BibRecord]) -> tuple[BibRecord, ...]:
    return normalize_records(tuple(sorted(records, key=lambda r: (r.artifact_id, r.ordinal))), ())


WORKS: dict[str, dict[str, str]] = {
    "he2016deep": {
        "author": "He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian",
        "title": "Deep residual learning for image recognition",
        "booktitle": "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition",
        "year": "2016",
        "pages": "770--778",
    },
    "vaswani2017attention": {
        "author": "Vaswani, Ashish and Shazeer, Noam and Parmar, Niki",
        "title": "Attention is all you need",
        "booktitle": "Advances in Neural Information Processing Systems",
        "year": "2017",
        "pages": "5998--6008",
    },
    "lecun2015deep": {
        "author": "LeCun, Yann and Bengio, Yoshua and Hinton, Geoffrey",
        "title": "Deep learning",
        "journal": "Nature",
        "year": "2015",
        "volume": "521",
        "pages": "436--444",
    },
    "shannon1948mathematical": {
        "author": "Shannon, Claude E.",
        "title": "A mathematical theory of communication",
        "journal": "Bell System Technical Journal",
        "year": "1948",
        "volume": "27",
        "pages": "379--423",
    },
}


EN_DASH = chr(0x2013)


def printed(work: str) -> dict[str, str]:
    """A PDF rendering of ``work``: initials only, en-dash page ranges."""
    w = dict(WORKS[work])
    names = []
    for person in w["author"].split(" and "):
        family, given = person.split(", ")
        names.append(f"{family}, {given[0]}.")
    w["author"] = " and ".join(names)
    w["pages"] = w["pages"].replace("--", EN_DASH)
    return w


def scratch_dir(prefix: str) -> Path:
    """A fresh temporary directory, removed when the interpreter exits (for cached helpers that
    cannot use pytest's ``tmp_path``)."""
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    atexit.register(shutil.rmtree, tmp, True)
    return tmp


def alignment_json() -> bytes:
    """Canonical JSON of the links, resolved citations and findings of two corpus projects
    (target of the fresh-interpreter determinism test)."""
    from citeproof.model.base import canonical_dumps

    out: list[object] = []
    for name, extensions in (("chicago", ("pdf", "bbl", "tex")), ("vancouver", ("pdf",))):
        tmp = scratch_dir("citeproof-det-")
        front = run_front(tmp, corpus_project(tmp, name, extensions))
        out.append(
            {
                "links": [link.model_dump(mode="json") for link in front.aligned.links],
                "citations": [c.model_dump(mode="json") for c in front.document.citations],
                "findings": {
                    k: [f.model_dump(mode="json") for f in v] for k, v in front.aligned.findings.items()
                },
            }
        )
    return canonical_dumps(out)
