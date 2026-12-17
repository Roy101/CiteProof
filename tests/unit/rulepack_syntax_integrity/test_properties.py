"""Properties of the integrity checks: total (never raise) on arbitrary field text, deterministic,
tri-state results only, sorted unique sub-findings, and pure (no forbidden imports)."""

from __future__ import annotations

import ast
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from citeproof.core.rules.checks import bibtex, common, identifiers
from citeproof.model.rules_context import FieldFacts
from tests.unit.rulepack_syntax_integrity.helpers import call, ctx, facts, registry

FIELDS = ("author", "doi", "eprint", "isbn", "issn", "month", "note", "pages", "title", "url", "year")
DEFAULT_PARAMS: dict[str, dict[str, object]] = {
    "bibtex.name_list_syntax": {"fields": ["author", "editor"]},
    "bibtex.page_range_valid": {"field": "pages"},
    "bibtex.unescaped_special": {"chars": ["%", "&", "#"]},
    "identifiers.checksum": {"kinds": ["isbn", "issn"]},
    "common.missing_fields": {"fields": ["title"]},
    "common.length_out_of_bounds": {"field": "title", "max_length": 20},
}
OWN = [s.name for m in (bibtex, common, identifiers) for s in m.CHECKS]

_token = st.sampled_from([*'ab1 0-,;.{}"#%&\\~/:<>ü', " and ", "10.1000/", "jan", "arXiv:", "978"])
text = st.lists(_token, max_size=12).map("".join)
field = st.builds(
    FieldFacts,
    value=st.none() | text,
    raw=st.none() | text,
    delimiter=st.none() | st.sampled_from(["brace", "quote", "bare", "concat"]),
    inherited=st.booleans(),
)


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    fields=st.dictionaries(st.sampled_from(FIELDS), field, max_size=5),
    key=st.none() | text,
    backend=st.sampled_from(["bibtex", "biber", "unknown"]),
    type_=st.sampled_from(["article", "book", "online", "thesis", "foo"]),
)
def test_checks_are_total_and_deterministic(
    fields: dict[str, FieldFacts], key: str | None, backend: str, type_: str
) -> None:
    entry = facts(
        key=key or None, type_=type_, fields=fields, logical_key="key:x", year=2020 if key else None
    )
    context = ctx(backend=backend)
    for name in OWN:
        params = DEFAULT_PARAMS.get(name, {})
        first = call(name, entry, context, **params)
        assert first == call(name, entry, context, **params)
        assert first.value in (True, False, None)
        discs = [f.discriminator for f in first.findings]
        assert discs == sorted(set(discs)), name
        if first.findings:
            assert first.value is True or name.endswith("_valid"), name


def test_every_check_is_registered_under_its_module_namespace() -> None:
    reg = registry()
    for module in (bibtex, common, identifiers):
        prefix = module.__name__.rsplit(".", 1)[1] + "."
        for spec in module.CHECKS:
            assert spec.name.startswith(prefix)
            assert spec.scope == "entry"
            assert reg.get(spec.name) is spec


def test_check_modules_import_nothing_impure() -> None:
    forbidden = {"os", "sys", "io", "time", "random", "uuid", "subprocess", "sqlite3", "httpx", "datetime"}
    for module in (bibtex, common, identifiers):
        tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [(node.module or "").split(".")[0]]
            else:
                continue
            assert not forbidden & set(names), (module.__name__, names)
