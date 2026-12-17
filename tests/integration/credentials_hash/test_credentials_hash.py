"""A contact email or an API key changes which requests may be sent and how fast, never a hash.

The ``full_check`` golden snapshot is run with and without credentials: replayed, and online
through a transport that answers from the same recorded exchanges. Every report file (the
JSON report, the key-migration map that embeds ``config_hash``, SARIF, CSV, HTML ...) is
byte-identical and the ``result_hash`` is the same. The secret values never reach an output.
"""

from __future__ import annotations

from pydantic import SecretStr

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import RunMode
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.snapshot.replay import ReplayTransport
from tests.golden.full_check import scenario as full_check

EMAIL = "someone@example.invalid"
KEYS = {"openalex": "oa-key-123", "crossref": "cr-key-456", "semanticscholar": "s2-key-789"}


def _with_credentials(cfg: CiteProofConfig) -> CiteProofConfig:
    providers = {
        name: pc.model_copy(update={"api_key": SecretStr(KEYS[name])}) if name in KEYS else pc
        for name, pc in cfg.providers.items()
    }
    network = cfg.network.model_copy(update={"contact_email": SecretStr(EMAIL)})
    return cfg.model_copy(update={"network": network, "providers": providers})


def _online(cfg: CiteProofConfig) -> RunOutcome:
    """An online run whose registry answers are the snapshot's recorded exchanges."""
    clock = FakeClock(full_check.START)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(full_check.PROJECT),
        network=ReplayTransport(full_check.load_bundle(), strict=False),
    )
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of=full_check.AS_OF, dry_run=True)
    return run_pipeline(full_check.PATHS, config=cfg, options=options, runtime=runtime)


def _assert_same(plain: RunOutcome, keyed: RunOutcome) -> None:
    assert keyed.result_hash == plain.result_hash
    assert keyed.manifest.config_hash == plain.manifest.config_hash
    assert sorted(keyed.outputs) == sorted(plain.outputs)
    assert [n for n in plain.outputs if keyed.outputs[n] != plain.outputs[n]] == []
    for data in keyed.outputs.values():
        assert EMAIL.encode() not in data
        assert not any(k.encode() in data for k in KEYS.values())


def test_config_hash_does_not_record_credentials() -> None:
    plain = full_check.config()
    keyed = _with_credentials(plain)
    assert keyed.network.contact_email is not None
    assert keyed.config_hash() == plain.config_hash()
    assert keyed.stable_json() == plain.stable_json()


def test_replay_with_and_without_credentials_gives_identical_reports() -> None:
    plain = full_check.run_replay()
    keyed = full_check.run_replay(cfg=_with_credentials(full_check.config()))
    _assert_same(plain, keyed)
    assert "report.json" in plain.outputs and "migration-map.json" in plain.outputs
    assert plain.outputs == full_check.run_replay().outputs


def test_online_run_with_and_without_credentials_gives_identical_reports() -> None:
    plain = _online(full_check.config())
    keyed = _online(_with_credentials(full_check.config()))
    _assert_same(plain, keyed)
    assert keyed.snapshot.snapshot_id == plain.snapshot.snapshot_id
