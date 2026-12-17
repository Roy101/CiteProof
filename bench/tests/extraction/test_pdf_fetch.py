"""``citeproof-bench fetch oa-pdfs``: the committed source list, pins, licences and downloads."""

from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from citeproof_bench.pdf_fetch import (
    DEFAULT_SOURCES,
    LICENCES,
    DocumentSource,
    HttpGetter,
    IntegrityError,
    PoliteGetter,
    SourceUnavailable,
    derive_document,
    dump_sources,
    fetch_oa_pdfs,
    jats_licence,
    load_sources,
    run_fetch,
)
from typer.testing import CliRunner

PINNED_ARXIV = {"1706.03762", "1512.03385", "1810.04805", "1409.0473", "1412.6980", "1311.2524"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


PDF_A = b"%PDF-1.4\n% document A\n%%EOF\n"
PDF_B = b"%PDF-1.4\n% document B\n%%EOF\n"
JATS_CC_BY = (
    b'<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><permissions>'
    b'<license xlink:href="https://creativecommons.org/licenses/by/4.0/"><p>CC BY</p></license>'
    b'</permissions></front><back><ref-list><ref id="r1"><mixed-citation>X</mixed-citation></ref>'
    b"</ref-list></back></article>"
)


class FakeGetter(HttpGetter):
    def __init__(self, responses: dict[str, bytes | Exception]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    @property
    def requests(self) -> int:
        return len(self.calls)

    def get(self, url: str) -> bytes:
        self.calls.append(url)
        r = self.responses[url]
        if isinstance(r, Exception):
            raise r
        return r


def doc(**kw: object) -> DocumentSource:
    base: dict[str, object] = {
        "id": "doc-a",
        "group": "publisher",
        "title": "A",
        "licence": "CC-BY-4.0",
        "attribution": "A, CC BY",
        "selection": "test",
        "pdf_url": "https://example.org/a.pdf",
    }
    base.update(kw)
    return DocumentSource(**base)  # type: ignore[arg-type]


# -- the committed list ---------------------------------------------------------------------------


def test_committed_sources_load_and_are_fully_pinned() -> None:
    docs = load_sources()
    assert docs, "sources_e.toml lists no documents"
    for d in docs:
        assert d.licence in LICENCES
        assert d.pdf_sha256, f"{d.id} has no PDF pin"
        if d.gold_kind in ("arxiv-eprint", "jats"):
            assert d.gold_sha256, f"{d.id} has no gold-source pin"
        if d.pdf_url.startswith("https://export.arxiv.org/pdf/"):
            assert "v" in d.pdf_url.rsplit("/", 1)[1], f"{d.id}: arXiv URLs must name the version"


def test_committed_sources_cover_the_required_documents() -> None:
    docs = load_sources()
    arxiv = [d for d in docs if d.group == "arxiv"]
    assert {d.id.removeprefix("arxiv-") for d in arxiv if d.pinned_set} == PINNED_ARXIV
    further = [d for d in arxiv if not d.pinned_set]
    assert len(further) >= 14
    modes = {d.citation_mode for d in further}
    assert {"numeric", "author-year", "alpha"} <= modes
    assert {d.layout for d in further} == {"one-column", "two-column"}
    assert sum(d.group == "publisher" for d in docs) >= 3
    assert sum(d.group == "humanities" for d in docs) >= 3
    negatives = [d for d in docs if d.group == "negative"]
    assert negatives and all(d.expect_no_references for d in negatives)
    # Everything beyond the six pinned arXiv papers is openly licensed.
    for d in docs:
        if d.group != "arxiv" or not d.pinned_set:
            assert LICENCES[d.licence], f"{d.id} must be redistributable"


def test_repository_fixture_pins_match_the_files(repo_root: Path) -> None:
    for d in load_sources():
        if d.pdf_path:
            assert sha((repo_root / d.pdf_path).read_bytes()) == d.pdf_sha256, d.id


def test_dump_round_trips(tmp_path: Path) -> None:
    docs = load_sources()
    path = tmp_path / "s.toml"
    path.write_text(dump_sources(docs, "# header\n"), encoding="utf-8")
    assert load_sources(path) == docs
    # The committed file is in canonical form.
    text = DEFAULT_SOURCES.read_text(encoding="utf-8")
    header = text[: text.find("[[document]]")]
    assert dump_sources(docs, header) == text


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"licence": "CC-BY-NC-4.0"}, "allow-list"),
        ({"pdf_url": "http://example.org/a.pdf"}, "https"),
        ({"pdf_sha256": "ABC"}, "SHA-256"),
        ({"pdf_path": "x.pdf"}, "exactly one"),
        ({"gold_kind": "jats"}, "gold_url"),
        ({"id": "Bad Id"}, "lower-case"),
    ],
)
def test_invalid_documents_are_rejected(tmp_path: Path, changes: dict[str, object], message: str) -> None:
    path = tmp_path / "s.toml"
    path.write_text(dump_sources([doc(**changes)], ""), encoding="utf-8")
    with pytest.raises(IntegrityError) as err:
        load_sources(path)
    assert any(message in p for p in err.value.problems)


