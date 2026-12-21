"""Reference lists through the REST API: pasted text as JSON or as a multipart field,
``.txt``/``.docx``/``.odt`` uploads, the server's list limits (which a project's
``citeproof.toml`` cannot raise) and the OpenAPI description."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from citeproof.errors import InputError
from citeproof.formats.reflist.canonical import PASTED_FILE_NAME, canonical_bytes
from tests.e2e.api_core.helpers import ApiWorld, isolated_environment, open_world
from tests.unit.formats_reflist.helpers import APA, docx, odt

pytestmark = pytest.mark.e2e

API = "/api/v1"
LIST = "\n".join(APA) + "\n"


@pytest.fixture
def api(tmp_path: Path) -> Iterator[ApiWorld]:
    with isolated_environment(tmp_path / "home"):
        world = open_world(tmp_path)
        try:
            yield world
        finally:
            world.close()


def _project(api: ApiWorld, name: str) -> str:
    created = api.client.post(f"{API}/projects", json={"name": name})
    assert created.status_code == 201, created.text
    return str(created.json()["project_id"])


def _items(response: Any) -> list[dict[str, Any]]:
    assert response.status_code == 201, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def test_json_and_multipart_pastes_give_the_same_stored_list(api: ApiWorld) -> None:
    one, two = _project(api, "json"), _project(api, "form")
    as_json = _items(
        api.client.post(f"{API}/projects/{one}/inputs", json={"references_text": LIST.replace("\n", "\r\n")})
    )
    as_form = _items(
        api.client.post(f"{API}/projects/{two}/inputs", data={"references_text": "﻿" + LIST + "\n\n"})
    )
    assert [(i["path"], i["format"]) for i in as_json] == [(PASTED_FILE_NAME, "reflist")]
    assert [(i["path"], i["artifact_id"]) for i in as_form] == [
        (i["path"], i["artifact_id"]) for i in as_json
    ]
    stored = api.services.registry.root(one) / PASTED_FILE_NAME
    assert stored.read_bytes() == canonical_bytes(LIST) == LIST.encode()


def test_the_same_paste_again_is_kept_and_a_different_one_is_refused(api: ApiWorld) -> None:
    pid = _project(api, "again")
    first = _items(api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": LIST}))
    again = _items(api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": LIST + "\n"}))
    assert again == first
    other = api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": APA[0]})
    assert other.status_code == 422 and "another pasted reference list" in other.json()["detail"]
    assert len(api.client.get(f"{API}/projects/{pid}/inputs").json()["items"]) == 1


@pytest.mark.parametrize(
    ("name", "data"), [("refs.txt", LIST.encode()), ("refs.docx", docx(*APA)), ("refs.odt", odt(*APA))]
)
def test_reference_list_files_are_accepted(api: ApiWorld, name: str, data: bytes) -> None:
    pid = _project(api, "files")
    items = _items(api.client.post(f"{API}/projects/{pid}/inputs", files=[("files", (name, data))]))
    assert [i["format"] for i in items] == ["reflist"]
    assert items[0]["path"].endswith("/" + name)


def test_a_paste_and_files_in_one_request(api: ApiWorld) -> None:
    pid = _project(api, "both")
    tex = b"\\documentclass{article}\\begin{document}\\cite{x}\\end{document}\n"
    items = _items(
        api.client.post(
            f"{API}/projects/{pid}/inputs",
            data={"references_text": LIST},
            files=[("files", ("main.tex", tex))],
        )
    )
    assert sorted(i["format"] for i in items) == ["latex", "reflist"]


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"json": {"references_text": ""}}, "references_text"),
        ({"json": {"references_text": 3}}, "references_text"),
        ({"data": {"references_text": ["a", "b"]}}, "one reference list"),
        ({"data": {"other": "x"}}, "nothing was uploaded"),
        ({"files": [("files", ("refs.doc", b"\xd0\xcf\x11\xe0"))]}, "only"),
    ],
)
def test_bad_requests_say_what_to_send(api: ApiWorld, kwargs: dict[str, Any], fragment: str) -> None:
    pid = _project(api, "bad")
    response = api.client.post(f"{API}/projects/{pid}/inputs", **kwargs)
    assert response.status_code in (400, 415, 422), response.text
    assert fragment in response.json()["detail"]
    assert api.client.get(f"{API}/projects/{pid}/inputs").json()["items"] == []


def test_a_list_over_the_limits_is_refused_before_anything_is_stored(api: ApiWorld) -> None:
    pid = _project(api, "long")
    too_long = api.client.post(
        f"{API}/projects/{pid}/inputs", data={"references_text": "x" * 200_001}
    )  # + 1 line end
    assert too_long.status_code == 422
    assert "200001 characters; at most 200000" in too_long.json()["detail"]
    too_many = "\n".join(
        f"Author{n}, A. ({1900 + n % 100}). Title number {n}. Journal, 1, {n}." for n in range(501)
    )
    many = api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": too_many})
    assert many.status_code == 422 and "501 references; at most 500" in many.json()["detail"]
    assert not (api.services.registry.root(pid) / PASTED_FILE_NAME).exists()


def test_only_the_server_configuration_sets_the_list_limits(tmp_path: Path) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / "citeproof.toml").write_text(
        "[input]\nmax_reflist_references = 5000\nmax_reflist_chars = 1000000\n", encoding="utf-8"
    )
    home = tmp_path / "home"
    (home / "config" / "citeproof").mkdir(parents=True)
    (home / "config" / "citeproof" / "config.toml").write_text(
        "[input]\nmax_reflist_references = 2\n", encoding="utf-8"
    )
    with isolated_environment(home):
        api = open_world(tmp_path, roots=(project,))
        try:
            pid = api.client.get(f"{API}/projects").json()["items"][0]["project_id"]
            limits = api.services.projects.reflist_limits()
            assert (limits.max_reflist_references, limits.max_reflist_chars) == (2, 200_000)
            refused = api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": LIST})
            assert refused.status_code == 422 and "3 references; at most 2" in refused.json()["detail"]
            # a list uploaded as a file is refused by the run, with the server's limit
            _items(
                api.client.post(
                    f"{API}/projects/{pid}/inputs", files=[("files", ("refs.txt", LIST.encode()))]
                )
            )
            started = api.client.post(f"{API}/projects/{pid}/runs", json={"mode": "offline"})
            assert started.status_code == 202, started.text
            run_id = started.json()["run_id"]
            with pytest.raises(InputError, match="at most 2 are checked"):
                api.services.worker.wait(run_id, timeout_s=300)
        finally:
            api.close()


def test_a_run_can_choose_the_reading_style(api: ApiWorld) -> None:
    pid = _project(api, "style")
    _items(api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": LIST}))
    started = api.client.post(
        f"{API}/projects/{pid}/runs", json={"mode": "offline", "overrides": ["input.reflist_style=apa"]}
    )
    assert started.status_code == 202, started.text
    result = api.services.worker.wait(started.json()["run_id"], timeout_s=300)
    assert len(result.outcome.result.records) == 3
    limit = api.client.post(
        f"{API}/projects/{pid}/runs",
        json={"mode": "offline", "overrides": ["input.max_reflist_chars=999999"]},
    )
    assert limit.status_code == 400 and "cannot be changed" in limit.json()["detail"]


def test_openapi_describes_both_ways_to_add_inputs(api: ApiWorld) -> None:
    spec = api.client.get(f"{API}/openapi.json").json()
    body = spec["paths"][f"{API}/projects/{{project_id}}/inputs"]["post"]["requestBody"]
    variants = body["content"]["application/json"]["schema"]["oneOf"]
    assert [sorted(v["properties"]) for v in variants] == [["paths"], ["references_text"]]
    form = body["content"]["multipart/form-data"]["schema"]["properties"]
    assert set(form) == {"files", "references_text"}
    assert ".txt" in form["files"]["description"] and ".docx" in form["files"]["description"]


# --------------------------------------------------------------- edge cases


@pytest.mark.parametrize(
    "extra",
    [
        "Knuth, D. E. (1984). \\emph{The TeXbook}. Addison-Wesley.",
        "@NatGeo (National Geographic). (2020, January 12). Photo of the day [Tweet]. Twitter.",
        "Adobe (2008). Document management: Portable document format %PDF-1.7 (ISO 32000-1).",
        "@article{key, title={T}} (a citation key quoted in a reference)",
    ],
)
def test_a_pasted_list_is_never_read_as_another_format(api: ApiWorld, extra: str) -> None:
    pid = _project(api, "sniff")
    items = _items(
        api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": extra + "\n" + LIST})
    )
    assert [(i["path"], i["format"], i["role"]) for i in items] == [
        (PASTED_FILE_NAME, "reflist", "bibliography")
    ]


def test_a_refused_file_leaves_no_pasted_list_behind(api: ApiWorld) -> None:
    pid = _project(api, "partial")
    refused = api.client.post(
        f"{API}/projects/{pid}/inputs",
        data={"references_text": LIST},
        files=[("files", ("refs.bib", b"\x00\x01binary-not-a-bib"))],
    )
    assert refused.status_code == 422, refused.text
    root = api.services.registry.root(pid)
    assert not (root / PASTED_FILE_NAME).exists()
    assert api.client.get(f"{API}/projects/{pid}/inputs").json()["items"] == []
    # another list is then accepted: nothing of the refused one is left
    other = "\n".join(reversed(APA)) + "\n"
    assert _items(api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": other}))


def test_a_conflicting_paste_with_files_writes_no_file(api: ApiWorld) -> None:
    pid = _project(api, "conflict")
    _items(api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": LIST}))
    refused = api.client.post(
        f"{API}/projects/{pid}/inputs",
        data={"references_text": "\n".join(reversed(APA)) + "\n"},
        files=[("files", ("other.bib", b"@article{a, title={T}, author={A}, year={2019}}\n"))],
    )
    assert refused.status_code == 422 and "another pasted reference list" in refused.text
    paths = [i["path"] for i in api.client.get(f"{API}/projects/{pid}/inputs").json()["items"]]
    assert paths == [PASTED_FILE_NAME]
    assert not (api.services.registry.root(pid) / "uploads").exists()


def test_a_long_json_paste_gets_the_list_limit_not_the_body_limit(api: ApiWorld) -> None:
    pid = _project(api, "long")
    text = ("Ünïcödé reference text, " * 20 + "\n") * 6000  # about 3 MB of UTF-8, over the 2 MiB body limit
    refused = api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": text})
    assert refused.status_code == 422, refused.text[:200]
    assert "characters; at most" in refused.json()["detail"]


def test_reflist_style_is_a_run_option(api: ApiWorld) -> None:
    pid = _project(api, "style")
    _items(api.client.post(f"{API}/projects/{pid}/inputs", json={"references_text": LIST}))
    started = api.client.post(f"{API}/projects/{pid}/runs", json={"mode": "offline", "reflist_style": "apa"})
    assert started.status_code in (201, 202), started.text
    rid = started.json()["run_id"]
    api.services.worker.wait(rid, timeout_s=600)
    report = api.services.runs.report(rid)
    style = next(d for d in report.result.diagnostics if d.code == "reflist.style")
    assert style.args["style"] == "apa" and style.args["source"] == "read as"
    clash = api.client.post(
        f"{API}/projects/{pid}/runs",
        json={"mode": "offline", "reflist_style": "apa", "overrides": ["input.reflist_style=ieee"]},
    )
    assert clash.status_code == 400 and "different styles" in clash.text
    schema = api.client.get(f"{API}/openapi.json").text
    assert "reflist_style" in schema
