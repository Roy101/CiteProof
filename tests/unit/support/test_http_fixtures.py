"""Tests of the recorded-fixture format, loader, writer and strict transport."""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path, PurePath, PureWindowsPath

import pytest

from citeproof.model import Outcome, UnavailableReason, sha256_hex
from citeproof.providers.transport import (
    FIXTURE_TIME,
    Credential,
    HttpResponse,
    MemoTransport,
    TransportError,
)
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder
from citeproof.snapshot.replay import ReplayTransport
from tests.support.factories import T0, make_doi_query, make_request, make_response
from tests.support.http_fixtures import (
    REQUIRED_KINDS,
    FixtureFormatError,
    FixtureMismatch,
    FixtureNote,
    StrictFixtureTransport,
    body_file_name,
    build_transport,
    find_secrets,
    load_case,
    load_cases,
    redact_secrets,
    write_case,
)
from tests.test_review_contracts import DOIS, _fixtures, _req, _run

HERE = Path(__file__).parent
REVIEW = HERE / "fixtures" / "review_contracts"
CROSSREF = HERE / "fixtures" / "http" / "crossref"


def _note(**kw: object) -> FixtureNote:
    fields: dict[str, object] = {
        "kind": "found",
        "expect": (Outcome.FOUND,),
        "synthetic": True,
        "recorded": "2026-12-11",
        "text": "unit test",
    }
    fields.update(kw)
    return FixtureNote(**fields)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- acceptance
def test_fixture_directory_reproduces_review_contract_fixtures() -> None:
    """Acceptance: the timeout and 503-then-200 cases, loaded from disk, behave exactly
    like the in-memory fixtures of tests/test_review_contracts.py (live and replayed)."""
    cases = load_cases(REVIEW)
    assert [c.name for c in cases] == ["flaky", "gone", "ok", "timeout"]
    from_disk = build_transport(cases)

    snap_disk, snap_mem = SnapshotBuilder(), SnapshotBuilder()
    live_disk = _run(MemoTransport(RecordingTransport(from_disk, snap_disk)), DOIS)
    live_mem = _run(MemoTransport(RecordingTransport(_fixtures(), snap_mem)), DOIS)
    assert live_disk == live_mem
    replayed = _run(MemoTransport(ReplayTransport(snap_disk, strict=True)), DOIS)
    assert replayed == live_disk

    timeout = snap_disk.exchange(_req("10.1234/timeout").fingerprint())
    assert timeout is not None and timeout.transport_error is UnavailableReason.TIMEOUT
    flaky = snap_disk.exchange(_req("10.1234/flaky").fingerprint())
    assert flaky is not None and flaky.status == 503  # one outcome per fingerprint per run
    m_disk = snap_disk.manifest("2026-12-11", tool_version="t", created_at=T0)
    m_mem = snap_mem.manifest("2026-12-11", tool_version="t", created_at=T0)
    assert m_disk.snapshot_id == m_mem.snapshot_id


def test_sequence_answers_are_consumed_in_order_and_last_repeats() -> None:
    t = build_transport(load_cases(REVIEW))
    req = _req("10.1234/flaky")
    assert [t.send(req).status for _ in range(3)] == [503, 200, 200]
    with pytest.raises(TransportError) as info:
        t.send(_req("10.1234/timeout"))
    assert info.value.reason is UnavailableReason.TIMEOUT
    assert t.calls == [req.fingerprint()] * 3 + [_req("10.1234/timeout").fingerprint()]
    assert t.unused() == tuple(sorted([_req("10.1234/gone").fingerprint(), _req("10.1234/ok").fingerprint()]))


def test_loaded_answers_equal_in_memory_fixtures() -> None:
    mem = _fixtures()
    for case in load_cases(REVIEW):
        (ex,) = case.exchanges
        assert list(ex.answers) == mem._fixtures[ex.fingerprint]


# --------------------------------------------------------------------------- round trip
def test_write_load_round_trip(tmp_path: Path) -> None:
    req = make_request(
        params=(("rows", "5"), ("select", "DOI")),
        credentials=(Credential(slot="contact_email", placement="query", name="mailto"),),
    )
    r1 = make_response(req, 503, b"<html>busy</html>", "text/html")
    r2 = make_response(req, 200, b'{"message":{"DOI":"x"}}', retrieved_at=FIXTURE_TIME.replace(year=2026))
    files = write_case(tmp_path / "c", [(req, [r1, r2, UnavailableReason.TIMEOUT])], _note())
    assert [f.name for f in files] == ["NOTE.md", "body-2.json", "body.html", "request.json", "response.json"]
    case = load_case(tmp_path / "c")
    (ex,) = case.exchanges
    assert ex.recorded.request == req
    assert ex.answers == (r1, r2, UnavailableReason.TIMEOUT)
    assert case.note == _note()
    assert case.call == "lookup_by_id" and case.queries == req.queries
    # bytes on disk are deterministic: writing again gives identical files
    write_case(tmp_path / "d", [(req, [r1, r2, UnavailableReason.TIMEOUT])], _note())
    for f in files:
        assert f.read_bytes() == (tmp_path / "d" / f.name).read_bytes()


