"""/rules, /rules/{id}, /rules/schema, POST /rules/validate and /projects/{pid}/rule-config.

* ``GET /rules`` lists the rule catalogue: every rule a run loads (the built-in packs and the
  packs of ``rules.paths``), with its default and effective severity and whether it is disabled.
  ``?project=`` evaluates the catalogue with that project's configuration (otherwise the
  defaults); filters ``?category=``, ``?severity=`` (effective), ``?active=`` and ``?q=`` (text
  in the id, name or description).
* ``GET /rules/{id}`` is one rule in full (conditions, required evidence, correction policy).
* ``GET /rules/schema`` lists the reference paths a condition may use per scope and the JSON
  Schema of a rule file.
* ``POST /rules/validate`` checks a rule file: the YAML text as the request body (or JSON
  ``{"name": ..., "text": ...}``). The file is loaded together with the built-in packs, as a
  run would load it, so clashes with built-in ids are found too. The answer is ``200`` with
  ``ok`` and, for an invalid file, every error with its line and column.
* ``GET /projects/{pid}/rule-config`` shows the project's rule configuration;
  ``PUT /projects/{pid}/rule-config`` with ``{"entries": [{"rule_id", "severity", "disabled"}]}``
  replaces it. An entry's ``severity`` (``error``, ``warning``, ``info`` or ``off``) overrides
  the rule's severity, ``null`` keeps what the configuration files say; ``disabled`` turns the
  rule off (or, when false, back on even if ``citeproof.toml`` disables it). The configuration
  is kept in the project state and applied to every later run of the project (and shown by
  ``citeproof config show``); ``--set`` overrides on the command line still win. To share it
  with CI, copy it into ``citeproof.toml`` (``[rules] severity_overrides`` and ``disabled``).
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from citeproof.api.app import DEFAULT_LIMIT, ApiSettings, get_services, get_settings, json_response, paginate
from citeproof.api.routes.suppressions import project_store
from citeproof.config.models import CiteProofConfig
from citeproof.errors import InputError, UsageError
from citeproof.model.base import CPModel
from citeproof.model.enums import RuleCategory, Severity
from citeproof.model.rules import Rule
from citeproof.pipeline.admin import (
    CatalogueRule,
    RuleCatalogue,
    rule_catalogue,
    rule_schema,
    validate_rule_texts,
)
from citeproof.pipeline.service_impl import (
    LocalServices,
    NotFoundError,
    load_project_config,
    project_rule_config,
)

__all__ = [
    "MAX_RULE_FILE_BYTES",
    "RuleConfigEntryView",
    "RuleConfigUpdate",
    "RuleConfigView",
    "RuleDetail",
    "RuleError",
    "RuleValidation",
    "RuleView",
    "router",
]

router = APIRouter(tags=["rules"])

#: Largest rule file accepted by ``POST /rules/validate``.
MAX_RULE_FILE_BYTES: Final = 1024 * 1024
_ERROR_LINE: Final = re.compile(
    r"^(?P<file>.*?):(?P<line>[0-9]+):(?P<column>[0-9]+): (?P<rest>.*)$", re.DOTALL
)
_NAME: Final = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_MAX_ENTRIES: Final = 2000


class RuleView(CPModel):
    """One rule of the catalogue."""

    id: str
    name: str
    category: RuleCategory
    scope: str
    description: str
    default_severity: Severity
    effective_severity: Severity
    disabled: bool
    active: bool
    deprecated: bool
    version: str
    precision: str
    tags: tuple[str, ...] = ()
    pack: str
    builtin: bool


class RuleDetail(CPModel):
    """A rule in full with how the configuration treats it."""

    rule: Rule
    pack: str
    builtin: bool
    effective_severity: Severity
    disabled: bool
    active: bool


class RuleError(CPModel):
    file: str | None = None
    line: int | None = None
    column: int | None = None
    location: str | None = None
    message: str
    text: str = Field(description="The loader's message exactly as 'citeproof rules validate' prints it.")


class RuleValidation(CPModel):
    ok: bool
    errors: tuple[RuleError, ...] = ()
    rule_counts: dict[str, int] = Field(default_factory=dict)


class RuleConfigEntryView(CPModel):
    rule_id: str = Field(min_length=1, max_length=40)
    severity: Severity | None = None
    disabled: bool = False


class RuleConfigUpdate(CPModel):
    """Body of ``PUT /projects/{pid}/rule-config``: the complete new rule configuration."""

    entries: tuple[RuleConfigEntryView, ...] = Field(default=(), max_length=_MAX_ENTRIES)


class RuleConfigView(CPModel):
    project_id: str
    entries: tuple[RuleConfigEntryView, ...] = ()
    effective_severity_overrides: dict[str, Severity] = Field(default_factory=dict)
    effective_disabled: tuple[str, ...] = ()


def _config(
    services: LocalServices, settings: ApiSettings, project: str | None
) -> tuple[CiteProofConfig, str]:
    if project is None or not project.strip():
        return CiteProofConfig(), "."
    root = services.registry.root(project.strip())
    return load_project_config(root, plugins=services.env.plugins, env=settings.env).config, str(root)


def _catalogue(services: LocalServices, settings: ApiSettings, project: str | None) -> RuleCatalogue:
    config, root = _config(services, settings, project)
    return rule_catalogue(config, project_root=root, plugins=services.env.plugins)


def _view(entry: CatalogueRule) -> RuleView:
    rule = entry.rule
    return RuleView(
        id=rule.id,
        name=rule.name,
        category=rule.category,
        scope=rule.scope,
        description=rule.description,
        default_severity=rule.severity,
        effective_severity=entry.effective_severity,
        disabled=entry.disabled,
        active=entry.active,
        deprecated=bool(rule.deprecated),
        version=rule.version,
        precision=rule.precision,
        tags=rule.tags,
        pack=entry.pack,
        builtin=entry.builtin,
    )


def _category(value: str | None) -> RuleCategory | None:
    if value is None or not value.strip():
        return None
    try:
        return RuleCategory(value.strip().lower())
    except ValueError:
        raise UsageError(
            f"unknown category {value!r} (use one of: {', '.join(c.value for c in RuleCategory)})"
        ) from None


def _severity(value: str | None) -> Severity | None:
    if value is None or not value.strip():
        return None
    try:
        return Severity(value.strip().lower())
    except ValueError:
        raise UsageError(
            f"unknown severity {value!r} (use one of: {', '.join(s.value for s in Severity)})"
        ) from None


@router.get("/rules")
def list_rules(
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    project: Annotated[
        str | None, Query(max_length=100, description="Use this project's configuration.")
    ] = None,
    category: str | None = None,
    severity: str | None = None,
    active: bool | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """The rule catalogue with default and effective severities."""
    wanted_category = _category(category)
    wanted_severity = _severity(severity)
    needle = (q or "").strip().casefold()
    catalogue = _catalogue(services, settings, project)
    views = [
        _view(e)
        for e in catalogue.rules
        if (wanted_category is None or e.rule.category is wanted_category)
        and (wanted_severity is None or e.effective_severity is wanted_severity)
        and (active is None or e.active is active)
        and (not needle or needle in f"{e.rule.id}\n{e.rule.name}\n{e.rule.description}".casefold())
    ]
    scope = (
        f"rules:{(project or '').strip()}:{wanted_category.value if wanted_category else ''}:"
        f"{wanted_severity.value if wanted_severity else ''}:{active}:{needle}"
    )
    response = paginate(views, key=lambda v: (v.id,), scope=scope, cursor=cursor, limit=limit)
    response.headers["X-CiteProof-Rules-Hash"] = catalogue.rules_hash
    return response


@router.get("/rules/schema")
def get_rule_schema() -> Response:
    """Reference paths per scope and the JSON Schema of a rule file."""
    return json_response(rule_schema())


@router.get("/rules/{rule_id}")
def get_rule(
    rule_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    project: Annotated[str | None, Query(max_length=100)] = None,
) -> Response:
    """One rule in full."""
    entry = _catalogue(services, settings, project).get(rule_id)
    if entry is None:
        raise NotFoundError(f"there is no rule {rule_id!r}: GET /rules lists them")
    return json_response(
        RuleDetail(
            rule=entry.rule,
            pack=entry.pack,
            builtin=entry.builtin,
            effective_severity=entry.effective_severity,
            disabled=entry.disabled,
            active=entry.active,
        )
    )


def _error(text: str) -> RuleError:
    match = _ERROR_LINE.match(text)
    if match is None:
        return RuleError(message=text, text=text)
    rest = match["rest"]
    location, sep, message = rest.partition(": ")
    if not sep:
        location, message = "", rest
    return RuleError(
        file=match["file"],
        line=int(match["line"]),
        column=int(match["column"]),
        location=location or None,
        message=message,
        text=text,
    )


def _validation_input(request_type: str, body: bytes, name: str | None) -> tuple[str, str]:
    if len(body) > MAX_RULE_FILE_BYTES:
        raise InputError(f"the rule file is larger than {MAX_RULE_FILE_BYTES} bytes")
    if request_type == "application/json":
        try:
            data: Any = json.loads(body)
        except ValueError:
            raise UsageError('send the rule file as YAML text, or JSON {"name": ..., "text": ...}') from None
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise UsageError('a JSON body needs "text" (the YAML rule file) and may give "name"')
        given = data.get("name")
        name = given if isinstance(given, str) else name
        text = data["text"]
    else:
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise InputError("the rule file is not UTF-8 text") from None
    file_name = (name or "rules.yaml").strip()
    if not _NAME.fullmatch(file_name):
        raise UsageError("name must be a plain file name such as my-rules.yaml")
    if not text.strip():
        raise UsageError("the rule file is empty: send the YAML text as the request body")
    return file_name, text.replace("\r\n", "\n")


@router.post("/rules/validate")
async def validate_rules(
    request: Request,
    services: Annotated[LocalServices, Depends(get_services)],
    name: Annotated[str | None, Query(max_length=100, description="File name used in messages.")] = None,
    builtin: Annotated[bool, Query(description="Load together with the built-in packs.")] = True,
) -> Response:
    """Validate a rule file; every error carries its line and column."""
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_RULE_FILE_BYTES:
            raise InputError(f"the rule file is larger than {MAX_RULE_FILE_BYTES} bytes")
    request_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    file_name, text = _validation_input(request_type, bytes(body), name)
    check = await run_in_threadpool(
        validate_rule_texts, [(file_name, text)], plugins=services.env.plugins, with_builtin=builtin
    )
    return json_response(
        RuleValidation(
            ok=check.ok,
            errors=tuple(_error(line) for line in check.errors),
            rule_counts=dict(check.rule_counts),
        )
    )


def _rule_config_view(services: LocalServices, settings: ApiSettings, project_id: str) -> RuleConfigView:
    root = services.registry.root(project_id)
    entries = project_rule_config(root)
    config = load_project_config(root, plugins=services.env.plugins, env=settings.env).config
    return RuleConfigView(
        project_id=project_id,
        entries=tuple(
            RuleConfigEntryView(rule_id=e.rule_id, severity=e.severity, disabled=e.disabled) for e in entries
        ),
        effective_severity_overrides=dict(sorted(config.rules.severity_overrides.items())),
        effective_disabled=tuple(sorted(config.rules.disabled)),
    )


@router.get("/projects/{project_id}/rule-config")
def get_rule_config(
    project_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """The project's stored rule configuration and the resulting overrides."""
    return json_response(_rule_config_view(services, settings, project_id))


