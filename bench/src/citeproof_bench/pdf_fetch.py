"""``citeproof-bench fetch oa-pdfs``: download and verify the PDFs of suite ``E``.

The documents are listed in ``bench/data/sources_e.toml`` (the ``E`` section of the benchmark
sources). Every document has a pinned PDF and, where one exists, a pinned *gold source*: the
arXiv e-print (LaTeX source with the ``.bbl``) or the publisher's JATS XML. Both are pinned by
SHA-256 and carry a licence id that is checked against :data:`LICENCES`.

* Downloads go into a local folder outside the repository (``--out``, default
  ``$XDG_CACHE_HOME/citeproof-bench/oa-pdfs``). PDFs are never committed.
* Requests are made one at a time with a fixed minimum interval per host (arXiv asks for at
  least 3 seconds), a generic User-Agent and no contact details. A failed request is
  reported as unavailable and is not retried.
* A file already present with the pinned SHA-256 is not downloaded again.
* A downloaded file whose SHA-256 differs from the pin is an integrity error (exit 3). With
  ``--pin``, documents that have no pin yet are pinned: the computed SHA-256 values are
  written back to the sources file. An existing pin is never changed.
* Negative controls (a rasterised, text-less copy and an encrypted copy) are derived locally
  from a pinned document with fixed, versioned procedures; their SHA-256 is pinned too.
* ``manifest.json`` in the output folder lists every file with its SHA-256, size, licence and
  redistribution status, sorted by path.

JATS gold sources must state their licence in the XML itself; the licence found there must
equal the pinned licence id. arXiv licences are pinned from the arXiv OAI-PMH record.

Exit codes: 0 success, 2 usage, 3 data integrity (checksum or licence mismatch, unavailable
source, unknown document id).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Final, Literal

import httpx
import typer

__all__ = [
    "DEFAULT_SOURCES",
    "DERIVATIONS",
    "FROZEN_DERIVATIONS",
    "LICENCES",
    "USER_AGENT",
    "DocumentSource",
    "FetchOutcome",
    "FetchReport",
    "HttpGetter",
    "IntegrityError",
    "PoliteGetter",
    "default_out_dir",
    "derive_document",
    "dump_sources",
    "fetch_oa_pdfs",
    "jats_licence",
    "load_sources",
    "register",
    "run_fetch",
    "sha256_hex",
]

#: The committed list of suite ``E`` documents.
DEFAULT_SOURCES: Final = Path(__file__).resolve().parents[2] / "data" / "sources_e.toml"

USER_AGENT: Final = "citeproof-bench/0.1 (benchmark corpus sourcing)"

#: Minimum seconds between two requests to one host (arXiv: one request every 3 seconds).
HOST_INTERVALS: Final[dict[str, float]] = {
    "export.arxiv.org": 3.5,
    "arxiv.org": 3.5,
    "oaipmh.arxiv.org": 3.5,
}
DEFAULT_INTERVAL: Final = 1.5
MAX_BYTES: Final = 64 * 1024 * 1024

#: Licence ids accepted for suite ``E`` and whether they allow redistribution of the PDF.
#: arXiv's non-exclusive distribution licence allows reading and local evaluation of a copy
#: fetched from arXiv, not redistribution: such documents are ``fetch-on-demand`` only.
LICENCES: Final[dict[str, bool]] = {
    "CC-BY-4.0": True,
    "CC-BY-3.0": True,
    "CC0-1.0": True,
    "MIT": True,
    "arXiv-nonexclusive-1.0": False,
}

#: Licence URLs (as printed in JATS or arXiv records) and the licence id they denote.
LICENCE_URLS: Final[dict[str, str]] = {
    "creativecommons.org/licenses/by/4.0": "CC-BY-4.0",
    "creativecommons.org/licenses/by/3.0": "CC-BY-3.0",
    "creativecommons.org/publicdomain/zero/1.0": "CC0-1.0",
    "arxiv.org/licenses/nonexclusive-distrib/1.0": "arXiv-nonexclusive-1.0",
}

Group = Literal["arxiv", "publisher", "humanities", "negative", "synthetic"]
GoldKind = Literal["arxiv-eprint", "jats", "fixture", "none"]

#: Versioned derivations of negative controls.
DERIVATIONS: Final[tuple[str, ...]] = ("rasterize@1", "encrypt@1")
#: Derivations whose output is not byte-reproducible; their pinned output is a frozen artefact.
FROZEN_DERIVATIONS: Final[frozenset[str]] = frozenset({"encrypt@1"})

EXIT_OK: Final = 0
EXIT_USAGE: Final = 2
EXIT_DATA: Final = 3


class IntegrityError(Exception):
    """A pinned file, licence or source is missing or differs from its pin."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = tuple(problems)


