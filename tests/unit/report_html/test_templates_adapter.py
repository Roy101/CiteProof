"""The template environment factory and the shared base template as the web UI uses it."""

from __future__ import annotations

import jinja2
import pytest

from citeproof.adapters.templates import STYLESHEET, load_stylesheet, template_environment
from citeproof.report.html_report import FILTERS, REPORT_TEMPLATE, render_html
from tests.unit.report_html.helpers import CSS_PATH, check_html, render
from tests.unit.report_html.sample import sample_report


def test_environment_loads_package_templates_with_autoescape() -> None:
    env = template_environment()
    assert env.autoescape is True
    assert env.undefined is jinja2.StrictUndefined
    env.get_template("base.html.j2")
    # the report and macro templates use the report filters, which the web UI registers too
    env.filters.update(FILTERS)
    for name in ("_macros/ui.html.j2", "_macros/diff.html.j2", REPORT_TEMPLATE):
        env.get_template(name)
    html = env.from_string("{{ value }}").render(value="<b>&</b>")
    assert html == "&lt;b&gt;&amp;&lt;/b&gt;"
    with pytest.raises(jinja2.UndefinedError):
        env.from_string("{{ missing }}").render()


def test_environments_are_independent() -> None:
    a, b = template_environment(), template_environment()
    a.filters["only_here"] = str
    assert "only_here" not in b.filters


def test_stylesheet_is_the_packaged_file() -> None:
    assert STYLESHEET == "static/css/citeproof.css"
    assert load_stylesheet() == CSS_PATH.read_text(encoding="utf-8")
    assert load_stylesheet() is load_stylesheet()


def test_base_template_serves_the_web_ui_with_a_linked_stylesheet() -> None:
    env = template_environment()
    template = env.from_string(
        '{% extends "base.html.j2" %}{% block content %}<h1>Projects</h1>{% endblock %}'
    )
    html = template.render(
        page_title="Projects", css_href="/static/css/citeproof.css", header_context="local"
    )
    check = check_html(html.encode("utf-8"))
    assert check.errors == []
    assert '<link rel="stylesheet" href="/static/css/citeproof.css">' in html
    assert "<style>" not in html and "Content-Security-Policy" not in html
    assert '<a class="skip-link" href="#main">' in html
    assert '<main id="main" tabindex="-1">' in html


def test_report_ignores_whitespace_settings_of_the_given_environment() -> None:
    loose = jinja2.Environment(loader=jinja2.PackageLoader("citeproof.web", "templates"), autoescape=False)  # noqa: S701 - the report must override it
    loose.filters.update(FILTERS)
    # templates compiled under the caller's settings are not reused by the report
    loose.get_template(REPORT_TEMPLATE)
    assert render_html(sample_report(), loose, stylesheet=load_stylesheet()) == render(sample_report())
    # the caller's environment is not modified
    assert loose.autoescape is False
    assert loose.trim_blocks is False


def test_report_does_not_modify_the_given_environment() -> None:
    env = template_environment()
    render_html(sample_report(), env, stylesheet=load_stylesheet())
    assert "verdict_label" not in env.filters