def test_post_body_and_multi_exchange_round_trip(tmp_path: Path) -> None:
    post = make_request(method="POST", body=b'{"ids":["DOI:10.1234/a"]}', url="https://api.example.org/batch")
    get = make_request(doi="10.1234/b")
    write_case(
        tmp_path / "m",
        [(post, [make_response(post)]), (get, [TransportError(UnavailableReason.NETWORK_ERROR)])],
        _note(kind="two_step", expect=(Outcome.UNAVAILABLE,), reason=(UnavailableReason.NETWORK_ERROR,)),
    )
    assert sorted(p.name for p in (tmp_path / "m").iterdir()) == ["01", "02", "NOTE.md"]
    assert (tmp_path / "m" / "01" / "request-body.bin").read_bytes() == post.body
    case = load_case(tmp_path / "m")
    assert [e.recorded.request for e in case.exchanges] == [post, get]
    assert case.exchanges[1].answers == (UnavailableReason.NETWORK_ERROR,)


def test_write_refuses_to_clobber(tmp_path: Path) -> None:
    req = make_request()
    write_case(tmp_path / "c", [(req, [make_response(req)])], _note())
    with pytest.raises(FileExistsError):
        write_case(tmp_path / "c", [(req, [make_response(req)])], _note())
    write_case(
        tmp_path / "c",
        [(req, [UnavailableReason.TIMEOUT])],
        _note(expect=(Outcome.UNAVAILABLE,), reason=(UnavailableReason.TIMEOUT,), kind="timeout"),
        overwrite=True,
    )
    assert sorted(p.name for p in (tmp_path / "c").iterdir()) == ["NOTE.md", "request.json", "response.json"]


@pytest.mark.parametrize(
    ("ctype", "index", "name"),
    [
        ("application/json; charset=utf-8", 0, "body.json"),
        ("application/vnd.api+json", 1, "body-2.json"),
        ("application/atom+xml", 0, "body.xml"),
        ("text/xml", 0, "body.xml"),
        ("text/html", 0, "body.html"),
        ("text/plain", 2, "body-3.txt"),
        (None, 0, "body.bin"),
    ],
)
def test_body_file_names(ctype: str | None, index: int, name: str) -> None:
    assert body_file_name(ctype, index) == name


# --------------------------------------------------------------------------- strictness
def _copy_case(tmp_path: Path, name: str = "found") -> Path:
    dst = tmp_path / name
    shutil.copytree(CROSSREF / name, dst)
    return dst


def _edit_json(path: Path, **changes: object) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    ("file", "changes", "match"),
    [
        ("request.json", {"url": "https://api.crossref.org/works/10.1/other"}, "edited inconsistently"),
        ("request.json", {"sanitized_url": "https://x.org/"}, "sanitized_url"),
        ("request.json", {"surprise": 1}, "unknown keys"),
        ("request.json", {"body_sha256": "a" * 64}, "body_sha256 without body_file"),
        ("request.json", {"headers": [["user-agent", "x"]]}, "invalid request"),
        ("response.json", {"body_file": "nope.json"}, "missing"),
        ("response.json", {"headers": [["set-cookie", "x"]]}, "allow-listed"),
        ("response.json", {"retrieved_at": "2026-12-11T10:00:00"}, "time zone"),
        ("response.json", {"retrieved_at": 5}, "ISO 8601"),
        ("response.json", {"extra": 1}, "expected status"),
    ],
)
def test_inconsistent_files_are_rejected(
    tmp_path: Path, file: str, changes: dict[str, object], match: str
) -> None:
    case_dir = _copy_case(tmp_path)
    _edit_json(case_dir / file, **changes)
    with pytest.raises(FixtureFormatError, match=match):
        load_case(case_dir)


