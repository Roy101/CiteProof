"""The suppressions and baseline page: list, add with a mandatory justification, remove; take,
clear and compare baselines. Every change goes through the services and is visible through the
REST API with the same suppression ids."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

from tests.e2e.api_review.helpers import API, ReviewWorld
from tests.e2e.web_more.helpers import (
    csrf_of,
    form_values,
    open_more_world,
    page,
    post_form,
    replace,
    text_of,
)
from tests.e2e.web_more.test_run_pages import assert_accessible_page

UNCITED = "CP-COV-002"


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ReviewWorld]:
    with open_more_world(tmp_path_factory.mktemp("web-more-supp")) as w:
        yield w


def _uncited_key(world: ReviewWorld) -> str:
    report = world.report(world.dedupe_run)
    keys = sorted(i.key for i in report.result.issues if i.rule_id == UNCITED and i.key)
    assert keys
    return keys[0]


def _api_suppressions(world: ReviewWorld, pid: str) -> list[dict[str, object]]:
    resp = world.client.get(f"{API}/projects/{pid}/suppressions", params={"limit": 100})
    assert resp.status_code == 200, resp.text
    return list(resp.json()["items"])


def test_page_renders_without_javascript(world: ReviewWorld) -> None:
    for pid in (world.paper, world.dedupe):
        path = f"/projects/{pid}/suppressions"
        text, checker = page(world.client, path)
        assert_accessible_page(path, text, checker)
        assert "No findings are suppressed in this project." in text
    page(world.client, "/projects/nope/suppressions", status=404)


def test_a_justification_is_required(world: ReviewWorld) -> None:
    pid = world.dedupe
    action = f"/projects/{pid}/suppressions"
    text, _ = page(world.client, action)
    assert re.search(r'<textarea id="supp-justification" name="justification"[^>]* required', text)
    values = replace(form_values(text, action), "rule_id", UNCITED)
    values = replace(values, "key", _uncited_key(world))
    values = replace(values, "justification", "   ")
    response = post_form(world.client, action, values)
    assert response.status_code == 400
    assert "The suppression was not added:" in response.text and "justification" in response.text
    # what was typed is kept
    assert f'value="{UNCITED}"' in response.text
    assert _api_suppressions(world, pid) == []


def test_add_by_key_list_and_remove(world: ReviewWorld) -> None:
    pid = world.dedupe
    key = _uncited_key(world)
    action = f"/projects/{pid}/suppressions"
    # the issues page links here with the finding filled in
    text, _ = page(world.client, f"{action}?rule_id={UNCITED}&key={key}")
    values = form_values(text, action)
    assert ("rule_id", UNCITED) in values and ("key", key) in values
    values = replace(values, "justification", "Kept for the reading list of the thesis.")
    values = replace(values, "author", "Maintainer")
    response = post_form(world.client, action, values)
    assert response.status_code == 303, response.text[:2000]
    assert response.headers["location"] == f"{action}?done=suppression-added"
    items = _api_suppressions(world, pid)
    assert len(items) == 1
    sid = str(items[0]["suppression_id"])
    record = items[0]["record"]
    assert isinstance(record, dict)
    assert (
        record["rule_id"] == UNCITED and record["justification"] == "Kept for the reading list of the thesis."
    )
    text, _ = page(world.client, f"{action}?done=suppression-added")
    assert "Suppression added." in text
    remove = f"{action}/{sid}/remove"
    assert f'action="{remove}"' in text  # the page and the API agree on the id
    assert "Kept for the reading list of the thesis." in text and "Project state" in text
    # the Suppress link of the issues page fills in the rule and the identity
    identity = "0123456789abcdef0123456789abcdef"
    text, _ = page(world.client, f"{action}?rule={UNCITED}&identity={identity}")
    linked = form_values(text, action)
    assert ("rule_id", UNCITED) in linked and ("identity", identity) in linked
    assert 'id="add-suppression"' in text
    # an unknown key is refused with the reason
    missing = replace(values, "key", "no-such-key")
    response = post_form(world.client, action, missing)
    assert response.status_code == 400 and "no-such-key" in response.text
    # removal
    token = csrf_of(world.client, action)
    assert post_form(world.client, f"{action}/{'0' * 15}/remove", [("csrf_token", token)]).status_code == 404
    assert post_form(world.client, remove, []).status_code == 403
    response = post_form(world.client, remove, [("csrf_token", token)])
    assert response.status_code == 303
    assert response.headers["location"] == f"{action}?done=suppression-removed"
    assert _api_suppressions(world, pid) == []


def test_suppressions_go_to_the_configured_file(world: ReviewWorld) -> None:
    pid = world.paper
    root = world.paper_root
    config = root / "citeproof.toml"
    original = config.read_bytes() if config.exists() else None
    config.write_text('[rules]\nsuppressions_file = "suppressions.yaml"\n', encoding="utf-8")
    try:
        action = f"/projects/{pid}/suppressions"
        text, _ = page(world.client, action)
        assert "New suppressions are written to" in text and "suppressions.yaml" in text
        values = replace(form_values(text, action), "rule_id", UNCITED)
        values = replace(values, "identity", "0123456789abcdef0123456789abcdef")
        values = replace(values, "justification", "Shared with the build.")
        response = post_form(world.client, action, values)
        assert response.status_code == 303, response.text[:2000]
        written = (root / "suppressions.yaml").read_text(encoding="utf-8")
        assert "Shared with the build." in written and "0123456789abcdef0123456789abcdef" in written
        items = _api_suppressions(world, pid)
        assert [i["source"] for i in items] == ["file"]
        sid = items[0]["suppression_id"]
        token = csrf_of(world.client, action)
        assert post_form(world.client, f"{action}/{sid}/remove", [("csrf_token", token)]).status_code == 303
        assert _api_suppressions(world, pid) == []
    finally:
        if original is None:
            config.unlink()
        else:
            config.write_bytes(original)
        (root / "suppressions.yaml").unlink(missing_ok=True)


def test_take_compare_and_clear_a_baseline(world: ReviewWorld) -> None:
    pid = world.dedupe
    rid = world.dedupe_run
    action = f"/projects/{pid}/suppressions"
    text, _ = page(world.client, action)
    assert "The project has no active baseline" in text
    values = form_values(text, f"/projects/{pid}/baseline")
    assert ("run_id", rid) in values
    response = post_form(world.client, f"/projects/{pid}/baseline", values)
    assert response.status_code == 303, response.text[:2000]
    assert response.headers["location"] == f"{action}?done=baseline-set"
    view = world.client.get(f"{API}/projects/{pid}/baseline").json()
    assert view["active"] is not None and view["active"]["run_id"] == rid
    assert (world.dedupe_root / ".citeproof" / "baseline.json").is_file()
    # compare the run with the active baseline: nothing is new
    issues = [i for i in world.report(rid).result.issues if i.severity.value != "off"]
    text, _ = page(world.client, f"{action}?run={rid}")
    plain = text_of(text)
    assert f"Run 1 against the active baseline: 0 new, 0 updated, {len(issues)} unchanged, 0 absent" in plain
    assert "None: new, updated and absent (fixed)." in plain
    # against the findings of a run
    text, _ = page(world.client, f"{action}?run={rid}&baseline={rid}")
    assert "against the findings of run 1" in text_of(text)
    text, _ = page(world.client, f"{action}?run=nope-9")
    assert "The comparison could not be made:" in text
    # stop using it
    clear = [("csrf_token", csrf_of(world.client, action)), ("action", "clear")]
    response = post_form(world.client, f"/projects/{pid}/baseline", clear)
    assert response.status_code == 303
    assert response.headers["location"] == f"{action}?done=baseline-cleared"
    view = world.client.get(f"{API}/projects/{pid}/baseline").json()
    assert view["active"] is None and len(view["baselines"]) == 1
    # without a run the baseline is not changed
    token = csrf_of(world.client, action)
    response = post_form(world.client, f"/projects/{pid}/baseline", [("csrf_token", token)])
    assert response.status_code == 400 and "The baseline was not changed:" in response.text
