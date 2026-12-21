"""scripts/record_fixtures.py: refusal without CITEPROOF_LIVE, spec parsing, recording through the
transport stack (over an httpx MockTransport), synthetic derivation, sanitizing, pacing."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import textwrap
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from citeproof.model import Outcome, ProviderRole, UnavailableReason
from citeproof.providers.registry import ProviderEntry
from citeproof.providers.transport import Credential, HttpResponse, TransportError
from tests.support.factories import make_request
from tests.support.http_fixtures import load_case, load_cases
from tests.unit.support.mini_provider import MiniCrossref

ROOT = Path(__file__).resolve().parents[3]
CROSSREF = Path(__file__).parent / "fixtures" / "http" / "crossref"
FOUND_BODY = (CROSSREF / "found" / "body.json").read_bytes()


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "record_fixtures_under_test", ROOT / "scripts" / "record_fixtures.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


rf = _load_script()


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("CITEPROOF_LIVE", "CITEPROOF_CONTACT_EMAIL", "CITEPROOF_CROSSREF_API_KEY"):
        monkeypatch.delenv(var, raising=False)


Handler = Callable[[httpx.Request], httpx.Response]


@dataclass
class MockHttp:
    """Requests the recorder sent, and the handler answering them."""

    seen: list[httpx.Request] = field(default_factory=list)
    handler: Handler | None = None

    def __bool__(self) -> bool:
        return bool(self.seen)

    def __len__(self) -> int:
        return len(self.seen)

    def __getitem__(self, i: int) -> httpx.Request:
        return self.seen[i]

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return self.handler(request) if self.handler is not None else httpx.Response(500)


@pytest.fixture
def mock_http(monkeypatch: pytest.MonkeyPatch) -> MockHttp:
    """Route the recorder's live client through an httpx MockTransport."""
    mock = MockHttp()

    def make_client() -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(mock.answer), follow_redirects=False)

    monkeypatch.setattr(rf, "make_client", make_client)
    monkeypatch.setattr(rf.time, "sleep", lambda s: None)
    return mock


def _spec(tmp_path: Path, body: str, output: Path | None = None) -> Path:
    out = output or tmp_path / "out"
    path = tmp_path / "spec.toml"
    # TOML basic strings treat backslashes as escapes, so Windows paths are written with "/".
    path.write_text(
        f'provider = "crossref"\noutput = "{out.as_posix()}"\nmin_interval_ms = 0\n' + textwrap.dedent(body),
        encoding="utf-8",
    )
    return path


RAW_FOUND = """
[[case]]
name = "found"
kind = "found"
expect = "found"
note = "recorded through the mock"
[case.request]
url = "https://api.crossref.org/works/10.1145/362384.362685"
headers = [["accept", "application/json"]]
queries = [{ mode = "identifier_lookup", identifier = { type = "doi", value = "10.1145/362384.362685" } }]
"""


def _json_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "application/json", "set-cookie": "id=1", "x-rate-limit-limit": "5"},
        content=FOUND_BODY,
    )


# --------------------------------------------------------------------------- gating
def test_refuses_live_cases_without_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mock_http: MockHttp
) -> None:
    spec = _spec(tmp_path, RAW_FOUND)
    assert rf.main([str(spec)]) == 2
    assert "set CITEPROOF_LIVE=1" in capsys.readouterr().err
    assert not mock_http and not (tmp_path / "out").exists()


def test_dry_run_sends_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], mock_http: MockHttp
) -> None:
    assert rf.main([str(_spec(tmp_path, RAW_FOUND)), "--dry-run"]) == 0
    assert "found" in capsys.readouterr().out and not mock_http


# --------------------------------------------------------------------------- recording
def test_raw_case_recorded_through_stack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mock_http: MockHttp
) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    mock_http.handler = _json_response
    assert rf.main([str(_spec(tmp_path, RAW_FOUND))]) == 0
    (sent,) = mock_http.seen
    assert sent.headers["user-agent"] == "CiteProof/0.2 (+https://citeproof.palashroy.me/)"
    assert "@" not in sent.headers["user-agent"] and "mailto" not in str(sent.url)
    case = load_case(tmp_path / "out" / "found")
    (ans,) = case.exchanges[0].answers
    assert isinstance(ans, HttpResponse)
    assert ans.headers == (
        ("content-type", "application/json"),
        ("x-rate-limit-limit", "5"),
    )  # set-cookie dropped
    assert ans.body == FOUND_BODY
    assert case.note.expect == (Outcome.FOUND,) and not case.note.synthetic
    assert "via scripts/record_fixtures.py" in case.note.source
    out = capsys.readouterr().out
    assert (
        "HTTP 200 application/json" in out
        and "GET https://api.crossref.org/works/10.1145/362384.362685" in out
    )


