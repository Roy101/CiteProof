"""The snapshots page (list, export, import) and the settings page (contact email, registries,
write-only API keys, offline mode, privacy). Settings go to the user configuration file the
loader reads; secrets are never sent back to the page."""

from __future__ import annotations

import io
import os
import stat
import tomllib
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from citeproof.config.loader import load_config
from citeproof.pipeline.service_impl import known_provider_names
from tests.e2e.api_review.helpers import API, ReviewWorld
from tests.e2e.web_core.helpers import web_world
from tests.e2e.web_more.helpers import (
    csrf_of,
    form_values,
    open_more_world,
    page,
    post_form,
    replace,
    text_of,
)
from tests.e2e.web_more.test_run_pages import assert_accessible_page

SECRET_KEY = "s2-key-0123456789-abcdefghij"  # noqa: S105 - a test value
SECRET_MAIL = "maintainer@example.org"  # noqa: S105 - a test value


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ReviewWorld]:
    with open_more_world(tmp_path_factory.mktemp("web-more-admin")) as w:
        yield w


def _config_path() -> Path:
    return Path(os.environ["XDG_CONFIG_HOME"]) / "citeproof" / "config.toml"


@pytest.fixture
def clean_config() -> Iterator[Path]:
    path = _config_path()
    path.unlink(missing_ok=True)
    yield path
    path.unlink(missing_ok=True)


# ----------------------------------------------------------------------------- snapshots
def test_snapshots_page_lists_the_stored_snapshots(world: ReviewWorld) -> None:
    text, checker = page(world.client, "/snapshots")
    assert_accessible_page("/snapshots", text, checker)
    assert world.snapshot_id[:12] in text
    assert f'href="/snapshots/{world.snapshot_id}/export"' in text
    assert "citeproof replay" in text


def test_export_is_deterministic_and_matches_the_api(world: ReviewWorld) -> None:
    first = world.client.get(f"/snapshots/{world.snapshot_id}/export")
    second = world.client.get(f"/snapshots/{world.snapshot_id[:12]}/export")
    api = world.client.get(f"{API}/snapshots/{world.snapshot_id}/export")
    assert first.status_code == second.status_code == api.status_code == 200
    assert first.content == second.content == api.content
    assert first.headers["content-type"] == "application/zip"
    assert first.headers["x-citeproof-snapshot-id"] == world.snapshot_id
    assert first.headers["content-disposition"].startswith("attachment; filename=")
    assert zipfile.is_zipfile(io.BytesIO(first.content))
    assert world.client.get(f"/snapshots/{'0' * 64}/export").status_code == 404


