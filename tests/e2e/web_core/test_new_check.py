"""The New check flow: upload files or a zipped LaTeX project, choose options, start the run
through the services, follow its progress and land on the run overview; plus the project page
forms (add files, run again), correction decisions and the sign-in page."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from citeproof.api.app import ApiSettings
from citeproof.model.enums import RunMode
from citeproof.pipeline.service_impl import RunStatus
from tests.e2e.web_core.helpers import (
    BIB_BYTES,
    csrf_of,
    page,
    run_id_of,
    start_check,
    web_world,
    zip_bytes,
)

TEX = (
    b"\\documentclass{article}\n\\begin{document}\nSee \\cite{shannon1948}.\n"
    b"\\bibliographystyle{plain}\n\\bibliography{refs}\n\\end{document}\n"
)


def test_upload_a_bib_file_and_land_on_the_overview(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        response = start_check(world.client, [("refs.bib", BIB_BYTES)])
        rid = run_id_of(response)
        world.services.worker.wait(rid, timeout_s=600)
        follow = world.client.get(f"/runs/{rid}/progress")
        assert follow.status_code == 200 and str(follow.url).endswith(f"/runs/{rid}")
        assert "Run 1 of refs" in follow.text
        status = world.services.runs.status(rid)
        assert status.mode is RunMode.ONLINE and status.command == "check"
        info = world.services.projects.project(status.project_id)
        assert info.name == "refs"
        # the stored file is byte-identical to the upload
        inputs = world.services.projects.inputs(status.project_id)
        assert [Path(a.path).name for a in inputs] == ["refs.bib"]
        stored = Path(info.root) / inputs[0].path
        assert stored.read_bytes() == BIB_BYTES
        # the project page lists the run and the input
        text, _ = page(world.client, f"/projects/{status.project_id}")
        assert f'href="/runs/{rid}"' in text and ">refs.bib<" in text


def test_upload_a_zipped_latex_project(tmp_path: Path) -> None:
    archive = zip_bytes(
        [
            ("paper/main.tex", TEX),
            ("paper/refs.bib", BIB_BYTES),
            ("paper/figures/plot.png", b"\x89PNG"),
            ("paper/.hidden.bib", b"@misc{x}"),
            ("__MACOSX/paper/._main.tex", b"junk"),
        ]
    )
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("paper.zip", archive)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        status = world.services.runs.status(rid)
        assert status.status == "finished" and status.mode is RunMode.OFFLINE
        info = world.services.projects.project(status.project_id)
        assert info.name == "paper"
        names = sorted(Path(a.path).name for a in world.services.projects.inputs(status.project_id))
        assert names == ["main.tex", "refs.bib"]
        report = world.services.runs.report(rid)
        assert report.result.citations, "the manuscript was read"
        text, _ = page(world.client, f"/runs/{rid}")
        assert "offline" in text


@pytest.mark.tex  # the style is resolved with kpsewhich
def test_style_option_reaches_the_run(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)], style="plain", offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        manifest = world.services.runs.report(rid).manifest
        assert manifest.style is not None and manifest.style.name == "plain"
        # "other style" overrides the list
        rid2 = run_id_of(
            start_check(
                world.client, [("refs.bib", BIB_BYTES)], style="plain", style_other="unsrt", offline="1"
            )
        )
        world.services.worker.wait(rid2, timeout_s=600)
        manifest2 = world.services.runs.report(rid2).manifest
        assert manifest2.style is not None and manifest2.style.name == "unsrt"


@pytest.mark.parametrize(
    ("files", "status", "message"),
    [
        ([("notes.md", b"hello")], 422, "notes.md is not a supported input"),
        ([("refs.doc", b"\xd0\xcf\x11\xe0")], 422, "refs.doc: .doc files cannot be read"),
        ([("refs.rtf", b"{\\rtf1 x}")], 422, "refs.rtf: .rtf files cannot be read"),
        ([("plain.bst", b"ENTRY")], 422, "is a citation style, not an input"),
        ([("evil.zip", zip_bytes([("../../etc/x.bib", b"@misc{a}")]))], 422, "points outside the archive"),
        ([("abs.zip", zip_bytes([("/etc/x.bib", b"@misc{a}")]))], 422, "has an absolute path"),
        ([("figs.zip", zip_bytes([("a.png", b"x")]))], 422, "contains no .bib"),
        ([("broken.zip", b"PK not really")], 422, "is not a readable .zip archive"),
        ([("", b"")], 422, "paste a reference list or add at least one file"),
    ],
)
def test_bad_uploads_show_the_form_again_with_the_reason(
    tmp_path: Path, files: list[tuple[str, bytes]], status: int, message: str
) -> None:
    with web_world(tmp_path) as world:
        response = start_check(world.client, files, name="kept name", style_other="IEEEtran")
        assert response.status_code == status, response.text[:300]
        assert message in response.text
        assert "The check was not started:" in response.text
        assert 'role="alert"' in response.text
        # the options the user chose are kept
        assert 'value="kept name"' in response.text and 'value="IEEEtran"' in response.text
        assert world.services.projects.projects() == ()


def test_an_upload_over_the_limit_is_refused(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", max_upload_bytes=4096)
    with web_world(tmp_path, settings=settings) as world:
        response = start_check(world.client, [("refs.bib", BIB_BYTES)])
        assert response.status_code in (413, 422)
        assert world.services.projects.projects() == ()


def test_a_zip_bomb_member_is_stopped_at_the_limit(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", max_upload_bytes=64 * 1024)
    bomb = zip_bytes([("big.bib", b"%" * (2 * 1024 * 1024))])
    assert len(bomb) < 64 * 1024
    with web_world(tmp_path, settings=settings) as world:
        response = start_check(world.client, [("bomb.zip", bomb)])
        assert response.status_code == 422
        assert "larger than the limit" in response.text


def test_style_names_are_validated(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        response = start_check(world.client, [("refs.bib", BIB_BYTES)], style_other="../../etc/passwd")
        assert response.status_code == 400
        assert "is not a style name" in response.text


def test_forms_without_a_valid_csrf_token_are_refused(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        csrf_of(world.client)
        files = [("files", ("refs.bib", BIB_BYTES, "text/plain"))]
        for data in ({}, {"csrf_token": "0" * 64}):
            response = world.client.post("/checks", data=data, files=files, follow_redirects=False)
            assert response.status_code == 403
            assert "This form has expired" in response.text
        # a token of another browser does not fit this browser's cookie
        token = csrf_of(world.client)
        world.client.cookies.clear()
        response = world.client.post(
            "/checks", data={"csrf_token": token}, files=files, follow_redirects=False
        )
        assert response.status_code == 403
        assert world.services.projects.projects() == ()


def test_progress_page_without_javascript_reloads_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        finished = world.services.runs.status(rid)
        running = RunStatus(
            run_id=rid,
            project_id=finished.project_id,
            command="check",
            mode=RunMode.ONLINE,
            status="running",
            as_of_date=finished.as_of_date,
            started_at=datetime(2026, 12, 11, 9, 0, tzinfo=UTC),
            finished_at=None,
            result_hash=None,
            error_code=None,
            error_message=None,
        )
        monkeypatch.setattr(world.services.runs, "status", lambda run_id: running)
        monkeypatch.setattr(world.services.worker, "progress", lambda run_id: (12, 40))
        text, checker = page(world.client, f"/runs/{rid}/progress")
        assert '<noscript><meta http-equiv="refresh" content="2"></noscript>' in text
        assert "Looked up 12 of 40 references in the registries." in text
        assert '<progress id="run-progress" max="40" value="12"' in text
        assert 'aria-live="polite"' in text
        assert f'href="/runs/{rid}"' in text
        assert any(t == "script" and a.get("src") == "/static/js/progress.js" for t, a in checker.tags)
        data = world.client.get(f"/runs/{rid}/progress.json").json()
        assert data == {
            "status": "running",
            "done": 12,
            "total": 40,
            "text": "Looked up 12 of 40 references in the registries.",
            "href": f"/runs/{rid}",
        }
        # a running run's pages lead to its progress page
        response = world.client.get(f"/runs/{rid}", follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == f"/runs/{rid}/progress"

        failed = RunStatus(
            **{**running.__dict__, "status": "failed", "error_code": "input", "error_message": "x"}
        )
        monkeypatch.setattr(world.services.runs, "status", lambda run_id: failed)
        text, _ = page(world.client, f"/runs/{rid}/progress")
        assert "http-equiv" not in text
        assert "The run stopped before it finished." in text


def test_add_files_and_run_again(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        pid = world.services.runs.status(rid).project_id
        token = csrf_of(world.client, f"/projects/{pid}")
        response = world.client.post(
            f"/projects/{pid}/inputs",
            data={"csrf_token": token},
            files=[
                ("files", ("main.tex", TEX, "text/plain")),
                ("files", ("refs.bib", BIB_BYTES, "text/plain")),
            ],
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text[:500]
        assert response.headers["location"] == f"/projects/{pid}?notice=added"
        text, _ = page(world.client, response.headers["location"])
        assert "Files added." in text and ">main.tex<" in text

        bad = world.client.post(
            f"/projects/{pid}/inputs",
            data={"csrf_token": token},
            files=[("files", ("x.docx", b"PK", "application/octet-stream"))],
            follow_redirects=False,
        )
        assert bad.status_code == 422 and "Nothing was added:" in bad.text

        again = world.client.post(
            f"/projects/{pid}/runs", data={"csrf_token": token, "offline": "1"}, follow_redirects=False
        )
        rid2 = run_id_of(again)
        assert rid2.endswith("-2")
        world.services.worker.wait(rid2, timeout_s=600)
        assert world.services.runs.report(rid2).result.citations


def test_without_a_workspace_the_form_explains_how_to_get_one(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        world.services.registry.workspace = None  # type: ignore[misc]
        world.client.app.state.web_route_shapes = None  # type: ignore[attr-defined]
        text, _ = page(world.client, "/")
        assert "citeproof serve --workspace DIR" in text
        assert 'action="/checks"' not in text


def test_an_offline_server_runs_every_check_offline(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", offline=True)
    with web_world(tmp_path, settings=settings) as world:
        text, _ = page(world.client, "/")
        assert "Offline server" in text
        assert re.search(
            r'<input id="new-offline" name="offline" type="checkbox" value="1" checked disabled', text
        )
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)]))
        world.services.worker.wait(rid, timeout_s=600)
        assert world.services.runs.status(rid).mode is RunMode.OFFLINE


def test_approve_and_reject_from_the_detail_page(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)]))
        world.services.worker.wait(rid, timeout_s=600)
        report = world.services.runs.report(rid)
        correction = sorted(report.result.corrections, key=lambda c: c.correction_id)[0]
        detail = f"/runs/{rid}/references/{correction.record_id}"
        token = csrf_of(world.client, detail)
        text = world.client.get(detail).text
        assert f'action="/corrections/{correction.correction_id}/decision"' in text

        response = world.client.post(
            f"/corrections/{correction.correction_id}/decision",
            data={"csrf_token": token, "state": "approved", "note": "checked", "next": detail},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"].startswith(f"{detail}?notice=approved#corr-")
        api = world.client.get(f"/api/v1/corrections/{correction.correction_id}").json()
        assert "approved" in str(api["decision"])
        text, _ = page(world.client, f"{detail}?notice=approved")
        assert "Correction approved." in text

        response = world.client.post(
            f"/corrections/{correction.correction_id}/decision",
            data={"csrf_token": token, "state": "rejected", "next": "https://elsewhere.example/"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"].startswith("/?notice=rejected")
        api = world.client.get(f"/api/v1/corrections/{correction.correction_id}").json()
        assert "rejected" in str(api["decision"])

        bad = world.client.post(
            f"/corrections/{correction.correction_id}/decision",
            data={"csrf_token": token, "state": "delete"},
            follow_redirects=False,
        )
        assert bad.status_code == 400


def test_a_server_with_a_token_asks_for_it_once(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", token=SecretStr("s3cret-token"))
    with web_world(tmp_path, settings=settings) as world:
        response = world.client.get("/", follow_redirects=False)
        assert response.status_code in (302, 303, 307)
        assert response.headers["location"].startswith("/login")
        token = csrf_of(world.client, "/login")
        wrong = world.client.post(
            "/login", data={"csrf_token": token, "token": "nope", "next": "/"}, follow_redirects=False
        )
        assert wrong.status_code == 401 and "not the one this server was started with" in wrong.text
        right = world.client.post(
            "/login", data={"csrf_token": token, "token": "s3cret-token", "next": "/"}, follow_redirects=False
        )
        assert right.status_code == 303
        assert "samesite=strict" in right.headers["set-cookie"].lower()
        text, _ = page(world.client, "/")
        assert "New check" in text


def test_a_refused_first_upload_leaves_no_project_behind(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        response = start_check(world.client, [("main.tex", TEX)])
        assert response.status_code == 422
        assert "refs.bib" in response.text and "was not uploaded" in response.text
        assert world.services.projects.projects() == ()
        assert list((tmp_path / "workspace").iterdir()) == []


def test_a_check_started_while_another_runs_is_queued_without_waiting(tmp_path: Path) -> None:
    """Checks run one at a time; a form submitted meanwhile must answer at once with a queue
    page (never block the request until the earlier run is done), and the queued check is
    tracked and opens its progress page once it starts."""
    import threading
    import time

    with web_world(tmp_path) as world:
        gate = threading.Event()
        blocker = world.services.worker._executor.submit(gate.wait, 60)  # an earlier, long check
        try:
            began = time.monotonic()
            response = start_check(world.client, [("refs.bib", BIB_BYTES)], follow_queue=False, offline="1")
            assert time.monotonic() - began < 20
            assert response.status_code == 303
            location = response.headers["location"]
            assert location.startswith("/queue/"), location
            text, _ = page(world.client, location)
            assert "Queued" in text and "Checks run one at a time" in text
            state = world.client.get(f"{location}/status.json").json()
            assert state["status"] == "running" and state["href"] == location
            # the project exists and is shown as queued, not as never run
            home, _ = page(world.client, "/")
            assert "Queued" in home
        finally:
            gate.set()
            blocker.result(timeout=60)
        deadline = time.monotonic() + 600
        while True:
            follow = world.client.get(location, follow_redirects=False)
            if follow.status_code == 303:
                break
            assert time.monotonic() < deadline
            time.sleep(0.05)
        rid = run_id_of(follow)
        world.services.worker.wait(rid, timeout_s=600)
        assert world.services.runs.status(rid).status == "finished"
        assert world.client.get(f"{location}/status.json").json()["status"] == "finished"
        assert world.client.get("/queue/000000unknown").status_code == 404


def test_an_internal_failure_shows_a_fixed_message_not_the_exception(tmp_path: Path) -> None:
    from citeproof.pipeline.service_impl import INTERNAL_RUN_ERROR, _run_error_message

    assert _run_error_message(ValueError("max() iterable argument is empty")) == INTERNAL_RUN_ERROR
    assert "max()" not in INTERNAL_RUN_ERROR
    assert _run_error_message(None) is None


def test_sign_out_forgets_the_session(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", token=SecretStr("s3cret-token"))
    with web_world(tmp_path, settings=settings) as world:
        token = csrf_of(world.client, "/login")
        world.client.post(
            "/login", data={"csrf_token": token, "token": "s3cret-token", "next": "/"}, follow_redirects=False
        )
        text, _ = page(world.client, "/")
        assert 'action="/logout"' in text and "Sign out" in text
        refused = world.client.post("/logout", data={"csrf_token": "wrong"}, follow_redirects=False)
        assert refused.status_code in (400, 403)
        out = world.client.post(
            "/logout", data={"csrf_token": csrf_of(world.client, "/")}, follow_redirects=False
        )
        assert out.status_code == 303 and out.headers["location"] == "/login"
        assert "citeproof_session=" in out.headers["set-cookie"]
        world.client.cookies.delete("citeproof_session")
        again = world.client.get("/", follow_redirects=False)
        assert again.headers["location"].startswith("/login")


def test_a_server_without_a_token_shows_no_sign_out(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        text, _ = page(world.client, "/")
        assert 'action="/logout"' not in text


def test_head_requests_are_answered_like_get_without_a_body(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        got = world.client.get("/")
        head = world.client.head("/")
        assert head.status_code == 200 and head.content == b""
        assert head.headers["content-type"] == got.headers["content-type"]
        assert world.client.head("/api/v1/health").status_code in (200, 404)
        assert world.client.head("/no/such/page").status_code == 404


def test_a_chunked_upload_over_the_limit_is_refused_with_413(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", max_upload_bytes=4096)
    with web_world(tmp_path, settings=settings) as world:
        token = csrf_of(world.client)
        boundary = "citeproofboundary"

        def body() -> Iterator[bytes]:
            yield (
                f'--{boundary}\r\nContent-Disposition: form-data; name="csrf_token"\r\n\r\n{token}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="a.bib"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode()
            for _ in range(400):  # 1.6 MB, above the limit plus the multipart allowance
                yield b"%" * 4096
            yield f"\r\n--{boundary}--\r\n".encode()

        response = world.client.post(
            "/checks",
            content=body(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            follow_redirects=False,
        )
        assert "content-length" not in {k.lower() for k in response.request.headers}
        assert response.status_code == 413
        assert "input.too_large" in response.text
        assert world.services.projects.projects() == ()


def test_entries_that_cannot_be_read_are_shown_on_the_overview(tmp_path: Path) -> None:
    unreadable = (
        b"@article{broken1 title = {No comma after the key}, year = {2020}}\n\n"
        b"@article{fine2020, title = {A readable entry}, author = {Doe, Jane}, year = {2020}}\n"
    )
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", unreadable)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        report = world.services.runs.report(rid)
        failed = [d for d in report.result.diagnostics if d.code == "bib.block_failed"]
        assert failed, report.result.diagnostics
        text, _ = page(world.client, f"/runs/{rid}")
        assert "Could not read" in text and 'id="input-problems"' in text
        assert "of the inputs could not be read" in text
        assert 'data-input-problem="bib.block_failed"' in text
        assert f'href="/runs/{rid}/diagnostics"' in text
        diagnostics, _ = page(world.client, f"/runs/{rid}/diagnostics")
        assert 'data-input-problem="bib.block_failed"' in diagnostics
        assert "refs.bib" in diagnostics


def test_the_form_helper_follows_the_queue_page_of_a_slow_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On a loaded machine the form answers with the queue page before the run is recorded; the
    # test helper follows it to the progress page instead of failing.
    from citeproof.web import views

    monkeypatch.setattr(views, "START_WAIT_S", 0.0)
    with web_world(tmp_path) as world:
        first = start_check(world.client, [("refs.bib", BIB_BYTES)], follow_queue=False, offline="1")
        assert first.status_code == 303
        followed = start_check(world.client, [("refs.bib", BIB_BYTES)], offline="1")
        rid = run_id_of(followed)
        world.services.worker.wait(rid, timeout_s=600)
        assert world.services.runs.status(rid).status == "finished"