def test_duplicate_ids_and_unknown_keys_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "s.toml"
    text = dump_sources([doc()], "")
    path.write_text(text + "\n" + text, encoding="utf-8")
    with pytest.raises(IntegrityError, match="duplicate"):
        load_sources(path)
    path.write_text(text.replace('title = "A"', 'title = "A"\ncolour = "red"'), encoding="utf-8")
    with pytest.raises(IntegrityError, match="unknown keys"):
        load_sources(path)


# -- fetching -------------------------------------------------------------------------------------


def test_download_verifies_and_reuses(tmp_path: Path) -> None:
    d = doc(pdf_sha256=sha(PDF_A))
    g = FakeGetter({d.pdf_url: PDF_A})
    report = fetch_oa_pdfs([d], tmp_path, g)
    assert report.ok and report.outcomes[0].pdf == "downloaded"
    assert (tmp_path / "doc-a.pdf").read_bytes() == PDF_A
    again = fetch_oa_pdfs([d], tmp_path, g)
    assert again.outcomes[0].pdf == "reused"
    assert len(g.calls) == 1
    manifest = (tmp_path / "manifest.json").read_text(encoding="utf-8")
    assert sha(PDF_A) in manifest and '"redistribution": "yes"' in manifest


def test_checksum_mismatch_is_an_integrity_problem(tmp_path: Path) -> None:
    d = doc(pdf_sha256=sha(PDF_A))
    report = fetch_oa_pdfs([d], tmp_path, FakeGetter({d.pdf_url: PDF_B}))
    assert not report.ok
    assert report.outcomes[0].pdf == "mismatch"
    assert not (tmp_path / "doc-a.pdf").exists()


def test_unavailable_is_reported_once_and_not_retried(tmp_path: Path) -> None:
    d = doc(pdf_sha256=sha(PDF_A))
    g = FakeGetter({d.pdf_url: SourceUnavailable(d.pdf_url, "http 503")})
    report = fetch_oa_pdfs([d], tmp_path, g)
    assert report.outcomes[0].pdf == "unavailable"
    assert any("http 503" in p for p in report.problems)
    assert g.calls == [d.pdf_url]


def test_non_pdf_response_is_rejected(tmp_path: Path) -> None:
    d = doc(pdf_sha256=sha(PDF_A))
    report = fetch_oa_pdfs([d], tmp_path, FakeGetter({d.pdf_url: b"<html>blocked</html>"}))
    assert report.outcomes[0].pdf == "mismatch"
    assert any("not a PDF" in p for p in report.problems)


def test_pin_fills_missing_pins_only(tmp_path: Path) -> None:
    d = doc()
    unpinned = fetch_oa_pdfs([d], tmp_path, FakeGetter({d.pdf_url: PDF_A}))
    assert any("no SHA-256 pinned" in p for p in unpinned.problems)
    pinned = fetch_oa_pdfs([d], tmp_path, FakeGetter({d.pdf_url: PDF_A}), pin=True)
    assert pinned.ok
    assert pinned.pinned[0].pdf_sha256 == sha(PDF_A)
    kept = fetch_oa_pdfs(
        [replace(d, pdf_sha256=sha(PDF_B))], tmp_path / "o", FakeGetter({d.pdf_url: PDF_A}), pin=True
    )
    assert kept.pinned[0].pdf_sha256 == sha(PDF_B)
    assert not kept.ok


