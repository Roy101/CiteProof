# ruff: noqa: RUF001 - look-alike letters (Kelvin sign, long s, Greek) are the point of these cases
"""The pure-Python RE2 fallback accepts, rejects and matches exactly like google-re2.

Every pattern of the built-in rules, a corpus of accepted and rejected patterns (same error
messages), match spans and groups on a text corpus, and a seeded differential sweep are
compared with the real ``re2`` module; the fallback must also take over when google-re2
cannot be imported.
"""

from __future__ import annotations

import builtins
import random
import time
from collections.abc import Iterator
from importlib import resources
from typing import Any

import pytest
import re2
import yaml  # type: ignore[import-untyped]

from citeproof.model import re2_fallback as fb
from citeproof.model.rules import MatchesArgs, re2_options


def _options() -> Any:
    opts = re2.Options()
    opts.log_errors = False
    return opts


def _compile_both(pattern: str) -> tuple[Any, str | None, Any, str | None]:
    try:
        real, real_err = re2.compile(pattern, _options()), None
    except re2.error as exc:
        real, real_err = None, str(exc)
    try:
        fall, fall_err = fb.compile(pattern, fb.Options()), None
    except fb.error as exc:
        fall, fall_err = None, str(exc)
    return real, real_err, fall, fall_err


def _spans(m: Any, groups: int) -> tuple[tuple[int, int], ...] | None:
    if m is None:
        return None
    return tuple(m.span(i) for i in range(groups + 1))


def _assert_same_matches(pattern: str, texts: list[str]) -> None:
    real, real_err, fall, fall_err = _compile_both(pattern)
    assert real_err is None and fall_err is None, (pattern, real_err, fall_err)
    assert fall.groups == real.groups
    for text in texts:
        for method in ("search", "match", "fullmatch"):
            want = _spans(getattr(real, method)(text), real.groups)
            got = _spans(getattr(fall, method)(text), fall.groups)
            assert got == want, (pattern, method, text)
        want_all = [_spans(m, real.groups) for m in real.finditer(text)]
        got_all = [_spans(m, fall.groups) for m in fall.finditer(text)]
        assert got_all == want_all, (pattern, "finditer", text)


