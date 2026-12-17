"""Official ``.bst`` styles travel inside the snapshot, so a replay needs no TeX installation.

A bibtex run with an official style records the style file as the output ``style.bst``.
``pipeline.engines.recorded_bst_styles`` reads those files back, and the replay's
``StyleResolver`` takes them before asking ``kpsewhich``. The committed ``full_check`` snapshot
therefore replays to the golden ``result_hash`` on a computer without TeX, which is what the
browser edition, the standalone programs and installs on macOS and Windows rely on.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.model.base import sha256_hex
from citeproof.model.enums import SnapshotEntryKind, StyleKind
from citeproof.model.evidence import EngineInfo
from citeproof.model.snapshot import RenderRun, render_fingerprint
from citeproof.pipeline.engines import recorded_bst_styles
from citeproof.render.bibtex import STYLE_NAME
from citeproof.render.styles import RECORDED_BST_LOCATION, BstLookup, StyleResolver
from citeproof.snapshot.recorder import SnapshotBuilder
from tests.golden.full_check import scenario

ROOT = Path(__file__).resolve().parents[3]
EXPECTED = ROOT / "tests" / "golden" / "full_check" / "expected" / "report.json"
T0 = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
PLAIN = b"% a stand-in style file\nENTRY { title } {} { label }\n"


def _no_tex(name: str) -> BstLookup:
    return BstLookup(None, "kpsewhich is not installed (no TeX installation found)", tool_missing=True)


def _run(
    data: bytes,
    *,
    name: str = "plain",
    source: str = "kpsewhich",
    engine: str = "bibtex",
    record_style: bool = True,
    style_sha: str | None = None,
    input_sha: str = "1" * 64,
) -> tuple[RenderRun, dict[str, bytes]]:
    sha = style_sha or sha256_hex(data)
    outputs = {"job.bbl": b"\\begin{thebibliography}{1}\n", "stdout": b""}
    if record_style:
        outputs[STYLE_NAME] = data
    info = EngineInfo(
        name=engine,
        version="0.99e",
        executable_sha256="e" * 64,
        detail={"style": name, "style_kind": "bst", "style_sha256": sha, "style_source": source},
    )
    run = RenderRun.build(
        fingerprint=render_fingerprint(engine, sha, input_sha, "0" * 64),
        engine=info,
        style_sha256=sha,
        input_sha256=input_sha,
        options_sha256="0" * 64,
        exit_status=0,
        outputs=tuple(sorted((n, sha256_hex(b)) for n, b in outputs.items())),
        retrieved_at=T0,
    )
    return run, outputs


def _styles(*runs: tuple[RenderRun, dict[str, bytes]]) -> dict[str, bytes]:
    builder = SnapshotBuilder()
    for run, outputs in runs:
        builder.record_render(run, outputs)
    manifest = builder.manifest("2026-12-11", tool_version="0.1.0", created_at=T0)
    return recorded_bst_styles(manifest.entries, builder)


# -- reading the recorded styles ---------------------------------------------------------------


def test_an_official_style_recorded_with_its_run_is_found() -> None:
    assert _styles(_run(PLAIN)) == {"plain": PLAIN}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"record_style": False},  # snapshots recorded before styles were kept
        {"source": "file"},  # a project style file is an input of the run, not recorded here
        {"source": "plugin"},
        {"engine": "pandoc"},
    ],
)
def test_runs_without_an_official_recorded_style_give_nothing(kwargs: dict[str, object]) -> None:
    assert _styles(_run(PLAIN, **kwargs)) == {}  # type: ignore[arg-type]


def test_a_style_whose_bytes_do_not_match_the_recorded_hash_is_ignored() -> None:
    run, outputs = _run(PLAIN, style_sha="7" * 64)
    assert _styles((run, outputs)) == {}


def test_a_name_recorded_with_two_different_files_is_left_out() -> None:
    first = _run(PLAIN)
    second = _run(PLAIN + b"% changed\n", input_sha="2" * 64)
    other = _run(b"% alpha\n", name="alpha", input_sha="3" * 64)
    assert _styles(first, second, other) == {"alpha": b"% alpha\n"}


def test_the_same_file_in_two_runs_is_kept() -> None:
    assert _styles(_run(PLAIN), _run(PLAIN, input_sha="2" * 64)) == {"plain": PLAIN}


# -- resolving -----------------------------------------------------------------------------------


def test_the_resolver_takes_a_recorded_style_before_asking_kpsewhich() -> None:
    asked: list[str] = []

    def locator(name: str) -> BstLookup:
        asked.append(name)
        return _no_tex(name)

    resolver = StyleResolver(bst_locator=locator, recorded_bst={"plain": PLAIN})
    style = resolver.resolve_bst("plain")
    assert not hasattr(style, "reason")
    assert style.ref.kind is StyleKind.BST  # type: ignore[union-attr]
    assert style.ref.source == "kpsewhich"  # type: ignore[union-attr]
    assert style.ref.sha256 == hashlib.sha256(PLAIN).hexdigest()  # type: ignore[union-attr]
    assert style.data == PLAIN  # type: ignore[union-attr]
    assert style.location == RECORDED_BST_LOCATION  # type: ignore[union-attr]
    assert asked == []
    # A style that is not recorded is still looked up (and here reported unavailable).
    missing = resolver.resolve_bst("alpha")
    assert asked == ["alpha"]
    assert "kpsewhich is not installed" in missing.reason  # type: ignore[union-attr]


def test_a_recorded_style_above_the_size_limit_is_not_used() -> None:
    resolver = StyleResolver(bst_locator=_no_tex, recorded_bst={"plain": PLAIN}, max_style_bytes=4)
    assert hasattr(resolver.resolve_bst("plain"), "reason")


# -- the committed golden snapshot -------------------------------------------------------------


def test_the_golden_snapshot_carries_plain_bst() -> None:
    bundle = scenario.load_bundle()
    styles = recorded_bst_styles(bundle.manifest.entries, bundle)
    assert sorted(styles) == ["plain"]
    renders = [e for e in bundle.manifest.entries if e.kind is SnapshotEntryKind.RENDER]
    assert renders, "the golden snapshot records a bibtex run"


def test_the_golden_replay_without_tex_gives_the_golden_result_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    import citeproof.render.styles as styles_module

    def no_kpsewhich(executable: str | None = None, *, timeout: float = 10.0) -> object:
        return _no_tex

    monkeypatch.setattr(styles_module, "kpsewhich_locator", no_kpsewhich)
    outcome = scenario.run_replay()
    expected = json.loads(EXPECTED.read_bytes())["manifest"]["result_hash"]
    assert outcome.result_hash == expected
    rendered = outcome.result.renders
    assert rendered and all(r.status.value in ("ok", "ok_with_warnings") for r in rendered)
