"""Property tests from the acceptance criteria: for random coverage x signals x candidates the
policy's output always satisfies the :class:`~citeproof.model.verdict.VerificationResult`
validator (the independent oracle), plus the safety invariants of VERIFICATION_PROTOCOL.md
sections 5 and 7: no LIKELY_FABRICATED without a strong basis, nothing but NOT_CHECKED /
UNRESOLVED when nothing answered, and a result that does not depend on candidate order."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.model import (
    Confidence,
    Outcome,
    ProviderRecord,
    UnavailableReason,
    Verdict,
    VerificationResult,
    WorkKind,
)
from citeproof.model.fields import Uncertainty
from tests.unit.verdict.builders import Run, doi_id, entry, provider_record, relevance
from tests.unit.verdict.test_decision_rows import (
    FAKE_DOI,
    FAKE_TITLE,
    FRCNN_AUTHORS,
    FRCNN_TITLE,
    RESNET_AUTHORS,
    RESNET_TITLE,
    crossref_noise,
    resnet,
)

pytestmark = pytest.mark.property

KINDS: dict[WorkKind, str] = {
    WorkKind.JOURNAL_ARTICLE: "article",
    WorkKind.PROCEEDINGS_ARTICLE: "inproceedings",
    WorkKind.PREPRINT: "misc",
    WorkKind.BOOK: "book",
    WorkKind.THESIS: "phdthesis",
    WorkKind.SOFTWARE: "misc",
}
REAL_DOI = "10.1109/cvpr.2016.90"
SEARCH_PROVIDERS = ("crossref", "datacite", "dblp", "openalex")
REASONS = (
    UnavailableReason.TIMEOUT,
    UnavailableReason.RATE_LIMITED,
    UnavailableReason.SERVER_ERROR,
    UnavailableReason.ANTI_BOT,
    UnavailableReason.DISABLED,
    UnavailableReason.PRIVACY_BLOCKED,
    UnavailableReason.RUN_BUDGET_EXHAUSTED,
)


def _pool(provider: str) -> tuple[ProviderRecord, ...]:
    """Candidate records a search of ``provider`` may return."""
    frcnn = provider_record(
        provider,
        f"{provider}:frcnn",
        title=FRCNN_TITLE,
        authors=FRCNN_AUTHORS,
        year=2015,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        container="Advances in Neural Information Processing Systems",
    )
    near = provider_record(
        provider,
        f"{provider}:near",
        title=FAKE_TITLE,
        authors="J. Smith; K. Lee",
        year=2022,
        container="Journal of Machine Learning Research",
    )
    other_authors = provider_record(
        provider,
        f"{provider}:other",
        title=FAKE_TITLE,
        authors="Max Mustermann; Erika Musterfrau",
        year=2019,
    )
    extra = tuple(r for r in (resnet(provider), *crossref_noise()) if isinstance(r, ProviderRecord))
    return (extra[0], frcnn, near, other_authors, *extra[1:])


# An outcome: FOUND with record indices, NOT_FOUND, UNAVAILABLE with a reason, or not called.
Spec = tuple[Outcome, list[int] | UnavailableReason] | None
_outcome: st.SearchStrategy[Spec] = st.one_of(
    st.tuples(st.just(Outcome.FOUND), st.lists(st.integers(0, 5), min_size=1, max_size=3, unique=True)),
    st.tuples(st.just(Outcome.NOT_FOUND), st.just([])),
    st.tuples(st.just(Outcome.UNAVAILABLE), st.sampled_from(REASONS)),
    st.none(),
)


@dataclass(frozen=True)
class Scenario:
    kind: WorkKind
    title: str
    title_conf: Confidence
    doi: str | None
    ra: tuple[Outcome, UnavailableReason] | None
    registry: Spec
    searches: tuple[Spec, ...]


scenarios = st.builds(
    Scenario,
    kind=st.sampled_from(tuple(KINDS)),
    title=st.sampled_from((FAKE_TITLE, RESNET_TITLE)),
    title_conf=st.sampled_from((Confidence.EXACT, Confidence.HIGH, Confidence.MEDIUM, Confidence.LOW)),
    doi=st.sampled_from((None, FAKE_DOI, REAL_DOI)),
    ra=st.one_of(
        st.none(),
        st.tuples(
            st.sampled_from((Outcome.FOUND, Outcome.NOT_FOUND, Outcome.UNAVAILABLE)), st.sampled_from(REASONS)
        ),
    ),
    registry=_outcome,
    searches=st.tuples(*(_outcome for _ in SEARCH_PROVIDERS)),
)


def build(sc: Scenario) -> Run:
    fields = {
        "title": sc.title,
        "author": "Smith, J. and Lee, K." if sc.title == FAKE_TITLE else RESNET_AUTHORS.replace(";", " and"),
        "year": "2022" if sc.title == FAKE_TITLE else "2016",
        "journal": "Journal of Machine Learning Research",
    }
    if sc.doi is not None:
        fields["doi"] = sc.doi
    unc = {}
    if sc.title_conf is not Confidence.EXACT:
        unc["title"] = Uncertainty(confidence=sc.title_conf, reasons=("ligature_unmapped",))
    run = Run(entry(fields, entry_type=KINDS[sc.kind], field_uncertainty=unc), sc.kind)
    if sc.doi is not None:
        if sc.ra is not None:
            outcome, reason = sc.ra
            if outcome is Outcome.FOUND and sc.doi == FAKE_DOI:
                outcome = Outcome.NOT_FOUND  # doi.org/ra is truthful about the fake prefix
            run.ra(sc.doi, outcome, reason=reason)
        _apply(run, "crossref", sc.registry, ident=sc.doi)
    for provider, spec in zip(SEARCH_PROVIDERS, sc.searches, strict=True):
        _apply(run, provider, spec)
    return run


def _apply(run: Run, provider: str, spec: Spec, *, ident: str | None = None) -> None:
    if spec is None:
        return
    outcome, arg = spec
    if outcome is Outcome.FOUND:
        if ident is not None:
            if ident != REAL_DOI:
                outcome = Outcome.NOT_FOUND  # a registry never returns a record for the fake DOI
            else:
                run.lookup(provider, doi_id(ident), Outcome.FOUND, _pool(provider)[0])
                return
        else:
            pool = _pool(provider)
            assert isinstance(arg, list)
            run.search(provider, Outcome.FOUND, *(pool[i] for i in arg))
            return
    if outcome is Outcome.NOT_FOUND:
        if ident is not None:
            run.lookup(provider, doi_id(ident), Outcome.NOT_FOUND)
        else:
            run.search(provider, Outcome.NOT_FOUND)
        return
    assert isinstance(arg, UnavailableReason)
    if ident is not None:
        run.lookup(provider, doi_id(ident), Outcome.UNAVAILABLE, reason=arg)
    else:
        run.search(provider, Outcome.UNAVAILABLE, reason=arg)


@settings(max_examples=300, deadline=None)
@given(scenarios)
def test_policy_output_satisfies_the_validator_and_safety_invariants(sc: Scenario) -> None:
    run = build(sc)
    result = run.decide()
    # the oracle: the contract validator accepts the result (again, from its serialized form)
    assert VerificationResult.model_validate(result.model_dump(mode="json")) == result

    if result.verdict is Verdict.LIKELY_FABRICATED:
        table = relevance()
        assert sum(table.is_relevant(sc.kind, p) for p in ("crossref", "datacite", "openalex")) >= 2
        assert sc.kind not in (WorkKind.BOOK, WorkKind.THESIS, WorkKind.SOFTWARE)
        if sc.doi is None:
            assert sc.title_conf in (Confidence.EXACT, Confidence.HIGH)
    if all(lk.outcome is Outcome.UNAVAILABLE for lk in run.lookups) and all(
        a.outcome is Outcome.UNAVAILABLE for a in run.ra_answers
    ):
        assert result.verdict in (Verdict.NOT_CHECKED, Verdict.UNRESOLVED)
    if sc.doi == FAKE_DOI and (sc.ra is None or sc.ra[0] is Outcome.UNAVAILABLE):
        # the DOI was never checked: no accusation, whatever the search found
        assert result.verdict is not Verdict.LIKELY_FABRICATED


@settings(max_examples=100, deadline=None)
@given(scenarios)
def test_result_is_deterministic_and_independent_of_candidate_order(sc: Scenario) -> None:
    run = build(sc)
    first = run.decide()
    assert run.decide() == first
    run.candidates.reverse()
    assert run.decide() == first