@dataclass(frozen=True)
class DocumentSource:
    """One suite ``E`` document as listed in ``sources_e.toml``."""

    id: str
    group: Group
    title: str
    licence: str
    attribution: str
    selection: str
    style: str = ""
    layout: str = ""
    citation_mode: str = ""
    pinned_set: bool = False
    pdf_url: str = ""
    pdf_path: str = ""
    pdf_sha256: str = ""
    gold_kind: GoldKind = "none"
    gold_url: str = ""
    gold_path: str = ""
    gold_sha256: str = ""
    derived_from: str = ""
    derivation: str = ""
    expect_no_references: bool = False
    retrieved: str = ""
    notes: str = ""

    @property
    def redistribution(self) -> str:
        return "yes" if LICENCES.get(self.licence, False) else "fetch-on-demand"

    @property
    def pdf_name(self) -> str:
        return f"{self.id}.pdf"

    @property
    def gold_name(self) -> str:
        ext = {"arxiv-eprint": ".src", "jats": ".xml"}.get(self.gold_kind, "")
        return f"{self.id}.gold{ext}" if ext else ""


_FIELDS: Final = tuple(DocumentSource.__dataclass_fields__)


def load_sources(path: Path = DEFAULT_SOURCES) -> tuple[DocumentSource, ...]:
    """The documents of ``path``, validated (ids unique, licences known, derivations known)."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    docs: list[DocumentSource] = []
    problems: list[str] = []
    for raw in data.get("document", []):
        unknown = sorted(set(raw) - set(_FIELDS))
        if unknown:
            problems.append(f"{raw.get('id', '?')}: unknown keys {unknown}")
            continue
        try:
            doc = DocumentSource(**raw)
        except TypeError as exc:
            problems.append(f"{raw.get('id', '?')}: {type(exc).__name__}")
            continue
        problems.extend(_validate(doc))
        docs.append(doc)
    ids = [d.id for d in docs]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"duplicate document id {dup}")
    by_id = {d.id: d for d in docs}
    for d in docs:
        if d.derived_from and d.derived_from not in by_id:
            problems.append(f"{d.id}: derived_from {d.derived_from} is not listed")
    if problems:
        raise IntegrityError(problems)
    return tuple(sorted(docs, key=lambda d: d.id))


_SHA_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_ID_RE: Final = re.compile(r"^[a-z0-9][a-z0-9.\-]*$")


def _validate(d: DocumentSource) -> list[str]:
    out: list[str] = []
    if not _ID_RE.match(d.id):
        out.append(f"{d.id}: id must be lower-case letters, digits, '.' and '-'")
    if d.licence not in LICENCES:
        out.append(f"{d.id}: licence {d.licence!r} is not on the allow-list")
    if d.group not in ("arxiv", "publisher", "humanities", "negative", "synthetic"):
        out.append(f"{d.id}: unknown group {d.group!r}")
    if d.gold_kind not in ("arxiv-eprint", "jats", "fixture", "none"):
        out.append(f"{d.id}: unknown gold_kind {d.gold_kind!r}")
    sources = [bool(d.pdf_url), bool(d.pdf_path), bool(d.derivation)]
    if sum(sources) != 1:
        out.append(f"{d.id}: exactly one of pdf_url, pdf_path and derivation is required")
    if d.derivation and (d.derivation not in DERIVATIONS or not d.derived_from):
        out.append(f"{d.id}: derivation must be one of {DERIVATIONS} with derived_from")
    for name in ("pdf_sha256", "gold_sha256"):
        value = getattr(d, name)
        if value and not _SHA_RE.match(value):
            out.append(f"{d.id}: {name} is not a lower-case SHA-256")
    if d.gold_kind in ("arxiv-eprint", "jats") and not d.gold_url:
        out.append(f"{d.id}: gold_kind {d.gold_kind} needs gold_url")
    if d.gold_kind == "fixture" and not d.gold_path:
        out.append(f"{d.id}: gold_kind fixture needs gold_path")
    for url in (d.pdf_url, d.gold_url):
        if url and not url.startswith("https://"):
            out.append(f"{d.id}: only https URLs are allowed")
    return out


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def dump_sources(docs: Iterable[DocumentSource], header: str) -> str:
    """Canonical TOML text of ``docs`` (sorted by id, fields in declaration order, defaults omitted)."""
    defaults = DocumentSource(id="x", group="arxiv", title="", licence="", attribution="", selection="")
    lines = [header.rstrip("\n"), ""] if header else []
    for d in sorted(docs, key=lambda d: d.id):
        lines.append("[[document]]")
        for name in _FIELDS:
            value = getattr(d, name)
            if name not in (
                "id",
                "group",
                "title",
                "licence",
                "attribution",
                "selection",
            ) and value == getattr(defaults, name):
                continue
            if isinstance(value, bool):
                lines.append(f"{name} = {'true' if value else 'false'}")
            else:
                lines.append(f"{name} = {_toml_str(str(value))}")
        lines.append("")
    return "\n".join(lines)


def _header_of(path: Path) -> str:
    """The leading comment block and ``[meta]`` table of a sources file (kept verbatim on --pin)."""
    text = path.read_text(encoding="utf-8")
    cut = text.find("[[document]]")
    return text if cut < 0 else text[:cut]


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# -- HTTP -----------------------------------------------------------------------------------------


class HttpGetter:
    """The download port: ``get(url) -> bytes``; raises :class:`SourceUnavailable` on failure."""

    def get(self, url: str) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError


class SourceUnavailable(Exception):
    """A download failed (HTTP status, transport error or size limit). Never retried."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{url}: {reason}")
        self.url = url
        self.reason = reason


