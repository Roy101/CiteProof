"""config.loader: layering, validation with file:line, secrets, config hash invariants ."""

from __future__ import annotations

import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from citeproof.config.loader import (
    MAX_CONFIG_BYTES,
    default_user_config_path,
    is_secret_path,
    load_config,
    parse_set_override,
    provider_env_var,
    render_config,
)
from citeproof.config.models import DEFAULT_PROVIDERS, CiteProofConfig, ProviderConfig
from citeproof.core.diagnostics import diagnostic, render
from citeproof.errors import ConfigError
from citeproof.model.enums import RunMode, Severity
from citeproof.providers.registry import builtin_names
from tests.test_contracts import make_report

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "config"
KNOWN = builtin_names("all")
USER_EMAIL = "fixture-user@example.invalid"


def _project(tmp_path: Path, fixture: str | None = None, text: str | None = None) -> Path:
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    if fixture is not None:
        shutil.copyfile(FIXTURES / fixture, root / "citeproof.toml")
    elif text is not None:
        (root / "citeproof.toml").write_text(text, encoding="utf-8")
    return root


def _load(root: Path, **kw: Any) -> Any:
    kw.setdefault("user_file", None)
    kw.setdefault("env", {})
    kw.setdefault("known_providers", KNOWN)
    return load_config(project_root=root, **kw)


# -- defaults and the documented example ----------------------------------------------------------


def test_no_files_gives_defaults(tmp_path: Path) -> None:
    loaded = _load(_project(tmp_path))
    assert loaded.config == CiteProofConfig()
    assert loaded.config.config_hash() == CiteProofConfig().config_hash()
    assert loaded.sources == ("defaults",)
    assert loaded.diagnostics == ()


def test_architecture_example_loads(tmp_path: Path) -> None:
    loaded = _load(_project(tmp_path, "project_example.toml"))
    cfg = loaded.config
    assert loaded.sources == ("defaults", "citeproof.toml")
    assert cfg.providers["dblp"].search_rows == 5
    assert cfg.providers["dblp"].max_requests_per_run == 500
    # untouched provider sections keep their defaults
    assert set(cfg.providers) == set(DEFAULT_PROVIDERS)
    assert cfg.providers["crossref"] == ProviderConfig()
    assert cfg.rules.severity_overrides == {"CP-STYLE-005": Severity.OFF}
    assert cfg.rules.paths == ("rules/local.yaml",)
    assert cfg.style.style == "IEEEtran"
    assert cfg.manuscript.authors == ("Doe, Jane",)
    assert cfg.sandbox.wall_timeout_s == 10.0
    assert loaded.diagnostics == ()


def test_partial_nested_tables_merge_with_defaults(tmp_path: Path) -> None:
    root = _project(tmp_path, text="[matching.weights.title]\nexact = 11000\n")
    cfg = _load(root).config
    default = CiteProofConfig().matching.weights
    assert cfg.matching.weights["title"] == {**default["title"], "exact": 11000}
    assert cfg.matching.weights["identifier"] == default["identifier"]
    assert cfg.matching.weights["pages"] == default["pages"]
    assert cfg.config_hash() != CiteProofConfig().config_hash()


# -- precedence -----------------------------------------------------------------------------------


def test_precedence_defaults_user_project_env_cli(tmp_path: Path) -> None:
    root = _project(tmp_path, text='[providers.dblp]\nsearch_rows = 7\n[style]\nstyle = "IEEEtran"\n')
    loaded = load_config(
        project_root=root,
        known_providers=KNOWN,
        user_file=FIXTURES / "user.toml",
        env={"CITEPROOF_CONTACT_EMAIL": "env@example.invalid"},
        overrides=["providers.dblp.max_pages=3", "cache.ttl_days=30"],
        flag_values={"style.style": "csl:ieee"},
    )
    cfg = loaded.config
    assert cfg.providers["dblp"].search_rows == 7  # project > user
    assert cfg.providers["dblp"].max_pages == 3  # --set > user
    assert cfg.cache.ttl_days == 30  # --set > user
    assert cfg.cache.path == "/srv/citeproof-cache"  # user > defaults
    assert cfg.style.style == "csl:ieee"  # flag > project > user
    assert cfg.network.contact_email is not None
    assert cfg.network.contact_email.get_secret_value() == "env@example.invalid"  # env > user
    assert [layer.kind for layer in loaded.layers] == ["defaults", "user", "project", "env", "cli"]


