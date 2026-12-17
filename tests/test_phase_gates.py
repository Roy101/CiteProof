"""Module status checks: implemented modules, planned modules and provider rule agreement.

``IMPLEMENTED`` lists every module that a finished milestone has delivered. Such a module must not
contain the text ``Contract stub`` and must not raise ``NotImplementedError``. Modules that are
still contract stubs for a later phase are not listed. ``PLANNED_MODULES`` lists modules that
must keep their ``PLANNED`` docstring (none at the moment: every built-in provider is in 1.0).

The second half checks that the provider not-found rules in the code and in
VERIFICATION_PROTOCOL.md section 6 agree, and that the provider registry, the default
configuration and the implemented provider classes agree.
"""

from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path

import pytest

from citeproof.config.models import DEFAULT_PROVIDERS, CiteProofConfig
from citeproof.pipeline.wiring import provider_classes
from citeproof.providers.registry import BUILTIN_PROVIDERS, builtin_names

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "citeproof"

#: Milestone 0 (foundations): shared registries.
MILESTONE_0: tuple[str, ...] = (
    "core/diagnostics.py",
    "core/refparse/reasons.py",
)

#: Milestone 1 (deterministic core and the verify slice).
MILESTONE_1: tuple[str, ...] = (
    # normalization and comparison
    "core/normalize/__init__.py",
    "core/normalize/text.py",
    "core/normalize/latex.py",
    "core/normalize/titles.py",
    "core/normalize/identifiers.py",
    "core/normalize/names.py",
    "core/normalize/dates.py",
    "core/normalize/pages.py",
    "core/normalize/venues.py",
    "core/normalize/records.py",
    "core/normalize/inheritance.py",
    "core/compare/__init__.py",
    "core/compare/textnorm.py",
    "core/compare/tokendiff.py",
    # .bib codec and format detection
    "formats/__init__.py",
    "formats/detect.py",
    "formats/bibtex/__init__.py",
    "formats/bibtex/reader.py",
    "formats/bibtex/writer.py",
    "formats/bibtex/directives.py",
    # storage, filesystem, configuration, packaged data
    "adapters/__init__.py",
    "adapters/clock.py",
    "adapters/data.py",
    "adapters/storage/__init__.py",
    "adapters/storage/sqlite.py",
    "adapters/storage/cache_store.py",
    "adapters/storage/evidence_store.py",
    "adapters/storage/project_store.py",
    "adapters/storage/dataset_index.py",
    "adapters/fs/__init__.py",
    "adapters/fs/inputs.py",
    "adapters/fs/outputs.py",
    "config/__init__.py",
    "config/loader.py",
    "config/models.py",
    "data/__init__.py",
    # rule engine and the syntax, integrity, metadata and status packs
    "core/rules/__init__.py",
    "core/rules/loader.py",
    "core/rules/evaluator.py",
    "core/rules/engine.py",
    "core/rules/context.py",
    "core/rules/suppressions.py",
    "core/rules/baseline.py",
    "core/rules/gating.py",
    "core/rules/registry.py",
    "core/rules/fingerprints.py",
    "core/rules/checks/__init__.py",
    "core/rules/checks/bibtex.py",
    "core/rules/checks/identifiers.py",
    "core/rules/checks/common.py",
    "core/rules/checks/metadata.py",
    "core/rules/checks/status.py",
    # HTTP transports and snapshots
    "adapters/http/__init__.py",
    "adapters/http/httpx_transport.py",
    "adapters/http/retry.py",
    "adapters/http/ratelimit.py",
    "adapters/http/cache.py",
    "snapshot/__init__.py",
    "snapshot/recorder.py",
    "snapshot/replay.py",
    "snapshot/bundle.py",
    # matching and verdicts
    "core/matching/__init__.py",
    "core/matching/queries.py",
    "core/matching/comparators.py",
    "core/matching/scoring.py",
    "core/matching/constraints.py",
    "core/matching/resolver.py",
    "core/verdict/__init__.py",
    "core/verdict/signals.py",
    "core/verdict/policy.py",
    "core/verdict/retraction.py",
    # providers
    "providers/__init__.py",
    "providers/base.py",
    "providers/transport.py",
    "providers/registry.py",
    "providers/doi_ra.py",
    "providers/crossref.py",
    "providers/datacite.py",
    "providers/arxiv.py",
    "providers/openalex.py",
    "providers/dblp.py",
    "providers/retraction_watch.py",
    "providers/semanticscholar.py",
    "providers/pubmed.py",
    "providers/europepmc.py",
    # pipeline: the verify slice
    "pipeline/orchestrator.py",
    "pipeline/wiring.py",
    "pipeline/stages/ingest.py",
    "pipeline/stages/parse.py",
    "pipeline/stages/normalize.py",
    "pipeline/stages/retrieve.py",
    "pipeline/stages/resolve.py",
    "pipeline/stages/verdict.py",
    "pipeline/stages/rules.py",
)

