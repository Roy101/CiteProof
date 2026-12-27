"""The form of a value a safe correction may write (VERIFICATION_PROTOCOL.md section 14.7).

Regression cases for values that a registry of record holds in its own notation and that are
wrong in a citation: the page span of an article-numbered journal's PDF (``1-13`` for article
7192646), a volume written ``Volume 13``, an issue ``0`` or ``2_suppl``, the ``PP``/``99``/``1-1``
placeholders of an article published ahead of its issue, the venue or pages of a conference
paper's journal version, a series named as a booktitle, and an addition taken from an aggregator
alone."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.core.corrections.planner import autofix_gate, fill_gate, value_form
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.enums import (
    CorrectionKind,
    CorrectionMode,
    DiffOp,
    RecordSourceFormat,
    Verdict,
    WorkKind,
)
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord
from citeproof.model.rules import CorrectionPolicy
from citeproof.web.filters import correction_reason
from tests.unit.corrections.helpers import (
    by_key,
    evidence,
    issue,
    looked_up,
    plan,
    provider_record,
    read,
    registry_diff,
    verification,
)
from tests.unit.corrections.test_fills import ARTICLE, add, article_record, ctx

POLICY = CorrectionPolicy(
    mode=CorrectionMode.AUTOFIX, field="pages", from_ref="evidence.best.pages", basis="identifier_lookup"
)

_ENTRIES = r"""@article{hindawi,
  author  = {Doe, Jane},
  title   = {An article-numbered paper},
  journal = {Journal of Tests},
  year    = {2018},
  pages   = {7192646},
  doi     = {10.1155/2018/7192646}
}

@article{nopages,
  author  = {Doe, Jane},
  title   = {Another paper},
  journal = {Journal of Tests},
  year    = {2018},
  doi     = {10.1155/2018/1234567}
}

@article{dove,
  author  = {Doe, Jane},
  title   = {A paper},
  journal = {Journal of Tests},
  volume  = {13},
  year    = {2018},
  doi     = {10.2147/x}
}

@article{suppl,
  author  = {Doe, Jane},
  title   = {A supplement paper},
  journal = {Journal of Tests},
  number  = {suppl 2},
  year    = {2006},
  doi     = {10.1000/x}
}

@article{eid,
  author  = {Doe, Jane},
  title   = {With an eid},
  journal = {Journal of Tests},
  eid     = {e1234},
  year    = {2020},
  doi     = {10.1000/x}
}

@inproceedings{conf,
  author = {Doe, Jane},
  title  = {A talk},
  year   = {2020},
  doi    = {10.1109/TSE.2020.1}
}

