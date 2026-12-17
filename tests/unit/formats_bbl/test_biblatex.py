"""biblatex ``.bbl`` files (biber output): fields equal those of the source ``.bib``."""

from __future__ import annotations

import pytest

from citeproof.core.normalize.records import normalize_records
from citeproof.formats.bbl.biblatex import (
    INTERNAL_FIELDS,
    SUPPORTED_FORMAT_VERSIONS,
    parse_biblatex_bbl,
    read_biblatex_bbl,
)
from citeproof.formats.bbl.thebibliography import read_bbl
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.bibfile import BibFile
from citeproof.model.enums import Confidence, ProvenanceKind, RecordSourceFormat
from citeproof.model.person import Person
from citeproof.model.record import BibRecord
from tests.unit.formats_bbl.fixtures import BIBLATEX, PDF_CORPUS

#: biber maps these BibTeX field names to the biblatex data model (biblatex manual 2.2.5).
ALIASES = {"journal": "journaltitle", "address": "location", "school": "institution", "key": "sortkey"}
#: Source fields biber does not write back as a field of the same name: dates are split into
#: year/month/day parts (compared through the ``issued`` view), crossref is resolved into
#: the inherited fields.
NOT_WRITTEN_BACK = {"date", "urldate", "crossref"}


def _bib_records(*names: str, root: str = "biblatex") -> dict[str, BibRecord]:
    base = BIBLATEX if root == "biblatex" else PDF_CORPUS / "src"
    records: list[BibRecord] = []
    files: list[BibFile] = []
    for name in names:
        result = read_bib((base / name).read_bytes(), dialect="biblatex")
        records.extend(result.records)
        files.append(result.bib_file)
    return {r.key: r for r in normalize_records(records, files, backend="biber") if r.key}


def _bbl_records(data: bytes) -> dict[str, BibRecord]:
    result = read_biblatex_bbl(data)
    assert result.diagnostics == ()
    return {r.key: r for r in normalize_records(result.records) if r.key}


def _person_parts(people: tuple[Person, ...]) -> list[tuple[object, ...]]:
    return [(p.given, p.von, p.family, p.suffix, p.literal, p.is_others) for p in people]


def _assert_fields_equal(source: BibRecord, compiled: BibRecord) -> int:
    """Every field of the source entry equals the compiled one; returns the number compared."""
    compared = 0
    for name, fv in source.fields.items():
        if name in NOT_WRITTEN_BACK:
            continue
        target = compiled.fields.get(ALIASES.get(name, name))
        assert target is not None, (source.key, name)
        if name in ("author", "editor"):
            continue  # compared as persons below (corporate names keep their braces)
        assert target.value == fv.value, (source.key, name, target.value, fv.value)
        compared += 1
    assert _person_parts(compiled.authors) == _person_parts(source.authors), source.key
    assert _person_parts(compiled.editors) == _person_parts(source.editors) or not source.editors
    assert compiled.issued == source.issued, source.key
    assert compiled.identifiers == source.identifiers, source.key
    assert compiled.entry_type == source.entry_type, source.key
    return compared


# -- acceptance: biblatex fields equal those of the source .bib -----------------------------------


def test_fields_equal_source_bib() -> None:
    source = _bib_records("sample.bib", "rich.bib")
    compiled = _bbl_records((BIBLATEX / "numeric.bbl").read_bytes())
    cited = {
        "vaswani2017",
        "goedel2020",
        "knuth1984",
        "incomplete",
        "smith2019deep",
        "lee2021repro",
        "garcia2018",
        "web2022",
    }
    assert set(compiled) == cited
    total = sum(_assert_fields_equal(source[key], compiled[key]) for key in sorted(cited))
    assert total == 38


def test_corpus_biblatex_fields_equal_source_bib() -> None:
    source = _bib_records("unicode.bib", root="pdf")
    compiled = _bbl_records((PDF_CORPUS / "biblatex_authoryear.bbl").read_bytes())
    assert compiled
    for key, record in compiled.items():
        _assert_fields_equal(source[key], record)


def test_crossref_fields_are_resolved_by_biber() -> None:
    record = _bbl_records((BIBLATEX / "numeric.bbl").read_bytes())["lee2021repro"]
    # inherited from the uncited @collection proc2021
    assert record.fields["publisher"].value == "ACM"
    assert record.fields["location"].value == "New York, NY and Berlin"
    assert record.fields["isbn"].value == "978-1-4503-0000-0"
    assert [p.literal or p.family for p in record.editors] == ["Lee", "World Health Organization"]


# -- record details ----------------------------------------------------------------------------------