def test_transport_errors_are_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_http: MockHttp
) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", "1")

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    mock_http.handler = boom
    body = RAW_FOUND.replace(
        'kind = "found"\nexpect = "found"', 'kind = "timeout"\nexpect = "unavailable"\nreason = "timeout"'
    )
    assert rf.main([str(_spec(tmp_path, body))]) == 0
    case = load_case(tmp_path / "out" / "found")
    assert case.exchanges[0].answers == (UnavailableReason.TIMEOUT,)


def test_secrets_are_redacted_from_bodies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_http: MockHttp
) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    monkeypatch.setenv("CITEPROOF_CONTACT_EMAIL", "someone@example.org")
    mock_http.handler = lambda r: httpx.Response(
        200, headers={"content-type": "application/json"}, content=b'{"echo":"someone@example.org"}'
    )
    assert rf.main([str(_spec(tmp_path, RAW_FOUND))]) == 0
    case = load_case(tmp_path / "out" / "found")
    assert case.note.redacted
    assert (case.path / "body.json").read_bytes() == b'{"echo":"REDACTED"}'


def test_secret_in_written_files_aborts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mock_http: MockHttp
) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    monkeypatch.setenv("CITEPROOF_CROSSREF_API_KEY", "362384.362685")  # occurs in the request URL
    mock_http.handler = _json_response
    assert rf.main([str(_spec(tmp_path, RAW_FOUND))]) == 2
    assert "contains configured secrets" in capsys.readouterr().err
    assert not (tmp_path / "out" / "found").exists()


def test_existing_case_needs_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_http: MockHttp
) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    mock_http.handler = _json_response
    spec = str(_spec(tmp_path, RAW_FOUND))
    assert rf.main([spec]) == 0
    assert rf.main([spec]) == 2
    assert rf.main([spec, "--overwrite"]) == 0
    assert len(mock_http) == 2


def test_synthetic_cases_are_offline_and_derived(tmp_path: Path, mock_http: MockHttp) -> None:
    out = tmp_path / "out"
    shutil.copytree(CROSSREF / "found", out / "found")
    spec = _spec(
        tmp_path,
        """
        [[case]]
        name = "rate_limited"
        kind = "rate_limited"
        expect = "unavailable"
        reason = "rate_limited"
        derive_from = "found"
        answers = [{ status = 429, headers = [["Retry-After", "5"], ["Set-Cookie", "x"]], body = "" }]

        [[case]]
        name = "flaky"
        kind = "server_error_then_ok"
        expect = "unavailable"
        reason = "server_error"
        derive_from = "found"
        answers = [{ transport_error = "timeout" }, { status = 200, headers = [["content-type", "application/json"]], body_path = "BODY" }]
        """.replace("BODY", (CROSSREF / "found" / "body.json").relative_to(ROOT).as_posix()),
        output=out,
    )
    assert rf.main([str(spec)]) == 0  # no CITEPROOF_LIVE needed: nothing is sent
    assert not mock_http
    rl = load_case(out / "rate_limited")
    assert rl.note.synthetic and rl.note.source == "synthetic, derived from case found"
    assert rl.exchanges[0].fingerprint == load_case(out / "found").exchanges[0].fingerprint
    (ans,) = rl.exchanges[0].answers
    assert isinstance(ans, HttpResponse) and ans.headers == (("retry-after", "5"),)
    flaky = load_case(out / "flaky")
    assert flaky.exchanges[0].answers[0] is UnavailableReason.TIMEOUT
    assert {c.name for c in load_cases(out)} == {"found", "rate_limited", "flaky"}


