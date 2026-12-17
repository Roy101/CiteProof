# Unicode dashes and full-width digits are the subject matter of these tests.
# ruff: noqa: RUF001
"""Identifier normalization (VERIFICATION_PROTOCOL.md sections 8.4, 8.5 and 2.1).

The test vectors include the DOI forms seen in PDFs (``https://doi.org/``, ``doi:``, line-broken
DOIs with and without an ambiguous hyphen) and invalid ISBN/ISSN check digits.
"""

from __future__ import annotations

import pytest

from citeproof.core.normalize import identifiers as ids
from citeproof.core.refparse.reasons import REASONS
from citeproof.model.enums import IdentifierType
from citeproof.model.fields import Alternative
from citeproof.model.identifiers import Identifier

# -- DOI ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # resolver prefixes (case-insensitive) and case folding
        ("10.1145/3292500.3330701", "10.1145/3292500.3330701"),
        ("https://doi.org/10.1038/nature14539", "10.1038/nature14539"),
        ("http://dx.doi.org/10.1038/NATURE14539", "10.1038/nature14539"),
        ("HTTPS://DOI.ORG/10.1038/nature14539", "10.1038/nature14539"),
        ("https://www.doi.org/10.1038/nature14539", "10.1038/nature14539"),
        ("doi.org/10.1038/nature14539", "10.1038/nature14539"),
        ("doi:10.1038/nature14539", "10.1038/nature14539"),
        ("doi: 10.1038/nature14539", "10.1038/nature14539"),
        ("DOI: 10.1038/nature14539", "10.1038/nature14539"),
        ("DOI 10.1038/nature14539", "10.1038/nature14539"),
        ("info:doi/10.1038/nature14539", "10.1038/nature14539"),
        ("doi:https://doi.org/10.1038/nature14539", "10.1038/nature14539"),
        # trailing punctuation from running text
        ("10.1038/nature14539.", "10.1038/nature14539"),
        ("10.1038/nature14539,", "10.1038/nature14539"),
        ("10.1038/nature14539;", "10.1038/nature14539"),
        ('10.1038/nature14539".', "10.1038/nature14539"),
        ("<10.1038/nature14539>", None),  # a leading '<' is not a prefix: invalid
        ("10.1038/nature14539>", "10.1038/nature14539"),
        ("10.1038/nature14539).", "10.1038/nature14539"),
        # balanced parentheses are part of the DOI (SICI-style Lancet DOIs)
        ("10.1016/S0140-6736(97)11096-0", "10.1016/s0140-6736(97)11096-0"),
        ("10.1016/S0140-6736(97)11096-0).", "10.1016/s0140-6736(97)11096-0"),
        # '<' and '>' are valid only as the angle segment of a SICI-based DOI (registered,
        # resolvable Wiley DOIs); anywhere else they still make the value invalid
        (
            "10.1002/(SICI)1097-4571(199806)49:8<693::AID-ASI4>3.0.CO;2-0",
            "10.1002/(sici)1097-4571(199806)49:8<693::aid-asi4>3.0.co;2-0",
        ),
        (
            "https://doi.org/10.1002/(SICI)1097-4636(199709)36:3<281::AID-JBM1>3.0.CO;2-L.",
            "10.1002/(sici)1097-4636(199709)36:3<281::aid-jbm1>3.0.co;2-l",
        ),
        (
            "https://doi.org/10.1002%2F%28SICI%291097%3C1%3A%3AAID-X%3E3.0.CO%3B2-0",
            "10.1002/(sici)1097<1::aid-x>3.0.co;2-0",
        ),
        ("10.1000/x</a", None),
        ("10.1000/x<b>y", None),
        # a resolver URL's query string and fragment are not part of the DOI; a bare DOI keeps them
        ("https://doi.org/10.1145/3290605?utm_source=x&b=1", "10.1145/3290605"),
        ("http://dx.doi.org/10.1145/3290605#sec", "10.1145/3290605"),
        ("10.1000/x?y", "10.1000/x?y"),
        ("10.1007/978-3-319-24574-4_28]", "10.1007/978-3-319-24574-4_28"),
        # minimal LaTeX unescape
        ("10.1007/978-3-319-24574-4\\_28", "10.1007/978-3-319-24574-4_28"),
        ("10.1007/978-3-319-24574-4\\textunderscore 28", "10.1007/978-3-319-24574-4_28"),
        ("10.1007/978-3-319-24574-4\\textunderscore{}28", "10.1007/978-3-319-24574-4_28"),
        ("{10.1038/nature14539}", "10.1038/nature14539"),
        ("10.1000/a\\%b", "10.1000/a%b"),  # '\%' unescapes to '%'; '%b' is no escape and stays
        # percent escapes in resolver URLs
        ("https://doi.org/10.1000%2Fxyz123", "10.1000/xyz123"),
        ("https://doi.org/10.1002/%28SICI%291097", "10.1002/(sici)1097"),
        # Unicode: NFKC, soft hyphen and zero-width characters, dashes
        ("10.1038/nature­14539", "10.1038/nature14539"),
        ("10.1038/nature​14539﻿", "10.1038/nature14539"),
        ("10.1016/S0140–6736(97)11096‐0", "10.1016/s0140-6736(97)11096-0"),
        ("１０.1038/nature14539", "10.1038/nature14539"),  # full-width digits
        ("  10.1038/nature14539  ", "10.1038/nature14539"),
        # invalid values
        ("10.1038", None),
        ("10.12/abc", None),  # registrant code too short
        ("11.1038/nature14539", None),
        ("nature14539", None),
        ("", None),
        ("10.1038/nature 14539", None),  # internal whitespace without a line-break reason
        ('10.1038/a"b', None),
    ],
)
def test_clean_doi_vectors(raw: str, expected: str | None) -> None:
    assert ids.clean_doi(raw) == expected