def test_record_shape() -> None:
    data = (BIBLATEX / "numeric.bbl").read_bytes()
    result = read_bbl(data, path="paper.bbl")
    assert result.backend == "biber"
    assert result.format_version == "3.3"
    assert result.missing_keys == ()
    # file order: the nty data list is sorted by name, title, year
    assert [r.key for r in result.records] == [
        "incomplete",
        "garcia2018",
        "goedel2020",
        "knuth1984",
        "lee2021repro",
        "smith2019deep",
        "web2022",
        "vaswani2017",
    ]
    goedel = next(r for r in result.records if r.key == "goedel2020")
    assert goedel.source_format is RecordSourceFormat.BIBLATEX_BBL_ENTRY
    assert goedel.entry_type == "inproceedings"
    assert goedel.fields["pages"].raw == "101\\bibrangedash 115"
    assert goedel.fields["pages"].value == "101\u2013115"
    assert goedel.fields["doi"].value == "10.1007/978-3-030-00000-0_7"
    assert goedel.fields["doi"].provenance.transforms == ("latex.verbatim@1",)
    assert goedel.fields["title"].provenance.kind is ProvenanceKind.INPUT
    assert goedel.fields["title"].uncertainty.confidence is Confidence.EXACT
    assert not set(goedel.fields) & INTERNAL_FIELDS
    assert not any(name.endswith("era") for name in goedel.fields)
    loc = goedel.location
    assert loc.path == "paper.bbl" and loc.logical == "goedel2020"
    assert loc.byte_start is not None and loc.byte_end is not None
    raw = data[loc.byte_start : loc.byte_end].decode()
    assert raw.startswith("\\entry{goedel2020}") and raw.endswith("\\endentry")
    assert raw == goedel.raw_text


def test_names() -> None:
    records = {r.key: r for r in read_bbl((BIBLATEX / "numeric.bbl").read_bytes()).records}
    smith = records["smith2019deep"]
    assert (
        smith.fields["author"].value
        == "Smith, John and van der Berg, Anna-Maria and Smith, Jr., Robert and others"
    )
    assert smith.authors[1] == Person(
        raw="van\\bibnamedelima der Berg, Anna-Maria", given="Anna-Maria", von="van der", family="Berg"
    )
    assert smith.authors[2].suffix == "Jr."
    assert smith.authors[-1].is_others
    web = records["web2022"]
    assert web.authors == (
        Person(raw="{The Rust Project Developers}", literal="The Rust Project Developers"),
    )
    assert web.fields["author"].value == "{The Rust Project Developers}"
    assert records["vaswani2017"].authors[6].given == "\u0141ukasz"
    assert records["garcia2018"].authors[0].family == "Garc\u00eda M\u00e1rquez"


def test_verbatim_and_list_fields() -> None:
    records = {r.key: r for r in read_bbl((BIBLATEX / "numeric.bbl").read_bytes()).records}
    smith = records["smith2019deep"]
    assert smith.fields["url"].value == "https://example.org/papers/smith_2019%20deep"
    assert "urlraw" not in smith.fields
    assert smith.fields["keywords"].value == "genomics, survey"
    assert (smith.fields["month"].value, smith.fields["day"].value) == ("4", "15")
    assert records["lee2021repro"].fields["eprint"].value == "2101.00001"
    assert records["knuth1984"].fields["location"].value == "Reading, MA"


# -- synthetic inputs -------------------------------------------------------------------------------

HEAD = "% $ biblatex bbl format version {version} $\n\\refsection{{0}}\n"


def _bbl(body: str, version: str = "3.3") -> bytes:
    return (HEAD.format(version=version) + body + "\\endrefsection\n").encode()


ENTRY = """  \\datalist[entry]{{nty/global//global/global/global}}
    \\entry{{{key}}}{{article}}{{}}{{}}
      \\name{{author}}{{1}}{{}}{{%
        {{{{un=0,uniquepart=base,hash=abc}}{{%
           family={{Doe}},
           familyi={{D\\bibinitperiod}},
           given={{Jane}},
           giveni={{J\\bibinitperiod}}}}}}%
      }}
      \\field{{title}}{{{title}}}
      \\field{{year}}{{2020}}
      \\lverb{{urls}}{{2}}
      \\lverb https://a.example/1
      \\lverb https://a.example/2
      \\endlverb
      \\warn{{\\item Something biber noticed}}
      \\field{{labelalpha}}{{Doe20}}
    \\endentry
  \\enddatalist
"""


@pytest.mark.parametrize("version", SUPPORTED_FORMAT_VERSIONS)
def test_supported_versions(version: str) -> None:
    result = read_biblatex_bbl(_bbl(ENTRY.format(key="a", title="T"), version))
    assert result.diagnostics == ()
    (record,) = result.records
    assert record.fields["urls"].value == "https://a.example/1 and https://a.example/2"
    assert "labelalpha" not in record.fields
    assert record.authors[0].family == "Doe"


@pytest.mark.parametrize("version", ["2.9", "3.4", "4.0"])
def test_unsupported_version_gives_diagnostic(version: str) -> None:
    result = read_biblatex_bbl(_bbl(ENTRY.format(key="a", title="T"), version))
    assert result.records == ()
    assert [(d.code, d.args) for d in result.diagnostics] == [
        ("bbl.biblatex_version_unsupported", {"version": version, "supported": "3.0, 3.1, 3.2, 3.3"})
    ]


