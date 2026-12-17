"""The rules pages: the catalogue with search, the rule detail, the project rule configuration
(saved through the services, visible through the REST API, refused with the reason shown) and
the rule pack check."""

from __future__ import annotations

import html
import re
from collections.abc import Iterator

import pytest

from citeproof.web.views_more import _check_calls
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
STYLE_DOI = "CP-STYLE-003"

_GOOD_RULE = """rules:
  - id: LAB-TTL-001
    name: title-mentions-draft
    description: The title still says DRAFT.
    category: syntax
    severity: warning
    message: "Entry '${key}' has DRAFT in its title."
    conditions:
      matches: {ref: entry.fields.title, pattern: "DRAFT"}
    applicable_formats: [bibtex]
    version: "1.0.0"
"""


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ReviewWorld]:
    with open_more_world(tmp_path_factory.mktemp("web-more-rules")) as w:
        yield w


def _catalogue_ids(world: ReviewWorld) -> list[str]:
    items = world.client.get(f"{API}/rules", params={"limit": 500}).json()["items"]
    return sorted(i["id"] for i in items)


def _row_ids(text: str) -> list[str]:
    return sorted(re.findall(r'<th scope="row" class="mono nowrap"><a href="/rules/([A-Z0-9-]+)', text))


def test_rule_pages_render_without_javascript(world: ReviewWorld) -> None:
    for path in (
        "/rules",
        f"/rules?project={world.paper}",
        f"/rules/{UNCITED}",
        f"/rules/{UNCITED}?project={world.paper}",
    ):
        text, checker = page(world.client, path)
        assert_accessible_page(path, text, checker)


def test_catalogue_lists_every_rule_and_searches(world: ReviewWorld) -> None:
    ids = _catalogue_ids(world)
    text, _ = page(world.client, "/rules")
    assert _row_ids(text) == ids
    assert f"{len(ids)} rules." in text_of(text)
    # search by id, by category and by severity, without JavaScript
    text, _ = page(world.client, f"/rules?q={UNCITED.lower()}")
    assert _row_ids(text) == [UNCITED]
    assert f"1 of {len(ids)} rules match." in text_of(text)
    text, _ = page(world.client, "/rules?category=style")
    assert _row_ids(text) and all(i.startswith("CP-STYLE-") for i in _row_ids(text))
    text, _ = page(world.client, "/rules?q=no-such-rule-anywhere")
    assert "No rule matches the search." in text
    # without a project the catalogue has no configuration form
    assert "/rule-config" not in page(world.client, "/rules")[0]


def test_rule_detail_shows_the_definition(world: ReviewWorld) -> None:
    text, _ = page(world.client, f"/rules/{UNCITED.lower()}")
    assert UNCITED in text and "uncited-reference" in text
    page(world.client, "/rules/CP-XYZ-999", status=404)


def _check_rows(text: str) -> list[tuple[str, str]]:
    section = text.split('id="params-title"', 1)[1].split("</section>", 1)[0]
    rows = re.findall(
        r'<tr><th scope="row" class="mono">([^<]+)</th><td class="mono">(.*?)</td></tr>', section
    )
    return [(name, html.unescape(text_of(params))) for name, params in rows]


def test_rule_detail_lists_its_checks_and_their_parameters(world: ReviewWorld) -> None:
    # a check with parameters, written as JSON
    text, _ = page(world.client, "/rules/CP-COV-003")
    assert _check_rows(text) == [("facts.stage_findings", '{"code": "coverage.no_citations"}')]
    text, _ = page(world.client, "/rules/CP-META-002")
    assert _check_rows(text) == [
        ("metadata.field_differs", '{"attr": "title", "comparator": "title", "field": "title"}')
    ]
    # a check without parameters, and one inside a "not"
    text, _ = page(world.client, "/rules/CP-COV-001")
    assert _check_rows(text) == [("coverage.unresolved_keys", "none")]
    text, _ = page(world.client, "/rules/CP-META-003")
    assert _check_rows(text) == [("metadata.author_families_match", "none")]
    # a check in the preconditions is listed too
    text, _ = page(world.client, f"/rules/{UNCITED}")
    assert _check_rows(text) == [("coverage.citations_detectable", "none")]
    # a declarative rule names no check
    text, _ = page(world.client, "/rules/CP-SYN-002")
    assert _check_rows(text) == []


def test_checks_inside_all_and_any_are_found_in_order() -> None:
    tree = {
        "all": [
            {"exists": "entry.fields.title"},
            {"check": {"name": "a.first", "params": {"z": 1, "a": [1, 2]}}},
            {"any": [{"check": {"name": "b.second"}}, {"not": {"check": {"name": "c.third", "params": {}}}}]},
        ]
    }
    assert _check_calls(tree) == [
        ("a.first", '{"a": [1, 2], "z": 1}'),
        ("b.second", ""),
        ("c.third", ""),
    ]