def test_canonical_doi_is_accepted_by_the_model() -> None:
    for raw in ("https://doi.org/10.1016/S0140-6736(97)11096-0.", "doi:10.48550/arXiv.1706.03762"):
        value = ids.clean_doi(raw)
        assert value is not None
        assert Identifier(type=IdentifierType.DOI, value=value).value == value


def test_line_broken_doi_needs_the_line_break_reason() -> None:
    raw = "10.1145/32925\n00.3330701"
    assert ids.normalize_doi(raw).doi is None
    assert "identifier_unparseable" in ids.normalize_doi(raw).reasons
    result = ids.normalize_doi(raw, reasons=[ids.LINE_BREAK_IN_IDENTIFIER])
    assert result.doi == "10.1145/3292500.3330701"
    assert result.readings == ("10.1145/3292500.3330701",)
    assert result.reasons == ()


def test_pdf_doi_with_resolver_url_broken_across_lines() -> None:
    raw = "https://doi.org/10.1109/CVPR.2016.\n90."
    result = ids.normalize_doi(raw, reasons=[ids.LINE_BREAK_IN_IDENTIFIER])
    assert result.doi == "10.1109/cvpr.2016.90"


def test_ambiguous_dehyphenation_gives_both_readings() -> None:
    raw = "10.1145/3292500.33-\n30701"
    result = ids.normalize_doi(raw, reasons=["dehyphenation_ambiguous"])
    # base reading (hyphen kept) first, then the others sorted
    assert result.readings == ("10.1145/3292500.33-30701", "10.1145/3292500.3330701")
    assert result.doi == "10.1145/3292500.33-30701"
    assert result.reasons == ("doi_reading_alternatives",)
    assert not result.readings_truncated


def test_hyphen_inside_a_line_is_not_ambiguous() -> None:
    raw = "10.1016/S0140-6736(97)11096-0"
    result = ids.normalize_doi(raw, reasons=["dehyphenation_ambiguous"])
    assert result.readings == ("10.1016/s0140-6736(97)11096-0",)


def test_readings_are_capped_and_flagged() -> None:
    raw = "10.1000/a-\nb-\nc-\nd"
    result = ids.normalize_doi(raw, reasons=["dehyphenation_ambiguous"])
    assert len(result.readings) == ids.MAX_IDENTIFIER_READINGS
    assert result.readings_truncated
    assert result.readings[0] == "10.1000/a-b-c-d"
    assert list(result.readings[1:]) == sorted(result.readings[1:])


def test_alternatives_become_readings() -> None:
    result = ids.normalize_doi(
        "10.1000/abc1",
        alternatives=[
            Alternative(reading="10.1000/ABC7"),
            "doi:10.1000/abc2",
            Alternative(field_assignments={"x": "y"}),
        ],
    )
    assert result.readings == ("10.1000/abc1", "10.1000/abc2", "10.1000/abc7")


def test_invalid_alternatives_are_ignored() -> None:
    result = ids.normalize_doi("10.1000/abc1", alternatives=["not a doi"])
    assert result.readings == ("10.1000/abc1",)
    assert result.reasons == ()


