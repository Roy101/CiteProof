"""State saved through the web pages changes the next run started from the web pages.

The rule configuration, a suppression and a correction approval are saved through the page
forms; the project is then run again through its "Run the check again" form, and the new run's
report and exports show the effect. Saving the same state through the REST API gives the same
stored state.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from citeproof.model.correction import Correction
from citeproof.model.enums import RecordSourceFormat, Severity
from citeproof.model.manifest import Report
from tests.e2e.api_review.helpers import API
from tests.e2e.web_more.helpers import form_values, page, post_form, replace
from tests.e2e.web_review.helpers import Worlds, open_worlds

UNCITED = "CP-COV-002"


@pytest.fixture(scope="module")
def worlds(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Worlds]:
    with open_worlds(tmp_path_factory.mktemp("web-effects")) as w:
        yield w


def _run_again(worlds: Worlds, pid: str, **fields: str) -> tuple[str, Report]:
    """Submit the project page's run form as a browser would, wait, and return the report."""
    action = f"/projects/{pid}/runs"
    text, _ = page(worlds.client, f"/projects/{pid}")
    values = form_values(text, action)
    for name, value in fields.items():
        values = replace(values, name, value)
    response = post_form(worlds.client, action, values)
    assert response.status_code == 303, response.text[:2000]
    location = response.headers["location"]
    assert location.startswith("/runs/") and location.endswith("/progress"), location
    rid = location.split("/")[2]
    worlds.review.api.services.worker.wait(rid, timeout_s=600)
    assert worlds.review.api.services.runs.status(rid).status == "finished"
    return rid, worlds.report(rid)


def _shown(report: Report, rule_id: str) -> list[Any]:
    return [i for i in report.result.issues if i.rule_id == rule_id and i.severity is not Severity.OFF]


def test_rule_configuration_and_suppression_saved_on_the_pages_change_the_next_run(worlds: Worlds) -> None:
    pid = worlds.review.dedupe
    _, before = _run_again(worlds, pid, offline="1")
    uncited = _shown(before, UNCITED)
    assert uncited, "the project has an uncited entry"
    # a warning to raise to an error, and another finding to suppress by its entry key
    warnings = sorted(
        {i.rule_id for i in before.result.issues if i.severity is Severity.WARNING and i.rule_id != UNCITED}
    )
    assert warnings
    raised = warnings[0]
    target = next(
        i
        for i in sorted(before.result.issues, key=lambda i: (i.rule_id, i.key or ""))
        if i.key and i.rule_id not in (UNCITED, raised) and not i.suppressions
    )

    # the rules page: switch the uncited rule off, raise the severity of the other
    action = f"/projects/{pid}/rule-config"
    text, _ = page(worlds.client, f"/rules?project={pid}")
    values = replace(form_values(text, action), f"enabled-{UNCITED}")
    values = replace(values, f"severity-{raised}", "error")
    assert post_form(worlds.client, action, values).status_code == 303
    # the suppressions page, filled in from the issue as its Suppress link does
    action = f"/projects/{pid}/suppressions"
    text, _ = page(worlds.client, f"{action}?rule_id={target.rule_id}&key={target.key}")
    values = replace(form_values(text, action), "justification", "Accepted after reading the entry.")
    assert post_form(worlds.client, action, values).status_code == 303

    _, after = _run_again(worlds, pid, offline="1")
    assert after.manifest.config_hash != before.manifest.config_hash
    assert after.manifest.state.suppressions_sha256 != before.manifest.state.suppressions_sha256
    assert _shown(after, UNCITED) == []
    assert {i.severity for i in after.result.issues if i.rule_id == raised} == {Severity.ERROR}
    matching = [i for i in after.result.issues if i.rule_id == target.rule_id and i.key == target.key]
    assert matching and all(i.suppressions for i in matching)
    others = [i for i in after.result.issues if i.rule_id == target.rule_id and i.key != target.key]
    assert all(not i.suppressions for i in others)

    # the same state saved through the REST API is stored identically
    config = worlds.client.get(f"{API}/projects/{pid}/rule-config").json()
    stored = worlds.client.get(f"{API}/projects/{pid}/suppressions", params={"limit": 100}).json()["items"]
    entries = [
        {"rule_id": e["rule_id"], "severity": e["severity"], "disabled": e["disabled"]}
        for e in config["entries"]
    ]
    assert worlds.client.put(f"{API}/projects/{pid}/rule-config", json={"entries": []}).status_code == 200
    assert worlds.client.put(f"{API}/projects/{pid}/rule-config", json={"entries": entries}).json() == config
    for item in stored:
        sid = item["suppression_id"]
        assert worlds.client.delete(f"{API}/projects/{pid}/suppressions/{sid}").status_code == 204
    created = worlds.client.post(
        f"{API}/projects/{pid}/suppressions",
        json={
            "rule_id": target.rule_id,
            "key": target.key,
            "justification": "Accepted after reading the entry.",
        },
    )
    assert created.status_code == 201, created.text
    again = worlds.client.get(f"{API}/projects/{pid}/suppressions", params={"limit": 100}).json()["items"]
    assert sorted(i["suppression_id"] for i in again) == sorted(i["suppression_id"] for i in stored)
    _, rest = _run_again(worlds, pid, offline="1")
    assert rest.manifest.state.suppressions_sha256 == after.manifest.state.suppressions_sha256
    assert rest.manifest.config_hash == after.manifest.config_hash


def _editable(report: Report) -> Correction:
    bib = {r.record_id for r in report.result.records if r.source_format is RecordSourceFormat.BIBTEX_ENTRY}
    for c in sorted(report.result.corrections, key=lambda c: c.correction_id):
        if c.record_id in bib and any(d.after for d in c.diffs):
            return c
    raise AssertionError("the run proposes no correction of a .bib entry")


def test_a_correction_approved_on_the_page_is_written_by_the_next_run(worlds: Worlds) -> None:
    pid = worlds.refs
    first = worlds.report(worlds.refs_run)
    correction = _editable(first)
    new_values = [d.after for d in correction.diffs if d.after]
    assert new_values
    queue = f"/runs/{worlds.refs_run}/corrections"
    action = f"/corrections/{correction.correction_id}/decision"
    text, _ = page(worlds.client, queue)
    values = form_values(text, action)
    assert ("project_id", pid) in values
    values = [(n, v) for n, v in values if n != "state"] + [("state", "approved")]
    response = post_form(worlds.client, action, values)
    assert response.status_code == 303, response.text[:2000]

    rid, after = _run_again(worlds, pid)
    assert after.manifest.state.approvals_sha256 != first.manifest.state.approvals_sha256
    applied = {c.correction_id: c for c in after.result.corrections}
    assert correction.correction_id in applied
    corrected = worlds.client.get(f"{API}/runs/{rid}/exports/bib-corrected")
    assert corrected.status_code == 200, corrected.text[:500]
    diff = worlds.client.get(f"{API}/runs/{rid}/exports/diff")
    assert diff.status_code == 200, diff.text[:500]
    for value in new_values:
        assert value is not None
        assert value in corrected.text, value
        assert value in diff.text, value
    # the previous run's corrected file did not hold the value (nothing was approved then)
    earlier = worlds.client.get(f"{API}/runs/{worlds.refs_run}/exports/bib-corrected")
    if earlier.status_code == 200:
        key_block = _entry_block(earlier.text, correction.key or "")
        assert not all(v in key_block for v in new_values if v)


def _entry_block(bib: str, key: str) -> str:
    start = bib.find("{" + key + ",")
    if start < 0:
        return ""
    end = bib.find("\n@", start)
    return bib[start : end if end >= 0 else len(bib)]
