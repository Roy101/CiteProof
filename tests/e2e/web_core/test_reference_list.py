"""The "Reference list" section of the run page and the ``reflist`` exports of a run that read a
pasted list (a ``.txt`` list stored in the project; the upload forms of a pasted list are another
phase): the table in list order with plain results and the technical verdict, the review mark
and the checkbox of a DOI replacement, the copy and download controls, the files of
``GET /api/v1/runs/{id}/exports``, and the server's own list limits.

Registry answers come from :class:`tests.support.paste_world.PasteWorld`; nothing is contacted."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from citeproof.adapters.clock import FakeClock
from citeproof.api.app import ApiSettings, create_app
from citeproof.config.models import InputConfig, RunOptions
from citeproof.errors import InputError
from citeproof.model.enums import RunMode
from citeproof.pipeline import service_impl
from citeproof.pipeline.service_impl import LocalServices, RunEnvironment
from citeproof.report import reflist_exports as rx
from tests.e2e.api_core.helpers import BASE_URL, isolated_environment
from tests.support.full_reading import full_reading
from tests.support.paste_world import PASTE_LIST, T0, PasteWorld
from tests.unit.report_html.helpers import check_html

pytestmark = [pytest.mark.e2e]


@dataclass
class World:
    client: TestClient
    services: LocalServices
    run_id: str


def _world(
    base: Path, monkeypatch: pytest.MonkeyPatch, *, toml: str = "", limits: InputConfig | None = None
) -> World:
    # a .txt list is stored the way the paste form will store it
    monkeypatch.setattr(service_impl, "UPLOAD_SUFFIXES", (*service_impl.UPLOAD_SUFFIXES, ".txt"))
    clock = FakeClock(T0)
    env = RunEnvironment(
        clock=clock,
        sleeper=clock,
        user_store=base / "store.sqlite",
        network=PasteWorld(others_unavailable=True),
        **({"reflist_limits": limits} if limits is not None else {}),
    )
    ws = base / "workspace"
    ws.mkdir(parents=True)
    services = LocalServices.open(roots=(), workspace=ws, env=env)
    app = create_app(ApiSettings(workspace=ws), services=services)
    info = services.projects.create_project("Chapter 2")
    if toml:
        (services.registry.root(info.project_id) / "citeproof.toml").write_text(toml, encoding="utf-8")
    services.projects.store_uploads(info.project_id, [("refs.txt", PASTE_LIST.encode("utf-8"))])
    job = services.projects.queue_run(
        info.project_id, RunOptions(command="check", mode=RunMode.ONLINE, as_of="2026-12-12")
    )
    job.future.result()
    return World(client=TestClient(app, base_url=BASE_URL), services=services, run_id=job.run_id)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    base = tmp_path_factory.mktemp("reflist-web")
    # the run page of a list read in full; the shipped DOI-only cap is tested apart
    with pytest.MonkeyPatch.context() as mp, isolated_environment(base / "home"), full_reading():
        w = _world(base, mp)
        try:
            yield w
        finally:
            w.services.close()


def test_run_page_has_the_reference_list(world: World) -> None:
    response = world.client.get(f"/runs/{world.run_id}")
    assert response.status_code == 200
    assert check_html(response.content).errors == []
    html = response.text
    assert 'id="reference-list"' in html
    assert html.count('data-attention="') == 7
    for label in (
        "Verified",
        "Identifier points elsewhere",
        "Verified with corrections",
        "Likely fabricated",
        rx.UNREADABLE_LABEL,
    ):
        assert label.replace("'", "&#39;") in html or label in html
    assert 'data-verdict="ID_POINTS_ELSEWHERE"' in html
    # a printed DOI of another work is not replaced: the matching work's DOI is only reported
    assert "10.9999/mel.2020.0201" in html and "Kept as given: correct the DOI by hand." in html
    # one checkbox per applied change; a DOI found for a reference that printed none is reported,
    # not applied, so it has no checkbox; a year is written only when the record is tied to the
    # reference firmly enough (VERIFICATION_PROTOCOL 7.3, corrected-list anchoring), so it is not
    assert html.count("data-reflist-use=") == 1
    assert "Copy corrected list" in html and "Copy list of problems" in html
    # the verdict code is in the badge's title, not printed; rules and evidence sit in a fold
    assert '<div class="muted mono">ID_POINTS_ELSEWHERE</div>' not in html
    assert html.count('<details class="reflist-evidence">') >= 5
    # each checkbox names its reference; the download follows the boxes (reflist.js)
    assert 'Use in the corrected list<span class="visually-hidden"> (reference 4)</span>' in html
    assert 'data-reflist-download="reflist-corrected-1"' in html
    # the filter starts at "Needs attention" and is shown by the script only
    assert 'data-reflist-filters data-default="attention" hidden' in html
    # a likely fabricated reference is kept with a warning, not "Unchanged"
    assert "Kept as given: not found anywhere." in html
    # the overview names the unreadable reference apart; the Corrections tab counts the list
    assert "could not be read, so it was not looked up" in html
    assert "got no answer from any registry" not in html
    assert f"/api/v1/runs/{world.run_id}/exports/reflist?file=references.corrected.txt" in html
    assert "reflist.js" in html


def test_a_numbered_list_has_no_number_column(world: World) -> None:
    # the pasted list numbers its references itself: the table shows the user's "1." in the
    # reference cell and has no "#" column of its own, so no row shows two numbers
    html = world.client.get(f"/runs/{world.run_id}").text
    table = html[html.index('<table class="data reflist') :]
    table = table[: table.index("</table>")]
    assert table.startswith('<table class="data reflist reflist-numbered"')
    head = table[table.index("<thead>") : table.index("</thead>")]
    assert '<th scope="col" class="num">#</th>' not in head
    assert re.search(r'<tr>\s*<th scope="col">Reference, as given</th>', head)
    assert '<td class="num">' not in table


def test_the_page_shows_controls_as_codes(world: World) -> None:
    from citeproof.web.filters import safe_output

    assert safe_output("a‮b") == "a[U+202E]b"


def test_exports_list_the_reference_list_files(world: World) -> None:
    data = world.client.get(f"/api/v1/runs/{world.run_id}/exports").json()
    fmt = next(f for f in data["formats"] if f["format"] == "reflist")
    assert fmt["available"] is True
    assert set(fmt["files"]) == {rx.CORRECTED_FILE, rx.ANNOTATED_FILE, rx.JSON_FILE, rx.CSV_FILE, rx.BIB_FILE}
    assert fmt["main_file"] == rx.CORRECTED_FILE


def test_corrected_list_download_matches_the_report(world: World) -> None:
    response = world.client.get(f"/api/v1/runs/{world.run_id}/exports/reflist")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    report = world.services.runs.report(world.run_id)
    (rl,) = rx.reference_lists(report)
    assert response.content == rx.corrected_text(rl).encode("utf-8")
    bib = world.client.get(f"/api/v1/runs/{world.run_id}/exports/reflist", params={"file": rx.BIB_FILE})
    assert bib.status_code == 200 and b"@article{" in bib.content


def test_project_cannot_change_the_list_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A project's citeproof.toml asks for 2 references at most; the server's limits apply."""
    with isolated_environment(tmp_path / "home"):
        w = _world(tmp_path, monkeypatch, toml="[input]\nmax_reflist_references = 2\n")
        try:
            report = w.services.runs.report(w.run_id)
            assert len(rx.reference_lists(report)[0].items) == 7
        finally:
            w.services.close()