#: Milestone 2 (extraction).
MILESTONE_2: tuple[str, ...] = (
    # reference grammars
    "core/refparse/__init__.py",
    "core/refparse/authors.py",
    "core/refparse/numeric.py",
    "core/refparse/author_year.py",
    "core/refparse/detect.py",
    # PDF reading adapters and the layout pipeline
    "adapters/pdf/__init__.py",
    "adapters/pdf/plumber.py",
    "adapters/pdf/pdfium.py",
    "extract/__init__.py",
    "extract/pdf/__init__.py",
    "extract/pdf/raw.py",
    "extract/pdf/chars.py",
    "extract/pdf/words.py",
    "extract/pdf/layout.py",
    "extract/pdf/lines.py",
    "extract/pdf/sections.py",
    # PDF references and citations
    "extract/pdf/splitter.py",
    "extract/pdf/joiner.py",
    "extract/pdf/citations.py",
    "extract/pdf/anchors.py",
    "extract/pdf/selfcheck.py",
    # LaTeX, .aux, .bcf and .bbl
    "formats/latex/__init__.py",
    "formats/latex/scanner.py",
    "formats/latex/auxfile.py",
    "formats/latex/bcf.py",
    "formats/bbl/__init__.py",
    "formats/bbl/thebibliography.py",
    "formats/bbl/biblatex.py",
    "formats/bbl/macros.py",
    # extraction integration and alignment
    "core/consistency/alignment.py",
    "pipeline/stages/align.py",
)

#: Milestone 3 (formatting): sandbox, style resolution, renderers and the style comparison.
MILESTONE_3: tuple[str, ...] = (
    "adapters/sandbox/__init__.py",
    "adapters/sandbox/runner.py",
    "adapters/sandbox/probe.py",
    "render/__init__.py",
    "render/base.py",
    "render/styles.py",
    "render/bibtex.py",
    "render/pandoc.py",
    "render/citeproc_py.py",
    "pipeline/engines.py",
    "pipeline/stages/render.py",
    "core/rules/checks/style.py",
)

#: Milestone 4: consistency, duplicates, key migration, corrections and statistics.
MILESTONE_4: tuple[str, ...] = (
    "core/duplicates/__init__.py",
    "core/duplicates/blocking.py",
    "core/duplicates/relations.py",
    "core/duplicates/linkage.py",
    "core/duplicates/clustering.py",
    "core/duplicates/canonical.py",
    "core/duplicates/consolidate.py",
    "core/duplicates/migration.py",
    "core/duplicates/engine.py",
    "pipeline/stages/duplicates.py",
    "formats/latex/keymigrate.py",
    "core/consistency/__init__.py",
    "core/consistency/coverage.py",
    "core/consistency/abbreviations.py",
    "core/consistency/authors.py",
    "core/consistency/capitalization.py",
    "core/consistency/ordering.py",
    "core/consistency/attribution.py",
    "core/rules/checks/consistency.py",
    "pipeline/stages/consistency.py",
    "core/corrections/__init__.py",
    "core/corrections/planner.py",
    "core/corrections/protect.py",
    "pipeline/stages/corrections.py",
    "core/stats/__init__.py",
    "core/stats/definitions.py",
    "core/stats/compute.py",
    "pipeline/stages/stats.py",
)

#: Milestone 5 (reporting): every export writer, the HTML report and the report stage.
MILESTONE_5: tuple[str, ...] = (
    "report/__init__.py",
    "report/json_report.py",
    "report/csv_report.py",
    "report/diff.py",
    "report/sarif.py",
    "report/sarif_validate.py",
    "report/bib_exports.py",
    "report/suggestions.py",
    "report/html_report.py",
    "adapters/templates.py",
    "pipeline/stages/report.py",
)

#: Milestone 6 (CLI and REST API): every 1.0 command, the services layer and every API route.
MILESTONE_6: tuple[str, ...] = (
    "cli/__init__.py",
    "cli/app.py",
    "cli/common.py",
    "cli/check.py",
    "cli/verify.py",
    "cli/replay.py",
    "cli/extract.py",
    "cli/fix.py",
    "cli/dedupe.py",
    "cli/migrate.py",
    "cli/render.py",
    "cli/stats.py",
    "cli/metrics.py",
    "cli/baseline.py",
    "cli/suppress.py",
    "cli/snapshot.py",
    "cli/rules.py",
    "cli/data.py",
    "cli/cache.py",
    "cli/config.py",
    "cli/engines.py",
    "cli/serve.py",
    "pipeline/services.py",
    "pipeline/service_impl.py",
    "pipeline/admin.py",
    "pipeline/keymigration.py",
    "pipeline/merge.py",
    "api/__init__.py",
    "api/app.py",
    "api/routes/__init__.py",
    "api/routes/citations.py",
    "api/routes/corrections.py",
    "api/routes/duplicates.py",
    "api/routes/evidence.py",
    "api/routes/exports.py",
    "api/routes/issues.py",
    "api/routes/projects.py",
    "api/routes/records.py",
    "api/routes/render.py",
    "api/routes/rules.py",
    "api/routes/runs.py",
    "api/routes/snapshots.py",
    "api/routes/stats.py",
    "api/routes/suppressions.py",
    "api/routes/system.py",
)

