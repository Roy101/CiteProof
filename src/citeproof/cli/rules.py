"""``citeproof rules list | show | validate | schema``: the rule catalogue and rule file checks.

* ``rules list`` lists every rule the configuration loads (built-in packs and the packs of
  ``rules.paths``) with its effective severity; ``--category``, ``--severity`` and ``--all``
  (include disabled and deprecated rules) filter the list.
* ``rules show ID`` prints one rule in full; ``--json`` prints its canonical JSON.
* ``rules validate FILE...`` loads rule files together with the built-in packs, as a run
  would, and prints every problem as ``file:line:col: location: message`` (exit status 2 when
  there is one).
* ``rules schema`` prints the legal reference paths per rule scope (``ref_catalogue``) and the
  JSON Schema of a rule file; ``--scope`` prints the paths of one scope, one per line.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Final

import typer

from citeproof.cli.common import Console, GlobalOptions, command, discover_plugins
from citeproof.cli.config import admin_config, admin_root, print_table
from citeproof.errors import InputError, RuleLoadError, UsageError
from citeproof.model.base import canonical_dumps
from citeproof.model.enums import RuleCategory, Severity
from citeproof.model.rules_context import SCOPE_ROOTS
from citeproof.pipeline.admin import CatalogueRule, rule_catalogue, rule_schema, validate_rule_texts

__all__ = ["RULES_HELP", "register"]

RULES_HELP: Final = """List, show and validate rules, and print the rule file schema.

\b
Examples:
  citeproof rules list
  citeproof rules list --category metadata --severity error
  citeproof rules show CP-SYN-004
  citeproof rules validate rules/acme.yaml
  citeproof rules schema --scope entry
"""

#: Largest rule file ``rules validate`` reads.
_MAX_RULE_FILE: Final = 2 * 1024 * 1024


def _catalogue(g: GlobalOptions) -> tuple[Console, list[CatalogueRule]]:
    root = admin_root(g)
    plugins = discover_plugins()
    loaded = admin_config(g, root, plugins=plugins)
    cat = rule_catalogue(loaded.config, project_root=str(root), plugins=plugins)
    c = Console.for_options(g)
    for name, missing in cat.unavailable_packs:
        c.note(f"note: rule pack {name} is not loaded: its checks are not available ({', '.join(missing)})")
    return c, list(cat.rules)


def _severity_label(r: CatalogueRule) -> str:
    if r.disabled:
        return "disabled"
    if r.rule.deprecated:
        return "deprecated"
    sev = r.effective_severity.value
    return sev if r.effective_severity is r.rule.severity else f"{sev}*"


_TONE: Final = {"error": "error", "warning": "warning", "info": "info"}


@command
def list_(
    category: Annotated[
        str | None,
        typer.Option(
            "--category",
            help="Only rules of this category (syntax, integrity, metadata, duplicates, consistency, style, "
            "status, coverage, extraction, engine).",
            metavar="NAME",
            show_default=False,
        ),
    ] = None,
    severity: Annotated[
        str | None,
        typer.Option(
            "--severity",
            help="Only rules with this effective severity (error, warning, info, off).",
            metavar="LEVEL",
            show_default=False,
        ),
    ] = None,
    show_all: Annotated[
        bool, typer.Option("--all", help="Also list disabled, switched-off and deprecated rules.")
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """List the rules the configuration loads."""
    cat_filter: RuleCategory | None = None
    if category is not None:
        try:
            cat_filter = RuleCategory(category.strip().lower())
        except ValueError:
            raise UsageError(
                f"unknown category {category!r} (use one of: {', '.join(c.value for c in RuleCategory)})"
            ) from None
    sev_filter: Severity | None = None
    if severity is not None:
        try:
            sev_filter = Severity(severity.strip().lower())
        except ValueError:
            raise UsageError(f"unknown severity {severity!r} (use error, warning, info or off)") from None
    c, rules = _catalogue(g)
    shown = [
        r
        for r in rules
        if (show_all or r.active or sev_filter is Severity.OFF)
        and (cat_filter is None or r.rule.category is cat_filter)
        and (sev_filter is None or r.effective_severity is sev_filter)
    ]
    rows = [[r.rule.id, _severity_label(r), r.rule.category.value, r.rule.scope, r.rule.name] for r in shown]
    if not rows:
        c.out("No rule matches.")
        return
    print_table(c, ["ID", "SEVERITY", "CATEGORY", "SCOPE", "NAME"], rows)
    hidden = len(rules) - len(shown)
    footer = f"{len(shown)} rule{'s' if len(shown) != 1 else ''}"
    if hidden and not show_all:
        footer += f" ({hidden} more disabled, switched off, deprecated or filtered out; --all lists them)"
    if any(_severity_label(r).endswith("*") for r in shown):
        footer += "; * severity changed by the configuration"
    c.out(c.style(footer, "muted"))


@command
def show(
    rule_id: Annotated[str, typer.Argument(help="Rule id, e.g. CP-SYN-004.", metavar="RULE_ID")],
    as_json: Annotated[bool, typer.Option("--json", help="Print the rule as canonical JSON.")] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Show one rule in full."""
    c, rules = _catalogue(g)
    wanted = rule_id.strip().upper()
    found = next((r for r in rules if r.rule.id.upper() == wanted), None)
    if found is None:
        close = sorted(r.rule.id for r in rules if r.rule.id.upper().startswith(wanted.rsplit("-", 1)[0]))
        hint = f" (rules in that area: {', '.join(close[:10])})" if close else ""
        raise UsageError(f"there is no rule {rule_id}{hint}; 'citeproof rules list --all' lists every rule")
    rule = found.rule
    if as_json:
        typer.echo(canonical_dumps(rule.model_dump(mode="json", by_alias=True)).decode("utf-8"), nl=False)
        return
    data = rule.model_dump(mode="json", by_alias=True, exclude_none=True)
    c.out(c.style(f"{rule.id}  {rule.name}", "heading"))
    c.out(rule.description)
    c.out("")
    fields = [
        (
            "severity",
            _severity_label(found)
            + (f" (default {rule.severity.value})" if _severity_label(found).endswith("*") else ""),
        ),
        ("category", rule.category.value),
        ("scope", rule.scope),
        ("field", rule.field or "-"),
        ("message", rule.message),
        ("formats", ", ".join(rule.applicable_formats)),
        ("styles", ", ".join(rule.applicable_styles)),
        ("correction", rule.correction_policy.mode.value),
        ("precision", rule.precision),
        ("version", rule.version),
        ("pack", found.pack),
    ]
    if rule.tags:
        fields.append(("tags", ", ".join(rule.tags)))
    if rule.help_uri:
        fields.append(("help", rule.help_uri))
    if rule.deprecated:
        fields.append(("deprecated", json.dumps(data.get("deprecated"), sort_keys=True)))
    width = max(len(k) for k, _ in fields)
    for k, v in fields:
        c.out(f"  {k:<{width}}  {v}")
    for title, key in (
        ("Preconditions", "preconditions"),
        ("Conditions", "conditions"),
        ("Required evidence", "required_evidence"),
    ):
        value = data.get(key)
        if value in (None, [], ()):
            continue
        c.out("")
        c.out(c.style(title, "heading"))
        for line in json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False).splitlines():
            c.out(f"  {line}")