def test_invalid_base_with_valid_alternative() -> None:
    result = ids.normalize_doi("10.1000/ab c", alternatives=["10.1000/abc"])
    assert result.doi is None
    assert result.readings == ("10.1000/abc",)
    assert "identifier_unparseable" in result.reasons


def test_arxiv_doi_records_the_arxiv_id() -> None:
    result = ids.normalize_doi("https://doi.org/10.48550/arXiv.1706.03762")
    assert result.doi == "10.48550/arxiv.1706.03762"
    assert result.arxiv == "1706.03762"
    old = ids.normalize_doi("10.48550/arXiv.hep-th/9901001")
    assert old.arxiv == "hep-th/9901001"
    assert ids.normalize_doi("10.1038/nature14539").arxiv is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Available at https://doi.org/10.1038/nature14539.", ("10.1038/nature14539.",)),
        ("doi:10.1145/3292500.3330701 and DOI 10.1000/xyz", ("10.1145/3292500.3330701", "10.1000/xyz")),
        ("http://dx.doi.org/10.1000/a http://dx.doi.org/10.1000/A", ("10.1000/a",)),
        ("https://example.org/10.1000/a", ()),
        ("", ()),
    ],
)
def test_extract_dois(text: str, expected: tuple[str, ...]) -> None:
    assert ids.extract_dois(text) == expected


def test_reason_codes_emitted_are_registered() -> None:
    for code in ("identifier_unparseable", "doi_reading_alternatives", ids.LINE_BREAK_IN_IDENTIFIER):
        assert code in REASONS


# -- arXiv ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "base", "version", "style"),
    [
        ("1706.03762", "1706.03762", None, "new"),
        ("1706.03762v5", "1706.03762", 5, "new"),
        ("arXiv:1706.03762v2", "1706.03762", 2, "new"),
        ("arxiv: 1706.03762", "1706.03762", None, "new"),
        ("https://arxiv.org/abs/1706.03762", "1706.03762", None, "new"),
        ("http://arxiv.org/pdf/1706.03762v1.pdf", "1706.03762", 1, "new"),
        ("https://export.arxiv.org/abs/2301.00001/", "2301.00001", None, "new"),
        ("abs/1706.03762", "1706.03762", None, "new"),  # CoRR volume
        ("10.48550/arXiv.1706.03762", "1706.03762", None, "new"),
        ("https://doi.org/10.48550/arXiv.2301.00001", "2301.00001", None, "new"),
        ("0704.0001", "0704.0001", None, "new"),  # first new-style id
        ("1412.6980", "1412.6980", None, "new"),  # 4-digit suffix before 2015
        ("1501.00001", "1501.00001", None, "new"),  # 5-digit suffix from 2015
        ("hep-th/9901001", "hep-th/9901001", None, "old"),
        ("Hep-Th/9901001v2", "hep-th/9901001", 2, "old"),
        # the subject class is not part of an old-style identifier (archive/YYMMNNN)
        ("math.AG/0309136", "math/0309136", None, "old"),
        ("math.ag/0309136", "math/0309136", None, "old"),
        ("cond-mat.str-el/0601001", "cond-mat/0601001", None, "old"),
        ("arXiv:cond-mat.mes-hall/0601001v3", "cond-mat/0601001", 3, "old"),
        ("physics.optics/0601001", "physics/0601001", None, "old"),
        ("cond-mat/9108001", "cond-mat/9108001", None, "old"),  # first month of arXiv
        ("cs/0703999", "cs/0703999", None, "old"),  # last old-style month
        ("arXiv:q-bio/0309012", "q-bio/0309012", None, "old"),
    ],
)
def test_arxiv_valid(raw: str, base: str, version: int | None, style: str) -> None:
    parsed = ids.normalize_arxiv(raw)
    assert parsed is not None
    assert (parsed.base, parsed.version, parsed.style) == (base, version, style)
    Identifier(type=IdentifierType.ARXIV, value=parsed.base)  # canonical per the model


@pytest.mark.parametrize(
    "raw",
    [
        "0703.1234",  # new style before 0704
        "1501.0001",  # 4-digit suffix after 1501
        "1412.12345",  # 5-digit suffix before 1501
        "1713.00001",  # month 13
        "1700.00001",  # month 00
        "hep-th/9107001",  # before 9108
        "hep-th/0704001",  # after 0703
        "hep-th/990100",  # too short
        "1706.03762v0",  # version 0
        "arXiv",
        "",
        "not an id",
    ],
)
def test_arxiv_invalid(raw: str) -> None:
    assert ids.normalize_arxiv(raw) is None