class PoliteGetter(HttpGetter):
    """Sequential GET requests with a minimum interval per host and no retries."""

    def __init__(
        self,
        *,
        timeout: float = 120.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )
        self._sleep = sleep
        self._clock = clock
        self._last: dict[str, float] = {}
        self.requests = 0

    def _pace(self, host: str) -> None:
        interval = HOST_INTERVALS.get(host, DEFAULT_INTERVAL)
        last = self._last.get(host)
        if last is not None:
            wait = interval - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last[host] = self._clock()

    def get(self, url: str) -> bytes:
        self._pace(httpx.URL(url).host)
        self.requests += 1
        try:
            response = self._client.get(url)
        except httpx.HTTPError as exc:
            raise SourceUnavailable(url, type(exc).__name__) from None
        if response.status_code != 200:
            raise SourceUnavailable(url, f"http {response.status_code}")
        if str(response.url).split(":", 1)[0] != "https":
            raise SourceUnavailable(url, "redirected to a non-https URL")
        body = response.content
        if len(body) > MAX_BYTES:
            raise SourceUnavailable(url, "response larger than the size limit")
        return body

    def close(self) -> None:
        self._client.close()


# -- licences -------------------------------------------------------------------------------------


_LICENSE_HREF: Final = re.compile(
    rb"<(?:license|ali:license_ref)\b[^>]*?(?:xlink:href=\"([^\"]+)\"|>([^<]+)</ali:license_ref)", re.S
)


def jats_licence(xml: bytes) -> str | None:
    """The licence id stated in a JATS document's ``<license>`` element (``None``: none found)."""
    found: list[str] = []
    for m in _LICENSE_HREF.finditer(xml):
        url = (m.group(1) or m.group(2) or b"").decode("utf-8", "replace")
        found.append(url)
    for m in re.finditer(rb"<license\b.*?</license>", xml, re.S):
        found.extend(
            u.decode("utf-8", "replace")
            for u in re.findall(rb"creativecommons\.org/[a-z]+/[a-z\-]+/[0-9.]+", m.group(0))
        )
    for url in found:
        for key, licence in LICENCE_URLS.items():
            if key in url:
                return licence
    return None


def _is_pdf(data: bytes) -> bool:
    return data[:1024].lstrip().startswith(b"%PDF-")


# -- derivations ----------------------------------------------------------------------------------


def derive_document(derivation: str, parent_pdf: bytes) -> bytes:
    """Deterministic negative controls derived from ``parent_pdf``.

    * ``rasterize@1``: the last two pages rendered at 100 dpi in greyscale with PDFium and
      written as an image-only PDF by Pillow (no text layer; a scanned document).
    * ``encrypt@1``: the whole document re-written by Ghostscript with a user password, so it
      cannot be opened without the password. Ghostscript keys the encryption with a document
      ID it generates itself, so this derivation is not byte-reproducible: the pinned copy is a
      frozen artefact kept in the release deposit, and a re-derived file is reported as
      differing from the pin (:data:`FROZEN_DERIVATIONS`).
    """
    if derivation == "rasterize@1":
        return _rasterize(parent_pdf)
    if derivation == "encrypt@1":
        return _encrypt(parent_pdf)
    raise IntegrityError([f"unknown derivation {derivation}"])