def test_other_malformed_cases(tmp_path: Path) -> None:
    with pytest.raises(FixtureFormatError, match="not a directory"):
        load_case(tmp_path / "absent")
    case_dir = _copy_case(tmp_path)
    (case_dir / "response.json").write_text("[]", encoding="utf-8")
    with pytest.raises(FixtureFormatError, match="no answers"):
        load_case(case_dir)
    (case_dir / "response.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(FixtureFormatError, match="invalid JSON"):
        load_case(case_dir)
    (case_dir / "response.json").write_text('{"transport_error": "nap"}', encoding="utf-8")
    with pytest.raises(FixtureFormatError, match="unknown transport_error"):
        load_case(case_dir)
    (case_dir / "response.json").write_text('{"transport_error": "timeout", "status": 1}', encoding="utf-8")
    with pytest.raises(FixtureFormatError, match="no other keys"):
        load_case(case_dir)
    (case_dir / "NOTE.md").unlink()
    with pytest.raises(FixtureFormatError, match=r"NOTE\.md: missing"):
        load_case(case_dir)
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "NOTE.md").write_text(_note().render(), encoding="utf-8")
    with pytest.raises(FixtureFormatError, match="numbered exchange"):
        load_case(empty)
    with pytest.raises(FixtureFormatError, match="does not exist"):
        load_cases(tmp_path / "nothing")


def test_load_cases_skips_private_dirs(tmp_path: Path) -> None:
    root = tmp_path / "crossref"
    shutil.copytree(CROSSREF, root)
    (root / "_drafts").mkdir()
    (root / ".hidden").mkdir()
    assert [c.name for c in load_cases(root)] == sorted(p.name for p in CROSSREF.iterdir() if p.is_dir())


def _windows_path_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make paths sort the way Windows paths do: case-insensitively."""

    def lt(self: PurePath, other: PurePath) -> bool:
        return str(self).casefold() < str(other).casefold()

    monkeypatch.setattr(PurePath, "__lt__", lt)


def test_written_files_have_lf_endings_whatever_the_platform_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fixture files are compared byte for byte, so Windows text mode must not add CR."""
    original = Path.write_text

    def crlf_write_text(self: Path, data: str, *args: object, **kwargs: object) -> int:
        kwargs["newline"] = "\r\n"  # what text mode does on Windows
        return original(self, data, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "write_text", crlf_write_text)
    req = make_request()
    files = write_case(
        tmp_path / "c", [(req, [make_response(req, 200, b"{}")])], _note(text="line one\nline two")
    )
    for f in files:
        assert b"\r" not in f.read_bytes(), f.name
    assert (tmp_path / "c" / "NOTE.md").read_bytes().count(b"\n") > 1


def test_written_and_loaded_order_does_not_depend_on_path_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _windows_path_order(monkeypatch)
    req = make_request()
    r1 = make_response(req, 503, b"<html>busy</html>", "text/html")
    r2 = make_response(req, 200, b"{}")
    files = write_case(tmp_path / "c", [(req, [r1, r2])], _note())
    assert [f.name for f in files] == ["NOTE.md", "body-2.json", "body.html", "request.json", "response.json"]
    root = tmp_path / "crossref"
    for name in ("ok", "Gone"):
        shutil.copytree(REVIEW / name.lower(), root / name)
    assert [c.name for c in load_cases(root)] == ["Gone", "ok"]


def test_mismatch_message_names_the_fixture_with_forward_slashes() -> None:
    (ok,) = load_case(REVIEW / "ok").exchanges
    windows = dataclasses.replace(ok, directory=PureWindowsPath(r"C:\fx\review_contracts\ok"))
    other = make_request(url="https://api.crossref.org/works/10.1234/ok", headers=(("accept", "text/xml"),))
    with pytest.raises(FixtureMismatch) as info:
        StrictFixtureTransport([windows]).send(other)  # type: ignore[list-item]
    assert "closest recorded request (C:/fx/review_contracts/ok):" in str(info.value)


def test_strict_transport_fails_loudly_with_closest_request() -> None:
    t = build_transport(load_cases(REVIEW))
    other = make_request(url="https://api.crossref.org/works/10.1234/ok", headers=(("accept", "text/xml"),))
    with pytest.raises(FixtureMismatch) as info:
        t.send(other)
    msg = str(info.value)
    assert "closest recorded request" in msg and "review_contracts/ok" in msg
    assert "headers: sent [('accept', 'text/xml')] != recorded []" in msg
    assert isinstance(info.value, AssertionError) and not isinstance(info.value, TransportError)
    with pytest.raises(FixtureMismatch, match="no fixtures"):
        StrictFixtureTransport(()).send(other)