def test_arxiv_helpers() -> None:
    assert ids.arxiv_doi("arXiv:1706.03762v3") == "10.48550/arxiv.1706.03762"
    assert ids.arxiv_doi("bogus") is None
    corr = ids.arxiv_from_corr("CoRR", "abs/1706.03762")
    assert corr is not None and corr.base == "1706.03762"
    assert ids.arxiv_from_corr("Nature", "abs/1706.03762") is None
    assert ids.arxiv_from_corr("CoRR", "12") is None
    found = ids.extract_arxiv_ids(
        "arXiv preprint arXiv:1706.03762; see https://arxiv.org/abs/hep-th/9901001v3 and arXiv:1706.03762v2"
    )
    assert [(a.base, a.version) for a in found] == [("1706.03762", None), ("hep-th/9901001", 3)]
    assert ids.extract_arxiv_ids("arXiv:1706.037621") == ()


# -- ISBN / ISSN ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "isbn13", "valid", "kind"),
    [
        ("0-306-40615-2", "9780306406157", True, "isbn10"),
        ("ISBN 0-306-40615-2", "9780306406157", True, "isbn10"),
        ("ISBN-10: 0306406152", "9780306406157", True, "isbn10"),
        ("978-0-306-40615-7", "9780306406157", True, "isbn13"),
        ("ISBN-13: 978 0 306 40615 7", "9780306406157", True, "isbn13"),
        ("0-8044-2957-X", "9780804429573", True, "isbn10"),
        ("0-8044-2957-x", "9780804429573", True, "isbn10"),
        ("979-10-90636-07-1", "9791090636071", True, "isbn13"),
        # invalid check digits
        ("0-306-40615-3", None, False, "isbn10"),
        ("978-0-306-40615-8", None, False, "isbn13"),
        ("0-8044-2957-1", None, False, "isbn10"),
        # not ISBNs
        ("123", None, None, None),
        ("977-0-306-40615-7", None, None, None),
        ("", None, None, None),
    ],
)
def test_isbn(raw: str, isbn13: str | None, valid: bool | None, kind: str | None) -> None:
    result = ids.normalize_isbn(raw)
    assert (result.isbn13, result.checksum_valid, result.kind) == (isbn13, valid, kind)
    if isbn13:
        Identifier(type=IdentifierType.ISBN, value=isbn13)


def test_isbn_check_digits() -> None:
    assert ids.isbn10_check_digit("030640615") == "2"
    assert ids.isbn10_check_digit("080442957") == "X"
    assert ids.isbn13_check_digit("978030640615") == "7"
    assert ids.isbn10_to_13("0306406152") == "9780306406157"


def test_split_isbn_field() -> None:
    assert ids.split_isbn_field("0-306-40615-2; 978-0-306-40615-7") == ("0-306-40615-2", "978-0-306-40615-7")
    assert ids.split_isbn_field("ISBN 0-306-40615-2 ISBN 978-0-306-40615-7") == (
        "ISBN 0-306-40615-2",
        "ISBN 978-0-306-40615-7",
    )
    assert ids.split_isbn_field("") == ()


@pytest.mark.parametrize(
    ("raw", "issn", "valid"),
    [
        ("0028-0836", "0028-0836", True),  # Nature
        ("00280836", "0028-0836", True),
        ("ISSN 0028-0836", "0028-0836", True),
        ("eISSN: 1476-4687", "1476-4687", True),  # Nature online
        ("2434-561X", "2434-561X", True),
        ("2434-561x", "2434-561X", True),
        ("0317-8471", "0317-8471", True),
        ("0028-0835", None, False),  # wrong check digit
        ("1476-4688", None, False),
        ("0028-083", None, None),
        ("abcd-efgh", None, None),
    ],
)
def test_issn(raw: str, issn: str | None, valid: bool | None) -> None:
    result = ids.normalize_issn(raw)
    assert (result.issn, result.checksum_valid) == (issn, valid)


def test_issn_check_digit_and_split() -> None:
    assert ids.issn_check_digit("0028083") == "6"
    assert ids.issn_check_digit("2434561") == "X"
    assert ids.split_issn_field("0028-0836, 1476-4687") == ("0028-0836", "1476-4687")
    assert ids.split_issn_field("0028 0836") == ("0028 0836",)
    assert ids.split_issn_field("garbage") == ("garbage",)


# -- PMID, PMCID, DBLP, OpenAlex, S2 --------------------------------------------------------