# ----------------------------------------------------------------------------- rule patterns
def _walk_patterns(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pattern" and isinstance(value, str):
                yield value
            else:
                yield from _walk_patterns(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_patterns(item)


def _rule_patterns() -> list[str]:
    found: set[str] = set()
    for entry in resources.files("citeproof.data").joinpath("rules").iterdir():
        if entry.name.endswith((".yaml", ".yml")):
            found.update(_walk_patterns(yaml.safe_load(entry.read_text(encoding="utf-8"))))
    return sorted(found)


RULE_PATTERNS = _rule_patterns()

FIELD_TEXTS = [
    "",
    "2019",
    " 2019 ",
    "19",
    "2019a",
    "key#2",
    "key#",
    "label:smith",
    "Label:smith",
    "10.48550/arXiv.1706.03762",
    "10.48550/ARXIV.1706.03762",
    "10.1038/nature14539",
    "Müller–Schmidt, “Über” α-β",
    "line one\nline two",
    "x" * 300,
]


def test_rule_patterns_are_found() -> None:
    assert RULE_PATTERNS, "no rule patterns found in data/rules"


@pytest.mark.parametrize("pattern", RULE_PATTERNS)
def test_every_rule_pattern_behaves_like_re2(pattern: str) -> None:
    _assert_same_matches(pattern, FIELD_TEXTS)


# ----------------------------------------------------------------------------- accepted patterns
ACCEPTED = [
    r"abc",
    r"^\s*[0-9]{4}\s*$",
    r"(?i)^10\.48550/arxiv\.",
    r"a{2,5}?b",
    r"(?P<year>\d{4})-(?P<month>\d{2})",
    r"(?i)straße|STRASSE",
    r"(?i)k",
    r"(?s).+",
    r"(?m)^\w+$",
    r"(?U)a+",
    r"[[:alpha:]][[:digit:]]+",
    r"[^[:space:]]+",
    r"\pL+\p{Nd}*",
    r"\p{Greek}+",
    r"\PL",
    r"\p{^Lu}",
    r"\Qa.b*c\E+",
    r"\x41\x{1F600}",
    r"\101",
    r"[\w.-]+@[\w-]+\.\w+",
    r"\bword\b",
    r"\Bx\B",
    r"\Aabc\z",
    r"a|b|",
    r"()",
    r"(?:)",
    r"[a-c-e]",
    r"[]a]",
    r"(a)(b)?(c)*",
    r"((a|b)*c)+",
    r"[\d\D]",
    r"(?P<1a>x)",
    r"(?P<n>a)(?P<n>b)",
]


@pytest.mark.parametrize("pattern", ACCEPTED)
def test_accepted_patterns_match_like_re2(pattern: str) -> None:
    texts = [*FIELD_TEXTS, "abc", "aab", "aaaab", "2019-12", "STRASSE", "straße", "KELVIN", "K", "αβγ 12"]
    _assert_same_matches(pattern, texts)


# ----------------------------------------------------------------------------- rejected patterns
REJECTED = [
    r"(a)\1",  # backreference
    r"(?=a)",  # lookahead
    r"(?!a)",  # negative lookahead
    r"(?<=a)b",  # lookbehind
    r"(?<!a)b",  # negative lookbehind
    r"a++",  # possessive
    r"x**",  # double repetition
    r"(?>a)",  # atomic group
    r"\Z",
    r"\G",
    r"\cA",
    r"\e",
    r"\K",
    r"\R",
    r"\X",
    r"\h",
    r"\N{DIGIT ONE}",
    r"(?#comment)",
    r"(?P=name)",
    r"(?<n>x",
    r"(?x) a b",
    r"(?i",
    r"(?z)",
    r"a{1001}",
    r"(a{100}){100}",
    r"a{2,1}",
    r"*a",
    r"a|*",
    r"(*)",
    r"[z-a]",
    r"[a",
    r"[[:foo:]]",
    r"\p{Foo}",
    r"\pZ\p",
    r"(a",
    r"a)",
    "a\\",
    r"\8",
    r"\x{110000}",
    r"\x{",
    r"\xZ",
]


@pytest.mark.parametrize("pattern", REJECTED)
def test_rejected_patterns_fail_with_re2_messages(pattern: str) -> None:
    _, real_err, _, fall_err = _compile_both(pattern)
    assert real_err is not None, f"google-re2 accepts {pattern!r}; move it to ACCEPTED"
    assert fall_err == real_err


@pytest.mark.parametrize("pattern", [r"(a)\1", r"(?=x)", r"(?<=x)y"])
def test_rule_validation_rejects_non_re2_syntax(pattern: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from citeproof.model import rules

    monkeypatch.setattr(rules, "re2", fb)
    with pytest.raises(ValueError, match="invalid RE2 pattern"):
        MatchesArgs.model_validate({"ref": "entry.key", "pattern": pattern})
    assert isinstance(re2_options(), fb.Options)


def test_rule_validation_rejects_any_byte() -> None:
    """``\\C`` may stop inside a UTF-8 character, so rule patterns may not use it."""
    assert fb.uses_any_byte(r"a\C")
    assert not fb.uses_any_byte(r"a\\C")
    assert not fb.uses_any_byte(r"\Qa\C\E")
    assert not fb.uses_any_byte(r"(a)\1")
    with pytest.raises(ValueError, match="any byte"):
        MatchesArgs.model_validate({"ref": "entry.key", "pattern": r"x\C"})
    MatchesArgs.model_validate({"ref": "entry.key", "pattern": r"x\\C"})


# ----------------------------------------------------------------------------- API surface
def test_match_object_api() -> None:
    real = re2.compile(r"(?P<a>\d+)-(?P<b>x)?", _options())
    fall = fb.compile(r"(?P<a>\d+)-(?P<b>x)?")
    for text in ("id 12- tail", "7-x"):
        rm, fm = real.search(text), fall.search(text)
        assert rm is not None and fm is not None
        assert fm.group() == rm.group()
        assert fm.group(1, 2) == rm.group(1, 2)
        assert fm.group("a") == rm.group("a")
        assert fm.groups() == rm.groups()
        assert fm.groupdict() == rm.groupdict()
        assert (fm.start(), fm.end()) == (rm.start(), rm.end())
        assert fm.span(2) == rm.span(2)
    assert fall.pattern == real.pattern
    assert fall.groupindex == dict(real.groupindex)
    assert fb.compile(fall) is fall


def test_pos_and_endpos() -> None:
    real = re2.compile(r"\bab", _options())
    fall = fb.compile(r"\bab")
    text = "xab ab abab"
    for pos in range(len(text) + 1):
        for endpos in range(pos, len(text) + 1):
            assert _spans(fall.search(text, pos, endpos), 0) == _spans(real.search(text, pos, endpos), 0)


def test_error_argument_is_bytes_like_google_re2() -> None:
    with pytest.raises(fb.error) as caught:
        fb.compile(r"(a)\1")
    with pytest.raises(re2.error) as real:
        re2.compile(r"(a)\1", _options())
    assert caught.value.args == real.value.args


# ----------------------------------------------------------------------------- linear time
def test_matching_is_linear_time() -> None:
    """A pattern that backtracks exponentially in a backtracking engine finishes quickly."""
    pattern = fb.compile(r"(a|a)*(a|a)*b")
    started = time.monotonic()
    assert pattern.search("a" * 400) is None
    assert time.monotonic() - started < 10.0


# ----------------------------------------------------------------------------- differential sweep
_TOKENS = [
    "a", "b", "A", "k", "K", "s", "ſ", "K", "é", "É", "0", "_", " ", "\n", ".", "*", "+", "?",
    "*?", "+?", "{2}", "{1,3}", "{0,}", "(", ")", "(?:", "(?i)", "(?-i)", "(?m)", "(?s)", "(?U)", "(?i:",
    "|", "^", "$", "\\b", "\\B", "\\A", "\\z", "\\d", "\\D", "\\w", "\\W", "\\s", "\\S", "[ab]", "[^a]",
    "[a-c]", "[[:alpha:]]", "[^\\d]", "\\pL", "\\p{Lu}", "\\PL", "\\p{Greek}", "α", "Ω", "\\.",
    "\\Qa.\\E", "\\x41", "\\x{e9}", "[\\w-]", "(?P<n>", "\\1", "(?=",
]  # fmt: skip
_ALPHABET = ["a", "b", "A", "k", "K", "s", "S", "ſ", "K", "é", "É", "0", "_", " ", "\n", "α", "Ω", "-"]


@pytest.mark.parametrize("seed", [11, 12, 13])
def test_differential_sweep(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - a reproducible test corpus, not a secret
    for _ in range(400):
        pattern = "".join(rng.choice(_TOKENS) for _ in range(rng.randint(1, 6)))
        real, real_err, fall, fall_err = _compile_both(pattern)
        assert fall_err == real_err, pattern
        if real is None:
            continue
        texts = ["".join(rng.choice(_ALPHABET) for _ in range(rng.randint(0, 7))) for _ in range(6)]
        for text in texts:
            for method in ("search", "match", "fullmatch"):
                want = _spans(getattr(real, method)(text), real.groups)
                got = _spans(getattr(fall, method)(text), fall.groups)
                assert got == want, (pattern, method, text)


# ----------------------------------------------------------------------------- loading
@pytest.fixture
def fresh_choice() -> Iterator[None]:
    """Let a test decide the engine again, and restore the process-wide choice afterwards."""
    fb.load_re2.cache_clear()
    yield
    fb.load_re2.cache_clear()


def test_load_re2_prefers_google_re2(fresh_choice: None) -> None:
    assert fb.load_re2() is re2
    assert fb.engine_name(re2) == "google-re2"


def test_load_re2_falls_back_without_google_re2(monkeypatch: pytest.MonkeyPatch, fresh_choice: None) -> None:
    real_import = builtins.__import__

    def blocked(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "re2":
            raise ImportError("no module named re2")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    module = fb.load_re2()
    assert module is fb
    assert fb.engine_name(module) == fb.ENGINE_NAME


def test_load_re2_keeps_its_first_choice(monkeypatch: pytest.MonkeyPatch, fresh_choice: None) -> None:
    # google-re2 not importable at first (a frozen build before its DLLs are found), importable later:
    # every caller must still get the engine chosen first, so options and compile never mix.
    real_import = builtins.__import__
    blocked_once = {"done": False}

    def flaky(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "re2" and not blocked_once["done"]:
            blocked_once["done"] = True
            raise ImportError("DLL load failed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", flaky)
    first = fb.load_re2()
    second = fb.load_re2()
    assert first is fb
    assert second is first
    compiled = second.compile(r"a+b", second.Options())
    assert compiled.search("xaab") is not None