def _rasterize(pdf: bytes) -> bytes:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(pdf)
    try:
        n = len(doc)
        images = []
        for index in range(max(0, n - 2), n):
            page = doc[index]
            bitmap = page.render(scale=100 / 72, grayscale=True)
            images.append(bitmap.to_pil().convert("L"))
            page.close()
    finally:
        doc.close()
    buf = io.BytesIO()
    images[0].save(buf, format="PDF", save_all=True, append_images=images[1:], resolution=100.0)
    return _strip_pil_dates(buf.getvalue())


def _strip_pil_dates(pdf: bytes) -> bytes:
    """Pillow writes the current time into the info dictionary; replace it with the epoch."""
    return re.sub(rb"\(D:\d{14}[^)]*\)", b"(D:19700101000000Z)", pdf)


def _encrypt(pdf: bytes) -> bytes:
    gs = shutil.which("gs")
    if gs is None:
        raise IntegrityError(["encrypt@1 needs Ghostscript (gs), which is not installed"])
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.pdf"
        dst = Path(tmp) / "out.pdf"
        src.write_bytes(pdf)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "SOURCE_DATE_EPOCH": "0"}
        cmd = [
            gs,
            "-q",
            "-dSAFER",
            "-dBATCH",
            "-dNOPAUSE",
            "-sDEVICE=pdfwrite",
            "-sOwnerPassword=citeproof-bench-owner",
            "-sUserPassword=citeproof-bench-user",
            "-dEncryptionR=3",
            "-dKeyLength=128",
            "-dPermissions=-3904",
            f"-sOutputFile={dst}",
            str(src),
        ]
        proc = subprocess.run(  # noqa: S603 - fixed argv, resolved executable, no shell
            cmd, env=env, capture_output=True, timeout=300, check=False
        )
        if proc.returncode != 0 or not dst.is_file():
            raise IntegrityError([f"encrypt@1 failed with Ghostscript exit code {proc.returncode}"])
        return dst.read_bytes()


# -- fetching -------------------------------------------------------------------------------------


@dataclass
class FetchOutcome:
    """What happened to one document."""

    id: str
    pdf: str = "missing"  # downloaded | reused | derived | repository | missing | unavailable | mismatch
    gold: str = "none"
    pdf_sha256: str = ""
    gold_sha256: str = ""
    problems: list[str] = field(default_factory=list)


@dataclass
class FetchReport:
    outcomes: list[FetchOutcome]
    requests: int
    pinned: tuple[DocumentSource, ...]

    @property
    def problems(self) -> list[str]:
        return [p for o in self.outcomes for p in o.problems]

    @property
    def ok(self) -> bool:
        return not self.problems


def default_out_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "citeproof-bench" / "oa-pdfs"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _obtain(
    *,
    name: str,
    pin: str,
    url: str,
    repo_path: str,
    out: Path,
    getter: HttpGetter,
    offline: bool,
) -> tuple[str, bytes | None, str]:
    """``(status, data, problem)`` for one file."""
    target = out / name
    if target.is_file():
        data = target.read_bytes()
        if pin and sha256_hex(data) == pin:
            return "reused", data, ""
    if repo_path:
        path = _repo_root() / repo_path
        if not path.is_file():
            return "missing", None, f"{name}: repository file {repo_path} is missing"
        return "repository", path.read_bytes(), ""
    if offline:
        return "missing", None, f"{name}: not in {out} (run without --offline)"
    try:
        data = getter.get(url)
    except SourceUnavailable as exc:
        return "unavailable", None, f"{name}: unavailable ({exc.reason})"
    return "downloaded", data, ""