@pytest.mark.parametrize(
    ("fn", "raw", "expected"),
    [
        (ids.normalize_pmid, "31452104", "31452104"),
        (ids.normalize_pmid, "PMID: 31452104", "31452104"),
        (ids.normalize_pmid, "https://pubmed.ncbi.nlm.nih.gov/31452104/", "31452104"),
        (ids.normalize_pmid, "https://www.ncbi.nlm.nih.gov/pubmed/31452104", "31452104"),
        (ids.normalize_pmid, "0031452104", "31452104"),
        (ids.normalize_pmid, "0", None),
        (ids.normalize_pmid, "PMC123", None),
        (ids.normalize_pmid, "12345678901", None),
        (ids.normalize_pmcid, "PMC6779411", "PMC6779411"),
        (ids.normalize_pmcid, "pmc6779411", "PMC6779411"),
        (ids.normalize_pmcid, "6779411", "PMC6779411"),
        (ids.normalize_pmcid, "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6779411/", "PMC6779411"),
        (ids.normalize_pmcid, "https://pmc.ncbi.nlm.nih.gov/articles/PMC6779411/", "PMC6779411"),
        (ids.normalize_pmcid, "PMCID: PMC6779411", "PMC6779411"),
        (ids.normalize_pmcid, "PMC", None),
        (ids.normalize_dblp, "conf/nips/VaswaniSPUJGKP17", "conf/nips/VaswaniSPUJGKP17"),
        (ids.normalize_dblp, "DBLP:conf/nips/VaswaniSPUJGKP17", "conf/nips/VaswaniSPUJGKP17"),
        (
            ids.normalize_dblp,
            "https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17.html",
            "conf/nips/VaswaniSPUJGKP17",
        ),
        (
            ids.normalize_dblp,
            "https://dblp.org/rec/journals/corr/abs-1706-03762.bib",
            "journals/corr/abs-1706-03762",
        ),
        (ids.normalize_dblp, "https://dblp.uni-trier.de/rec/bibtex/journals/nature/LeCunBH15", None),
        (ids.normalize_dblp, "https://dblp.org/rec/journals/nature/LeCunBH15", "journals/nature/LeCunBH15"),
        (ids.normalize_dblp, "phd/de/Smith2020", "phd/de/Smith2020"),
        (ids.normalize_dblp, "foo/bar", None),
        (ids.normalize_dblp, "", None),
        (ids.normalize_openalex, "W2963403868", "W2963403868"),
        (ids.normalize_openalex, "https://openalex.org/W2963403868", "W2963403868"),
        (ids.normalize_openalex, "https://api.openalex.org/works/w2963403868", "W2963403868"),
        (ids.normalize_openalex, "A123", None),
        (
            ids.normalize_s2,
            "204E3073870FAE3D05BCBC2F6A8E263D9B72E776",
            "204e3073870fae3d05bcbc2f6a8e263d9b72e776",
        ),
        (
            ids.normalize_s2,
            "https://www.semanticscholar.org/paper/Attention-is-All-you-Need-Vaswani/204e3073870fae3d05bcbc2f6a8e263d9b72e776",
            "204e3073870fae3d05bcbc2f6a8e263d9b72e776",
        ),
        (ids.normalize_s2, "204e30", None),
        (ids.normalize_s2_corpus, "CorpusId:13756489", "13756489"),
        (ids.normalize_s2_corpus, "13756489", "13756489"),
        (ids.normalize_s2_corpus, "x", None),
    ],
)
def test_other_identifiers(fn: object, raw: str, expected: str | None) -> None:
    assert callable(fn)
    assert fn(raw) == expected


# -- extract_identifiers --------------------------------------------------------------------


def test_extract_identifiers_full_entry() -> None:
    result = ids.extract_identifiers(
        {
            "doi": "https://doi.org/10.48550/arXiv.1706.03762",
            "url": "https://doi.org/10.5555/3295222.3295349",
            "eprint": "1706.03762v5",
            "archiveprefix": "arXiv",
            "isbn": "0-306-40615-2; 978-0-306-40615-8",
            "issn": "0028-0836",
            "pmid": "PMID: 31452104",
            "pmcid": "PMC6779411",
            "dblp": "DBLP:conf/nips/VaswaniSPUJGKP17",
        }
    )
    s = result.identifiers
    assert s.doi == "10.48550/arxiv.1706.03762"
    assert (s.arxiv, s.arxiv_version) == ("1706.03762", 5)
    assert s.isbn == ("9780306406157",)
    assert s.issn == ("0028-0836",)
    assert (s.pmid, s.pmcid, s.dblp) == ("31452104", "PMC6779411", "conf/nips/VaswaniSPUJGKP17")
    assert result.distinct_dois == ("10.48550/arxiv.1706.03762", "10.5555/3295222.3295349")
    assert [o.field for o in result.dois] == ["doi", "url"]
    assert result.invalid == (
        ids.InvalidIdentifier(IdentifierType.ISBN, "isbn", "978-0-306-40615-8", "checksum_invalid"),
    )
    assert result.reasons == ("identifier_unparseable",)
    assert result.transforms == tuple(sorted(result.transforms))
    assert ids.DOI in result.transforms and ids.ISBN in result.transforms