def test_user_file_from_xdg_config_home(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    (xdg / "citeproof").mkdir(parents=True)
    shutil.copyfile(FIXTURES / "user.toml", xdg / "citeproof" / "config.toml")
    root = _project(tmp_path)
    loaded = load_config(
        project_root=root, known_providers=KNOWN, env={"XDG_CONFIG_HOME": str(xdg)}, user_file="default"
    )
    assert loaded.config.providers["dblp"].search_rows == 3
    assert loaded.config.network.contact_email is not None
    assert loaded.diagnostics == ()  # secrets in the USER file are fine


def test_default_user_path_rules(tmp_path: Path) -> None:
    assert default_user_config_path({"XDG_CONFIG_HOME": "/x/cfg", "HOME": "/h"}, system="linux") == Path(
        "/x/cfg/citeproof/config.toml"
    )
    # a relative XDG_CONFIG_HOME is ignored (XDG Base Directory specification)
    assert default_user_config_path({"XDG_CONFIG_HOME": "rel", "HOME": "/h"}, system="linux") == Path(
        "/h/.config/citeproof/config.toml"
    )
    missing = load_config(
        project_root=_project(tmp_path),
        known_providers=KNOWN,
        env={"HOME": str(tmp_path / "nohome")},
        user_file="default",
    )
    assert missing.sources == ("defaults",)


def test_explicit_missing_files_are_errors(tmp_path: Path) -> None:
    root = _project(tmp_path)
    with pytest.raises(ConfigError, match="user configuration file does not exist"):
        _load(root, user_file=tmp_path / "nope.toml")
    with pytest.raises(ConfigError, match="project configuration file does not exist"):
        _load(root, project_file=tmp_path / "nope.toml")


def test_explicit_project_file_and_skip(tmp_path: Path) -> None:
    root = _project(tmp_path, text="[ci]\nfail_on = 'warning'\n")
    other = tmp_path / "other.toml"
    other.write_text("[ci]\nfail_on = 'info'\n", encoding="utf-8")
    assert _load(root, project_file=other).config.ci.fail_on is Severity.INFO
    assert _load(root, project_file=None).config.ci.fail_on is Severity.ERROR
    assert _load(root).config.ci.fail_on is Severity.WARNING


# -- validation errors with file:line --------------------------------------------------------------


def test_unknown_keys_reported_with_file_and_line(tmp_path: Path) -> None:
    root = _project(tmp_path, "unknown_keys.toml")
    with pytest.raises(ConfigError) as info:
        _load(root, known_providers=[*KNOWN])
    msg = str(info.value)
    # the unknown provider section is reported first (checked before the model)
    assert "citeproof.toml:15: providers.nosuchregistry: unknown provider" in msg
    root2 = _project(
        tmp_path, text=(FIXTURES / "unknown_keys.toml").read_text().split("[providers.nosuch")[0]
    )
    with pytest.raises(ConfigError) as info2:
        _load(root2)
    msg2 = str(info2.value)
    assert "citeproof.toml:2: colour: unknown key" in msg2
    assert "citeproof.toml:6: network.proxy: unknown key" in msg2
    assert "citeproof.toml:10: providers.crossref.rows: unknown key" in msg2
    # errors are ordered by line
    assert msg2.index(":2:") < msg2.index(":6:") < msg2.index(":10:")


def test_unknown_key_inside_inline_table(tmp_path: Path) -> None:
    root = _project(tmp_path, text='# c\n\nnetwork = { mode = "offline", proxy = 1 }\n')
    with pytest.raises(ConfigError, match=r"citeproof.toml:3: network.proxy: unknown key"):
        _load(root)


def test_plugin_provider_names_are_accepted(tmp_path: Path) -> None:
    root = _project(tmp_path, text="[providers.acme]\nenabled = false\n")
    with pytest.raises(ConfigError, match=r"citeproof.toml:1: providers.acme: unknown provider"):
        _load(root)
    cfg = _load(root, known_providers=[*KNOWN, "acme"]).config
    assert cfg.providers["acme"].enabled is False


def test_bad_values_and_model_validators_located(tmp_path: Path) -> None:
    root = _project(tmp_path, "bad_values.toml")
    with pytest.raises(ConfigError) as info:
        _load(root)
    msg = str(info.value)
    assert "citeproof.toml:1: matching: lower threshold must be <= upper" in msg
    assert "citeproof.toml:6: sandbox.cpu_s:" in msg
    assert "citeproof.toml:9: verdict.min_strong_signal_groups:" in msg
    assert "citeproof.toml:12: style.style:" in msg
    assert "style.file" in msg


def test_invalid_toml_has_line_and_column(tmp_path: Path) -> None:
    root = _project(tmp_path, "invalid_syntax.toml")
    with pytest.raises(ConfigError, match=r"^citeproof\.toml:3:\d+: invalid TOML: "):
        _load(root)


def test_user_file_errors_name_the_user_file(tmp_path: Path) -> None:
    user = tmp_path / "user.toml"
    user.write_text("[cache]\nttl = 3\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=rf"{re.escape(str(user))}:2: cache\.ttl: unknown key"):
        _load(_project(tmp_path), user_file=user)


def test_non_utf8_and_oversized_config_files(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "citeproof.toml").write_bytes(b'[style]\nstyle = "caf\xe9"\n')
    with pytest.raises(ConfigError, match=r"citeproof.toml:2: configuration files must be UTF-8"):
        _load(root)
    (root / "citeproof.toml").write_bytes(b"#" * (MAX_CONFIG_BYTES + 1))
    with pytest.raises(ConfigError, match="larger than"):
        _load(root)


def test_utf8_bom_is_accepted(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "citeproof.toml").write_bytes(b"\xef\xbb\xbf[ci]\nfail_on = 'info'\n")
    assert _load(root).config.ci.fail_on is Severity.INFO


# -- --set ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arg", "path", "value"),
    [
        ("matching.upper=13000", ("matching", "upper"), 13000),
        ("ci.fail_on=warning", ("ci", "fail_on"), "warning"),
        ('ci.fail_on="warning"', ("ci", "fail_on"), "warning"),
        ("providers.dblp.enabled=false", ("providers", "dblp", "enabled"), False),
        ("report.formats=['json','sarif']", ("report", "formats"), ["json", "sarif"]),
        ("rules.severity_overrides.CP-STYLE-005=off", ("rules", "severity_overrides", "CP-STYLE-005"), "off"),
        (" style.locale = en-GB ", ("style", "locale"), "en-GB"),
        ("sandbox.wall_timeout_s=2.5", ("sandbox", "wall_timeout_s"), 2.5),
    ],
)
def test_parse_set_override(arg: str, path: tuple[str, ...], value: object) -> None:
    assert parse_set_override(arg) == (path, value)


@pytest.mark.parametrize("arg", ["noequals", "=1", "a..b=1", "a.b c=1", ".a=1"])
def test_parse_set_override_rejects(arg: str) -> None:
    with pytest.raises(ConfigError):
        parse_set_override(arg)


def test_set_errors_name_the_argument(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"--set cache\.nope=1: cache\.nope: unknown key"):
        _load(_project(tmp_path), overrides=["cache.nope=1"])
    with pytest.raises(
        ConfigError, match=r"--set providers\.zzz\.enabled=true: providers\.zzz: unknown provider"
    ):
        _load(_project(tmp_path), overrides=["providers.zzz.enabled=true"])


@pytest.mark.parametrize(
    "arg", ["network.contact_email=a@b.c", "providers.crossref.api_key=k", "network={contact_email='x'}"]
)
def test_secrets_cannot_be_set_on_the_command_line(tmp_path: Path, arg: str) -> None:
    with pytest.raises(ConfigError, match="secrets come only from"):
        _load(_project(tmp_path), overrides=[arg])


# -- secrets --------------------------------------------------------------------------------------


def test_secret_in_project_file_warns_per_key(tmp_path: Path) -> None:
    loaded = _load(_project(tmp_path, "secrets_in_project.toml"))
    codes = [(d.code, d.args["key"], d.args["file"]) for d in loaded.diagnostics]
    assert codes == [
        ("config.secret_in_project_file", "network.contact_email", "citeproof.toml"),
        ("config.secret_in_project_file", "providers.crossref.api_key", "citeproof.toml"),
        ("config.secret_in_project_file", "providers.openalex.api_key", "citeproof.toml"),
    ]
    for d in loaded.diagnostics:  # args match the registered template exactly
        assert diagnostic(d.code, d.args) == d
        assert "keep secrets in the user config" in render(d)
    # still applied (a warning, not an error)
    key = loaded.config.providers["crossref"].api_key
    assert key is not None
    assert key.get_secret_value() == "fixture-crossref-key-0000"


def test_env_secrets_only_for_existing_provider_sections(tmp_path: Path) -> None:
    env = {
        "CITEPROOF_CROSSREF_API_KEY": "env-crossref-key",
        "CITEPROOF_RETRACTION_WATCH_API_KEY": "env-rw-key",
        "CITEPROOF_ACME_REGISTRY_API_KEY": "env-acme-key",  # no section: must not create/enable one
        "CITEPROOF_OPENALEX_API_KEY": "",  # empty: ignored
        "CITEPROOF_MATCHING_UPPER": "1",  # not a secret: ignored
    }
    known = (*KNOWN, "acme_registry")  # a plugin provider: known, but without a default section
    loaded = _load(_project(tmp_path), env=env, known_providers=known)
    cfg = loaded.config
    assert cfg.providers["crossref"].api_key == SecretStr("env-crossref-key")
    assert cfg.providers["retraction_watch"].api_key == SecretStr("env-rw-key")
    assert "acme_registry" not in cfg.providers
    assert cfg.providers["openalex"].api_key is None
    assert cfg.matching.upper == CiteProofConfig().matching.upper
    assert provider_env_var("retraction_watch") == "CITEPROOF_RETRACTION_WATCH_API_KEY"
    # with a section, the key applies
    root = _project(tmp_path, text="[providers.acme_registry]\nenabled = true\n")
    acme = _load(root, env=env, known_providers=known).config.providers["acme_registry"]
    assert acme.api_key == SecretStr("env-acme-key")
    assert loaded.diagnostics == ()


def test_env_errors_name_the_variable(tmp_path: Path) -> None:
    root = _project(tmp_path, text="[providers.crossref]\napi_key = 5\n")
    with pytest.raises(ConfigError, match=r"citeproof\.toml:2: providers\.crossref\.api_key"):
        _load(root)
    # an environment value overrides the bad file value
    ok = _load(root, env={"CITEPROOF_CROSSREF_API_KEY": "k"})
    assert ok.config.providers["crossref"].api_key == SecretStr("k")


def _secret_values() -> tuple[str, ...]:
    return (USER_EMAIL, "fixture-contact@example.invalid", "fixture-crossref-key-0000", "env-dblp-key")


def test_secrets_never_in_show_output_hash_or_exports(tmp_path: Path) -> None:
    root = _project(tmp_path, "secrets_in_project.toml")
    loaded = _load(root, user_file=FIXTURES / "user.toml", env={"CITEPROOF_DBLP_API_KEY": "env-dblp-key"})
    cfg = loaded.config
    assert cfg.providers["dblp"].api_key == SecretStr("env-dblp-key")
    shown = render_config(cfg)
    outputs = {
        "show": shown.encode(),
        "stable": cfg.stable_json(),
        "export": cfg.export_json(),
        "canonical": cfg.canonical_json(),
        "hash": cfg.config_hash().encode(),
        "repr": repr(cfg).encode(),
        "diagnostics": repr(loaded.diagnostics).encode(),
    }
    report = make_report().model_copy(
        update={"manifest": make_report().manifest.model_copy(update={"config_hash": cfg.config_hash()})}
    )
    outputs["report"] = report.export_json()
    for value in _secret_values():
        for name, blob in outputs.items():
            assert value.encode() not in blob, (name, value)
    assert "# contact_email = <set, hidden>" in shown
    assert shown.count("# api_key = <set, hidden>") == 3  # crossref, openalex, dblp
    # presence only: different secret values give the same hash
    other_user = tmp_path / "other-user.toml"
    other_user.write_text((FIXTURES / "user.toml").read_text().replace(USER_EMAIL, "o@x.invalid"))
    other = _load(root, user_file=other_user, env={"CITEPROOF_DBLP_API_KEY": "another"})
    assert other.config.config_hash() == cfg.config_hash()


def test_every_secret_field_is_known_to_the_loader() -> None:
    """is_secret_path must cover every SecretStr field of the model (project warning, --set ban)."""

    def walk(model: type[BaseModel], prefix: tuple[str, ...]) -> list[tuple[str, ...]]:
        out: list[tuple[str, ...]] = []
        for name, field in model.model_fields.items():
            ann = field.annotation
            text = repr(ann)
            if "SecretStr" in text:
                out.append((*prefix, name))
            elif isinstance(ann, type) and issubclass(ann, BaseModel):
                out.extend(walk(ann, (*prefix, name)))
        return out

    secrets = walk(CiteProofConfig, ())
    secrets += [("providers", "x", *p) for p in walk(ProviderConfig, ())]
    assert sorted(secrets) == [("network", "contact_email"), ("providers", "x", "api_key")]
    assert all(is_secret_path(p) for p in secrets)
    assert not is_secret_path(("providers", "x", "enabled"))
    assert not is_secret_path(("providers", "api_key"))


# -- config hash invariants -----------------------------------------------------------------------


def test_config_hash_unchanged_when_project_moves(tmp_path: Path) -> None:
    a = tmp_path / "a" / "deep" / "proj"
    b = tmp_path / "elsewhere"
    for d in (a, b):
        d.mkdir(parents=True)
        shutil.copyfile(FIXTURES / "project_example.toml", d / "citeproof.toml")
    ha = _load(a, overrides=[f"report.project_root={a}", f"report.output_dir={a}/out"]).config
    hb = _load(b, overrides=[f"report.project_root={b}", f"cache.path={b}/cache"]).config
    assert ha.report.project_root != hb.report.project_root
    assert ha.config_hash() == hb.config_hash()
    # but a result-affecting setting changes it
    hc = _load(b, overrides=["matching.upper=12001"]).config
    assert hc.config_hash() != hb.config_hash()


@pytest.mark.parametrize("mode", [RunMode.OFFLINE, RunMode.REPLAY])
def test_config_hash_same_online_and_replay(tmp_path: Path, mode: RunMode) -> None:
    root = _project(tmp_path, "project_example.toml")
    online = _load(root, overrides=["network.mode=online"]).config
    other = _load(root, overrides=[f"network.mode={mode.value}"]).config
    assert other.network.mode is mode
    assert online.config_hash() == other.config_hash()


def test_volatile_paths_do_not_change_the_hash(tmp_path: Path) -> None:
    root = _project(tmp_path)
    base = _load(root).config.config_hash()
    moved = _load(
        root,
        overrides=[
            "rules.paths=['x/y.yaml']",
            "rules.suppressions_file='s.yaml'",
            "rules.baseline_file='b.json'",
            "style.file='styles/my.bst'",
            "report.formats=['json','sarif']",
        ],
    ).config
    assert moved.config_hash() == base


# -- config show ----------------------------------------------------------------------------------


def test_render_config_roundtrips_without_secrets(tmp_path: Path) -> None:
    root = _project(tmp_path, "project_example.toml")
    cfg = _load(root, user_file=FIXTURES / "user.toml", overrides=["style.locale=en-GB"]).config
    shown = render_config(cfg)
    assert shown.startswith(f"# config_hash = {cfg.config_hash()}\n")
    reparsed = tomllib.loads(shown)
    again = CiteProofConfig.model_validate(reparsed)
    expected = cfg.model_copy(update={"network": cfg.network.model_copy(update={"contact_email": None})})
    assert again == expected
    # deterministic
    assert render_config(cfg) == shown


def test_render_config_escapes_strings() -> None:
    cfg = CiteProofConfig.model_validate({"manuscript": {"authors": ['Doe, "J"\\\n\t\x01 é']}})
    again = CiteProofConfig.model_validate(tomllib.loads(render_config(cfg)))
    assert again.manuscript.authors == cfg.manuscript.authors


def test_sandbox_unisolated_warning(tmp_path: Path) -> None:
    loaded = _load(_project(tmp_path), overrides=["sandbox.allow_unisolated=true"])
    assert [d.code for d in loaded.diagnostics] == ["config.sandbox_unisolated"]
    assert diagnostic("config.sandbox_unisolated") == loaded.diagnostics[0]