def fetch_oa_pdfs(
    docs: Sequence[DocumentSource],
    out: Path,
    getter: HttpGetter,
    *,
    pin: bool = False,
    offline: bool = False,
    only: Sequence[str] = (),
) -> FetchReport:
    """Fetch, derive and verify the documents ``docs`` into ``out`` and write ``manifest.json``.

    Returns the report; with ``pin`` the returned ``pinned`` documents carry the SHA-256 values
    computed for documents that had none (existing pins are never replaced).
    """
    out.mkdir(parents=True, exist_ok=True)
    by_id = {d.id: d for d in docs}
    unknown = sorted(set(only) - set(by_id))
    if unknown:
        raise IntegrityError([f"unknown document id {u}" for u in unknown])
    selected = [d for d in docs if not only or d.id in only]
    selected_ids = {d.id for d in selected}
    # Parents first, so derived documents can be built from them.
    parents = sorted(
        {d.derived_from for d in selected if d.derived_from and d.derived_from not in selected_ids}
    )
    order = [by_id[p] for p in parents] + sorted(selected, key=lambda d: (bool(d.derivation), d.id))
    outcomes: dict[str, FetchOutcome] = {}
    pinned: dict[str, DocumentSource] = {d.id: d for d in docs}
    pdf_bytes: dict[str, bytes] = {}
    for d in order:
        if d.id in outcomes:
            continue
        o = FetchOutcome(d.id)
        outcomes[d.id] = o
        # PDF
        if d.derivation:
            parent = pdf_bytes.get(d.derived_from)
            if parent is None:
                o.pdf = "missing"
                o.problems.append(f"{d.pdf_name}: parent {d.derived_from} is not available")
            else:
                target = out / d.pdf_name
                if target.is_file() and d.pdf_sha256 and sha256_hex(target.read_bytes()) == d.pdf_sha256:
                    o.pdf, data = "reused", target.read_bytes()
                else:
                    o.pdf, data = "derived", derive_document(d.derivation, parent)
                _check_and_store(d, o, data, "pdf", out, pin, pinned)
                pdf_bytes[d.id] = data
        else:
            status, got, problem = _obtain(
                name=d.pdf_name,
                pin=d.pdf_sha256,
                url=d.pdf_url,
                repo_path=d.pdf_path,
                out=out,
                getter=getter,
                offline=offline,
            )
            o.pdf = status
            if problem:
                o.problems.append(problem)
            if got is not None:
                if not _is_pdf(got):
                    o.pdf = "mismatch"
                    o.problems.append(f"{d.pdf_name}: the response is not a PDF")
                else:
                    _check_and_store(d, o, got, "pdf", out, pin, pinned)
                    pdf_bytes[d.id] = got
        # gold source
        if d.gold_kind in ("arxiv-eprint", "jats"):
            status, got, problem = _obtain(
                name=d.gold_name,
                pin=d.gold_sha256,
                url=d.gold_url,
                repo_path="",
                out=out,
                getter=getter,
                offline=offline,
            )
            o.gold = status
            if problem:
                o.problems.append(problem)
            if got is not None:
                if d.gold_kind == "jats":
                    stated = jats_licence(got)
                    if stated != d.licence:
                        o.problems.append(
                            f"{d.gold_name}: the XML states licence {stated}, pinned {d.licence}"
                        )
                _check_and_store(d, o, got, "gold", out, pin, pinned)
        elif d.gold_kind == "fixture":
            stem = _repo_root() / d.gold_path
            present = all(stem.with_name(stem.name + ext).is_file() for ext in (".bbl", ".aux"))
            o.gold = "repository" if present else "missing"
            if not present:
                o.problems.append(f"{d.id}: fixture gold {d.gold_path} is missing")
    report = FetchReport(
        outcomes=[outcomes[k] for k in sorted(outcomes) if k in selected_ids],
        requests=getattr(getter, "requests", 0),
        pinned=tuple(sorted(pinned.values(), key=lambda d: d.id)),
    )
    _write_manifest(out, docs)
    return report


def _check_and_store(
    d: DocumentSource,
    o: FetchOutcome,
    data: bytes,
    which: Literal["pdf", "gold"],
    out: Path,
    pin: bool,
    pinned: dict[str, DocumentSource],
) -> None:
    digest = sha256_hex(data)
    expected = d.pdf_sha256 if which == "pdf" else d.gold_sha256
    name = d.pdf_name if which == "pdf" else d.gold_name
    if which == "pdf":
        o.pdf_sha256 = digest
    else:
        o.gold_sha256 = digest
    if expected and digest != expected:
        if which == "pdf":
            o.pdf = "mismatch"
        else:
            o.gold = "mismatch"
        if which == "pdf" and d.derivation in FROZEN_DERIVATIONS:
            o.problems.append(
                f"{name}: {d.derivation} is not byte-reproducible; copy the frozen file with SHA-256 "
                f"{expected} from the release deposit into the output folder"
            )
        else:
            o.problems.append(f"{name}: SHA-256 {digest} differs from the pin {expected}")
        return
    if not expected:
        if not pin:
            o.problems.append(f"{name}: no SHA-256 pinned (run with --pin to pin it)")
            return
        current = pinned[d.id]
        pinned[d.id] = (
            replace(current, pdf_sha256=digest) if which == "pdf" else replace(current, gold_sha256=digest)
        )
    if (which == "pdf" and d.pdf_path) or (which == "gold" and d.gold_kind == "fixture"):
        return
    target = out / name
    if not target.is_file() or sha256_hex(target.read_bytes()) != digest:
        target.write_bytes(data)