def test_missing_version_line() -> None:
    data = ("\\refsection{0}\n" + ENTRY.format(key="a", title="T") + "\\endrefsection\n").encode()
    result = read_bbl(data)
    assert result.backend == "biber"
    assert result.records == ()
    assert result.diagnostics[0].args["version"] == "(missing)"


def test_entries_repeated_in_several_datalists_are_read_once() -> None:
    body = ENTRY.format(key="a", title="T") + ENTRY.format(key="a", title="T").replace("nty", "ynt")
    body += "  \\missing{ghost}\n  \\missing{ghost}\n"
    result = read_biblatex_bbl(_bbl(body))
    assert [r.key for r in result.records] == ["a"]
    assert result.missing_keys == ("ghost",)


def test_refsections_are_kept_apart() -> None:
    body = (
        ENTRY.format(key="a", title="One")
        + "\\endrefsection\n\\refsection{1}\n"
        + ENTRY.format(key="a", title="Two")
    )
    result = read_biblatex_bbl(_bbl(body))
    assert [r.fields["title"].value for r in result.records] == ["One", "Two"]
    assert [r.ordinal for r in result.records] == [0, 1]
    assert normalize_records(result.records)[1].logical_key == "key:a#1"


def test_unknown_macro_in_value() -> None:
    result = read_biblatex_bbl(_bbl(ENTRY.format(key="a", title="A \\mystery{B} title")))
    (record,) = result.records
    assert record.fields["title"].value == "A B title"
    assert record.fields["title"].uncertainty.confidence is Confidence.MEDIUM
    assert record.uncertainty.reasons == ("unknown_macro_dropped",)
    assert [(d.code, d.args) for d in record.diagnostics] == [
        ("bbl.unknown_macro", {"macro": "\\mystery", "key": "a"})
    ]


def test_malformed_entry_is_reported_and_reading_continues() -> None:
    broken = "    \\entry{broken}{article}{}{}\n      \\field{title}{Never closed\n    \\endentry\n"
    body = "  \\datalist[entry]{x}\n" + broken + ENTRY.format(key="b", title="Fine").split("\n", 1)[1]
    result = read_biblatex_bbl(_bbl(body))
    assert [r.key for r in result.records] == ["b"]
    codes = [d.code for d in result.diagnostics]
    assert codes == ["bbl.unparsed_item"]
    assert result.diagnostics[0].args["index"] == "1"


def test_entry_without_endentry() -> None:
    body = (
        "  \\datalist[entry]{x}\n    \\entry{a}{article}{}{}\n      \\field{title}{T}\n"
        + ENTRY.format(key="b", title="U").split("\n", 1)[1]
    )
    result = read_biblatex_bbl(_bbl(body))
    assert [r.key for r in result.records] == ["b"]
    assert result.diagnostics[0].args["reason"] == "missing \\endentry"


def test_malformed_header() -> None:
    result = read_biblatex_bbl(_bbl("  \\datalist[entry]{x}\n    \\entry{a}{article\n  \\enddatalist\n"))
    assert result.records == ()
    assert result.diagnostics[0].code == "bbl.unparsed_item"


def test_directive_targets_next_entry() -> None:
    body = "% citeproof-disable-next-entry CP-SYN-001 -- generated file\n" + ENTRY.format(key="a", title="T")
    result = read_biblatex_bbl(_bbl(body))
    (directive,) = result.directives
    assert directive.target_record_id == result.records[0].record_id


def test_parse_returns_raw_entries() -> None:
    parsed = parse_biblatex_bbl((BIBLATEX / "numeric.bbl").read_text("utf-8"))
    assert parsed.supported and parsed.format_version == "3.3"
    goedel = next(e for e in parsed.entries if e.key == "goedel2020")
    assert dict(goedel.verbs) == {"doi": "10.1007/978-3-030-00000-0_7"}
    assert dict(goedel.lists) == {"publisher": ("Springer",)}
    ((role, names),) = goedel.names
    assert role == "author" and names[0].part("family") == "G\u00f6del"
    smith = next(e for e in parsed.entries if e.key == "smith2019deep")
    assert "moreauthor" in smith.flags and smith.keywords == ("genomics", "survey")


def test_reading_is_deterministic() -> None:
    data = (BIBLATEX / "numeric.bbl").read_bytes()
    assert [r.model_dump() for r in read_bbl(data).records] == [
        r.model_dump() for r in read_bbl(data).records
    ]


def test_comments_inside_biber_structure_are_ignored() -> None:
    entry = ENTRY.format(key="a", title="T").replace(
        "        {{un=0", "% \\entry{fake}{article}{}{} {[\n        {{un=0"
    )
    result = read_biblatex_bbl(_bbl("%   \\entry{commented}{book}{}{}\n" + entry))
    assert result.diagnostics == ()
    assert [r.key for r in result.records] == ["a"]
    assert result.records[0].authors[0].family == "Doe"