@router.put("/projects/{project_id}/rule-config")
def put_rule_config(
    project_id: str,
    body: RuleConfigUpdate,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """Replace the project's rule configuration (severity overrides and disabled rules)."""
    root = services.registry.root(project_id)
    base = load_project_config(
        root, plugins=services.env.plugins, env=settings.env, rule_overlay=False
    ).config
    catalogue = rule_catalogue(base, project_root=str(root), plugins=services.env.plugins)
    wanted: dict[str, RuleConfigEntryView] = {}
    for entry in body.entries:
        found = catalogue.get(entry.rule_id)
        if found is None:
            raise UsageError(f"there is no rule {entry.rule_id!r}: GET /rules lists the rule ids")
        if found.rule.id in wanted:
            raise UsageError(f"rule {found.rule.id} is listed twice")
        wanted[found.rule.id] = RuleConfigEntryView(
            rule_id=found.rule.id, severity=entry.severity, disabled=entry.disabled
        )
    with project_store(services, project_id) as store:
        for existing in store.rule_config():
            if existing.rule_id not in wanted:
                store.delete_rule_config(existing.rule_id)
        for rule_id, entry in sorted(wanted.items()):
            if entry.severity is None and not entry.disabled and rule_id not in base.rules.disabled:
                store.delete_rule_config(rule_id)  # changes nothing: not kept
            else:
                store.set_rule_config(rule_id, severity=entry.severity, disabled=entry.disabled)
    return json_response(_rule_config_view(services, settings, project_id))