def test_jats_licence_must_match_the_pin(tmp_path: Path) -> None:
    good = doc(
        pdf_sha256=sha(PDF_A),
        gold_kind="jats",
        gold_url="https://example.org/a.xml",
        gold_sha256=sha(JATS_CC_BY),
    )
    g = FakeGetter({good.pdf_url: PDF_A, good.gold_url: JATS_CC_BY})
    assert fetch_oa_pdfs([good], tmp_path, g).ok
    nc = JATS_CC_BY.replace(b"licenses/by/4.0", b"licenses/by-nc/4.0")
    bad = replace(good, gold_sha256=sha(nc))
    report = fetch_oa_pdfs([bad], tmp_path / "b", FakeGetter({good.pdf_url: PDF_A, good.gold_url: nc}))
    assert any("states licence None" in p for p in report.problems)


def test_jats_licence_forms() -> None:
    assert jats_licence(JATS_CC_BY) == "CC-BY-4.0"
    ali = b"<license><ali:license_ref>http://creativecommons.org/licenses/by/4.0/</ali:license_ref></license>"
    assert jats_licence(ali) == "CC-BY-4.0"
    assert jats_licence(b"<article/>") is None


def test_offline_reports_missing_files(tmp_path: Path) -> None:
    d = doc(pdf_sha256=sha(PDF_A))
    g = FakeGetter({})
    report = fetch_oa_pdfs([d], tmp_path, g, offline=True)
    assert report.outcomes[0].pdf == "missing" and not g.calls


def test_unknown_only_id_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(IntegrityError, match="unknown document id"):
        fetch_oa_pdfs([doc()], tmp_path, FakeGetter({}), only=("nope",))


def test_run_fetch_exit_codes(tmp_path: Path) -> None:
    d = doc(pdf_sha256=sha(PDF_A))
    sources = tmp_path / "s.toml"
    sources.write_text(dump_sources([d], "# test\n"), encoding="utf-8")
    assert (
        run_fetch(
            sources=sources,
            out=tmp_path / "o",
            pin=False,
            offline=False,
            only=(),
            getter=FakeGetter({d.pdf_url: PDF_A}),
        )
        == 0
    )
    assert (
        run_fetch(
            sources=sources,
            out=tmp_path / "p",
            pin=False,
            offline=False,
            only=(),
            getter=FakeGetter({d.pdf_url: PDF_B}),
        )
        == 3
    )
    assert run_fetch(sources=tmp_path / "missing.toml", out=tmp_path, pin=False, offline=True, only=()) == 2
    unpinned = tmp_path / "u.toml"
    unpinned.write_text(dump_sources([doc()], "# test\n"), encoding="utf-8")
    assert (
        run_fetch(
            sources=unpinned,
            out=tmp_path / "q",
            pin=True,
            offline=False,
            only=(),
            getter=FakeGetter({d.pdf_url: PDF_A}),
        )
        == 0
    )
    assert load_sources(unpinned)[0].pdf_sha256 == sha(PDF_A)
    assert unpinned.read_text(encoding="utf-8").startswith("# test\n")


def test_command_is_registered() -> None:
    from citeproof_bench.cli import build_app

    app = build_app(("citeproof_bench.pdf_fetch",))
    result = CliRunner().invoke(app, ["fetch", "oa-pdfs", "--help"])
    assert result.exit_code == 0
    assert "--pin" in result.output and "--offline" in result.output


# -- polite HTTP ----------------------------------------------------------------------------------


def test_polite_getter_paces_per_host_and_never_retries() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["user-agent"].startswith("citeproof-bench/")
        assert "from" not in request.headers
        if request.url.path == "/bad":
            return httpx.Response(429)
        return httpx.Response(200, content=b"ok")

    now = [100.0]
    sleeps: list[float] = []

    def sleep(s: float) -> None:
        sleeps.append(s)
        now[0] += s

    g = PoliteGetter(transport=httpx.MockTransport(handler), sleep=sleep, clock=lambda: now[0])
    assert g.get("https://export.arxiv.org/a") == b"ok"
    assert g.get("https://export.arxiv.org/b") == b"ok"
    assert sleeps == [pytest.approx(3.5)]
    assert g.get("https://example.org/c") == b"ok"
    assert len(sleeps) == 1
    with pytest.raises(SourceUnavailable, match="http 429"):
        g.get("https://example.org/bad")
    assert seen.count("https://example.org/bad") == 1
    g.close()