#: Milestone 7 (web UI): every 1.0 page, upload handling and the services the pages read through.
MILESTONE_7: tuple[str, ...] = (
    "web/__init__.py",
    "web/filters.py",
    "web/overview.py",
    "web/uploads.py",
    "web/views.py",
    "web/views_review.py",
    "web/views_more.py",
    "pipeline/evidence_access.py",
    "pipeline/project_admin.py",
)

#: Milestone 9 (distribution): native installs on every system, the sandbox per operating system, the
#: desktop launcher of the standalone programs and the browser edition.
MILESTONE_9: tuple[str, ...] = (
    "config/userdirs.py",
    "adapters/platform.py",
    "adapters/sandbox/host.py",
    "adapters/sandbox/levels.py",
    "adapters/sandbox/macos.py",
    "adapters/sandbox/windows.py",
    "cli/launcher.py",
    "model/re2_fallback.py",
    "model/re2_tables.py",
    "adapters/browser/__init__.py",
    "adapters/browser/fetch.py",
    "adapters/browser/storage.py",
    "browser/__init__.py",
    "browser/runner.py",
)

IMPLEMENTED: tuple[str, ...] = (
    MILESTONE_0
    + MILESTONE_1
    + MILESTONE_2
    + MILESTONE_3
    + MILESTONE_4
    + MILESTONE_5
    + MILESTONE_6
    + MILESTONE_7
    + MILESTONE_9
)

#: Modules that must keep a ``PLANNED`` docstring (not implemented before their milestone).
PLANNED_MODULES: tuple[str, ...] = ()


def _raises_not_implemented(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and node.exc is not None:
            exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
                lines.append(node.lineno)
    return lines


def test_implemented_list_has_no_duplicates_and_every_file_exists() -> None:
    assert len(set(IMPLEMENTED)) == len(IMPLEMENTED)
    missing = [m for m in IMPLEMENTED if not (SRC / m).is_file()]
    assert missing == []


@pytest.mark.parametrize("module", IMPLEMENTED)
def test_implemented_module_is_not_a_stub(module: str) -> None:
    text = (SRC / module).read_text(encoding="utf-8")
    assert "Contract stub" not in text, f"{module} still says 'Contract stub'"
    raises = _raises_not_implemented(ast.parse(text))
    assert raises == [], f"{module} raises NotImplementedError at lines {raises}"


def test_planned_modules_keep_their_docstring() -> None:
    for module in PLANNED_MODULES:
        doc = ast.get_docstring(ast.parse((SRC / module).read_text(encoding="utf-8"))) or ""
        assert "PLANNED" in doc, module


# --------------------------------------------------------------------------- providers
_VP = ROOT / "VERIFICATION_PROTOCOL.md"


def _section_6_rule_ids() -> set[str]:
    text = _VP.read_text(encoding="utf-8")
    start = text.index("## 6. Documented not-found rules")
    end = text.index("## 7.", start)
    return set(re.findall(r"^\| `([a-z_]+\.[a-z0-9_]+@\d+)` \|", text[start:end], flags=re.MULTILINE))


def _provider_rule_ids() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for entry in BUILTIN_PROVIDERS:
        module = importlib.import_module(entry.module)
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        pattern = rf'"({re.escape(entry.name)}\.[a-z0-9_]+@\d+)"'
        out[entry.name] = set(re.findall(pattern, source))
    return out


def test_every_provider_not_found_rule_is_documented_and_vice_versa() -> None:
    in_code = {rule for rules in _provider_rule_ids().values() for rule in rules}
    documented = _section_6_rule_ids()
    assert sorted(in_code - documented) == [], "add these rules to VERIFICATION_PROTOCOL.md section 6"
    assert sorted(documented - in_code) == [], "section 6 lists rules no provider declares"


def test_registry_defaults_and_classes_agree() -> None:
    names_10 = set(builtin_names("1.0"))
    assert {p.name for p in BUILTIN_PROVIDERS if p.phase == "planned"} == set(PLANNED_MODULES)
    assert set(DEFAULT_PROVIDERS) == names_10
    assert set(CiteProofConfig().providers) == names_10
    assert {p.name for p in BUILTIN_PROVIDERS if p.default_enabled} == names_10
    # every 1.0 provider has exactly one implementation class, found by the wiring
    assert set(provider_classes()) == names_10
