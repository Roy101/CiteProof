"""The generated pages follow the program: every rule and metric, the provider table, and the
plain, professional wording of the site."""

from __future__ import annotations

import html
import re
from pathlib import Path
from types import ModuleType

import pytest
from ruamel.yaml import YAML

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "src" / "citeproof" / "data"


def _yaml(path: Path) -> object:
    return YAML(typ="safe").load(path.read_text(encoding="utf-8"))


def _text(data: bytes) -> str:
    return html.unescape(re.sub(r"\s+", " ", data.decode("utf-8")))


def test_rule_reference_lists_every_rule(default_bundle: dict[str, bytes]) -> None:
    page = default_bundle["rules.html"].decode("utf-8")
    text = _text(default_bundle["rules.html"])
    count = 0
    for path in sorted((DATA / "rules").glob("*.yaml")):
        doc = _yaml(path)
        assert isinstance(doc, dict)
        for rule in doc["rules"]:
            count += 1
            rid = rule["id"]
            assert f'<tr id="{rid}">' in page, rid
            row = page[page.index(f'<tr id="{rid}">') :]
            row = row[: row.index("</tr>")]
            # the severity chip reads Error / Warning / Info, as on the web pages and the report
            assert f">{str(rule['severity']).capitalize()}</span>" in row, rid
            assert rule["name"] in row, rid
            description = " ".join(str(rule["description"]).split())
            assert description in text, rid
            policy = rule.get("correction_policy", {}).get("mode", "none")
            expected = {"none": "report only", "suggest": "suggested fix", "autofix": "automatic fix"}[policy]
            assert expected in row, rid
            for item in rule.get("required_evidence", []):
                for field in item.get("fields", []):
                    assert field in row, (rid, field)
    assert count >= 90
    assert f"these {count} built-in rules" in text
    for word in ("error", "warning", "info"):
        assert f'tone-{word}">{word}</span>' not in page
        assert f'tone-{word}">{word.capitalize()}</span>' in page


def test_rule_categories_all_have_titles(site: ModuleType) -> None:
    from citeproof.model.enums import RuleCategory

    assert set(site.CATEGORY_TITLES) == set(RuleCategory)


def test_metric_catalogue_lists_every_metric(default_bundle: dict[str, bytes]) -> None:
    page = default_bundle["metrics.html"].decode("utf-8")
    text = _text(default_bundle["metrics.html"])
    paths = sorted((DATA / "metrics").glob("*.yaml"))
    assert len(paths) == 23
    for path in paths:
        metric = _yaml(path)
        assert isinstance(metric, dict)
        assert f'<h2 id="{metric["key"]}">' in page, metric["key"]
        for key in ("definition", "applicability", "missing_data_policy"):
            assert " ".join(str(metric[key]).split()) in text, (metric["key"], key)
        assert " ".join(str(metric["numerator"]["description"]).split()) in text
        if metric.get("denominator"):
            assert " ".join(str(metric["denominator"]["description"]).split()) in text
    assert "these 23 metrics" in text


def test_provider_table_covers_every_builtin_provider(
    site: ModuleType, default_bundle: dict[str, bytes]
) -> None:
    from citeproof.providers.registry import BUILTIN_PROVIDERS

    names = {p.name for p in BUILTIN_PROVIDERS}
    assert set(site.PROVIDER_HOSTS) == names
    assert set(site.PROVIDER_TITLES) == names
    page = _text(default_bundle["privacy.html"])
    for row in site.provider_rows():
        assert row.title in page
        for host in row.hosts:
            assert host in page


def test_provider_hosts_match_the_provider_modules(site: ModuleType) -> None:
    from citeproof.providers.registry import BUILTIN_PROVIDERS

    for entry in BUILTIN_PROVIDERS:
        source = (
            (ROOT / "src" / Path(*entry.module.split("."))).with_suffix(".py").read_text(encoding="utf-8")
        )
        for host in site.PROVIDER_HOSTS[entry.name]:
            assert f"https://{host}" in source, (entry.name, host)


def test_privacy_page_credential_statements_match_the_providers(default_bundle: dict[str, bytes]) -> None:
    """The prose names the registries that receive a contact email and accept an API key."""
    email: set[str] = set()
    keys: set[str] = set()
    for path in sorted((ROOT / "src" / "citeproof" / "providers").glob("*.py")):
        source = path.read_text(encoding="utf-8")
        if 'slot="contact_email"' in source:
            email.add(path.stem)
        if 'slot="api_key"' in source:
            keys.add(path.stem)
    assert email == {"crossref", "datacite", "europepmc", "pubmed"}
    assert keys == {"crossref", "openalex", "pubmed", "semanticscholar"}
    text = _text(default_bundle["privacy.html"])
    assert "is sent to Crossref, DataCite, PubMed and Europe PMC" in text
    assert "optional for Crossref (Metadata Plus), OpenAlex, PubMed and Semantic Scholar" in text


def test_pages_are_relative_and_self_contained(default_bundle: dict[str, bytes]) -> None:
    for name, data in default_bundle.items():
        if not name.endswith(".html"):
            continue
        page = html.unescape(data.decode("utf-8"))
        assert re.search(r'(?:href|src)="/(?!/)', page) is None, name
        # no script runs: structured data blocks are the only script elements
        scripts = re.findall(r"<script\b[^>]*>", page)
        assert all(tag == '<script type="application/ld+json">' for tag in scripts), name
        assert 'http-equiv="Content-Security-Policy"' in page, name
        assert "default-src 'none'" in page, name


#: Marketing words the UI style guide bans from the site.
FORBIDDEN_WORDS = re.compile(r"\b(llm-powered|ai-powered|powered by ai|magic|sparkles?)\b", re.IGNORECASE)


def test_sources_have_plain_professional_wording() -> None:
    sources = [p for p in sorted((ROOT / "docs" / "site").rglob("*")) if p.is_file() and p.suffix != ".png"]
    sources += [ROOT / "scripts" / "build_site.py", ROOT / ".github" / "workflows" / "pages.yml"]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert FORBIDDEN_WORDS.search(text) is None, (path, FORBIDDEN_WORDS.search(text))
        # no emoji or pictographs
        assert all(ord(ch) < 0x2190 or 0x2500 <= ord(ch) < 0x2600 for ch in text), path


def test_stylesheet_follows_the_visual_system() -> None:
    css = (ROOT / "docs" / "site" / "assets" / "site.css").read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    for banned in ("gradient", "box-shadow", "@font-face", "@import", "animation", "transition"):
        assert banned not in css, banned
    for radius in re.findall(r"border-radius:\s*(\d+)px", css):
        assert int(radius) <= 4
    # every colour is a token of the shared stylesheet, so the contrast check covers it
    assert re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", css) == []


def test_faq_anchor_used_by_the_landing_page(default_bundle: dict[str, bytes]) -> None:
    assert (
        'id="why-is-a-reference-unverified-but-not-called-fabricated"' in default_bundle["faq.html"].decode()
    )


def test_deployment_page_covers_dns_and_wasm(default_bundle: dict[str, bytes]) -> None:
    text = _text(default_bundle["deployment.html"])
    for needle in ("CNAME", "<user>.github.io", "SITE_DOMAIN", "application/wasm", "Enforce HTTPS"):
        assert needle in text, needle
