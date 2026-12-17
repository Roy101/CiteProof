"""/health, /version, /engines (tool and renderer availability with versions) and /providers
(capabilities, enabled flag and key presence; never a key or an email address).

The engine listing probes the local tools (bibtex, kpsewhich, biber, pandoc, bwrap, prlimit and
the Python interpreter used for sandboxed rendering) and the style renderers once per server;
``?refresh=true`` probes again. The provider listing reads the configuration of the user
(defaults, the user configuration file and environment variables), or of one project with
``?project=<project_id>``.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from citeproof import __version__
from citeproof.adapters.clock import SystemClock
from citeproof.adapters.http.cache import OfflineTerminal
from citeproof.adapters.sandbox.probe import ToolProbe, probe_all
from citeproof.api.app import API_PREFIX, ApiSettings, get_services, get_settings, json_response
from citeproof.config.loader import load_config
from citeproof.config.models import CiteProofConfig
from citeproof.model.base import CPModel, export_jsonable
from citeproof.model.enums import ProviderRole, RunMode
from citeproof.model.evidence import EngineInfo
from citeproof.model.manifest import SoftwareVersions
from citeproof.pipeline.engines import build_engines
from citeproof.pipeline.service_impl import (
    LocalServices,
    known_provider_names,
    load_project_config,
    provider_roles,
)
from citeproof.pipeline.wiring import NullDatasetIndex, provider_classes, provider_context, software_versions

__all__ = [
    "EngineView",
    "EnginesView",
    "HealthView",
    "ProviderView",
    "ToolView",
    "VersionView",
    "router",
]

router = APIRouter(tags=["system"])

_REGISTRY_ROLES = (ProviderRole.SEARCH_REGISTRY, ProviderRole.ID_REGISTRY)


class HealthView(CPModel):
    status: str
    version: str


class VersionView(CPModel):
    citeproof: str
    api: str
    versions: SoftwareVersions


class ToolView(CPModel):
    """One external tool: availability, version and the hash of its executable."""

    name: str
    available: bool
    version: str | None = None
    banner: str | None = None
    executable_sha256: str | None = None
    reason: str | None = None


class EngineView(CPModel):
    """One style renderer (bibtex for ``.bst``; pandoc and citeproc-py for CSL)."""

    name: str
    available: bool
    engine: EngineInfo | None = None
    reason: str | None = None


class EnginesView(CPModel):
    tools: tuple[ToolView, ...]
    renderers: tuple[EngineView, ...]


class ProviderView(CPModel):
    """One registry or dataset: what it can do and whether it is used. Never a secret value."""

    name: str
    role: ProviderRole
    builtin: bool
    enabled: bool
    counts_as_registry: bool
    api_key_present: bool
    contact_email_present: bool
    key_requirement: str | None = None
    terms_url: str | None = None
    data_license: str | None = None
    capabilities: dict[str, Any] | None = None
    capabilities_unavailable: str | None = None


class _EngineCache:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.value: EnginesView | None = None


def _tool_view(probe: ToolProbe) -> ToolView:
    return ToolView(
        name=probe.name,
        available=probe.available,
        version=probe.version,
        banner=probe.banner,
        executable_sha256=probe.executable_sha256,
        reason=probe.reason,
    )


def _probe_engines() -> EnginesView:
    tools = tuple(_tool_view(p) for p in probe_all())
    engines = build_engines(CiteProofConfig(), mode=RunMode.ONLINE)
    renderers = tuple(
        EngineView(name=s.name, available=s.available, engine=s.engine, reason=s.reason)
        for s in engines.statuses()
    )
    return EnginesView(
        tools=tuple(sorted(tools, key=lambda t: t.name)),
        renderers=tuple(sorted(renderers, key=lambda r: r.name)),
    )


@router.get("/health")
def health() -> Response:
    """Liveness: answers without a token."""
    return json_response(HealthView(status="ok", version=__version__))


@router.get("/version")
def version(services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The CiteProof version and every software version that determines results."""
    versions = software_versions(services.env.plugins)
    return json_response(
        VersionView(citeproof=__version__, api=API_PREFIX.rsplit("/", 1)[-1], versions=versions)
    )


@router.get("/engines")
def engines(request: Request, refresh: bool = False) -> Response:
    """Availability and versions of the tools and style renderers on this machine."""
    cache: _EngineCache = getattr(request.app.state, "engine_cache", None) or _EngineCache()
    request.app.state.engine_cache = cache
    with cache.lock:
        if cache.value is None or refresh:
            cache.value = _probe_engines()
        value = cache.value
    return json_response(value)


def _config(services: LocalServices, settings: ApiSettings, project: str | None) -> CiteProofConfig:
    plugins = services.env.plugins
    if project is not None:
        root = services.registry.root(project)
        return load_project_config(root, plugins=plugins, env=settings.env).config
    return load_config(
        project_root=Path.cwd(),
        known_providers=known_provider_names(plugins),
        project_file=None,
        env=settings.env,
    ).config


def _capabilities(cls: Any, config: CiteProofConfig, name: str) -> tuple[dict[str, Any] | None, str | None]:
    """The provider's declared capabilities (no request is sent: the transport is offline)."""
    if cls is None:
        return None, "no implementation is installed for this provider"
    ctx = provider_context(config, name)
    try:
        if hasattr(cls, "dataset"):
            instance = cls(NullDatasetIndex(), ctx)
        else:
            instance = cls(OfflineTerminal(clock=SystemClock()), ctx)
        caps = instance.capabilities()
    except Exception as exc:  # a plugin that cannot describe itself is reported, not fatal
        return None, f"the provider could not describe its capabilities ({type(exc).__name__})"
    data = export_jsonable(caps)
    return (data if isinstance(data, dict) else None), None


def _is_builtin(cls: Any) -> bool:
    return cls is not None and str(getattr(cls, "__module__", "")).startswith("citeproof.providers.")


@router.get("/providers")
def providers(
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    project: Annotated[str | None, Query(description="Use this project's configuration.")] = None,
) -> Response:
    """Every known provider, sorted by name, with its enabled flag and key presence."""
    config = _config(services, settings, project)
    plugins = services.env.plugins
    classes = provider_classes(plugins)
    roles = provider_roles(plugins)
    email = config.network.contact_email is not None
    views: list[ProviderView] = []
    for name in known_provider_names(plugins):
        pc = config.providers.get(name)
        caps, why = _capabilities(classes.get(name), config, name)
        role = roles.get(name, ProviderRole.SEARCH_REGISTRY)
        if caps is not None and isinstance(caps.get("role"), str):
            role = ProviderRole(caps["role"])
        views.append(
            ProviderView(
                name=name,
                role=role,
                builtin=_is_builtin(classes.get(name)),
                enabled=pc is not None and pc.enabled,
                counts_as_registry=role in _REGISTRY_ROLES,
                api_key_present=pc is not None and pc.api_key is not None,
                contact_email_present=email,
                key_requirement=caps.get("key_requirement") if caps else None,
                terms_url=caps.get("terms_url") if caps else None,
                data_license=caps.get("data_license") if caps else None,
                capabilities=caps,
                capabilities_unavailable=why,
            )
        )
    return json_response({"items": views, "total": len(views)})
