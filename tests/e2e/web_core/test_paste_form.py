"""The paste box of the web pages (local server and desktop app): a pasted reference list as a
first-class input next to file uploads, stored in canonical form, kept when the form is shown
again, combined with files, and the same artifact and result as through the REST API."""

from __future__ import annotations

import html
import re
from pathlib import Path

from citeproof import branding
from citeproof.formats.reflist.canonical import PASTED_FILE_NAME, canonical_bytes
from tests.e2e.web_core.helpers import csrf_of, page, run_id_of, start_check, web_world
from tests.unit.formats_reflist.helpers import APA, docx

LIST = "\n".join(APA) + "\n"
#: What a browser posts for a textarea: CRLF line ends.
POSTED = LIST.replace("\n", "\r\n")


def test_the_new_check_form_offers_paste_and_upload_as_tabs(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        text, _ = page(world.client, "/")
        tabs = re.findall(r'<input type="radio" class="source-radio" id="new-source-(\w+)"', text)
        assert tabs == ["paste", "files"]  # paste first
        assert 'name="pasted"' in text and '<label for="new-pasted">Paste your reference list</label>' in text
        assert branding.PASTE_HINT in text
        assert 'aria-describedby="new-pasted-error new-pasted-help"' in text
        assert 'data-paste-sample="new-pasted"' in text
        files = re.search(r'<input id="new-files"[^>]*>', text)
        assert files is not None and " required" not in files.group(0)
        assert ".txt,.docx,.odt" in files.group(0)
        assert 'name="read_as"' in text and '<option value="detect" selected>' in text


def test_a_pasted_list_alone_starts_a_check(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        response = start_check(world.client, [], pasted=POSTED, offline="1")
        rid = run_id_of(response)
        result = world.services.worker.wait(rid, timeout_s=600)
        status = world.services.runs.status(rid)
        info = world.services.projects.project(status.project_id)
        assert info.name == "pasted-references"
        inputs = world.services.projects.inputs(status.project_id)
        assert [(a.path, a.format.value) for a in inputs] == [(PASTED_FILE_NAME, "reflist")]
        # stored in canonical form: LF line ends, one final line end
        assert (Path(info.root) / PASTED_FILE_NAME).read_bytes() == canonical_bytes(POSTED) == LIST.encode()
        assert len(result.outcome.result.records) == 3


def test_web_form_and_rest_api_give_the_same_artifact_and_result(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [], pasted=POSTED, offline="1"))
        web = world.services.worker.wait(rid, timeout_s=600)
        pid = world.client.post("/api/v1/projects", json={"name": "rest"}).json()["project_id"]
        added = world.client.post(
            f"/api/v1/projects/{pid}/inputs", json={"references_text": "﻿" + LIST + "\n"}
        )
        assert added.status_code == 201, added.text
        started = world.client.post(f"/api/v1/projects/{pid}/runs", json={"mode": "offline"})
        assert started.status_code == 202, started.text
        rest = world.services.worker.wait(started.json()["run_id"], timeout_s=600)
        assert [a.artifact_id for a in web.outcome.manifest.inputs] == [
            a.artifact_id for a in rest.outcome.manifest.inputs
        ]
        assert web.outcome.result_hash == rest.outcome.result_hash


def test_a_pasted_list_and_files_are_checked_together(tmp_path: Path) -> None:
    tex = b"\\documentclass{article}\\begin{document}\\cite{x}\\bibliography{missing}\\end{document}\n"
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("main.tex", tex)], pasted=POSTED, offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        status = world.services.runs.status(rid)
        paths = sorted(a.path for a in world.services.projects.inputs(status.project_id))
        assert paths[0] == PASTED_FILE_NAME and paths[1].endswith("/main.tex")
        # a Word file uploaded by name is a reference list too
        rid2 = run_id_of(start_check(world.client, [("refs.docx", docx(*APA))], offline="1"))
        world.services.worker.wait(rid2, timeout_s=600)
        status2 = world.services.runs.status(rid2)
        assert [a.format.value for a in world.services.projects.inputs(status2.project_id)] == ["reflist"]