def test_import_round_trip_and_refusals(world: ReviewWorld) -> None:
    bundle = world.client.get(f"/snapshots/{world.snapshot_id}/export").content
    token = csrf_of(world.client, "/snapshots")
    files = {"bundle": ("paper.cpsnap", bundle, "application/zip")}
    response = world.client.post(
        "/snapshots/import", data={"csrf_token": token, "pin": "1"}, files=files, follow_redirects=False
    )
    assert response.status_code == 303, response.text[:2000]
    assert response.headers["location"] == "/snapshots?done=snapshot-imported"
    text, _ = page(world.client, "/snapshots?done=snapshot-imported")
    assert "Snapshot imported into the local evidence store." in text
    assert "<td>Pinned</td>" in text
    # a bundle whose member was changed is refused and nothing is stored
    broken = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(bundle)) as src, zipfile.ZipFile(broken, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if not info.filename.endswith("manifest.json") and data:
                data = data[:-1] + bytes([data[-1] ^ 1])
            dst.writestr(info, data)
    before = world.client.get(f"{API}/snapshots").json()["total"]
    response = world.client.post(
        "/snapshots/import",
        data={"csrf_token": token},
        files={"bundle": ("x.cpsnap", broken.getvalue(), "application/zip")},
    )
    assert response.status_code in (409, 422), response.status_code
    assert "The snapshot was not imported:" in response.text
    assert world.client.get(f"{API}/snapshots").json()["total"] == before
    response = world.client.post(
        "/snapshots/import", data={"csrf_token": token}, files={"bundle": ("x.cpsnap", b"not a zip", "x/y")}
    )
    assert response.status_code in (409, 422)
    response = world.client.post("/snapshots/import", files=files, follow_redirects=False)
    assert response.status_code == 403


def test_a_damaged_snapshot_record_is_listed_and_can_be_removed(world: ReviewWorld) -> None:
    """One stored record that fails validation (here an impossible as-of date written by an
    older version) must not take the whole page down: it is listed as damaged with a remove
    button, the REST listing marks it too, and only damaged records can be removed."""
    import sqlite3

    store = world.api.services.env.user_store
    assert store is not None
    damaged_id = "f" * 64
    conn = sqlite3.connect(store)
    try:
        row = conn.execute(
            "SELECT manifest_json, created_at FROM snapshots WHERE snapshot_id = ?", (world.snapshot_id,)
        ).fetchone()
        manifest = row[0].replace(world.snapshot_id, damaged_id)
        manifest = manifest.replace('"as_of_date":"', '"as_of_date":"2026-13-01","_x":"', 1)
        conn.execute(
            "INSERT INTO snapshots(snapshot_id, as_of_date, created_at, manifest_json, pinned) "
            "VALUES (?, ?, ?, ?, 0)",
            (damaged_id, "2026-13-01", row[1], manifest),
        )
        conn.commit()
    finally:
        conn.close()
    try:
        response = world.client.get("/snapshots")
        assert response.status_code == 200, response.text[:2000]
        assert "Damaged" in response.text
        assert world.snapshot_id[:12] in response.text  # the intact snapshots are still listed
        assert f'action="/snapshots/{damaged_id}/remove"' in response.text
        assert f'action="/snapshots/{world.snapshot_id}/remove"' not in response.text
        listed = world.client.get(f"{API}/snapshots?limit=500")
        assert listed.status_code == 200, listed.text
        flags = {item["snapshot_id"]: item["damaged"] for item in listed.json()["items"]}
        assert flags[damaged_id] is True and flags[world.snapshot_id] is False
        token = csrf_of(world.client, "/snapshots")
        refused = world.client.post(f"/snapshots/{world.snapshot_id}/remove", data={"csrf_token": token})
        assert refused.status_code == 400 and "is intact" in refused.text
        assert world.client.post(f"/snapshots/{damaged_id}/remove", data={"x": "1"}).status_code == 403
        done = world.client.post(
            f"/snapshots/{damaged_id}/remove", data={"csrf_token": token}, follow_redirects=False
        )
        assert done.status_code == 303 and done.headers["location"] == "/snapshots?done=snapshot-removed"
        after = world.client.get("/snapshots")
        assert after.status_code == 200 and "Damaged" not in after.text
        assert world.snapshot_id[:12] in after.text
    finally:
        conn = sqlite3.connect(store)
        conn.execute("DELETE FROM snapshots WHERE snapshot_id = ?", (damaged_id,))
        conn.commit()
        conn.close()


def test_an_import_over_the_upload_limit_is_refused(tmp_path: Path) -> None:
    from citeproof.api.app import ApiSettings

    settings = ApiSettings(workspace=tmp_path / "workspace", max_upload_bytes=1024)
    with web_world(tmp_path, settings=settings) as w:
        token = csrf_of(w.client, "/snapshots")
        response = w.client.post(
            "/snapshots/import",
            data={"csrf_token": token},
            files={"bundle": ("big.cpsnap", b"x" * 4096, "application/zip")},
        )
        assert response.status_code == 413
        assert "larger than the upload limit" in response.text


# ----------------------------------------------------------------------------- settings
def test_settings_page_explains_what_is_sent(world: ReviewWorld, clean_config: Path) -> None:
    text, checker = page(world.client, "/settings")
    assert_accessible_page("/settings", text, checker)
    plain = text_of(text)
    assert "What leaves this computer" in plain
    assert (
        "Manuscript text, abstracts, venues, file names and the raw reference text are never sent." in plain
    )
    for name in (
        "crossref",
        "datacite",
        "openalex",
        "dblp",
        "arxiv",
        "semanticscholar",
        "pubmed",
        "europepmc",
    ):
        assert f'<span class="mono">{name}</span>' in text, name
    assert str(clean_config) in text and "(created when you save)" in text
    # a dataset that was never downloaded is not shown as on, and says how to get it
    assert "Not downloaded" in plain and "citeproof data fetch retraction-watch" in plain
    assert "unstated (user-fetched" not in plain
    # identifier types that no registry looks up are not offered as choices
    for tag, attrs in checker.tags:
        if tag == "input" and attrs.get("name") == "identifier_types" and attrs.get("type") == "checkbox":
            assert attrs.get("value") not in ("isbn", "issn"), attrs
    # key fields are password fields with nothing filled in
    for tag, attrs in checker.tags:
        if tag == "input" and str(attrs.get("name", "")).startswith("key-"):
            assert attrs.get("type") == "password" and "value" not in attrs


def test_save_settings_writes_the_user_config(world: ReviewWorld, clean_config: Path) -> None:
    text, _ = page(world.client, "/settings")
    values = form_values(text, "/settings")
    assert ("enabled-dblp", "1") in values and ("identifier_types", "isbn") in values
    values = replace(values, "contact_email", SECRET_MAIL)
    values = replace(values, "key-semanticscholar", SECRET_KEY)
    values = replace(values, "enabled-dblp")
    values = [(n, v) for n, v in values if (n, v) != ("identifier_types", "isbn")]
    values = replace(values, "offline", "1")
    response = post_form(world.client, "/settings", values)
    assert response.status_code == 303, response.text[:3000]
    assert response.headers["location"] == "/settings?done=settings-saved"
    # the file holds the secrets, readable by the owner only, and the loader accepts it
    assert os.name == "nt" or stat.S_IMODE(clean_config.stat().st_mode) == 0o600
    data = tomllib.loads(clean_config.read_text(encoding="utf-8"))
    assert data["network"] == {"mode": "offline", "contact_email": SECRET_MAIL}
    assert data["providers"]["semanticscholar"] == {"api_key": SECRET_KEY}
    assert data["providers"]["dblp"] == {"enabled": False}
    assert "isbn" not in data["privacy"]["allowed_identifier_types"]
    config = load_config(
        project_root=clean_config.parent,
        known_providers=known_provider_names(world.api.services.env.plugins),
        user_file=str(clean_config),
        project_file=None,
        env={},
    ).config
    assert config.network.contact_email is not None
    assert config.network.contact_email.get_secret_value() == SECRET_MAIL
    assert config.providers["dblp"].enabled is False
    # the page shows that they are set, never what they are
    text, _ = page(world.client, "/settings?done=settings-saved")
    assert "Settings saved." in text
    assert SECRET_KEY not in text and SECRET_MAIL not in text
    assert 'id="offline" name="offline" type="checkbox" value="1" checked' in text
    assert 'id="enabled-dblp" name="enabled-dblp" type="checkbox" value="1">' in text
    assert 'name="clear-key-semanticscholar"' in text and 'name="clear_contact_email"' in text
    # saving again unchanged keeps the secrets; removing them takes them out of the file
    again = form_values(text, "/settings")
    assert all(v != SECRET_KEY for _, v in again)
    assert post_form(world.client, "/settings", again).status_code == 303
    assert tomllib.loads(clean_config.read_text(encoding="utf-8"))["providers"]["semanticscholar"] == {
        "api_key": SECRET_KEY
    }
    cleared = replace(again, "clear-key-semanticscholar", "1")
    cleared = replace(cleared, "clear_contact_email", "1")
    assert post_form(world.client, "/settings", cleared).status_code == 303
    raw = clean_config.read_text(encoding="utf-8")
    assert SECRET_KEY not in raw and SECRET_MAIL not in raw


def test_offline_by_default_pre_checks_the_check_forms(world: ReviewWorld, clean_config: Path) -> None:
    """The New check and Run the check again forms start offline when the user chose so; the
    box can still be cleared for one check."""
    new_box = 'id="new-offline" name="offline" type="checkbox" value="1"'
    again_box = 'id="again-offline" name="offline" type="checkbox" value="1"'
    text, _ = page(world.client, "/")
    assert new_box + " aria-describedby" in text
    text, _ = page(world.client, "/settings")
    response = post_form(world.client, "/settings", replace(form_values(text, "/settings"), "offline", "1"))
    assert response.status_code == 303, response.text[:3000]
    text, _ = page(world.client, "/")
    assert new_box + " checked" in text
    text, _ = page(world.client, f"/projects/{world.paper}")
    assert again_box + " checked" in text
    clean_config.unlink()
    text, _ = page(world.client, f"/projects/{world.paper}")
    assert again_box + " aria-describedby" in text


def test_invalid_settings_are_refused_and_nothing_is_written(world: ReviewWorld, clean_config: Path) -> None:
    text, _ = page(world.client, "/settings")
    values = form_values(text, "/settings")
    bad = replace(values, "contact_email", "not an address")
    response = post_form(world.client, "/settings", bad)
    assert response.status_code == 400
    assert "The settings were not saved:" in response.text
    assert "The fields with a problem are marked below." in response.text
    assert text_of(response.text).count("The settings were not saved") == 1
    assert 'aria-invalid="true"' in response.text and "not an address" not in response.text
    bad_key = replace(values, "key-semanticscholar", "bad\x01key")
    assert post_form(world.client, "/settings", bad_key).status_code == 400
    bad_type = replace(values, "identifier_types", "doi", "telephone")
    assert post_form(world.client, "/settings", bad_type).status_code == 400
    assert not clean_config.exists()
    assert post_form(world.client, "/settings", [("offline", "1")]).status_code == 403
    assert not clean_config.exists()


def test_comments_are_kept_and_unsafe_layouts_refused(world: ReviewWorld, clean_config: Path) -> None:
    clean_config.parent.mkdir(parents=True, exist_ok=True)
    original = "# my settings\n[cache]\n# a shorter life\nttl_days = 3 # days\n"
    clean_config.write_text(original, encoding="utf-8")
    os.chmod(clean_config, 0o644)
    text, _ = page(world.client, "/settings")
    values = replace(form_values(text, "/settings"), "offline", "1")
    assert post_form(world.client, "/settings", values).status_code == 303
    written = clean_config.read_text(encoding="utf-8")
    assert written.startswith(original)
    assert tomllib.loads(written) == {"cache": {"ttl_days": 3}, "network": {"mode": "offline"}}
    assert (
        os.name == "nt" or stat.S_IMODE(clean_config.stat().st_mode) == 0o644
    )  # no secret: the mode is kept
    # an inline table cannot be edited line by line: the page says so and changes nothing
    inline = "providers = { dblp = { enabled = true } }\n"
    clean_config.write_text(inline, encoding="utf-8")
    text, _ = page(world.client, "/settings")
    values = replace(form_values(text, "/settings"), "enabled-dblp")
    response = post_form(world.client, "/settings", values)
    assert response.status_code == 400 and "edit it by hand" in response.text
    assert clean_config.read_text(encoding="utf-8") == inline
    # a broken file is reported and saving is disabled until it is corrected
    clean_config.write_text("[network\n", encoding="utf-8")
    text, _ = page(world.client, "/settings")
    assert "The configuration file cannot be used:" in text
    assert '<button type="submit" class="primary" disabled>Save settings</button>' in text


def test_environment_values_take_precedence_and_are_named(
    world: ReviewWorld, clean_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CITEPROOF_CONTACT_EMAIL", "env@example.org")
    monkeypatch.setenv("CITEPROOF_SEMANTICSCHOLAR_API_KEY", "env-secret-key")
    text, _ = page(world.client, "/settings")
    assert "CITEPROOF_CONTACT_EMAIL" in text and "takes precedence" in text
    assert "CITEPROOF_SEMANTICSCHOLAR_API_KEY" in text
    assert "env@example.org" not in text and "env-secret-key" not in text
