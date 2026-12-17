"""Load and merge configuration: defaults < user TOML < project citeproof.toml < env secrets < CLI
--set overrides (stdlib tomllib). Rejects unknown keys with file:line context; never invents
secrets.

Layers, lowest to highest precedence (ARCHITECTURE.md section 15):

1. ``defaults``: ``CiteProofConfig()`` (no secrets);
2. the user file, ``$XDG_CONFIG_HOME/citeproof/config.toml`` (default
   ``~/.config/citeproof/config.toml`` on Linux, ``~/Library/Application Support/citeproof``
   on macOS, ``%APPDATA%\\citeproof`` on Windows: :func:`default_user_config_path`); skipped
   when absent unless given explicitly;
3. the project file ``<project root>/citeproof.toml``; skipped when absent unless given
   explicitly. Secrets in it are applied but produce a ``config.secret_in_project_file``
   warning;
4. the environment, secrets only: ``CITEPROOF_CONTACT_EMAIL`` and
   ``CITEPROOF_<PROVIDER>_API_KEY`` for provider sections that exist after layer 3 (an
   environment variable never creates or enables a provider). Empty values are ignored;
5. CLI overrides: ``--set section.key=value`` (the value is parsed as a TOML value; if
   that fails it is taken as a string) and then values of dedicated flags such as
   ``--style``. Secrets cannot be set on the command line (shell history, process list).

Tables merge recursively; scalars and arrays replace. The merged document is validated
once by :class:`~citeproof.config.models.CiteProofConfig` (``extra="forbid"``). Every
error names the layer that supplied the offending key: ``file:line: path: message`` for
files, ``environment VAR: ...`` and ``--set key=value: ...`` otherwise. Provider sections
are validated against the names known at load time (built-in registry plus plugins),
passed in by the caller because this module may not import ``providers``.

:func:`render_config` produces the ``config show`` text: TOML that never contains secret
values (only whether a secret is set).
"""

from __future__ import annotations

import os
import re
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from citeproof.config.models import CiteProofConfig
from citeproof.config.userdirs import SystemName, system_name, user_dirs
from citeproof.errors import ConfigError
from citeproof.model.fields import Diagnostic

__all__ = [
    "CONFIG_FILE_NAME",
    "MAX_CONFIG_BYTES",
    "SECRET_ENV_EMAIL",
    "ConfigLayer",
    "LoadedConfig",
    "default_user_config_path",
    "is_secret_path",
    "load_config",
    "parse_set_override",
    "provider_env_var",
    "render_config",
    "toml_key_lines",
]

CONFIG_FILE_NAME = "citeproof.toml"
SECRET_ENV_EMAIL = "CITEPROOF_CONTACT_EMAIL"  # noqa: S105 - a variable name, not a secret
#: Configuration files are small; anything larger is refused before parsing.
MAX_CONFIG_BYTES = 1024 * 1024

LayerKind = Literal["defaults", "user", "project", "env", "cli"]
KeyPath = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConfigLayer:
    """One configuration source that contributed to the merged document."""

    kind: LayerKind
    label: str  # file label, "environment" or "command line"
    data: dict[str, Any]
    key_lines: dict[KeyPath, int]
    env_names: dict[KeyPath, str]
    set_args: dict[KeyPath, str]