def _write_manifest(out: Path, docs: Sequence[DocumentSource]) -> None:
    rows = []
    for d in sorted(docs, key=lambda d: d.id):
        for name, kind in ((d.pdf_name, "pdf"), (d.gold_name, d.gold_kind)):
            if not name:
                continue
            path = out / name
            if not path.is_file():
                continue
            data = path.read_bytes()
            rows.append(
                {
                    "path": name,
                    "document": d.id,
                    "kind": kind,
                    "sha256": sha256_hex(data),
                    "size": len(data),
                    "licence": d.licence,
                    "redistribution": d.redistribution,
                    "attribution": d.attribution,
                }
            )
    text = json.dumps(
        {"files": rows, "format": "citeproof-bench-oa-pdfs", "version": 1}, sort_keys=True, indent=1
    )
    (out / "manifest.json").write_text(text + "\n", encoding="utf-8")


# -- command --------------------------------------------------------------------------------------


def run_fetch(
    *,
    sources: Path,
    out: Path,
    pin: bool,
    offline: bool,
    only: Sequence[str],
    getter: HttpGetter | None = None,
) -> int:
    """The command body; returns the exit code."""
    try:
        docs = load_sources(sources)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        typer.echo(f"error: cannot read {sources}: {type(exc).__name__}", err=True)
        return EXIT_USAGE
    except IntegrityError as exc:
        for p in exc.problems:
            typer.echo(f"error: {p}", err=True)
        return EXIT_DATA
    own = getter is None
    g = getter if getter is not None else PoliteGetter()
    try:
        report = fetch_oa_pdfs(docs, out, g, pin=pin, offline=offline, only=only)
    except IntegrityError as exc:
        for p in exc.problems:
            typer.echo(f"error: {p}", err=True)
        return EXIT_DATA
    finally:
        if own and isinstance(g, PoliteGetter):
            g.close()
    for o in report.outcomes:
        typer.echo(f"{o.id:28} pdf {o.pdf:10} gold {o.gold:10}")
    if pin and report.pinned != tuple(docs):
        sources.write_text(dump_sources(report.pinned, _header_of(sources)), encoding="utf-8")
        typer.echo(f"pinned new SHA-256 values in {sources}")
    typer.echo(
        f"{len(report.outcomes)} documents, {report.requests} requests; manifest: {out / 'manifest.json'}"
    )
    for p in report.problems:
        typer.echo(f"error: {p}", err=True)
    return EXIT_OK if report.ok else EXIT_DATA


def register(app: typer.Typer) -> None:
    """Add ``fetch oa-pdfs`` to the bench application."""
    from citeproof_bench.cli import group

    fetch = group(app, "fetch")

    @fetch.command("oa-pdfs")
    def oa_pdfs(
        out: Annotated[
            Path | None, typer.Option("--out", help="Folder for the PDFs (default: the user cache).")
        ] = None,
        sources: Annotated[
            Path, typer.Option("--sources", help="The suite E source list.")
        ] = DEFAULT_SOURCES,
        pin: Annotated[
            bool, typer.Option("--pin", help="Pin the SHA-256 of documents that have no pin yet.")
        ] = False,
        offline: Annotated[
            bool, typer.Option("--offline", help="Verify the files already in --out; download nothing.")
        ] = False,
        only: Annotated[
            list[str] | None,
            typer.Option("--only", metavar="ID", help="Fetch only this document id (repeatable)."),
        ] = None,
    ) -> None:
        """Fetch the suite E PDFs and gold sources; check SHA-256 values and licences."""
        code = run_fetch(
            sources=sources, out=out or default_out_dir(), pin=pin, offline=offline, only=tuple(only or ())
        )
        raise typer.Exit(code)