def test_nothing_given_says_what_to_do(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        response = start_check(world.client, [], pasted="  \r\n ")
        assert response.status_code == 422
        assert (
            "The check was not started:</strong> paste a reference list or add at least one file."
            in response.text
        )
        assert world.services.projects.projects() == ()


def test_a_refused_form_keeps_the_pasted_text_exactly(tmp_path: Path) -> None:
    pasted = '\r\nSmith & Jones <b> (2020). Über "quotes".\r\n' + POSTED
    with web_world(tmp_path) as world:
        response = start_check(world.client, [("refs.doc", b"\xd0\xcf\x11\xe0")], pasted=pasted)
        assert response.status_code == 422 and "refs.doc: .doc files cannot be read" in response.text
        match = re.search(r'<textarea id="new-pasted"[^>]*>\n(.*?)</textarea>', response.text, flags=re.S)
        assert match is not None
        # the leading line end survives (the parser drops only the one after the tag)
        assert html.unescape(match.group(1)) == pasted
        assert "Smith &amp; Jones &lt;b&gt;" in match.group(1)


def test_a_list_over_the_limit_is_refused_on_the_form(tmp_path: Path) -> None:
    many = "\n".join(
        f"Author{n}, A. ({1900 + n % 100}). Title number {n}. Journal, 1, {n}." for n in range(501)
    )
    with web_world(tmp_path) as world:
        response = start_check(world.client, [], pasted=many)
        assert response.status_code == 422
        assert "The list has 501 references; at most 500 are checked at once." in response.text
        assert "Split it into parts and check each part." in response.text
        assert world.services.projects.projects() == ()


def test_the_reading_style_is_a_run_option(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        detect = world.services.worker.wait(
            run_id_of(start_check(world.client, [], pasted=POSTED, offline="1")), timeout_s=600
        )
        apa = world.services.worker.wait(
            run_id_of(start_check(world.client, [], pasted=POSTED, offline="1", read_as="apa")), timeout_s=600
        )
        assert detect.outcome.manifest.config_hash != apa.outcome.manifest.config_hash
        bad = start_check(world.client, [], pasted=POSTED, read_as="turabian")
        assert bad.status_code == 400 and "is not a reference style" in bad.text


def test_a_list_can_be_pasted_into_an_existing_project(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        pid = world.client.post("/api/v1/projects", json={"name": "paper"}).json()["project_id"]
        text, _ = page(world.client, f"/projects/{pid}")
        tabs = re.findall(r'<input type="radio" class="source-radio" id="add-source-(\w+)"', text)
        assert tabs == ["files", "paste"]  # files first on a project page
        token = csrf_of(world.client, f"/projects/{pid}")
        added = world.client.post(
            f"/projects/{pid}/inputs", data={"csrf_token": token, "pasted": POSTED}, follow_redirects=False
        )
        assert added.status_code == 303, added.text[:300]
        assert [a.path for a in world.services.projects.inputs(pid)] == [PASTED_FILE_NAME]
        other = world.client.post(
            f"/projects/{pid}/inputs", data={"csrf_token": token, "pasted": APA[0]}, follow_redirects=False
        )
        assert other.status_code == 422 and "Nothing was added:" in other.text
        assert "already holds another pasted reference list" in other.text


# --------------------------------------------------------------- edge cases
#: A list holding a right-to-left mark, a right-to-left override and a form feed.
CONTROLS = LIST + "Haddad, F. (2016). Groundwater ‏ recharge ‮ beneath\x0c orchards. Journal, 1, 1-2.\n"


def _textarea(text: str, attr: str) -> str:
    m = re.search(r"<textarea[^>]*" + attr + r"[^>]*>(.*?)</textarea>", text, re.S)
    assert m is not None, attr
    return html.unescape(m.group(1))


def test_a_refused_form_gives_back_the_pasted_characters_unchanged(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        response = start_check(world.client, [("bad.rtf", b"x")], pasted=CONTROLS)
        assert response.status_code == 422
        echoed = _textarea(response.text, 'name="pasted"').removeprefix("\n")
        assert echoed == CONTROLS
        assert "[U+200F]" not in echoed and "‮" in echoed


def test_the_corrected_list_on_the_page_is_the_file_byte_for_byte(tmp_path: Path) -> None:
    from citeproof.report import reflist_exports as rx

    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [], pasted=CONTROLS, offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        text, _ = page(world.client, f"/runs/{rid}")
        (rl,) = rx.reference_lists(world.services.runs.report(rid))
        on_page = _textarea(text, "data-reflist-corrected")
        assert on_page == rx.corrected_text(rl)
        assert "‏" in on_page and "‮" in on_page and "\x0c" in on_page
        originals = [html.unescape(v) for v in re.findall(r'data-original="([^"]*)"', text)]
        assert any("‮" in v for v in originals)
        # displayed text shows the controls as codes
        assert "[U+202E]" in text
        assert "invisible direction or control characters" in text


def test_adding_files_with_a_conflicting_paste_adds_nothing(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [], pasted=POSTED, offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        pid = world.services.runs.status(rid).project_id
        tex = b"\\documentclass{article}\\begin{document}\\cite{x}\\bibliography{missing}\\end{document}\n"
        response = world.client.post(
            f"/projects/{pid}/inputs",
            data={"csrf_token": csrf_of(world.client), "pasted": "\n".join(reversed(APA)) + "\n"},
            files=[("files", ("main.tex", tex, "application/octet-stream"))],
            follow_redirects=False,
        )
        assert response.status_code == 422
        assert [a.path for a in world.services.projects.inputs(pid)] == [PASTED_FILE_NAME]


def test_a_list_only_project_names_its_inputs_and_hides_latex_options(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [], pasted=POSTED, offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        pid = world.services.runs.status(rid).project_id
        text, _ = page(world.client, f"/projects/{pid}")
        assert "<td>Reference list (pasted)</td>" in text
        assert 'name="style"' not in text  # no citation style for a project of lists only
        assert ">Add to project</button>" in text
        overview, _ = page(world.client, f"/runs/{rid}")
        nav = re.search(r'<nav class="toc run-nav".*?</nav>', overview, re.S)
        assert nav is not None
        assert "/citations" not in nav.group(0) and "/style" not in nav.group(0)
        assert "#reference-list" in nav.group(0) and "Corrected list" in nav.group(0)
        # the count of .bib corrections says nothing about a list, so its tab shows none
        assert re.search(r'#reference-list">Corrected list</a>', nav.group(0))
        assert "Download corrected .bib" not in overview
        # the .bib downloads that are empty for a list are not offered
        assert "Corrected .bib" not in overview and "Annotated reference list (.txt)" in overview
