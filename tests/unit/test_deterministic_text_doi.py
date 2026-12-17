"""Registered DOIs are deterministic text: a slash after a closing bracket is not a host path,
and a ``0x...`` DOI suffix is not an object address."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.model.base import check_deterministic_text
from citeproof.model.matching import TraceStep

DOI = "10.36721/pjps/30/3(special)/03.06.2017/5695/1133-1138"


def test_doi_with_bracket_before_slash_is_accepted() -> None:
    assert check_deterministic_text(f"cluster=doi:{DOI}") == f"cluster=doi:{DOI}"
    TraceStep(step="retrieval", rule="resolve.work_cluster@1", result="id", detail=f"cluster=doi:{DOI}")
    check_deterministic_text("10.1002/(sici)1097-4571(199806)49:8]/x/y and a{b}/c/d")


@pytest.mark.parametrize(
    "text",
    ["failed in /tmp/tmpab12/job.blg", "(/home/user/refs.bib)", "see /var/lib/x", "path=/root/a/b"],
)
def test_host_paths_are_still_rejected(text: str) -> None:
    with pytest.raises(ValueError, match="absolute host path"):
        check_deterministic_text(text)
    with pytest.raises(ValidationError):
        TraceStep(step="s", rule="r", result="x", detail=text)


def test_doi_suffix_that_looks_like_an_address_is_accepted() -> None:
    text = "entry doi:10.5334/gjgl.729 vs candidate doi:10.1553/0x0031aefb; entry identifier absent"
    assert check_deterministic_text(text) == text
    TraceStep(step="s", rule="r", result="x", detail=text)


@pytest.mark.parametrize("text", ["<Block object at 0x7f3a2b1c9d40>", "id 0x7f3a12bc", "(0x00ab12cd)"])
def test_object_addresses_are_still_rejected(text: str) -> None:
    with pytest.raises(ValueError, match="object address"):
        check_deterministic_text(text)
