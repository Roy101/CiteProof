"""Configuration model (ARCHITECTURE.md section 15).

Sources, lowest to highest precedence: built-in defaults -> user file
(``$XDG_CONFIG_HOME/citeproof/config.toml``) -> project file (``citeproof.toml``) ->
environment (secrets only: ``CITEPROOF_CONTACT_EMAIL``, ``CITEPROOF_<PROVIDER>_API_KEY``)
-> CLI overrides (``--set section.key=value`` and dedicated flags). Merging and TOML
parsing (stdlib ``tomllib``) live in :mod:`citeproof.config.loader`.

``config_hash()`` covers every result-affecting SETTING and nothing machine-specific:

* secrets (the contact email and API keys) do not contribute at all, not even their
  presence: they decide only which requests may be sent and how fast, and that is already
  captured by the evidence. A secret field hashes as ``null`` whether or not it is set, so
  a run with credentials and its replay without them report the same ``config_hash``
  (and the same ``result_hash``). ``config show`` still says whether each secret is set;
* paths (rule files, suppression/baseline files, a user style file, cache and output
  locations) are VOLATILE: what matters is their CONTENT, which is hashed separately
  (``rules_hash``, ``RunManifest.state``, ``RunManifest.style.sha256``);
* the run mode, replay snapshot and strictness are not configuration but
  :class:`RunOptions` (recorded as ``RunManifest.mode`` / ``snapshot_id``), so an online
  run and its replay report the same ``config_hash``.

There are NO defaults for contact email or API keys.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator

from citeproof.errors import ConfigError
from citeproof.model.base import VOLATILE, CPModel, IsoDate, canonical_dumps, stable_jsonable
from citeproof.model.enums import RunMode, Severity
from citeproof.model.provider import PrivacyPolicy
from citeproof.model.verdict import MIN_REACHABLE_PROVIDERS, MIN_STRONG_SIGNAL_GROUPS

__all__ = [
    "DEFAULT_PROVIDERS",
    "CacheConfig",
    "CiConfig",
    "CiteProofConfig",
    "DuplicatesConfig",
    "InputConfig",
    "ManuscriptConfig",
    "MatchingConfig",
    "NetworkConfig",
    "PdfConfig",
    "ProviderConfig",
    "ReportConfig",
    "RulesConfig",
    "RunOptions",
    "SandboxConfig",
    "StyleConfig",
    "VerdictConfig",
]

#: Providers with a default config section in 1.0 (ARCHITECTURE.md section 7, phase 1.0).
#: The set of ACCEPTED provider names is not hard-coded: the loader passes the names of
#: the provider registry plus loaded plugins to :meth:`CiteProofConfig.check_provider_names`.
DEFAULT_PROVIDERS: tuple[str, ...] = (
    "arxiv",
    "crossref",
    "datacite",
    "dblp",
    "doi_ra",
    "europepmc",
    "openalex",
    "pubmed",
    "retraction_watch",
    "semanticscholar",
)


class ProviderConfig(CPModel):
    enabled: bool = True
    api_key: SecretStr | None = None
    timeout_s: float = Field(default=20.0, gt=0, le=300)
    min_interval_ms: int | None = Field(
        default=None, ge=0, description="May only TIGHTEN the built-in pacing."
    )
    max_retries: int | None = Field(default=None, ge=0, le=10)
    max_requests_per_run: int | None = Field(
        default=None,
        ge=0,
        description="Deterministic per-run request COUNT budget (requests are issued in sorted order); "
        "beyond it: UNAVAILABLE(run_budget_exhausted), recorded in the snapshot. No wall-clock budget.",
    )
    search_rows: int | None = Field(
        default=None, ge=1, le=100, description="Candidates requested per search (default: capability)."
    )
    max_pages: int | None = Field(default=None, ge=1, le=10, description="Result pages read per search.")


def _default_providers() -> dict[str, ProviderConfig]:
    return {p: ProviderConfig() for p in DEFAULT_PROVIDERS}


class NetworkConfig(CPModel):
    mode: RunMode = Field(
        default=RunMode.ONLINE,
        json_schema_extra=VOLATILE,
        description="Default run mode; recorded as RunManifest.mode, not in config_hash.",
    )
    contact_email: SecretStr | None = Field(
        default=None, description="Sent only if configured (Crossref mailto)."
    )

    @field_validator("contact_email")
    @classmethod
    def _email_shape(cls, v: SecretStr | None) -> SecretStr | None:
        """A plain address: one '@', no spaces, a dot in the domain (the value is not echoed)."""
        if v is None:
            return v
        text = v.get_secret_value()
        local, at, domain = text.partition("@")
        if (
            not at
            or not local
            or "@" in domain
            or "." not in domain.strip(".")
            or any(c.isspace() or ord(c) < 32 for c in text)
        ):
            raise ValueError("is not an email address like you@example.org")
        return v


class CacheConfig(CPModel):
    """TTLs apply online only. Offline mode ignores TTLs (any cached answer is used and the
    exchange is marked ``stale`` in VOLATILE metadata); replay never reads the cache."""

    path: str | None = Field(default=None, json_schema_extra=VOLATILE, description="Default: XDG cache dir.")
    ttl_days: int = Field(default=7, ge=0)
    retraction_ttl_days: int = Field(default=1, ge=0)
    negative_ttl_days: int = Field(default=1, ge=0, description="TTL for NOT_FOUND answers.")


class MatchingConfig(CPModel):
    """Fixed, configured Fellegi-Sunter weights (integer milli-bits), hard-constraint and
    validation thresholds (VERIFICATION_PROTOCOL.md sections 9-11 and 17). Never learned."""

    weights: dict[str, dict[str, int]] = Field(
        default_factory=lambda: {
            # identifier.same = round(1000*log2(0.95/1e-6)): the entry's own DOI/arXiv id equals the
            # candidate's (VERIFICATION_PROTOCOL.md section 9.1).
            "identifier": {"same": 19858},
            "title": {"exact": 10814, "near": 5129, "similar": 1000, "diff": -6626},
            "authors": {"all_family": 9731, "first_family": 2322, "some_overlap": -1000, "none": -6490},
            "year": {"exact": 4087, "pm1": 263, "diff": -4824},
            "venue": {"same": 4907, "diff": -1293},
            "pages": {"same": 12773, "diff": -1737},
        }
    )
    title_near: float = Field(default=0.95, ge=0, le=1)
    title_similar: float = Field(default=0.85, ge=0, le=1)
    title_floor: float = Field(
        default=0.75, ge=0, le=1, description="Hard constraint title.floor@1 (marple support: 0.75)."
    )
    author_overlap_min: float = Field(
        default=0.6, ge=0, le=1, description="Hard constraint authors.overlap@1 (RefChecker/HaRC: 0.6)."
    )
    author_overlap_min_authors: int = Field(
        default=3, ge=1, description="authors.overlap@1 applies its ratio only from this list length."
    )
    year_tolerance: int = Field(default=1, ge=0, le=5, description="Hard constraint year.tolerance@1.")
    sbmv_accept: float = Field(
        default=0.34, ge=0, le=1, description="sbmv.validation@1 similarity floor (marple accept: 0.34)."
    )
    sbmv_support_journal: int = Field(default=4, ge=1, description="marple support gate, journal articles.")
    sbmv_support_other: int = Field(default=3, ge=1, description="marple support gate, other kinds.")
    upper: int = 12000
    lower: int = 4000
    ambiguity_margin: int = Field(
        default=2000, ge=0, description="Top-2 MATCH candidates of DIFFERENT work clusters within margin."
    )

    @model_validator(mode="after")
    def _ordered(self) -> MatchingConfig:
        if self.lower > self.upper:
            raise ValueError("lower threshold must be <= upper")
        if not self.title_floor <= self.title_similar <= self.title_near:
            raise ValueError("title thresholds must satisfy title_floor <= title_similar <= title_near")
        return self


class VerdictConfig(CPModel):
    policy_version: str = "1.0.0"
    min_reachable_providers_for_fabrication: int = Field(
        default=MIN_REACHABLE_PROVIDERS, ge=MIN_REACHABLE_PROVIDERS
    )
    min_strong_signal_groups: int = Field(default=MIN_STRONG_SIGNAL_GROUPS, ge=MIN_STRONG_SIGNAL_GROUPS)
    allow_likely_fabricated: bool = True


class DuplicatesConfig(CPModel):
    upper: int = 12000
    lower: int = 6000
    year_gap_cannot_link: int = Field(default=1, ge=0)
    prefer_most_cited_key: bool = True
    merge_probable: bool = Field(default=False, description="dedupe --merge probable")
    use_biblatex_ids_alias: bool = False


class RulesConfig(CPModel):
    builtin: bool = True
    paths: tuple[str, ...] = Field(
        default=(), json_schema_extra=VOLATILE, description="Content -> rules_hash."
    )
    severity_overrides: dict[str, Severity] = Field(default_factory=dict)
    disabled: tuple[str, ...] = ()
    suppressions_file: str | None = Field(
        default=None, json_schema_extra=VOLATILE, description="Content -> state.suppressions_sha256."
    )
    baseline_file: str | None = Field(
        default=None, json_schema_extra=VOLATILE, description="Content -> state.baseline_sha256."
    )


class StyleConfig(CPModel):
    style: str | None = Field(
        default=None,
        pattern=r"^(csl:)?[A-Za-z0-9_.\-]+$",
        description="'IEEEtran' (.bst name) or 'csl:ieee'.",
    )
    file: str | None = Field(
        default=None,
        json_schema_extra=VOLATILE,
        description="Path to a user .bst/.csl; its content hash is RunManifest.style.sha256.",
    )
    csl_engine_order: tuple[Literal["pandoc", "citeproc_py"], ...] = ("pandoc", "citeproc_py")
    require_engine: bool = False
    locale: str = "en-US"

    @field_validator("style")
    @classmethod
    def _not_a_path(cls, v: str | None) -> str | None:
        if v is not None and v.lower().endswith((".bst", ".csl")):
            raise ValueError("give style files with 'style.file', not 'style.style'")
        return v

    @model_validator(mode="after")
    def _one(self) -> StyleConfig:
        if self.style is not None and self.file is not None:
            raise ValueError("set either style.style or style.file")
        return self


class SandboxConfig(CPModel):
    use_bwrap: bool = Field(default=True, description="Linux: confine engines with bubblewrap when it works.")
    allow_unisolated: bool = Field(
        default=False,
        validation_alias=AliasChoices("allow_unisolated", "allow_unsandboxed_styles"),
        description="Also run user-supplied .bst styles and the citeproc-py fallback when no OS sandbox "
        "is available (resource limits only). Also accepted as 'allow_unsandboxed_styles' (the "
        "setting behind --allow-unsandboxed-styles).",
    )
    wall_timeout_s: float = Field(default=10.0, gt=0)
    cpu_s: int = Field(default=10, ge=1)
    fsize_mb: int = Field(default=5, ge=1)
    address_space_mb: int = Field(default=1024, ge=64)
    max_print_line: int = Field(default=10000, ge=80, le=10000)


class PdfConfig(CPModel):
    use_hyperref_anchors: bool = True
    max_entry_chars: int = Field(default=450, ge=50)


#: Reference styles a plain-text list may be read as (``input.reflist_style``); ``detect``
#: decides from the text (core.refparse.detect).
ReflistStyle = Literal["detect", "apa", "mla", "harvard", "chicago", "ieee", "vancouver"]


class InputConfig(CPModel):
    """How plain-text reference lists (pasted text, ``.txt``, ``.docx``/``.odt``) are read.

    The limits are checked before anything is looked up; a longer list is refused with a
    message that says how to split it.
    """

    reflist_style: ReflistStyle = Field(
        default="detect", description="Read the list in this reference style instead of detecting it."
    )
    max_reflist_references: int = Field(
        default=500, ge=1, le=5000, description="Most references in one list (at most 5000)."
    )
    max_reflist_chars: int = Field(
        default=200_000, ge=1000, le=1_000_000, description="Most characters in one list (at most 1,000,000)."
    )


class ManuscriptConfig(CPModel):
    """Facts about the manuscript that cannot always be extracted (self-citation metric)."""

    authors: tuple[str, ...] = Field(
        default=(), description="Manuscript author names ('Family, Given'); overrides extraction."
    )


class ReportConfig(CPModel):
    formats: tuple[str, ...] = Field(default=("json",), json_schema_extra=VOLATILE)
    output_dir: str = Field(default="citeproof-out", json_schema_extra=VOLATILE)
    project_root: str = Field(default=".", json_schema_extra=VOLATILE)


class CiConfig(CPModel):
    fail_on: Severity = Severity.ERROR
    fail_on_regression: bool = True


def _without_secrets[M: CPModel](model: M) -> M:
    """``model`` with every ``SecretStr`` field (at any depth) set to None."""
    update: dict[str, Any] = {}
    for name in type(model).model_fields:
        value = getattr(model, name)
        if isinstance(value, SecretStr):
            update[name] = None
        elif isinstance(value, CPModel):
            stripped = _without_secrets(value)
            if stripped is not value:
                update[name] = stripped
        elif isinstance(value, dict):
            items = {k: _without_secrets(v) if isinstance(v, CPModel) else v for k, v in value.items()}
            if any(items[k] is not value[k] for k in value):
                update[name] = items
    return model.model_copy(update=update) if update else model


class CiteProofConfig(CPModel):
    config_version: Literal[1] = 1
    network: NetworkConfig = NetworkConfig()
    privacy: PrivacyPolicy = PrivacyPolicy()
    providers: dict[str, ProviderConfig] = Field(default_factory=_default_providers)
    cache: CacheConfig = CacheConfig()
    matching: MatchingConfig = MatchingConfig()
    verdict: VerdictConfig = VerdictConfig()
    duplicates: DuplicatesConfig = DuplicatesConfig()
    rules: RulesConfig = RulesConfig()
    style: StyleConfig = StyleConfig()
    sandbox: SandboxConfig = SandboxConfig()
    pdf: PdfConfig = PdfConfig()
    manuscript: ManuscriptConfig = ManuscriptConfig()
    report: ReportConfig = ReportConfig()
    ci: CiConfig = CiConfig()
    input: InputConfig = InputConfig()

    def stable_json(self) -> bytes:
        """Stable JSON with every secret field as ``null``: neither values nor presence are hashed."""
        return canonical_dumps(stable_jsonable(_without_secrets(self)))

    def config_hash(self) -> str:
        """SHA-256 of :meth:`stable_json` (independent of configured credentials)."""
        return self.content_hash()

    def check_provider_names(self, known: Iterable[str]) -> None:
        """Reject provider sections that name no registered provider (registry + plugins)."""
        known_set = set(known)
        unknown = sorted(p for p in self.providers if p not in known_set)
        if unknown:
            raise ConfigError(f"unknown provider section(s): {', '.join(unknown)}")


class RunOptions(CPModel):
    """Per-run options that are NOT configuration (not in config_hash; recorded in the manifest).

    ``as_of`` is the run's reference date (``--as-of``; default: today's UTC date at run
    start, taken by the CLI from ``adapters.clock``). In replay it must be None or equal to
    the snapshot's ``as_of_date``.
    """

    command: str = Field(pattern=r"^[a-z][a-z\-]*$")
    mode: RunMode = RunMode.ONLINE
    snapshot: str | None = Field(default=None, description="Snapshot id or bundle path (replay).")
    strict_replay: bool = False
    as_of: IsoDate | None = None
    dry_run: bool = Field(default=False, description="No project files and no project state are written.")
    no_store: bool = Field(default=False, description="Also no cache/evidence/snapshot writes (user store).")
    self_check: bool = False

    @model_validator(mode="after")
    def _replay(self) -> RunOptions:
        if (self.mode is RunMode.REPLAY) != (self.snapshot is not None):
            raise ValueError("a snapshot is given iff mode is 'replay'")
        if self.strict_replay and self.mode is not RunMode.REPLAY:
            raise ValueError("strict_replay applies to replay mode only")
        if self.self_check and self.no_store:
            raise ValueError("--self-check needs the run's snapshot: incompatible with --no-store")
        return self