def test_rule_configuration_is_saved_through_the_services(world: ReviewWorld) -> None:
    pid = world.dedupe
    action = f"/projects/{pid}/rule-config"
    text, _ = page(world.client, f"/rules?project={pid}")
    values = form_values(text, action)
    assert ("rule", UNCITED) in values and (f"enabled-{UNCITED}", "1") in values
    values = replace(values, f"enabled-{UNCITED}")  # unchecked: the rule is switched off
    values = replace(values, f"severity-{STYLE_DOI}", "error")
    response = post_form(world.client, action, values)
    assert response.status_code == 303, response.text[:2000]
    assert response.headers["location"] == f"/rules?project={pid}&done=rule-config"
    view = world.client.get(f"{API}/projects/{pid}/rule-config").json()
    entries = {e["rule_id"]: e for e in view["entries"]}
    assert set(entries) == {UNCITED, STYLE_DOI}
    assert entries[UNCITED]["disabled"] is True and entries[UNCITED]["severity"] is None
    assert entries[STYLE_DOI]["severity"] == "error" and entries[STYLE_DOI]["disabled"] is False
    assert view["effective_disabled"] == [UNCITED]
    assert view["effective_severity_overrides"] == {STYLE_DOI: "error"}
    # the page shows the saved state, with the notice
    text, _ = page(world.client, f"/rules?project={pid}&done=rule-config")
    assert "Rule configuration saved." in text
    assert f'id="on-{UNCITED}" name="enabled-{UNCITED}" type="checkbox" value="1" data-initial="0"' in text
    # the detail page changes one rule and keeps the others
    detail, _ = page(world.client, f"/rules/{UNCITED}?project={pid}")
    one = replace(form_values(detail, action), f"enabled-{UNCITED}", "1")
    response = post_form(world.client, action, one)
    assert response.status_code == 303
    assert response.headers["location"] == f"/rules/{UNCITED}?project={pid}&done=rule-config"
    view = world.client.get(f"{API}/projects/{pid}/rule-config").json()
    assert [e["rule_id"] for e in view["entries"]] == [STYLE_DOI]
    # restore
    text, _ = page(world.client, f"/rules?project={pid}")
    values = replace(form_values(text, action), f"severity-{STYLE_DOI}", "")
    assert post_form(world.client, action, values).status_code == 303
    assert world.client.get(f"{API}/projects/{pid}/rule-config").json()["entries"] == []


def test_invalid_rule_configuration_is_refused_with_the_reason(world: ReviewWorld) -> None:
    pid = world.dedupe
    action = f"/projects/{pid}/rule-config"
    text, _ = page(world.client, f"/rules?project={pid}")
    values = replace(form_values(text, action), f"severity-{STYLE_DOI}", "fatal")
    response = post_form(world.client, action, values)
    assert response.status_code == 400
    assert "The rule configuration was not saved:" in response.text
    assert 'aria-invalid="true"' in response.text and "Not saved" in response.text
    assert world.client.get(f"{API}/projects/{pid}/rule-config").json()["entries"] == []
    unknown = [("csrf_token", csrf_of(world.client, f"/rules?project={pid}")), ("rule", "CP-NOPE-999")]
    response = post_form(world.client, action, unknown)
    assert response.status_code == 400
    assert "CP-NOPE-999: " in text_of(response.text)
    # a form without the token changes nothing
    response = post_form(world.client, action, [("rule", UNCITED)])
    assert response.status_code == 403
    assert world.client.get(f"{API}/projects/{pid}/rule-config").json()["entries"] == []
    # an unknown project is a 404 page
    token = csrf_of(world.client, "/rules")
    response = post_form(
        world.client, "/projects/nope/rule-config", [("csrf_token", token), ("rule", UNCITED)]
    )
    assert response.status_code == 404


def test_rule_pack_check_reports_errors_with_their_location(world: ReviewWorld) -> None:
    token = csrf_of(world.client, "/rules")
    ok = world.client.post(
        "/rules/validate", data={"csrf_token": token, "pack_name": "lab.yaml", "pack_text": _GOOD_RULE}
    )
    assert ok.status_code == 200
    assert "Valid" in ok.text and "lab.yaml" in ok.text and "1 rule" in text_of(ok.text)
    broken = _GOOD_RULE.replace("    category: syntax\n", "")
    bad = world.client.post(
        "/rules/validate", data={"csrf_token": token, "pack_name": "lab.yaml", "pack_text": broken}
    )
    assert bad.status_code == 200
    assert "has 1 error" in text_of(bad.text) or "errors" in text_of(bad.text)
    assert re.search(r"lab\.yaml:2:5", bad.text), text_of(bad.text)[-1500:]
    # the pasted text is kept, escaped, so it can be fixed
    assert "title-mentions-draft" in bad.text
    upload = world.client.post(
        "/rules/validate",
        data={"csrf_token": token},
        files={"pack_file": ("../my rules.yaml", _GOOD_RULE.encode(), "text/yaml")},
    )
    assert upload.status_code == 200 and "my_rules.yaml" in upload.text and "Valid" in upload.text
    binary = world.client.post(
        "/rules/validate",
        data={"csrf_token": token},
        files={"pack_file": ("x.yaml", b"\xff\xfe\x00bad", "text/yaml")},
    )
    assert binary.status_code == 422 and "not UTF-8" in binary.text