def test_polite_getter_maps_transport_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    g = PoliteGetter(transport=httpx.MockTransport(handler), sleep=lambda s: None)
    with pytest.raises(SourceUnavailable, match="ConnectTimeout"):
        g.get("https://example.org/x")
    g.close()


# -- derivations ----------------------------------------------------------------------------------


def test_rasterize_is_deterministic_and_has_no_text(fixtures_dir: Path) -> None:
    import pdfplumber

    parent = (fixtures_dir / "unsrt_cite.pdf").read_bytes()
    a = derive_document("rasterize@1", parent)
    b = derive_document("rasterize@1", parent)
    assert a == b and a.startswith(b"%PDF")
    import io

    with pdfplumber.open(io.BytesIO(a)) as pdf:
        assert len(pdf.pages) == 2
        assert all(not page.chars for page in pdf.pages)


@pytest.mark.skipif(shutil.which("gs") is None, reason="Ghostscript is not installed")
def test_encrypt_needs_a_password(fixtures_dir: Path) -> None:
    import pypdfium2 as pdfium

    data = derive_document("encrypt@1", (fixtures_dir / "unsrt_cite.pdf").read_bytes())
    with pytest.raises(pdfium.PdfiumError):
        pdfium.PdfDocument(data)
    opened = pdfium.PdfDocument(data, password="citeproof-bench-user")  # noqa: S106 - the fixed test password
    assert len(opened) >= 1
    opened.close()


def test_derived_documents_are_built_from_their_parent(tmp_path: Path, fixtures_dir: Path) -> None:
    parent_bytes = (fixtures_dir / "unsrt_cite.pdf").read_bytes()
    raster = derive_document("rasterize@1", parent_bytes)
    parent = doc(id="parent", pdf_sha256=sha(parent_bytes))
    child = doc(
        id="scan",
        pdf_url="",
        derived_from="parent",
        derivation="rasterize@1",
        pdf_sha256=sha(raster),
        expect_no_references=True,
        group="negative",
    )
    g = FakeGetter({parent.pdf_url: parent_bytes})
    report = fetch_oa_pdfs([parent, child], tmp_path, g, only=("scan",))
    assert report.ok, report.problems
    assert [o.id for o in report.outcomes] == ["scan"]
    assert (tmp_path / "scan.pdf").read_bytes() == raster


@pytest.mark.skipif(shutil.which("gs") is None, reason="Ghostscript is not installed")
def test_frozen_derivation_mismatch_points_to_the_deposit(tmp_path: Path, fixtures_dir: Path) -> None:
    parent_bytes = (fixtures_dir / "unsrt_cite.pdf").read_bytes()
    parent = doc(id="parent", pdf_sha256=sha(parent_bytes))
    child = doc(id="enc", pdf_url="", derived_from="parent", derivation="encrypt@1", pdf_sha256="0" * 64)
    report = fetch_oa_pdfs(
        [parent, child], tmp_path, FakeGetter({parent.pdf_url: parent_bytes}), only=("enc",)
    )
    assert any("release deposit" in p for p in report.problems)


# -- downloaded copies (optional) -----------------------------------------------------------------


def _local_copies() -> Path | None:
    value = os.environ.get("CITEPROOF_BENCH_PDFS")
    return Path(value) if value and Path(value).is_dir() else None


@pytest.mark.skipif(_local_copies() is None, reason="set CITEPROOF_BENCH_PDFS to a fetched oa-pdfs folder")
def test_local_copies_match_the_pins() -> None:
    folder = _local_copies()
    assert folder is not None
    report = fetch_oa_pdfs(load_sources(), folder, FakeGetter({}), offline=True)
    assert report.ok, report.problems