@article{art,
  author = {Doe, Jane},
  title  = {A journal paper},
  year   = {2020},
  doi    = {10.1145/3368089.1}
}
"""


def entries() -> dict[str, BibRecord]:
    return by_key(read(_ENTRIES))


def _gate(diff: FieldDiff, adopted: list[ProviderRecord], entry_type: str | None = None) -> str | None:
    return autofix_gate(
        diff,
        POLICY,
        verdict=Verdict.VERIFIED_WITH_CORRECTIONS,
        source_format=RecordSourceFormat.BIBTEX_ENTRY,
        adopted=adopted,
        entry_type=entry_type,
    )


def _plan_one(
    key: str,
    diffs_of: Callable[[BibRecord], list[FieldDiff]],
    rec: ProviderRecord,
    rule_id: str | None = None,
) -> tuple[Correction, ...]:
    recs = read(_ENTRIES)
    r = by_key(recs)[key]
    adopted = {r.record_id: [rec]}
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, diffs_of(r), work_kind=ARTICLE)
    issues = [issue(rule_id, r)] if rule_id else []
    return plan(recs, issues, verifications=[v], adopted=adopted, retrievals=looked_up(adopted)).corrections


# -- pages: article numbers, PDF page spans, single pages -------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "gate"),
    [
        ("7192646", "1--13", "pages_form"),  # an article number replaced by the PDF's page span
        ("40", "40--52", "pages_form"),  # a single page is never widened automatically
        (None, "1--13", "pages_form"),  # an added range from page 1 (Hindawi, Crossref page "1-13")
        (None, "1--1", "pages_form"),  # a single page written as a range (IEEE Early Access)
        (None, "100--1", "pages_form"),  # read as 100--101: never written abbreviated
        (None, "1425--37", "pages_form"),
        (None, "12--12", "pages_form"),
        (None, "725--737", None),
        (None, "S12--S19", None),
        ("725--73", "725--737", None),
        ("1--12", "1--13", None),  # a range from page 1 the entry already had
        ("S57-67", "57--67", "pages_form"),  # drops the supplement prefix the entry wrote
        ("57--67", "S57--S67", "pages_form"),  # adds a prefix the entry did not write
        ("e101--e10", "e101--110", "pages_form"),
        ("S57-67", "S57--S67", None),  # the same range written in full
        ("274-U163", "274--277", None),  # a last page that is not a page at all
    ],
)
def test_pages_form(before: str | None, after: str, gate: str | None) -> None:
    assert value_form("pages", before, after, None) == gate


def test_b1_an_article_number_is_never_replaced_by_a_page_span_in_the_plan() -> None:
    rec = article_record(pages="1-13")
    (c,) = _plan_one("hindawi", lambda r: [registry_diff(r, "pages", "{1--13}")], rec, "CP-META-013")
    assert c.diffs[0].op is DiffOp.CHANGE
    assert c.mode is CorrectionMode.SUGGEST and not c.safe
    assert c.reason.startswith("downgraded:pages_form")


def test_b1_a_page_span_from_page_1_is_not_a_safe_fill() -> None:
    rec = article_record(pages="1-13")
    (c,) = _plan_one("nopages", lambda r: [add(r, "pages", "{1--13}")], rec, "CP-META-013")
    assert c.kind is CorrectionKind.FILL and not c.safe and c.mode is CorrectionMode.SUGGEST
    assert c.reason.endswith("fill:form")


@pytest.mark.parametrize("alias", ["eid", "articleno", "numpages"])
def test_b1_an_article_number_field_counts_as_pages(alias: str) -> None:
    text = _ENTRIES.split("@inproceedings")[0].replace("eid     = {e1234}", f"{alias} = {{e1234}}")
    r = by_key(read(text))["eid"]
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r)) == "absent"


# -- volume and issue: plain designations only --------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "gate"),
    [
        ("13", "Volume 13", "value_form"),  # Dove Press deposits
        ("12", "Vol. 12", "value_form"),
        (None, "Volume 13", "value_form"),
        (None, "0", "value_form"),  # continuous publication: no issue
        ("suppl 2", "2_suppl", "value_form"),
        ("SUPPL. 2", "2_suppl", "value_form"),
        ("8", "05", "value_form"),  # a leading zero
        (None, "PP", "value_form"),
        ("Suppl 2", "S2", "value_form"),  # only the notation changes
        ("5", "6", None),
        (None, "12A", None),
        (None, "S2", None),
        (None, "1-2", None),  # a double issue
        (None, "2-1", "value_form"),
        (None, "IV", None),
        (None, "iv", None),
        (None, "IVX", "value_form"),
    ],
)
def test_volume_and_issue_form(before: str | None, after: str, gate: str | None) -> None:
    assert value_form("volume", before, after, None) == gate
    assert value_form("number", before, after, None) == gate


def test_b2_a_volume_in_the_registrys_notation_is_neither_automatic_nor_safe() -> None:
    rec = article_record(volume="Volume 13")
    (c,) = _plan_one("dove", lambda r: [registry_diff(r, "volume", "{Volume 13}")], rec, "CP-META-006")
    assert c.mode is CorrectionMode.SUGGEST and not c.safe and c.reason.startswith("downgraded:value_form")
    (fill,) = _plan_one("nopages", lambda r: [add(r, "volume", "{Volume 13}")], rec, "CP-META-006")
    assert fill.kind is CorrectionKind.FILL and not fill.safe and fill.reason.endswith("fill:form")


def test_b3_a_supplement_token_never_replaces_the_entrys_value() -> None:
    rec = article_record(issue="2_suppl")
    (c,) = _plan_one("suppl", lambda r: [registry_diff(r, "number", r"{2\_suppl}")], rec, "CP-META-012")
    assert c.mode is CorrectionMode.SUGGEST and not c.safe


def test_b3_issue_zero_is_not_a_safe_fill() -> None:
    r = entries()["nopages"]
    assert fill_gate(add(r, "number", "{0}"), ctx(r, [article_record(issue="0")])) == "form"


def test_b3_early_access_placeholders_are_never_written() -> None:
    r = entries()["nopages"]
    rec = article_record(volume="PP", issue="99", pages="1-1")
    for name, after in (("volume", "{PP}"), ("number", "{99}"), ("pages", "{1--1}")):
        assert value_form(name, None, after.strip("{}"), rec) == "early_access"
        assert fill_gate(add(r, name, after), ctx(r, [rec])) == "form"
        assert _gate(add(r, name, after), [rec], "article") == "early_access"


# -- the kind of publication -----------------------------------------------------------------


def test_b4_a_conference_paper_takes_nothing_from_its_journal_version() -> None:
    r = entries()["conf"]
    journal = article_record(container_title="IEEE Transactions on Software Engineering", pages="501-520")
    for name, after in (
        ("booktitle", "{IEEE Transactions on Software Engineering}"),
        ("pages", "{501--520}"),
    ):
        assert fill_gate(add(r, name, after), ctx(r, [journal], kind=ARTICLE)) == "form"
        assert _gate(add(r, name, after), [journal], "inproceedings") == "record_kind"


def test_b4_a_journal_article_takes_nothing_from_a_proceedings_paper() -> None:
    r = entries()["art"]
    paper = article_record(
        work_kind=WorkKind.PROCEEDINGS_ARTICLE,
        container_title="Proceedings of the 27th ACM Joint Meeting",
        pages="1-12",
    )
    kind = WorkKind.PROCEEDINGS_ARTICLE
    assert fill_gate(
        add(r, "journal", "{Proceedings of the 27th ACM Joint Meeting}"), ctx(r, [paper], kind=kind)
    ) == ("form")
    assert _gate(add(r, "pages", "{20--31}"), [paper.model_copy(update={"pages": "20-31"})], "article") == (
        "record_kind"
    )


def test_b4_a_proceedings_paper_fills_a_conference_entry() -> None:
    r = entries()["conf"]
    paper = article_record(
        work_kind=WorkKind.PROCEEDINGS_ARTICLE,
        container_title="Proceedings of Tests",
        pages="20-31",
    )
    kind = WorkKind.PROCEEDINGS_ARTICLE
    assert fill_gate(add(r, "booktitle", "{Proceedings of Tests}"), ctx(r, [paper], kind=kind)) is None
    assert fill_gate(add(r, "pages", "{20--31}"), ctx(r, [paper], kind=kind)) is None


def test_a_record_of_unknown_kind_does_not_block_an_automatic_fix() -> None:
    r = entries()["conf"]
    rec = provider_record(pages="20-31")
    assert _gate(add(r, "pages", "{20--31}"), [rec], "inproceedings") is None


def test_m3_a_series_named_as_the_only_container_is_never_a_booktitle_fill() -> None:
    r = entries()["conf"]
    kind = WorkKind.PROCEEDINGS_ARTICLE
    for series in ("Lecture Notes in Computer Science", "Communications in Computer and Information Science"):
        paper = article_record(work_kind=kind, container_title=series, pages="20-31")
        assert fill_gate(add(r, "booktitle", "{" + series + "}"), ctx(r, [paper], kind=kind)) == "form"


# -- additions are safe only as fills ----------------------------------------------------------


@pytest.mark.parametrize("provider", ["openalex", "semanticscholar"])
def test_an_addition_from_an_aggregator_alone_is_not_safe(provider: str) -> None:
    rec = article_record(provider=provider, evidence=evidence(provider, 2))
    (c,) = _plan_one(
        "nopages",
        lambda r: [add(r, "volume", "{5}", provider=provider, agreeing=(provider,), evidence_n=2)],
        rec,
        "CP-META-006",
    )
    assert c.mode is CorrectionMode.AUTOFIX
    assert c.kind is CorrectionKind.FIX and not c.safe
    assert c.reason.endswith("safe:source")
    assert "Not a safe fix: the value is not a fill from the registry of record" in correction_reason(
        c.reason
    )


def test_a_field_crossref_lacks_and_an_aggregator_has_is_not_safe() -> None:
    crossref = article_record(volume=None)
    openalex = article_record(provider="openalex", evidence=evidence("openalex", 2))
    recs = read(_ENTRIES)
    r = by_key(recs)["nopages"]
    adopted = {r.record_id: [crossref, openalex]}
    diff = add(r, "volume", "{5}", provider="openalex", agreeing=("openalex",), evidence_n=2)
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [diff], work_kind=ARTICLE)
    out = plan(
        recs, [issue("CP-META-006", r)], verifications=[v], adopted=adopted, retrievals=looked_up(adopted)
    )
    assert all(not c.safe for c in out.corrections)


def test_an_unsafe_automatic_fix_says_why() -> None:
    assert correction_reason("rule:CP-META-013; safe:review").endswith(
        "Not a safe fix: the entry needs review for another reason (a duplicate or a key rename)."
    )
    assert "duplicate entry or a rule" in correction_reason("rule:CP-META-013; safe:value_source")


# -- properties ------------------------------------------------------------------------------------


@given(st.text(max_size=12))
def test_an_accepted_volume_is_a_plain_designation(text: str) -> None:
    if value_form("volume", None, text, None) is None:
        value = text.strip()
        assert value[:1].isdigit() or value[:1] in "SivxlcdmIVXLCDM"
        assert not value.startswith("0") and " " not in value and "_" not in value


@given(st.integers(min_value=1, max_value=99999), st.integers(min_value=0, max_value=99999))
def test_an_accepted_page_range_ascends_and_is_written_in_full(first: int, length: int) -> None:
    after = f"{first}--{first + length}"
    gate = value_form("pages", None, after, None)
    assert (gate is None) == (length > 0 and first != 1)