@command
def validate(
    files: Annotated[
        list[Path] | None,
        typer.Argument(help="Rule files (YAML) to check.", metavar="FILE...", show_default=False),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Check rule files; every problem is printed as file:line:col: location: message."""
    if not files:
        raise UsageError("name at least one rule file, e.g. 'citeproof rules validate rules/acme.yaml'")
    here = Path.cwd()
    texts: list[tuple[str, str]] = []
    for f in files:
        full = f if f.is_absolute() else here / f
        if not full.is_file():
            raise InputError(f"rule file {f} does not exist")
        size = full.stat().st_size
        if size > _MAX_RULE_FILE:
            raise InputError(f"rule file {f} is larger than {_MAX_RULE_FILE // (1024 * 1024)} MB")
        try:
            text = full.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise InputError(f"rule file {f} is not UTF-8 text") from None
        texts.append((f.as_posix(), text.replace("\r\n", "\n")))
    loaded = admin_config(g, admin_root(g))
    result = validate_rule_texts(texts, plugins=discover_plugins(), with_builtin=loaded.config.rules.builtin)
    c = Console.for_options(g)
    if not result.ok:
        for line in result.errors:
            typer.echo(line)
        n = len(result.errors)
        c.error(
            f"{n} problem{'s' if n != 1 else ''} found in the rule file{'s' if len(files) != 1 else ''}",
            "Fix the lines listed above; 'citeproof rules schema' lists the reference paths rules may use.",
        )
        raise typer.Exit(RuleLoadError.exit_code)
    for name, count in result.rule_counts:
        c.out(f"{name}: {c.style('valid', 'verified')} ({count} rule{'s' if count != 1 else ''})")


@command
def schema(
    scope: Annotated[
        str | None,
        typer.Option(
            "--scope",
            help="Print only the reference paths of this scope (entry, citation, group, document).",
            metavar="SCOPE",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Print the reference paths rules may use (ref_catalogue) and the rule file JSON Schema."""
    doc = rule_schema()
    if scope is not None:
        key = scope.strip().lower()
        if key not in SCOPE_ROOTS:
            raise UsageError(f"unknown scope {scope!r} (use one of: {', '.join(sorted(SCOPE_ROOTS))})")
        for path in doc["ref_catalogue"][key]:
            typer.echo(path)
        return
    typer.echo(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False))


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="rules",
        help=RULES_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command("list", help="List the rules the configuration loads, with their effective severity.")(list_)
    sub.command("show", help="Show one rule in full (--json for its canonical JSON).")(show)
    sub.command(
        "validate",
        help="Check rule files together with the built-in rules; problems are printed as "
        "file:line:col: location: message.",
        no_args_is_help=True,
    )(validate)
    sub.command(
        "schema", help="Print the reference paths per scope (ref_catalogue) and the rule file JSON Schema."
    )(schema)
    app.add_typer(sub, name="rules")