@dataclass(frozen=True, slots=True)
class LoadedConfig:
    """The validated configuration, the layers used (lowest first) and load warnings."""

    config: CiteProofConfig
    layers: tuple[ConfigLayer, ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(layer.label for layer in self.layers)


# -- secrets -------------------------------------------------------------------------------------


def is_secret_path(path: Sequence[str]) -> bool:
    """True for the configuration keys that hold secrets (``SecretStr`` fields)."""
    p = tuple(path)
    return p == ("network", "contact_email") or (len(p) == 3 and p[0] == "providers" and p[2] == "api_key")


def _secret_paths(data: Mapping[str, Any], prefix: KeyPath = ()) -> list[KeyPath]:
    out: list[KeyPath] = []
    for key, value in data.items():
        path = (*prefix, str(key))
        if is_secret_path(path):
            out.append(path)
        elif isinstance(value, Mapping):
            out.extend(_secret_paths(value, path))
    return sorted(out)


def provider_env_var(provider: str) -> str:
    return f"CITEPROOF_{re.sub(r'[^A-Za-z0-9]', '_', provider).upper()}_API_KEY"


# -- TOML key locations --------------------------------------------------------------------------

_BARE_KEY = re.compile(r"[A-Za-z0-9_\-]+")
_BASIC_ESC = re.compile(r'\\(u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|["\\bfnrte/])')
_ESC_MAP = {
    '"': '"',
    "\\": "\\",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "e": "\x1b",
    "/": "/",
}


def _unescape(s: str) -> str:
    def repl(m: re.Match[str]) -> str:
        g = m.group(1)
        if g[0] in "uU":
            return chr(int(g[1:], 16))
        return _ESC_MAP[g]

    return _BASIC_ESC.sub(repl, s)


class _KeyScanner:
    """Maps every key path of a (syntactically valid) TOML document to its 1-based line.

    It only needs to be right for documents that ``tomllib`` already accepted, so it is
    lenient: it understands tables, arrays of tables, dotted and quoted keys, inline
    tables, arrays and all four string forms (to skip their content).
    """

    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0
        self.line = 1
        self.lines: dict[KeyPath, int] = {}

    # low-level helpers
    def _peek(self, n: int = 1) -> str:
        return self.s[self.i : self.i + n]

    def _adv(self, n: int = 1) -> None:
        chunk = self.s[self.i : self.i + n]
        self.line += chunk.count("\n")
        self.i += n

    def _skip_ws(self, newlines: bool) -> None:
        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t\r" or (newlines and c == "\n"):
                self._adv()
            elif c == "#":
                while self.i < len(self.s) and self.s[self.i] != "\n":
                    self._adv()
            else:
                return

    def _record(self, path: KeyPath, line: int) -> None:
        for k in range(1, len(path) + 1):
            self.lines.setdefault(path[:k], line)

    # strings and keys
    def _string(self) -> str:
        if self._peek(3) in ('"""', "'''"):
            q = self._peek(3)
            self._adv(3)
            start = self.i
            while self.i < len(self.s):
                if q == '"""' and self._peek() == "\\":
                    self._adv(2)
                    continue
                if self._peek(3) == q:
                    # up to two extra quotes may belong to the content
                    while self._peek(4) == q + q[0]:
                        self._adv()
                    body = self.s[start : self.i]
                    self._adv(3)
                    return body
                self._adv()
            return self.s[start:]
        q = self._peek()
        self._adv()
        start = self.i
        while self.i < len(self.s) and self._peek() != q:
            if q == '"' and self._peek() == "\\":
                self._adv(2)
                continue
            if self._peek() == "\n":
                break
            self._adv()
        body = self.s[start : self.i]
        self._adv()
        return _unescape(body) if q == '"' else body

    def _key(self) -> KeyPath:
        parts: list[str] = []
        while True:
            self._skip_ws(newlines=False)
            c = self._peek()
            if c in ('"', "'"):
                parts.append(self._string())
            else:
                m = _BARE_KEY.match(self.s, self.i)
                if not m:
                    break
                parts.append(m.group(0))
                self._adv(m.end() - self.i)
            self._skip_ws(newlines=False)
            if self._peek() == ".":
                self._adv()
                continue
            break
        return tuple(parts)

    # values
    def _value(self, path: KeyPath) -> None:
        self._skip_ws(newlines=False)
        c = self._peek()
        if c in ('"', "'"):
            self._string()
        elif c == "[":
            self._adv()
            while self.i < len(self.s):
                self._skip_ws(newlines=True)
                if self._peek() == "]":
                    self._adv()
                    return
                if self._peek() == ",":
                    self._adv()
                    continue
                self._value(path)
        elif c == "{":
            self._adv()
            while self.i < len(self.s):
                self._skip_ws(newlines=True)
                if self._peek() == "}":
                    self._adv()
                    return
                if self._peek() == ",":
                    self._adv()
                    continue
                line = self.line
                sub = self._key()
                if not sub:  # malformed: give up on this inline table
                    self._adv()
                    continue
                self._record((*path, *sub), line)
                self._skip_ws(newlines=False)
                if self._peek() == "=":
                    self._adv()
                self._value((*path, *sub))
        else:
            while self.i < len(self.s) and self._peek() not in ",]}\n#":
                self._adv()

    def scan(self) -> dict[KeyPath, int]:
        table: KeyPath = ()
        while self.i < len(self.s):
            self._skip_ws(newlines=True)
            if self.i >= len(self.s):
                break
            line = self.line
            if self._peek() == "[":
                double = self._peek(2) == "[["
                self._adv(2 if double else 1)
                table = self._key()
                self._record(table, line)
                self._skip_ws(newlines=False)
                self._adv(2 if double else 1)
                continue
            key = self._key()
            if not key:
                # not a key: skip the rest of the line
                while self.i < len(self.s) and self._peek() != "\n":
                    self._adv()
                continue
            path = (*table, *key)
            self._record(path, line)
            self._skip_ws(newlines=False)
            if self._peek() == "=":
                self._adv()
            self._value(path)
        return self.lines


def toml_key_lines(text: str) -> dict[KeyPath, int]:
    """1-based line of every key path (and table header) of a TOML document."""
    return _KeyScanner(text).scan()


# -- layers --------------------------------------------------------------------------------------

_TOML_POS = re.compile(r"\(at line (\d+), column (\d+)\)")


def _read_toml(path: Path, label: str) -> tuple[dict[str, Any], dict[KeyPath, int]]:
    try:
        st = path.stat()
        if st.st_size > MAX_CONFIG_BYTES:
            raise ConfigError(f"{label}: configuration file is larger than {MAX_CONFIG_BYTES} bytes")
        with path.open("rb") as fh:
            raw = fh.read(MAX_CONFIG_BYTES + 1)
    except OSError as exc:
        raise ConfigError(f"{label}: cannot read configuration file ({exc.strerror})") from None
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(f"{label}: configuration file is larger than {MAX_CONFIG_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        line = raw[: exc.start].count(b"\n") + 1
        raise ConfigError(f"{label}:{line}: configuration files must be UTF-8") from None
    text = text.removeprefix("\ufeff")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        msg = str(exc)
        m = _TOML_POS.search(msg)
        where = f"{label}:{m.group(1)}:{m.group(2)}" if m else label
        reason = _TOML_POS.sub("", msg).strip()
        raise ConfigError(f"{where}: invalid TOML: {reason}") from None
    return data, toml_key_lines(text)


def default_user_config_path(
    env: Mapping[str, str] | None = None, *, system: SystemName | None = None
) -> Path | None:
    """The user configuration file ``config.toml`` in the per-user configuration directory.

    An absolute ``$XDG_CONFIG_HOME`` wins on every system (a relative one is ignored, XDG Base
    Directory specification); otherwise ``~/.config/citeproof`` on Linux,
    ``~/Library/Application Support/citeproof`` on macOS and ``%APPDATA%\\citeproof`` on
    Windows (:func:`citeproof.config.userdirs.user_dirs`). ``system`` defaults to the running
    operating system. Returns None when no home directory can be determined.
    """
    environ = os.environ if env is None else env
    target: SystemName = system if system is not None else system_name(sys.platform)
    try:
        home: Path | None = Path.home()
    except RuntimeError:
        home = None
    return user_dirs(environ, target, home).config_file


_SET_KEY = re.compile(r"^[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+)*$")


def parse_set_override(arg: str) -> tuple[KeyPath, Any]:
    """Parse ``section.key=value``; the value is a TOML value, or else a plain string."""
    key, sep, value = arg.partition("=")
    key = key.strip()
    if not sep or not _SET_KEY.match(key):
        raise ConfigError(f"--set {arg}: expected section.key=value")
    value = value.strip()
    try:
        parsed: Any = tomllib.loads(f"v = {value}")["v"]
    except tomllib.TOMLDecodeError:
        parsed = value
    return tuple(key.split(".")), parsed


def _nest(path: KeyPath, value: Any) -> dict[str, Any]:
    out: dict[str, Any] = {path[-1]: value}
    for part in reversed(path[:-1]):
        out = {part: out}
    return out


#: Alternative spellings of configuration keys -> the field they set (merged as that field).
KEY_ALIASES: dict[KeyPath, str] = {("sandbox", "allow_unsandboxed_styles"): "allow_unisolated"}


def _merge(base: dict[str, Any], top: Mapping[str, Any], origin: dict[KeyPath, int], index: int) -> None:
    """Merge ``top`` into ``base`` in place; ``origin`` maps each touched path to the layer."""

    def walk(b: dict[str, Any], t: Mapping[str, Any], prefix: KeyPath) -> None:
        for raw_key, value in t.items():
            key = KEY_ALIASES.get((*prefix, raw_key), raw_key)
            path = (*prefix, key)
            origin[path] = index
            if isinstance(value, Mapping) and isinstance(b.get(key), dict):
                walk(b[key], value, path)
            elif isinstance(value, Mapping):
                b[key] = {}
                walk(b[key], value, path)
            else:
                b[key] = value

    walk(base, top, ())


# -- error reporting -----------------------------------------------------------------------------


def _where(
    layers: Sequence[ConfigLayer], origin: Mapping[KeyPath, int], path: KeyPath
) -> tuple[int, int, str]:
    """(layer index, line, prefix) for the longest prefix of ``path`` with a known origin."""
    for k in range(len(path), 0, -1):
        idx = origin.get(path[:k])
        if idx is None:
            continue
        layer = layers[idx]
        if layer.kind in ("user", "project"):
            line = layer.key_lines.get(path[:k])
            if line is None:
                # the key came from this file but the scanner did not see it: use its table
                for j in range(k - 1, 0, -1):
                    line = layer.key_lines.get(path[:j])
                    if line is not None:
                        break
            return idx, line or 0, f"{layer.label}:{line}" if line else layer.label
        if layer.kind == "env":
            var = layer.env_names.get(path[:k], "")
            return idx, 0, f"environment {var}"
        if layer.kind == "cli":
            arg = layer.set_args.get(path[:k], ".".join(path[:k]))
            return idx, 0, f"--set {arg}"
        return idx, 0, "defaults"
    return 0, 0, "configuration"


def _validation_messages(
    exc: ValidationError, layers: Sequence[ConfigLayer], origin: Mapping[KeyPath, int]
) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for err in exc.errors(include_url=False, include_input=False):
        loc = tuple(str(x) for x in err["loc"])
        idx, line, where = _where(layers, origin, loc)
        dotted = ".".join(loc) if loc else "(root)"
        msg = (
            "unknown key"
            if err["type"] == "extra_forbidden"
            else str(err["msg"]).removeprefix("Value error, ")
        )
        out.append((idx, line, f"{where}: {dotted}: {msg}"))
    return out


def _raise(messages: list[tuple[int, int, str]]) -> None:
    lines = [m for _, _, m in sorted(set(messages))]
    raise ConfigError("invalid configuration:\n  " + "\n  ".join(lines))


# -- loading -------------------------------------------------------------------------------------


def _file_layer(kind: LayerKind, path: Path, label: str) -> ConfigLayer:
    data, lines = _read_toml(path, label)
    return ConfigLayer(kind=kind, label=label, data=data, key_lines=lines, env_names={}, set_args={})


def _project_label(project_file: Path, project_root: Path) -> str:
    try:
        return project_file.resolve().relative_to(project_root.resolve()).as_posix()
    except (OSError, ValueError):
        return project_file.name


def load_config(
    *,
    project_root: str | os.PathLike[str],
    known_providers: Iterable[str],
    user_file: str | os.PathLike[str] | Literal["default"] | None = "default",
    project_file: str | os.PathLike[str] | Literal["default"] | None = "default",
    env: Mapping[str, str] | None = None,
    overrides: Sequence[str] = (),
    flag_values: Mapping[str, Any] | None = None,
) -> LoadedConfig:
    """Load, merge and validate the configuration.

    ``user_file`` / ``project_file``: ``"default"`` uses the standard location and skips a
    missing file; ``None`` skips the layer; a path must exist. ``env`` defaults to
    ``os.environ``. ``overrides`` are ``--set`` arguments; ``flag_values`` maps dotted keys to
    already-typed values from dedicated CLI flags (applied after ``--set``).
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    root = Path(project_root)
    known = sorted(set(known_providers))

    defaults = CiteProofConfig().model_dump(mode="json")
    layers: list[ConfigLayer] = [
        ConfigLayer(kind="defaults", label="defaults", data=defaults, key_lines={}, env_names={}, set_args={})
    ]

    if user_file == "default":
        user_candidate = default_user_config_path(environ)
        if user_candidate is not None and user_candidate.is_file():
            layers.append(_file_layer("user", user_candidate, str(user_candidate)))
    elif user_file is not None:
        p = Path(user_file)
        if not p.is_file():
            raise ConfigError(f"{p}: user configuration file does not exist")
        layers.append(_file_layer("user", p, str(p)))

    if project_file == "default":
        candidate = root / CONFIG_FILE_NAME
        if candidate.is_file():
            layers.append(_file_layer("project", candidate, _project_label(candidate, root)))
    elif project_file is not None:
        p = Path(project_file)
        if not p.is_file():
            raise ConfigError(f"{p}: project configuration file does not exist")
        layers.append(_file_layer("project", p, _project_label(p, root)))

    merged: dict[str, Any] = {}
    origin: dict[KeyPath, int] = {}
    for idx, layer in enumerate(layers):
        _merge(merged, layer.data, origin, idx)

    diagnostics: list[Diagnostic] = []
    for layer in layers:
        if layer.kind != "project":
            continue
        for sp in _secret_paths(layer.data):
            diagnostics.append(
                Diagnostic(
                    code="config.secret_in_project_file",
                    args={"file": layer.label, "key": ".".join(sp)},
                )
            )

    # layer 4: environment secrets
    env_data: dict[str, Any] = {}
    env_names: dict[KeyPath, str] = {}
    email = environ.get(SECRET_ENV_EMAIL, "")
    if email:
        env_data.setdefault("network", {})["contact_email"] = email
        env_names[("network", "contact_email")] = SECRET_ENV_EMAIL
    providers = merged.get("providers")
    if isinstance(providers, dict):
        for name in sorted(providers):
            var = provider_env_var(name)
            key = environ.get(var, "")
            if key:
                env_data.setdefault("providers", {}).setdefault(name, {})["api_key"] = key
                env_names[("providers", name, "api_key")] = var
    if env_data:
        layers.append(
            ConfigLayer(
                kind="env", label="environment", data=env_data, key_lines={}, env_names=env_names, set_args={}
            )
        )
        _merge(merged, env_data, origin, len(layers) - 1)

    # layer 5: command line
    cli_data: dict[str, Any] = {}
    set_args: dict[KeyPath, str] = {}
    items: list[tuple[KeyPath, Any, str]] = []
    for arg in overrides:
        path, value = parse_set_override(arg)
        items.append((path, value, arg))
    for dotted, value in (flag_values or {}).items():
        if not _SET_KEY.match(dotted):
            raise ConfigError(f"invalid configuration key {dotted!r}")
        items.append((tuple(dotted.split(".")), value, f"{dotted}={value}"))
    for path, value, arg in items:
        if any(is_secret_path(path[:k]) for k in range(1, len(path) + 1)) or _secret_paths(
            _nest(path, value)
        ):
            raise ConfigError(
                f"--set {'.'.join(path)}: secrets come only from the user configuration file or "
                "the environment"
            )
        _merge(cli_data, _nest(path, value), {}, 0)
        for k in range(1, len(path) + 1):
            set_args[path[:k]] = arg
    if cli_data:
        layers.append(
            ConfigLayer(
                kind="cli", label="command line", data=cli_data, key_lines={}, env_names={}, set_args=set_args
            )
        )
        _merge(merged, cli_data, origin, len(layers) - 1)

    # provider names: checked first so the error carries file:line
    messages: list[tuple[int, int, str]] = []
    if isinstance(merged.get("providers"), dict):
        for name in sorted(merged["providers"]):
            if name not in known:
                idx, line, where = _where(layers, origin, ("providers", name))
                messages.append(
                    (idx, line, f"{where}: providers.{name}: unknown provider (known: {', '.join(known)})")
                )
    if messages:
        _raise(messages)

    try:
        config = CiteProofConfig.model_validate(merged)
    except ValidationError as exc:
        _raise(_validation_messages(exc, layers, origin))
        raise  # pragma: no cover - _raise always raises
    config.check_provider_names(known)

    if config.sandbox.allow_unisolated:
        diagnostics.append(Diagnostic(code="config.sandbox_unisolated"))

    return LoadedConfig(
        config=config,
        layers=tuple(layers),
        diagnostics=tuple(sorted(diagnostics, key=lambda d: (d.code, sorted(d.args.items())))),
    )


# -- config show ---------------------------------------------------------------------------------

_BARE_OK = re.compile(r"^[A-Za-z0-9_\-]+$")


def _toml_key(k: str) -> str:
    return k if _BARE_OK.match(k) else _toml_str(k)


def _toml_str(s: str) -> str:
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif o < 0x20 or o == 0x7F:
            out.append(f"\\u{o:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, str):
        return _toml_str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, Mapping):
        if not v:
            return "{}"
        return (
            "{ " + ", ".join(f"{_toml_key(str(k))} = {_toml_value(x)}" for k, x in sorted(v.items())) + " }"
        )
    raise TypeError(f"cannot render {type(v).__name__} as TOML")


class _Secret:
    """Marker for a configured secret in :func:`render_config`."""


_SECRET_SET = _Secret()


def _python_dump(config: CiteProofConfig) -> dict[str, Any]:
    """JSON-like dump that keeps SecretStr objects (to mark them) instead of masking text."""
    plain = config.model_dump(mode="json")

    def put_secrets(d: dict[str, Any], prefix: KeyPath) -> None:
        for k, v in d.items():
            path = (*prefix, k)
            if is_secret_path(path) and v is not None:
                d[k] = _SECRET_SET
            elif isinstance(v, dict):
                put_secrets(v, path)

    put_secrets(plain, ())
    return plain


def render_config(config: CiteProofConfig) -> str:
    """TOML text of the effective configuration for ``config show``.

    Secret values are never printed: a configured secret appears as the comment
    ``# key = <set, hidden>`` and an unset one as ``# key = <not set>``; other unset (None)
    values appear as ``# key = <not set>`` too, because TOML has no null. Parsing the
    output and loading it again gives the same configuration without its secrets.
    """
    data = _python_dump(config)
    lines: list[str] = [f"# config_hash = {config.config_hash()}"]

    def emit(table: KeyPath, d: Mapping[str, Any]) -> None:
        scalars = [(k, v) for k, v in d.items() if not isinstance(v, dict) or not v]
        tables = [(k, v) for k, v in d.items() if isinstance(v, dict) and v]
        if table and (scalars or not tables):
            lines.append("")
            lines.append("[" + ".".join(_toml_key(p) for p in table) + "]")
        for k, v in scalars:
            if v is _SECRET_SET:
                lines.append(f"# {_toml_key(k)} = <set, hidden>")
            elif v is None:
                lines.append(f"# {_toml_key(k)} = <not set>")
            else:
                lines.append(f"{_toml_key(k)} = {_toml_value(v)}")
        for k, v in tables:
            emit((*table, k), v)

    emit((), data)
    return "\n".join(lines) + "\n"