def test_extract_identifiers_google_scholar_preprint_form() -> None:
    result = ids.extract_identifiers({"journal": "arXiv preprint arXiv:1706.03762"})
    assert result.identifiers.arxiv == "1706.03762"
    assert result.identifiers.doi is None
    assert result.arxiv_ids[0][0] == "journal"


def test_extract_identifiers_corr_and_biblatex_eprints() -> None:
    corr = ids.extract_identifiers({"journal": "CoRR", "volume": "abs/1706.03762"})
    assert corr.identifiers.arxiv == "1706.03762"
    eprint_doi = ids.extract_identifiers({"eprinttype": "doi", "eprint": "10.1038/nature14539"})
    assert eprint_doi.identifiers.doi == "10.1038/nature14539"
    pubmed = ids.extract_identifiers({"eprinttype": "pubmed", "eprint": "31452104"})
    assert pubmed.identifiers.pmid == "31452104"
    arxiv_doi_only = ids.extract_identifiers({"doi": "10.48550/arXiv.2301.00001"})
    assert arxiv_doi_only.identifiers.arxiv == "2301.00001"


def test_extract_identifiers_invalid_values_are_reported_not_guessed() -> None:
    result = ids.extract_identifiers(
        {"doi": "10.1038/nature 14539", "eprint": "1713.99999", "archiveprefix": "arXiv", "issn": "0028-0835"}
    )
    assert result.identifiers.is_empty()
    kinds = {(i.type, i.problem) for i in result.invalid}
    assert kinds == {
        (IdentifierType.DOI, "syntax"),
        (IdentifierType.ARXIV, "syntax"),
        (IdentifierType.ISSN, "checksum_invalid"),
    }
    assert result.reasons == ("identifier_unparseable",)


def test_extract_identifiers_uses_field_uncertainty() -> None:
    result = ids.extract_identifiers(
        {"doi": "10.1145/3292500.33-\n30701"},
        field_reasons={"doi": ["dehyphenation_ambiguous"]},
    )
    assert result.dois[0].result.readings == ("10.1145/3292500.33-30701", "10.1145/3292500.3330701")
    assert "doi_reading_alternatives" in result.reasons


def test_extract_identifiers_empty() -> None:
    result = ids.extract_identifiers({})
    assert result.identifiers.is_empty()
    assert result.dois == () and result.invalid == () and result.reasons == ()


def test_transform_ids_sorted_and_versioned() -> None:
    assert list(ids.TRANSFORM_IDS) == sorted(ids.TRANSFORM_IDS)
    assert all(t.startswith("normalize.") and "@" in t for t in ids.TRANSFORM_IDS)


def test_many_ambiguous_hyphens_are_bounded() -> None:
    """Only the first MAX_AMBIGUOUS_HYPHENS line-end hyphens vary: no exponential blow-up, and
    the readings are reported as truncated."""
    many = "10.1000/" + "-\n".join(["ab"] * 30)
    result = ids.normalize_doi(many, reasons=["dehyphenation_ambiguous"])
    assert result.readings_truncated
    assert len(result.readings) == ids.MAX_IDENTIFIER_READINGS
    assert result.doi == "10.1000/" + "-".join(["ab"] * 30)
    few = ids.normalize_doi("10.1000/ab-\ncd", reasons=["dehyphenation_ambiguous"])
    assert few.readings == ("10.1000/ab-cd", "10.1000/abcd") and not few.readings_truncated


def test_old_style_arxiv_with_long_subject_class_in_text() -> None:
    found = ids.extract_arxiv_ids("see arXiv:cond-mat.str-el/0601001v2 and arXiv:math.AG/0309136")
    assert [(a.base, a.version) for a in found] == [("cond-mat/0601001", 2), ("math/0309136", None)]
