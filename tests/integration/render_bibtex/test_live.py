"""The bibtex engine with the installed TeX Live in bubblewrap: determinism, escaping, limits, replay."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import pytest

from citeproof.adapters.sandbox.probe import probe_bibtex
from citeproof.model.enums import RenderStatus
from citeproof.model.render import EngineFinding
from citeproof.render.base import RenderRequest
from citeproof.render.bibtex import BBL_NAME, BibtexEngine, ReplayEngineDiffers
from citeproof.snapshot.recorder import SnapshotBuilder
from citeproof.snapshot.replay import compare_engine
from tests.integration.render_bibtex.helpers import (
    FIXTURES,
    KEYS,
    bst_style,
    fake_bst,
    macros,
    records,
    request,
    runner,
)
from tests.integration.render_bibtex.test_engine import _ChangedVersion
from tests.integration.render_csl.helpers import no_subprocess

LOOP_BST = b"ENTRY {} {} {}\nFUNCTION {loop} { { #1 } { skip$ } while$ }\nREAD\nEXECUTE {loop}\n"
BIG_BST = (
    b"ENTRY {} {} {}\nINTEGERS {i}\n"
    b'FUNCTION {big} { #0 \'i := { i #2000000 < } { "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" write$ '
    b"newline$ i #1 + 'i := } while$ }\nREAD\nEXECUTE {big}\n"
)


class TestLive:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [
        pytest.mark.integration,
        pytest.mark.tex,
        pytest.mark.sandbox,
    ]

    def test_rendering_twice_gives_identical_bbl_bytes(self, tmp_path: Path) -> None:
        engine = BibtexEngine(runner(tmp_path))
        req = request(bst_style("IEEEtran"))
        first = engine.render_outcome(req)
        second = engine.render_outcome(req)
        assert first.result.status is RenderStatus.OK, first.result.engine_messages
        assert first.outputs[BBL_NAME] == second.outputs[BBL_NAME]
        assert first.outputs == second.outputs
        assert first.result == second.result
        assert first.run is not None and second.run is not None
        assert first.run.run_id == second.run.run_id
        assert first.result.engine is not None and first.result.engine.isolation == "bwrap"
        assert first.result.engine.version.startswith("0.99")

    def test_non_ascii_names_are_abbreviated_correctly(self, tmp_path: Path) -> None:
        path = FIXTURES / "unicode.bib"
        req = RenderRequest(records=records(path), style=bst_style("IEEEtran"), cite_keys=("zolc2021",))
        out = BibtexEngine(runner(tmp_path)).render_outcome(req, macros=macros(path))
        assert out.result.status is RenderStatus.OK, out.result.engine_messages
        (entry,) = out.result.entries
        assert entry.latex is not None
        assert entry.latex.startswith(
            "\\BIBentryALTinterwordspacing\n{\\L}.~{\\.Z}{\\'o}{\\l}{\\'c}, {\\'E}.~{\\r{A}}ngstr{\\\"o}m, and {\\O}.~{\\O}stby"
        )
        assert entry.text is not None
        assert entry.text.startswith("Ł. Żółć, É. Ångström, and Ø. Østby, “Über straße und brücke,”")
        assert "\\emph{ACM Computing Surveys}" in entry.latex  # the @string macro was expanded
        assert "Jan. 2021" in entry.text  # the month macro of the style
        assert entry.text.endswith("Available: https://example.org/ü")  # the url is kept verbatim

    def test_a_cut_multibyte_initial_does_not_corrupt_other_entries(self, tmp_path: Path) -> None:
        bib = tmp_path / "cut.bib"
        bib.write_text(
            "@article{a1, author = {Zhang, \u4f1f}, title = {T1}, journal = {J}, year = {2020}}\n"
            "@article{a2, author = {Nguy\u1ec5n, John}, title = {\u0110\u1ed5i M\u1edbi}, journal = {J},"
            " year = {2021}}\n",
            encoding="utf-8",
        )
        req = RenderRequest(records=records(bib), style=bst_style("abbrv"), cite_keys=("a1", "a2"))
        out = BibtexEngine(runner(tmp_path)).render_outcome(req)
        by_key = {e.key: e for e in out.result.entries}
        assert by_key["a2"].text == "J. Nguy\u1ec5n. \u0110\u1ed5i m\u1edbi. J, 2021."
        assert by_key["a1"].text is None  # bibtex cut the first byte of the given name
        assert EngineFinding(code="bibtex.output.invalid_utf8", key="a1") in out.result.findings
        assert not any(f.code == "bibtex.output.invalid_utf8" and f.key == "a2" for f in out.result.findings)

    def test_style_error_keeps_the_output(self, tmp_path: Path) -> None:
        keys = (*KEYS, "incomplete")
        out = BibtexEngine(runner(tmp_path)).render_outcome(request(bst_style("vancouver"), keys))
        result = out.result
        assert result.status is RenderStatus.ERROR and result.reason == "bibtex exited with status 2"
        assert [e.key for e in result.entries] == list(keys)
        assert EngineFinding(code="bibtex.warning.empty_field", key="incomplete", field="journal") in (
            result.findings
        )
        assert any(f.code == "bibtex.error.missing_field" and f.key == "incomplete" for f in result.findings)

    def test_warnings_give_ok_with_warnings(self, tmp_path: Path) -> None:
        result = BibtexEngine(runner(tmp_path)).render(
            request(bst_style("plain"), ("incomplete", "knuth1984"))
        )
        assert result.status is RenderStatus.OK_WITH_WARNINGS
        assert result.findings == (
            EngineFinding(code="bibtex.warning.empty_field", key="incomplete", field="journal"),
        )
        assert any("Warning--empty journal in incomplete" in m for m in result.engine_messages)

    def test_infinite_loop_times_out_without_output(self, tmp_path: Path) -> None:
        engine = BibtexEngine(runner(tmp_path, wall_timeout_s=2.0, cpu_s=5))
        result = engine.render(request(fake_bst(LOOP_BST)))
        assert result.status in (RenderStatus.TIMEOUT, RenderStatus.RESOURCE_LIMIT)
        assert result.entries == () and result.reason

    def test_huge_output_hits_the_file_size_limit(self, tmp_path: Path) -> None:
        engine = BibtexEngine(runner(tmp_path, fsize_mb=1))
        result = engine.render(request(fake_bst(BIG_BST)))
        assert result.status is RenderStatus.RESOURCE_LIMIT
        assert result.entries == () and result.reason is not None and "fsize" in result.reason

    def test_replay_answers_without_running_bibtex(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sink = SnapshotBuilder()
        req = request(bst_style("splncs04"))
        live = BibtexEngine(runner(tmp_path), sink=sink).render_outcome(req)
        local = probe_bibtex()  # probed before the guard: a run probes once and reuses it
        with no_subprocess(monkeypatch):
            replay = BibtexEngine(source=sink, bibtex=local).render_outcome(req)
            strict = BibtexEngine(source=sink, bibtex=local, strict=True).render_outcome(req)
        assert replay.replayed and replay.result == live.result == strict.result
        assert replay.engine_comparison == "same" and replay.stage_findings == {}
        assert replay.evidence is not None and live.evidence is not None
        assert replay.evidence.evidence_id == live.evidence.evidence_id

    def test_modified_recorded_version_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sink = SnapshotBuilder()
        req = request(bst_style("IEEEtran"))
        live = BibtexEngine(runner(tmp_path), sink=sink).render_outcome(req)
        assert live.run is not None
        local = probe_bibtex()
        source = _ChangedVersion(sink, "0.99d")
        changed = source.render(live.run.fingerprint)
        assert changed is not None
        assert compare_engine(changed.engine, local.engine_info(changed.engine.isolation)) == "different"
        with no_subprocess(monkeypatch):
            lenient = BibtexEngine(source=source, bibtex=local).render_outcome(req)
            with pytest.raises(ReplayEngineDiffers) as exc:
                BibtexEngine(source=source, bibtex=local, strict=True).render(req)
        assert exc.value.exit_code == 5
        assert lenient.engine_comparison == "different"
        assert [f.discriminator for f in lenient.stage_findings["engine.replay_differs"]] == ["bibtex"]
        assert [e.text for e in lenient.result.entries] == [e.text for e in live.result.entries]
