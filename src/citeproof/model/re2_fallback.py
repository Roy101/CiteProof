"""Pure-Python regular expressions with RE2 syntax and semantics, for platforms without
``google-re2`` (the browser edition runs on WebAssembly, where no ``google-re2`` build exists).

Rule patterns are RE2 patterns (RULE_SPECIFICATION.md): no backreferences, no lookaround,
linear-time matching. :func:`load_re2` returns the ``re2`` module when it can be imported and
this module otherwise; both offer ``Options``, ``compile`` and ``error``, and a compiled
pattern offers ``search``, ``match`` and ``fullmatch``. The fallback is never used when
``google-re2`` is installed.

What "the same" means here:

* **Syntax.** The parser follows RE2's parser (``re2/parse.cc``) step by step, so a pattern
  is accepted exactly when RE2 accepts it, and a rejected pattern raises :class:`error` with
  the same message (the error code text and the offending part of the pattern, as RE2 reports
  them). Rejected constructs include backreferences (``\\1``), lookahead and lookbehind
  (``(?=``, ``(?!``, ``(?<=``, ``(?<!``), atomic groups (``(?>``), possessive quantifiers
  (``a++``), ``\\Z``, inline comments, ``(?x)``, and repetition counts above 1000 (also
  when nested repetitions multiply beyond 1000).
* **Semantics.** RE2's defaults: ``\\d``, ``\\s``, ``\\w`` and ``\\b`` are ASCII; ``^`` and
  ``$`` match only at the ends of the text unless ``(?m)``; ``.`` does not match ``\\n``
  unless ``(?s)``; ``(?U)`` swaps greedy and lazy; ``(?i)`` folds case with Unicode simple
  case folding; ``\\pX`` / ``\\p{Name}`` use RE2's Unicode tables (general categories and
  scripts, copied into :mod:`citeproof.model.re2_tables`). Matching is leftmost-first, like
  RE2 and Perl.
* **Time.** Matching runs a Pike VM (Thompson NFA simulation): time is linear in the text
  length times the pattern size, never exponential, so a hostile pattern cannot stall a run.

Differences: RE2 also rejects patterns whose compiled program exceeds its memory budget
("pattern too large"); the fallback has no such budget and accepts them. ``\\C`` (any single
byte) matches one whole character here, while RE2 can stop inside a multi-byte character;
rule patterns may not use it (:func:`uses_any_byte`, checked when rules load), so no rule
depends on the difference. Matching speed is that of pure Python.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from types import ModuleType
from typing import Any, Final

from citeproof.model import re2_tables

__all__ = [
    "ENGINE_NAME",
    "MAX_REPEAT",
    "Match",
    "Options",
    "Pattern",
    "compile",
    "engine_name",
    "error",
    "load_re2",
    "uses_any_byte",
]

ENGINE_NAME: Final = "citeproof-re2-fallback"
#: RE2's maximum repetition count (``kMaxRepeat``); nested repetitions may not multiply past it.
MAX_REPEAT: Final = 1000
_RUNE_MAX: Final = 0x10FFFF


@cache
def load_re2() -> Any:
    """The ``re2`` module of google-re2, or this module when google-re2 cannot be imported.

    The choice is made once per process, so every caller compiles with the same engine and
    passes it that engine's ``Options``. In some frozen builds google-re2's extension cannot be
    imported at first and becomes importable once other libraries have loaded their DLLs;
    without the cache, modules imported at different times would mix the two engines.
    """
    try:
        import re2
    except ImportError:
        import citeproof.model.re2_fallback as fallback

        return fallback
    return re2


def engine_name(module: ModuleType | Any) -> str:
    """``"google-re2"`` or :data:`ENGINE_NAME` for a module returned by :func:`load_re2`."""
    return ENGINE_NAME if getattr(module, "ENGINE_NAME", None) == ENGINE_NAME else "google-re2"


class error(Exception):
    """A pattern RE2 rejects. Like google-re2, the argument is the UTF-8 message as bytes."""


class Options:
    """Accepted for compatibility with ``re2.Options``; the defaults are the only behaviour."""

    def __init__(self) -> None:
        self.log_errors = True


# ============================================================================ character classes
Ranges = tuple[tuple[int, int], ...]


def _normalize(ranges: list[tuple[int, int]]) -> Ranges:
    """Sorted, merged, non-overlapping ranges."""
    out: list[tuple[int, int]] = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1] + 1:
            if hi > out[-1][1]:
                out[-1] = (out[-1][0], hi)
        else:
            out.append((lo, hi))
    return tuple(out)


def _negate(ranges: Ranges) -> Ranges:
    out: list[tuple[int, int]] = []
    nxt = 0
    for lo, hi in ranges:
        if lo > nxt:
            out.append((nxt, lo - 1))
        nxt = hi + 1
    if nxt <= _RUNE_MAX:
        out.append((nxt, _RUNE_MAX))
    return tuple(out)


@cache
def _orbits() -> tuple[tuple[int, ...], ...]:
    return re2_tables.fold_orbits()


@cache
def _orbit_index() -> tuple[tuple[int, ...], dict[int, int]]:
    """Sorted members of every case-fold orbit, and member -> orbit number."""
    members: list[int] = []
    where: dict[int, int] = {}
    for n, orbit in enumerate(_orbits()):
        for cp in orbit:
            members.append(cp)
            where[cp] = n
    return tuple(sorted(members)), where


def _fold_closure(ranges: Ranges) -> Ranges:
    """``ranges`` plus every rune that folds to a rune in them (RE2 ``AddFoldedRange``)."""
    members, where = _orbit_index()
    extra: list[tuple[int, int]] = []
    orbits = _orbits()
    seen: set[int] = set()
    for lo, hi in ranges:
        i = bisect_right(members, lo - 1)
        while i < len(members) and members[i] <= hi:
            n = where[members[i]]
            if n not in seen:
                seen.add(n)
                extra.extend((cp, cp) for cp in orbits[n])
            i += 1
    if not extra:
        return ranges
    return _normalize([*ranges, *extra])


def _group(name: str) -> Ranges | None:
    return re2_tables.group(name)


_PERL_GROUPS: Final[dict[str, Ranges]] = {
    "d": ((0x30, 0x39),),
    "s": ((0x09, 0x0A), (0x0C, 0x0D), (0x20, 0x20)),
    "w": ((0x30, 0x39), (0x41, 0x5A), (0x5F, 0x5F), (0x61, 0x7A)),
}

_POSIX_GROUPS: Final[dict[str, Ranges]] = {
    "alnum": ((0x30, 0x39), (0x41, 0x5A), (0x61, 0x7A)),
    "alpha": ((0x41, 0x5A), (0x61, 0x7A)),
    "ascii": ((0x00, 0x7F),),
    "blank": ((0x09, 0x09), (0x20, 0x20)),
    "cntrl": ((0x00, 0x1F), (0x7F, 0x7F)),
    "digit": ((0x30, 0x39),),
    "graph": ((0x21, 0x7E),),
    "lower": ((0x61, 0x7A),),
    "print": ((0x20, 0x7E),),
    "punct": ((0x21, 0x2F), (0x3A, 0x40), (0x5B, 0x60), (0x7B, 0x7E)),
    "space": ((0x09, 0x0D), (0x20, 0x20)),
    "upper": ((0x41, 0x5A),),
    "word": ((0x30, 0x39), (0x41, 0x5A), (0x5F, 0x5F), (0x61, 0x7A)),
    "xdigit": ((0x30, 0x39), (0x41, 0x46), (0x61, 0x66)),
}

#: Categories a capture-group name may use (RE2 ``IsValidCaptureName``).
_NAME_CATEGORIES: Final = ("Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Mn", "Mc", "Nd", "Pc")


@cache
def _name_ranges() -> Ranges:
    ranges: list[tuple[int, int]] = []
    for cat in _NAME_CATEGORIES:
        ranges.extend(_group(cat) or ())
    return _normalize(ranges)


def _in(ranges: Ranges, cp: int) -> bool:
    lo, hi = 0, len(ranges)
    while lo < hi:
        mid = (lo + hi) // 2
        if ranges[mid][1] < cp:
            lo = mid + 1
        else:
            hi = mid
    return lo < len(ranges) and ranges[lo][0] <= cp


# ============================================================================ syntax tree
# Flags (RE2 parse flags that the pattern can change).
_FOLD: Final = 1  # (?i)
_ONELINE_OFF: Final = 2  # (?m): ^ and $ match at line boundaries
_DOTNL: Final = 4  # (?s)
_UNGREEDY: Final = 8  # (?U)


@dataclass(frozen=True, slots=True)
class _Cls:
    ranges: Ranges


@dataclass(frozen=True, slots=True)
class _Empty:
    pass


@dataclass(frozen=True, slots=True)
class _Assert:
    kind: str  # begin_text, end_text, begin_line, end_line, word, not_word


@dataclass(frozen=True, slots=True)
class _Cat:
    items: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class _Alt:
    items: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class _Rep:
    sub: Any
    lo: int
    hi: int  # -1: unbounded
    greedy: bool


@dataclass(frozen=True, slots=True)
class _Cap:
    index: int
    name: str | None
    sub: Any


@dataclass(slots=True)
class _Frame:
    flags: int  # flags to restore at ')'
    cap: int | None  # capture index, or None for a non-capturing group / the root
    name: str | None
    alts: list[list[Any]]
    cur: list[Any]


def _fail(code: str, arg: str | None = None) -> error:
    text = code if arg is None else f"{code}: {arg}"
    return error(text.encode("utf-8"))


_BAD_ESCAPE: Final = "invalid escape sequence"
_BAD_CHAR_RANGE: Final = "invalid character class range"
_MISSING_BRACKET: Final = "missing ]"
_MISSING_PAREN: Final = "missing )"
_UNEXPECTED_PAREN: Final = "unexpected )"
_TRAILING_BACKSLASH: Final = "trailing \\"
_REPEAT_ARGUMENT: Final = "no argument for repetition operator"
_REPEAT_SIZE: Final = "invalid repetition size"
_REPEAT_OP: Final = "bad repetition operator"
_BAD_PERL_OP: Final = "invalid perl operator"
_BAD_NAMED_CAPTURE: Final = "invalid named capture group"
_BAD_UTF8: Final = "invalid UTF-8"


def _is_hex(c: str) -> bool:
    return c in "0123456789abcdefABCDEF"


class _Parser:
    """RE2's parser over the pattern's code points (the error arguments are slices of it)."""

    def __init__(self, pattern: str) -> None:
        self.p = pattern
        self.flags = 0
        self.ncap = 0
        self.names: dict[str, int] = {}
        self.any_byte = False
        self.frames: list[_Frame] = [_Frame(flags=0, cap=None, name=None, alts=[], cur=[])]

    # ------------------------------------------------------------------ helpers
    @property
    def top(self) -> _Frame:
        return self.frames[-1]

    def push(self, node: Any) -> None:
        self.top.cur.append(node)

    def literal(self, cp: int) -> Any:
        ranges: Ranges = ((cp, cp),)
        if self.flags & _FOLD:
            ranges = _fold_closure(ranges)
        return _Cls(ranges)

    def klass(self, ranges: Ranges, *, negated: bool) -> _Cls:
        """A class built from parsed items; folding as RE2 ``AddRangeFlags`` does."""
        if self.flags & _FOLD:
            ranges = _fold_closure(ranges)
        return _Cls(_negate(ranges) if negated else ranges)

    # ------------------------------------------------------------------ main loop
    def parse(self) -> Any:
        p = self.p
        n = len(p)
        i = 0
        lastunary: int | None = None  # start of the previous token when it was a repetition
        while i < n:
            isunary: int | None = None
            c = p[i]
            if c == "(":
                if i + 1 < n and p[i + 1] == "?":
                    i = self.perl_flags(i)
                else:
                    self.ncap += 1
                    self.frames.append(_Frame(flags=self.flags, cap=self.ncap, name=None, alts=[], cur=[]))
                    i += 1
            elif c == "|":
                self.top.alts.append(self.top.cur)
                self.top.cur = []
                i += 1
            elif c == ")":
                self.right_paren()
                i += 1
            elif c == "^":
                self.push(_Assert("begin_line" if self.flags & _ONELINE_OFF else "begin_text"))
                i += 1
            elif c == "$":
                self.push(_Assert("end_line" if self.flags & _ONELINE_OFF else "end_text"))
                i += 1
            elif c == ".":
                if self.flags & _DOTNL:
                    self.push(_Cls(((0, _RUNE_MAX),)))
                else:
                    self.push(_Cls(((0, 0x09), (0x0B, _RUNE_MAX))))
                i += 1
            elif c == "[":
                i = self.char_class(i)
            elif c in "*+?":
                start = i
                i += 1
                nongreedy = False
                if i < n and p[i] == "?":
                    nongreedy = True
                    i += 1
                if lastunary is not None:
                    raise _fail(_REPEAT_OP, p[lastunary:i])
                lo, hi = {"*": (0, -1), "+": (1, -1), "?": (0, 1)}[c]
                self.repeat(lo, hi, nongreedy, p[start:i], check_size=False)
                isunary = start
            elif c == "{":
                start = i
                parsed = self.maybe_repeat(i)
                if parsed is None:
                    self.push(self.literal(ord("{")))
                    i += 1
                else:
                    lo, hi, i = parsed
                    nongreedy = False
                    if i < n and p[i] == "?":
                        nongreedy = True
                        i += 1
                    if lastunary is not None:
                        raise _fail(_REPEAT_OP, p[lastunary:i])
                    self.repeat(lo, hi, nongreedy, p[start:i], check_size=True)
                    isunary = start
            elif c == "\\":
                i = self.backslash(i)
            else:
                self.push(self.literal(ord(c)))
                i += 1
            lastunary = isunary
        if len(self.frames) > 1:
            raise _fail(_MISSING_PAREN, p)
        root = self.frames[0]
        return _alternate([*root.alts, root.cur])

    # ------------------------------------------------------------------ groups
    def right_paren(self) -> None:
        if len(self.frames) == 1:
            raise _fail(_UNEXPECTED_PAREN, self.p)
        frame = self.frames.pop()
        node = _alternate([*frame.alts, frame.cur])
        if frame.cap is not None:
            node = _Cap(frame.cap, frame.name, node)
        self.flags = frame.flags
        self.push(node)

    def perl_flags(self, i: int) -> int:
        """``(?`` at ``i``: lookaround (rejected), a named group, or flags. Returns the index after."""
        p = self.p
        t = p[i:]
        if (len(t) > 3 and t[2] in "=!") or (len(t) > 4 and t[2] == "<" and t[3] in "=!"):
            raise _fail(_BAD_PERL_OP, t[: 4 if t[2] == "<" else 3])
        if (len(t) > 4 and t[2] == "P" and t[3] == "<") or (len(t) > 3 and t[2] == "<"):
            begin = 4 if t[2] == "P" else 3
            end = t.find(">", 2)
            if end < 0:
                raise _fail(_BAD_NAMED_CAPTURE, t)
            capture = t[: end + 1]
            name = t[begin:end]
            if not name or not all(_in(_name_ranges(), ord(ch)) for ch in name):
                raise _fail(_BAD_NAMED_CAPTURE, capture)
            self.ncap += 1
            self.names.setdefault(name, self.ncap)
            self.frames.append(_Frame(flags=self.flags, cap=self.ncap, name=name, alts=[], cur=[]))
            return i + end + 1
        j = i + 2
        negated = False
        sawflag = False
        nflags = self.flags
        while True:
            if j >= len(p):
                raise _fail(_BAD_PERL_OP, p[i:j])
            c = p[j]
            j += 1
            if c in "imsU":
                bit = {"i": _FOLD, "m": _ONELINE_OFF, "s": _DOTNL, "U": _UNGREEDY}[c]
                sawflag = True
                nflags = nflags & ~bit if negated else nflags | bit
            elif c == "-":
                if negated:
                    raise _fail(_BAD_PERL_OP, p[i:j])
                negated = True
                sawflag = False
            elif c == ":":
                self.frames.append(_Frame(flags=self.flags, cap=None, name=None, alts=[], cur=[]))
                break
            elif c == ")":
                break
            else:
                raise _fail(_BAD_PERL_OP, p[i:j])
        if negated and not sawflag:
            raise _fail(_BAD_PERL_OP, p[i:j])
        self.flags = nflags
        return j

    # ------------------------------------------------------------------ repetition
    def maybe_repeat(self, i: int) -> tuple[int, int, int] | None:
        """``{n}``, ``{n,}`` or ``{n,m}`` at ``i`` (``hi`` -1 for unbounded), else ``None``."""
        p = self.p
        j = i + 1
        lo = _parse_int(p, j)
        if lo is None:
            return None
        value, j = lo
        if j >= len(p):
            return None
        if p[j] == ",":
            j += 1
            if j >= len(p):
                return None
            if p[j] == "}":
                hi = -1
            else:
                parsed = _parse_int(p, j)
                if parsed is None:
                    return None
                hi, j = parsed
        else:
            hi = value
        if j >= len(p) or p[j] != "}":
            return None
        return value, hi, j + 1

    def repeat(self, lo: int, hi: int, nongreedy: bool, opstr: str, *, check_size: bool) -> None:
        cur = self.top.cur
        # RE2 checks the counts before the argument (PushRepetition).
        if check_size and ((hi != -1 and hi < lo) or lo > MAX_REPEAT or hi > MAX_REPEAT):
            raise _fail(_REPEAT_SIZE, opstr)
        if not cur:
            raise _fail(_REPEAT_ARGUMENT, opstr)
        greedy = not nongreedy
        if self.flags & _UNGREEDY:
            greedy = not greedy
        node = _Rep(cur[-1], lo, hi, greedy)
        if check_size and (lo >= 2 or hi >= 2) and _repetition_budget(node, MAX_REPEAT) == 0:
            raise _fail(_REPEAT_SIZE, opstr)
        cur[-1] = node

    # ------------------------------------------------------------------ escapes
    def backslash(self, i: int) -> int:
        p = self.p
        n = len(p)
        if i + 1 < n and p[i + 1] in "bB":
            self.push(_Assert("word" if p[i + 1] == "b" else "not_word"))
            return i + 2
        if i + 1 < n:
            nxt = p[i + 1]
            if nxt == "A":
                self.push(_Assert("begin_text"))
                return i + 2
            if nxt == "z":
                self.push(_Assert("end_text"))
                return i + 2
            if nxt == "C":
                self.any_byte = True
                self.push(_Cls(((0, _RUNE_MAX),)))
                return i + 2
            if nxt == "Q":
                j = i + 2
                while j < n:
                    if j + 1 < n and p[j] == "\\" and p[j + 1] == "E":
                        j += 2
                        break
                    self.push(self.literal(ord(p[j])))
                    j += 1
                return j
            if nxt in "pP":
                ranges, j = self.unicode_group(i)
                self.push(_Cls(ranges))
                return j
            perl = self.perl_class(i)
            if perl is not None:
                self.push(_Cls(perl))
                return i + 2
        cp, j = self.escape(i)
        self.push(self.literal(cp))
        return j

    def perl_class(self, i: int) -> Ranges | None:
        """``\\d \\D \\s \\S \\w \\W`` at ``i`` (folded and negated as RE2 ``AddUGroup``)."""
        p = self.p
        if i + 1 >= len(p) or p[i + 1] not in "dDsSwW":
            return None
        ranges = _PERL_GROUPS[p[i + 1].lower()]
        return self.ugroup(ranges, negated=p[i + 1].isupper())

    def ugroup(self, ranges: Ranges, *, negated: bool) -> Ranges:
        if self.flags & _FOLD:
            ranges = _fold_closure(ranges)
        return _negate(ranges) if negated else ranges

    def unicode_group(self, i: int) -> tuple[Ranges, int]:
        """``\\pN``, ``\\p{Name}``, ``\\PN``, ``\\p{^Name}`` at ``i``."""
        p = self.p
        negated = p[i + 1] == "P"
        j = i + 2
        if j >= len(p):
            # RE2 reads one more rune here; an empty rest gives a bad range on "\p".
            raise _fail(_BAD_CHAR_RANGE, p[i:j])
        c = p[j]
        j += 1
        if c != "{":
            name = c
        else:
            end = p.find("}", j)
            if end < 0:
                raise _fail(_BAD_CHAR_RANGE, p[i:])
            name = p[j:end]
            j = end + 1
        seq = p[i:j]
        if name.startswith("^"):
            negated = not negated
            name = name[1:]
        ranges = ((0, _RUNE_MAX),) if name == "Any" else _group(name)
        if ranges is None:
            raise _fail(_BAD_CHAR_RANGE, seq)
        return self.ugroup(ranges, negated=negated), j

    def escape(self, i: int) -> tuple[int, int]:
        """One escaped rune at ``i`` (RE2 ``ParseEscape``): returns (code point, next index)."""
        p = self.p
        n = len(p)
        if i + 1 >= n:
            raise _fail(_TRAILING_BACKSLASH)
        c = p[i + 1]
        j = i + 2

        def bad() -> error:
            return _fail(_BAD_ESCAPE, p[i:j])

        if c in "1234567" and (j >= n or not ("0" <= p[j] <= "7")):
            raise bad()  # a single digit 1-7 is a backreference
        if c in "01234567":
            code = ord(c) - 48
            if j < n and "0" <= p[j] <= "7":
                code = code * 8 + ord(p[j]) - 48
                j += 1
                if j < n and "0" <= p[j] <= "7":
                    code = code * 8 + ord(p[j]) - 48
                    j += 1
            return code, j
        if c == "x":
            if j >= n:
                raise bad()
            c1 = p[j]
            j += 1
            if c1 == "{":
                if j >= n:  # RE2 reads a rune from an empty rest here: a UTF-8 error
                    raise _fail(_BAD_UTF8)
                c2 = p[j]
                j += 1
                nhex = 0
                code = 0
                while _is_hex(c2):
                    nhex += 1
                    code = code * 16 + int(c2, 16)
                    if code > _RUNE_MAX:
                        raise bad()
                    if j >= n:
                        raise bad()
                    c2 = p[j]
                    j += 1
                if c2 != "}" or nhex == 0:
                    raise bad()
                return code, j
            if j >= n:
                raise bad()
            c2 = p[j]
            j += 1
            if not _is_hex(c1) or not _is_hex(c2):
                raise bad()
            return int(c1 + c2, 16), j
        simple = {"n": 0x0A, "r": 0x0D, "t": 0x09, "a": 0x07, "f": 0x0C, "v": 0x0B}
        if c in simple:
            return simple[c], j
        if ord(c) < 0x80 and not c.isalnum():
            return ord(c), j
        raise bad()

    # ------------------------------------------------------------------ bracket classes
    def char_class(self, i: int) -> int:
        p = self.p
        n = len(p)
        whole = p[i:]
        j = i + 1
        negated = False
        if j < n and p[j] == "^":
            negated = True
            j += 1
        ranges: list[tuple[int, int]] = []
        first = True
        while j < n and (p[j] != "]" or first):
            first = False
            if j + 2 < n and p[j] == "[" and p[j + 1] == ":":
                end = p.find(":]", j + 2)
                if end >= 0:
                    name = p[j + 2 : end]
                    neg = name.startswith("^")
                    group = _POSIX_GROUPS.get(name[1:] if neg else name)
                    if group is None:
                        raise _fail(_BAD_CHAR_RANGE, p[j : end + 2])
                    ranges.extend(self.ugroup(group, negated=neg))
                    j = end + 2
                    continue
            if j + 2 < n and p[j] == "\\" and p[j + 1] in "pP":
                group_ranges, j = self.unicode_group(j)
                ranges.extend(group_ranges)
                continue
            perl = self.perl_class(j)
            if perl is not None:
                ranges.extend(perl)
                j += 2
                continue
            start = j
            lo, j = self.class_char(j, whole)
            hi = lo
            if j + 1 < n and p[j] == "-" and p[j + 1] != "]":
                j += 1
                hi, j = self.class_char(j, whole)
                if hi < lo:
                    raise _fail(_BAD_CHAR_RANGE, p[start:j])
            rr: Ranges = ((lo, hi),)
            if self.flags & _FOLD:
                rr = _fold_closure(rr)
            ranges.extend(rr)
        if j >= n:
            raise _fail(_MISSING_BRACKET, whole)
        merged = _normalize(ranges)
        self.push(_Cls(_negate(merged) if negated else merged))
        return j + 1

    def class_char(self, j: int, whole: str) -> tuple[int, int]:
        p = self.p
        if j >= len(p):
            raise _fail(_MISSING_BRACKET, whole)
        if p[j] == "\\":
            return self.escape(j)
        return ord(p[j]), j + 1


def _parse_int(p: str, j: int) -> tuple[int, int] | None:
    """RE2 ``ParseInteger``: digits without a leading zero, at most nine of them."""
    if j >= len(p) or not ("0" <= p[j] <= "9"):
        return None
    if j + 1 < len(p) and p[j] == "0" and "0" <= p[j + 1] <= "9":
        return None
    value = 0
    while j < len(p) and "0" <= p[j] <= "9":
        if value >= 100_000_000:
            return None
        value = value * 10 + ord(p[j]) - 48
        j += 1
    return value, j


def _repetition_budget(node: Any, budget: int) -> int:
    """RE2 ``RepetitionWalker``: ``budget`` divided by the counts of nested repetitions along
    the deepest path; 0 means the nesting multiplies past :data:`MAX_REPEAT`."""
    if isinstance(node, _Rep):
        m = node.hi if node.hi >= 0 else node.lo
        if m > 0:
            budget //= m
        return _repetition_budget(node.sub, budget)
    if isinstance(node, _Cap):
        return _repetition_budget(node.sub, budget)
    if isinstance(node, (_Cat, _Alt)):
        return min((_repetition_budget(x, budget) for x in node.items), default=budget)
    return budget


def _alternate(branches: list[list[Any]]) -> Any:
    nodes = [_concat(b) for b in branches]
    return nodes[0] if len(nodes) == 1 else _Alt(tuple(nodes))


def _concat(items: list[Any]) -> Any:
    if not items:
        return _Empty()
    return items[0] if len(items) == 1 else _Cat(tuple(items))


# ============================================================================ program
# Instructions: (op, a, b). CLASS a=ranges; SPLIT a=preferred, b=other; JMP a; SAVE a=slot;
# ASSERT a=kind; MATCH.
_CLASS, _SPLIT, _JMP, _SAVE, _ASSERT, _MATCH = range(6)


class _Compiler:
    def __init__(self) -> None:
        self.prog: list[list[Any]] = []

    def emit(self, op: int, a: Any = None, b: Any = None) -> int:
        self.prog.append([op, a, b])
        return len(self.prog) - 1

    def node(self, n: Any) -> None:
        if isinstance(n, _Cls):
            self.emit(_CLASS, n.ranges)
        elif isinstance(n, _Empty):
            return
        elif isinstance(n, _Assert):
            self.emit(_ASSERT, n.kind)
        elif isinstance(n, _Cat):
            for item in n.items:
                self.node(item)
        elif isinstance(n, _Alt):
            jumps: list[int] = []
            for k, item in enumerate(n.items):
                if k < len(n.items) - 1:
                    split = self.emit(_SPLIT)
                    self.prog[split][1] = len(self.prog)
                    self.node(item)
                    jumps.append(self.emit(_JMP))
                    self.prog[split][2] = len(self.prog)
                else:
                    self.node(item)
            for jmp in jumps:
                self.prog[jmp][1] = len(self.prog)
        elif isinstance(n, _Cap):
            self.emit(_SAVE, 2 * n.index)
            self.node(n.sub)
            self.emit(_SAVE, 2 * n.index + 1)
        elif isinstance(n, _Rep):
            self.rep(n)
        else:  # pragma: no cover - the parser builds only the node types above
            raise TypeError(type(n).__name__)

    def optional(self, sub: Any, greedy: bool) -> None:
        split = self.emit(_SPLIT)
        body = len(self.prog)
        self.node(sub)
        after = len(self.prog)
        self.prog[split][1:] = [body, after] if greedy else [after, body]

    def star(self, sub: Any, greedy: bool) -> None:
        split = self.emit(_SPLIT)
        body = len(self.prog)
        self.node(sub)
        self.emit(_JMP, split)
        after = len(self.prog)
        self.prog[split][1:] = [body, after] if greedy else [after, body]

    def rep(self, n: _Rep) -> None:
        for _ in range(n.lo):
            self.node(n.sub)
        if n.hi == -1:
            self.star(n.sub, n.greedy)
            return
        # x{lo,hi}: lo copies, then hi-lo nested optional copies: (x(x(x)?)?)?
        splits: list[int] = []
        for _ in range(n.hi - n.lo):
            split = self.emit(_SPLIT)
            splits.append(split)
            self.prog[split][1 if n.greedy else 2] = len(self.prog)
            self.node(n.sub)
        end = len(self.prog)
        for split in splits:
            self.prog[split][2 if n.greedy else 1] = end


def _is_word(text: str, i: int) -> bool:
    if i < 0 or i >= len(text):
        return False
    c = text[i]
    return ("0" <= c <= "9") or ("a" <= c <= "z") or ("A" <= c <= "Z") or c == "_"


def _assert_ok(kind: str, text: str, i: int, endpos: int) -> bool:
    if kind == "begin_text":
        return i == 0
    if kind == "end_text":
        return i == endpos
    if kind == "begin_line":
        return i == 0 or text[i - 1] == "\n"
    if kind == "end_line":
        return i == endpos or text[i] == "\n"
    before = _is_word(text, i - 1)
    after = i < endpos and _is_word(text, i)
    if kind == "word":
        return before != after
    return before == after


class Match:
    """A successful match (``span``, ``start``, ``end``, ``group``, ``groups``, ``groupdict``)."""

    def __init__(self, pattern: Pattern, text: str, caps: tuple[int, ...], pos: int, endpos: int) -> None:
        self.re = pattern
        self.string = text
        self.pos = pos
        self.endpos = endpos
        self._caps = caps

    def span(self, group: int | str = 0) -> tuple[int, int]:
        k = self.re.groupindex[group] if isinstance(group, str) else group
        if k < 0 or k > self.re.groups:
            raise IndexError("no such group")
        return self._caps[2 * k], self._caps[2 * k + 1]

    def start(self, group: int | str = 0) -> int:
        return self.span(group)[0]

    def end(self, group: int | str = 0) -> int:
        return self.span(group)[1]

    def group(self, *groups: int | str) -> Any:
        if not groups:
            groups = (0,)
        values = []
        for g in groups:
            s, e = self.span(g)
            values.append(None if s < 0 else self.string[s:e])
        return values[0] if len(values) == 1 else tuple(values)

    def groups(self) -> tuple[str | None, ...]:
        return tuple(self.group(k) for k in range(1, self.re.groups + 1))

    def groupdict(self) -> dict[str, str | None]:
        return {name: self.group(name) for name in self.re.groupindex}

    def __repr__(self) -> str:
        return f"<re2_fallback.Match span={self.span()!r} match={self.group()!r}>"


class Pattern:
    """A compiled pattern (``search``, ``match``, ``fullmatch``, ``finditer``)."""

    def __init__(self, pattern: str) -> None:
        pattern.encode("utf-8")  # like google-re2: lone surrogates raise UnicodeEncodeError
        parser = _Parser(pattern)
        tree = parser.parse()
        compiler = _Compiler()
        compiler.emit(_SAVE, 0)
        compiler.node(tree)
        compiler.emit(_SAVE, 1)
        compiler.emit(_MATCH)
        self.pattern = pattern
        self.groups = parser.ncap
        self.groupindex: dict[str, int] = dict(parser.names)
        self.any_byte = parser.any_byte
        self._prog = [tuple(inst) for inst in compiler.prog]

    def __repr__(self) -> str:
        return f"re2_fallback.compile({self.pattern!r})"

    # ------------------------------------------------------------------ Pike VM
    def _run(self, text: str, pos: int, endpos: int, *, anchor_start: bool, anchor_end: bool) -> Match | None:
        prog = self._prog
        nslots = 2 * (self.groups + 1)
        empty: tuple[int, ...] = (-1,) * nslots
        matched: tuple[int, ...] | None = None
        clist: list[tuple[int, tuple[int, ...]]] = []
        i = pos
        while True:
            if matched is None and (not anchor_start or i == pos):
                clist = self._add(clist, 0, empty, text, i, endpos)
            if not clist and (matched is not None or anchor_start or i >= endpos):
                break
            nlist: list[tuple[int, tuple[int, ...]]] = []
            seen: set[int] = set()
            ch = ord(text[i]) if i < endpos else -1
            for pc, caps in clist:
                op, a, _b = prog[pc]
                if op == _MATCH:
                    if anchor_end and i != endpos:
                        continue
                    matched = caps
                    break  # lower-priority threads are cut off (leftmost-first)
                if op == _CLASS and ch >= 0 and _in(a, ch):
                    nlist = self._add(nlist, pc + 1, caps, text, i + 1, endpos, seen)
            if i >= endpos:
                break
            if matched is None and not anchor_start and ord(text[i]) >= 0x80:
                matched = self._interior(text, i + 1, endpos, empty)
            clist = nlist
            i += 1
        if matched is None:
            return None
        return Match(self, text, matched, pos, endpos)

    def _interior(self, text: str, label: int, endpos: int, empty: tuple[int, ...]) -> tuple[int, ...] | None:
        """An empty match inside a multi-byte character. RE2 matches UTF-8 bytes, so between
        two bytes of one character ``\\B`` holds (both bytes are non-word) and every other
        assertion fails; google-re2 reports such a position as the index of the next
        character (``label``). Nothing can be consumed from there, so only a path of empty
        transitions to the match counts."""
        for pc, caps in self._add([], 0, empty, text, label, endpos, None, interior=True):
            if self._prog[pc][0] == _MATCH:
                return caps
        return None

    def _add(
        self,
        threads: list[tuple[int, tuple[int, ...]]],
        pc: int,
        caps: tuple[int, ...],
        text: str,
        i: int,
        endpos: int,
        seen: set[int] | None = None,
        *,
        interior: bool = False,
    ) -> list[tuple[int, tuple[int, ...]]]:
        """Follow empty transitions from ``pc`` at position ``i`` in priority order."""
        visited = seen if seen is not None else {p for p, _ in threads}
        prog = self._prog
        stack: list[tuple[int, tuple[int, ...]]] = [(pc, caps)]
        while stack:
            pc, caps = stack.pop()
            if pc in visited:
                continue
            visited.add(pc)
            op, a, b = prog[pc]
            if op == _JMP:
                stack.append((a, caps))
            elif op == _SPLIT:
                stack.append((b, caps))
                stack.append((a, caps))
            elif op == _SAVE:
                stack.append((pc + 1, (*caps[:a], i, *caps[a + 1 :])))
            elif op == _ASSERT:
                if (a == "not_word") if interior else _assert_ok(a, text, i, endpos):
                    stack.append((pc + 1, caps))
            else:
                threads.append((pc, caps))
        return threads

    @staticmethod
    def _bounds(text: str, pos: int, endpos: int | None) -> tuple[int, int]:
        text.encode("utf-8")  # like google-re2: lone surrogates raise UnicodeEncodeError
        n = len(text)
        end = n if endpos is None else max(0, min(endpos, n))
        return max(0, min(pos, end)), end

    def search(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        start, end = self._bounds(text, pos, endpos)
        return self._run(text, start, end, anchor_start=False, anchor_end=False)

    def match(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        start, end = self._bounds(text, pos, endpos)
        return self._run(text, start, end, anchor_start=True, anchor_end=False)

    def fullmatch(self, text: str, pos: int = 0, endpos: int | None = None) -> Match | None:
        start, end = self._bounds(text, pos, endpos)
        return self._run(text, start, end, anchor_start=True, anchor_end=True)

    def finditer(self, text: str, pos: int = 0, endpos: int | None = None) -> Iterator[Match]:
        start, end = self._bounds(text, pos, endpos)
        while start <= end:
            m = self._run(text, start, end, anchor_start=False, anchor_end=False)
            if m is None:
                return
            yield m
            s, e = m.span()
            start = e + 1 if e == s else e


def compile(pattern: str | Pattern, options: Options | None = None) -> Pattern:
    """Compile an RE2 pattern; raises :class:`error` with RE2's message when RE2 would."""
    if isinstance(pattern, Pattern):
        return pattern
    return Pattern(pattern)


def uses_any_byte(pattern: str) -> bool:
    """Whether ``pattern`` uses ``\\C`` (any single byte); ``False`` when it does not compile."""
    try:
        return Pattern(pattern).any_byte
    except (error, UnicodeEncodeError):
        return False