# --------------------------------------------------------------------------- provider mode
@pytest.fixture
def mini_provider_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    pkg = tmp_path / "modroot"
    pkg.mkdir()
    (pkg / "cp_mini_provider.py").write_text(
        '"""Mini provider for recorder tests."""\n'
        "from tests.unit.support.mini_provider import MiniCrossref\n\n\n"
        "class Mini(MiniCrossref):\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(pkg))
    entry = ProviderEntry(
        name="crossref",
        module="cp_mini_provider",
        role=ProviderRole.ID_REGISTRY,
        phase="1.0",
        default_enabled=True,
    )
    monkeypatch.setattr(rf, "BUILTIN_PROVIDERS", (entry,))
    yield "cp_mini_provider"
    sys.modules.pop("cp_mini_provider", None)


def test_provider_mode_records_the_providers_own_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_http: MockHttp, mini_provider_module: str
) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    mock_http.handler = _json_response
    spec = _spec(
        tmp_path,
        """
        [[case]]
        name = "found"
        kind = "found"
        call = "lookup_by_id"
        identifier = { type = "doi", value = "10.1145/362384.362685" }
        """,
    )
    assert rf.main([str(spec)]) == 0
    case = load_case(tmp_path / "out" / "found")
    assert case.note.expect == (Outcome.FOUND,)  # observed, since the spec gave none
    assert case.note.call == "lookup_by_id"
    assert mock_http[0].headers["accept"] == "application/json"
    assert rf.provider_class("crossref").__name__ == "Mini"


def test_provider_mode_without_implementation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pkg = tmp_path / "stubroot"
    pkg.mkdir()
    (pkg / "cp_stub_provider.py").write_text('"""Contract stub."""\n', encoding="utf-8")
    monkeypatch.syspath_prepend(str(pkg))
    entry = ProviderEntry(
        name="crossref",
        module="cp_stub_provider",
        role=ProviderRole.ID_REGISTRY,
        phase="1.0",
        default_enabled=True,
    )
    monkeypatch.setattr(rf, "BUILTIN_PROVIDERS", (entry,))
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    spec = _spec(
        tmp_path, '[[case]]\nname = "x"\nkind = "found"\nidentifier = { type = "doi", value = "10.1234/x" }\n'
    )
    assert rf.main([str(spec)]) == 2
    assert "no implemented class yet" in capsys.readouterr().err
    with pytest.raises(rf.RecorderError, match="unknown provider"):
        rf.provider_class("nope")