def test_conflicting_answers_for_one_fingerprint_are_rejected(tmp_path: Path) -> None:
    a = load_case(CROSSREF / "found")
    b = load_case(CROSSREF / "timeout")
    with pytest.raises(FixtureFormatError, match="different answers"):
        build_transport([a, b])
    assert build_transport([a, a]).unused() == (a.exchanges[0].fingerprint,)


def test_retrieved_at_override() -> None:
    case = load_case(CROSSREF / "found")
    when = T0.replace(year=2001)
    resp = case.transport(retrieved_at=when).send(case.exchanges[0].recorded.request)
    assert resp.retrieved_at == when


# --------------------------------------------------------------------------- notes
def test_note_parse_and_render_round_trip() -> None:
    note = FixtureNote(
        kind="not_found",
        expect=(Outcome.NOT_FOUND,),
        not_found_rule="crossref.404_text_plain@1",
        synthetic=False,
        recorded="2026-12-11",
        call="lookup_by_id",
        source="live",
        redacted=True,
        text="Prose.\n\nMore prose.",
    )
    assert FixtureNote.parse(note.render()) == note


def test_note_batch_expectations() -> None:
    note = FixtureNote.parse(
        "kind: batch\nexpect: found,unavailable,not_found\nreason: rate_limited\n"
        "not_found_rule: doi_ra.does_not_exist@1\nsynthetic: false\nrecorded: 2026-12-11\n"
    )
    assert [note.expected_outcome(i) for i in range(3)] == [
        Outcome.FOUND,
        Outcome.UNAVAILABLE,
        Outcome.NOT_FOUND,
    ]
    assert note.expected_reason(0) is None and note.expected_reason(1) is UnavailableReason.RATE_LIMITED


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("kind: found\nexpect: found\nsynthetic: false\n", "missing header keys"),
        ("kind: found\nbogus: 1\n", "not a known"),
        ("kind: found\nkind: found\n", "duplicate"),
        ("kind: found\nexpect: maybe\nsynthetic: false\nrecorded: x\n", "maybe"),
        ("kind: found\nexpect: found\nsynthetic: yes\nrecorded: x\n", "true or false"),
        ("kind: found\nexpect: found\nsynthetic: false\nrecorded: x\ncall: fetch\n", "call must be"),
        ("kind: timeout\nexpect: found\nsynthetic: false\nrecorded: x\n", "must expect 'unavailable'"),
        ("kind: x\nexpect: not_found\nsynthetic: false\nrecorded: x\n", "not_found_rule"),
        ("kind: x\nexpect: unavailable\nsynthetic: false\nrecorded: x\n", "needs reason"),
        ("kind: Bad-Kind\nexpect: found\nsynthetic: false\nrecorded: x\n", "snake_case"),
    ],
)
def test_note_errors(text: str, match: str) -> None:
    with pytest.raises(FixtureFormatError, match=match):
        FixtureNote.parse(text)


def test_required_kinds_table() -> None:
    assert set(REQUIRED_KINDS) == {
        "found", "not_found", "rate_limited", "server_error", "timeout", "anti_bot", "schema_drift",
    }  # fmt: skip


# --------------------------------------------------------------------------- secrets
def test_secret_detection_and_redaction() -> None:
    secret, email = "s3cr3t-key-value", "someone@example.org"
    body = f'{{"mailto":"{email}","q":"someone%40example.org","k":"{secret}"}}'.encode()
    assert find_secrets(body, [secret, email, ""]) == ("s3***", "so***")
    clean, changed = redact_secrets(body, [secret, email])
    assert changed and find_secrets(clean, [secret, email]) == ()
    assert clean.count(b"REDACTED") == 3
    assert redact_secrets(b"nothing here", [secret]) == (b"nothing here", False)


def test_fixture_requests_carry_no_secrets() -> None:
    """Credentials are slots: a recorded request never contains a value, only the slot name."""
    for root in (CROSSREF, REVIEW):
        for case in load_cases(root):
            for ex in case.exchanges:
                data = (ex.directory / "request.json").read_bytes()
                assert b"mailto=" not in data and b"api_key=" not in data
                assert ex.recorded.request.queries[0] == make_doi_query(
                    "crossref",
                    ex.recorded.request.queries[0].identifier.value,  # type: ignore[union-attr]
                )


def test_response_body_hash_matches_file() -> None:
    case = load_case(CROSSREF / "found")
    (ans,) = case.exchanges[0].answers
    assert isinstance(ans, HttpResponse)
    assert ans.body_sha256() == sha256_hex((case.path / "body.json").read_bytes())