def test_server_limits_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's limit of 3 references refuses the list of 7, whatever the project says."""
    with isolated_environment(tmp_path / "home"), pytest.raises(InputError, match="at most 3 are checked"):
        _world(
            tmp_path,
            monkeypatch,
            toml="[input]\nmax_reflist_references = 500\n",
            limits=InputConfig(max_reflist_references=3),
        )


class _Rows(HTMLParser):
    """The data attributes of the reference list rows and the corrected-list text field."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, str]] = []
        self.area: str | None = None
        self._in_area = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "tr" and "data-original" in a:
            self.rows.append(a)
        if tag == "textarea" and "data-reflist-corrected" in a:
            self._in_area, self.area = True, ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea":
            self._in_area = False

    def handle_data(self, data: str) -> None:
        if self._in_area and self.area is not None:
            self.area += data


def _rebuild(rows: list[dict[str, str]], skip: frozenset[str] = frozenset()) -> str:
    """What reflist.js builds from the rows (the same steps, in Python)."""
    parts: list[str] = []
    for i, row in enumerate(rows):
        text = row["data-original"] if row.get("data-record") in skip else row["data-corrected"]
        parts.append(re.sub(r"\n+$", "", text))
        if i < len(rows) - 1:
            parts.append(row["data-sep"])
    out = "".join(parts)
    return out + "\n" if out else out


def test_the_page_rebuilds_the_corrected_file_byte_for_byte(world: World) -> None:
    parser = _Rows()
    parser.feed(world.client.get(f"/runs/{world.run_id}").text)
    report = world.services.runs.report(world.run_id)
    (rl,) = rx.reference_lists(report)
    assert len(parser.rows) == 7
    assert parser.area is not None
    # a textarea drops one leading line end; the list starts with a reference
    assert parser.area == rx.corrected_text(rl)
    assert _rebuild(parser.rows) == rx.corrected_text(rl)
    brennan = rl.items[1].record.record_id
    assert _rebuild(parser.rows, frozenset({brennan})) == rx.corrected_text(rl, skip=[brennan])