# --------------------------------------------------------------------------- pieces
def test_live_transport_injects_configured_credentials_only(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(200, content=b"{}", headers={"content-type": "application/json"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    req = make_request(
        credentials=(
            Credential(slot="contact_email", placement="query", name="mailto"),
            Credential(slot="api_key", placement="header", name="x-api-key", template="Bearer {value}"),
        )
    )
    rf.live_transport("crossref", {}, client).send(req)
    assert "mailto" not in str(seen[-1].url) and "x-api-key" not in seen[-1].headers
    env = {"CITEPROOF_CONTACT_EMAIL": "a@b.org", "CITEPROOF_CROSSREF_API_KEY": "k1"}
    resp = rf.live_transport("crossref", env, client).send(req)
    assert seen[-1].url.params["mailto"] == "a@b.org" and seen[-1].headers["x-api-key"] == "Bearer k1"
    assert resp.request_fingerprint == req.fingerprint()  # credentials are outside the fingerprint
    # another provider's key is never sent
    rf.live_transport("openalex", {"CITEPROOF_CROSSREF_API_KEY": "k1"}, client).send(req)
    assert "x-api-key" not in seen[-1].headers


def test_live_sender_is_the_httpx_transport_of_the_package() -> None:
    """The recorder sends through citeproof.adapters.http.HttpxTransport, the only network path:
    the recorder's User-Agent (no email), redirects followed by the transport, headers filtered."""
    from citeproof.adapters.http.httpx_transport import HttpxTransport

    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.url.path == "/works/start":
            return httpx.Response(302, headers={"location": "https://api.crossref.org/works/end"})
        return httpx.Response(
            200, content=b"{}", headers={"content-type": "application/json", "set-cookie": "id=1"}
        )

    t = rf.live_transport("crossref", {}, httpx.Client(transport=httpx.MockTransport(handler)))
    assert isinstance(t, HttpxTransport)
    resp = t.send(make_request(url="https://api.crossref.org/works/start"))
    assert [r.url.path for r in seen] == ["/works/start", "/works/end"]
    assert seen[0].headers["user-agent"] == rf.USER_AGENT and "@" not in rf.USER_AGENT
    assert resp.status == 200 and dict(resp.headers) == {"content-type": "application/json"}
    t.close()


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (httpx.ConnectTimeout, UnavailableReason.TIMEOUT),
        (httpx.ConnectError, UnavailableReason.NETWORK_ERROR),
    ],
)
def test_live_transport_error_mapping(exc: type[Exception], reason: UnavailableReason) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        raise exc("x", request=r)  # type: ignore[call-arg]

    t = rf.live_transport("crossref", {}, httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(TransportError) as info:
        t.send(make_request())
    assert info.value.reason is reason


def test_paced_transport_budgets_and_spacing(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(rf.time, "sleep", sleeps.append)

    class Echo:
        def send(self, request: Any) -> HttpResponse:
            return HttpResponse(request_fingerprint=request.fingerprint(), status=200, retrieved_at=rf._now())

    paced = rf.PacedTransport(Echo(), interval_ms=60_000, max_requests=7)
    for _ in range(5):
        paced.send(make_request())
    assert len(sleeps) == 4 and all(s > 50 for s in sleeps)
    with pytest.raises(rf.RecorderError, match="at most 5"):
        paced.send(make_request())
    paced.case_sent = 0
    paced.send(make_request())
    paced.send(make_request())
    with pytest.raises(rf.RecorderError, match="run budget of 7"):
        paced.send(make_request())


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ('bogus = 1\nprovider = "crossref"\n', "unknown top-level keys"),
        ("[[case]]\nname = 'x'\n", "'provider' is required"),
        ('provider = "crossref"\noutput = "../../elsewhere"\n', "inside the repository"),
        ('provider = "crossref"\n[[case]]\nname = "a b"\nkind = "found"\n', "slug"),
        (
            'provider = "crossref"\n[[case]]\nname = "a"\nkind = "found"\n[[case]]\nname = "a"\nkind = "found"\n',
            "duplicate",
        ),
        ('provider = "crossref"\n[[case]]\nname = "a"\n', "needs 'kind'"),
        ('provider = "crossref"\n[[case]]\nname = "a"\nkind = "x"\nderive_from = "b"\n', "needs 'answers'"),
        ('provider = "crossref"\n[[case]]\nname = "a"\nkind = "x"\nwhatever = 1\n', "unknown keys"),
        ("provider = [", "Invalid"),
    ],
)
def test_spec_errors(tmp_path: Path, body: str, match: str) -> None:
    path = tmp_path / "s.toml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(rf.RecorderError, match=match):
        rf.load_spec(path)


def test_unknown_case_selection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rf.main([str(_spec(tmp_path, RAW_FOUND)), "--case", "nope"]) == 2
    assert "unknown cases ['nope']" in capsys.readouterr().err


def test_configured_secrets_only_from_named_variables() -> None:
    env = {
        "CITEPROOF_CONTACT_EMAIL": "a@b",
        "CITEPROOF_OPENALEX_API_KEY": "k",
        "CITEPROOF_LIVE": "1",
        "HOME": "/x",
    }
    assert rf.configured_secrets(env) == {"CITEPROOF_CONTACT_EMAIL": "a@b", "CITEPROOF_OPENALEX_API_KEY": "k"}


def test_committed_selftest_fixtures_match_spec() -> None:
    """The committed self-test fixtures are what the committed spec describes."""
    spec = rf.load_spec(Path(__file__).parent / "fixtures" / "crossref_mini.toml")
    assert spec.output == CROSSREF
    assert sorted(c.name for c in spec.cases) == sorted(c.name for c in load_cases(CROSSREF))
    for c in spec.cases:
        assert (c.mode == "synthetic") == load_case(CROSSREF / c.name).note.synthetic
    data = json.loads((CROSSREF / "found" / "request.json").read_text(encoding="utf-8"))
    assert data["url"] == "https://api.crossref.org/works/10.1145/362384.362685"


@pytest.mark.network
def test_live_recording_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Live (opt-in): record one real Crossref answer and check only tri-state invariants."""
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    spec = _spec(tmp_path, RAW_FOUND)
    spec.write_text(spec.read_text().replace("min_interval_ms = 0", "min_interval_ms = 1500"))
    assert rf.main([str(spec)]) == 0
    case = load_case(tmp_path / "out" / "found")
    (ans,) = case.exchanges[0].answers
    if isinstance(ans, HttpResponse):
        assert ans.status in (200, 429) or ans.status >= 500
    run = MiniCrossref(case.transport(), None).lookup_by_id(case.queries[0].identifier)  # type: ignore[arg-type]
    assert run.result.outcome in (Outcome.FOUND, Outcome.UNAVAILABLE)


def test_display_paths_use_forward_slashes() -> None:
    assert rf._display(rf.REPO_ROOT / "tests" / "fixtures" / "http") == "tests/fixtures/http"
