"""Builds the Unicode tables of the pure-Python RE2 fallback from google-re2 itself.

The fallback must accept and match exactly what RE2 does, so its tables are not taken from
Python's ``unicodedata`` (a different Unicode version) but read out of RE2:

* every general category and script RE2 knows, as code point ranges: the ranges of
  ``\\p{Name}+`` over a string of every code point;
* the case-fold orbits: for every cased code point, the code points ``(?i)<it>`` matches.

``render_module()`` returns the text of ``src/citeproof/model/re2_tables.py``;
``tests/browser/test_re2_tables.py`` checks the committed module against it and rewrites it
under ``CITEPROOF_UPDATE_GOLDEN=1``.
"""

from __future__ import annotations

from typing import Any

__all__ = ["CANDIDATE_GROUPS", "build_tables", "render_module"]

CATEGORIES = (
    "C", "Cc", "Cf", "Co", "Cs", "L", "Ll", "Lm", "Lo", "Lt", "Lu", "M", "Mc", "Me", "Mn", "N",
    "Nd", "Nl", "No", "P", "Pc", "Pd", "Pe", "Pf", "Pi", "Po", "Ps", "S", "Sc", "Sk", "Sm",
    "So", "Z", "Zl", "Zp", "Zs", "Cn", "LC", "L&",
)  # fmt: skip

SCRIPTS = (
    "Adlam", "Ahom", "Anatolian_Hieroglyphs", "Arabic", "Armenian", "Avestan", "Balinese",
    "Bamum", "Bassa_Vah", "Batak", "Bengali", "Bhaiksuki", "Bopomofo", "Brahmi", "Braille",
    "Buginese", "Buhid", "Canadian_Aboriginal", "Carian", "Caucasian_Albanian", "Chakma",
    "Cham", "Cherokee", "Chorasmian", "Common", "Coptic", "Cuneiform", "Cypriot",
    "Cypro_Minoan", "Cyrillic", "Deseret", "Devanagari", "Dives_Akuru", "Dogra", "Duployan",
    "Egyptian_Hieroglyphs", "Elbasan", "Elymaic", "Ethiopic", "Garay", "Georgian", "Glagolitic",
    "Gothic", "Grantha", "Greek", "Gujarati", "Gunjala_Gondi", "Gurmukhi", "Gurung_Khema", "Han",
    "Hangul", "Hanifi_Rohingya", "Hanunoo", "Hatran", "Hebrew", "Hiragana", "Imperial_Aramaic",
    "Inherited", "Inscriptional_Pahlavi", "Inscriptional_Parthian", "Javanese", "Kaithi",
    "Kannada", "Katakana", "Kawi", "Kayah_Li", "Kharoshthi", "Khitan_Small_Script", "Khmer",
    "Khojki", "Khudawadi", "Kirat_Rai", "Lao", "Latin", "Lepcha", "Limbu", "Linear_A",
    "Linear_B", "Lisu", "Lycian", "Lydian", "Mahajani", "Makasar", "Malayalam", "Mandaic",
    "Manichaean", "Marchen", "Masaram_Gondi", "Medefaidrin", "Meetei_Mayek", "Mende_Kikakui",
    "Meroitic_Cursive", "Meroitic_Hieroglyphs", "Miao", "Modi", "Mongolian", "Mro", "Multani",
    "Myanmar", "Nabataean", "Nag_Mundari", "Nandinagari", "New_Tai_Lue", "Newa", "Nko", "Nushu",
    "Nyiakeng_Puachue_Hmong", "Ogham", "Ol_Chiki", "Ol_Onal", "Old_Hungarian", "Old_Italic",
    "Old_North_Arabian", "Old_Permic", "Old_Persian", "Old_Sogdian", "Old_South_Arabian",
    "Old_Turkic", "Old_Uyghur", "Oriya", "Osage", "Osmanya", "Pahawh_Hmong", "Palmyrene",
    "Pau_Cin_Hau", "Phags_Pa", "Phoenician", "Psalter_Pahlavi", "Rejang", "Runic", "Samaritan",
    "Saurashtra", "Sharada", "Shavian", "Siddham", "SignWriting", "Sinhala", "Sogdian",
    "Sora_Sompeng", "Soyombo", "Sundanese", "Sunuwar", "Syloti_Nagri", "Syriac", "Tagalog",
    "Tagbanwa", "Tai_Le", "Tai_Tham", "Tai_Viet", "Takri", "Tamil", "Tangsa", "Tangut", "Telugu",
    "Thaana", "Thai", "Tibetan", "Tifinagh", "Tirhuta", "Todhri", "Toto", "Tulu_Tigalari",
    "Ugaritic", "Vai", "Vithkuqi", "Wancho", "Warang_Citi", "Yezidi", "Yi", "Zanabazar_Square",
)  # fmt: skip

#: Every name tried; the ones RE2 rejects are left out of the tables.
CANDIDATE_GROUPS = CATEGORIES + SCRIPTS

_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _b36(n: int) -> str:
    if n == 0:
        return "0"
    out = []
    while n:
        n, r = divmod(n, 36)
        out.append(_DIGITS[r])
    return "".join(reversed(out))


def encode_ranges(ranges: list[tuple[int, int]]) -> str:
    """Delta encoding: ``gap.length`` pairs in base 36, separated by spaces."""
    out: list[str] = []
    prev = -1
    for lo, hi in ranges:
        out.append(f"{_b36(lo - prev - 1)}.{_b36(hi - lo)}")
        prev = hi
    return " ".join(out)


def _chunks(text: str, width: int) -> list[str]:
    return [text[k : k + width] for k in range(0, len(text), width)]


def _all_code_points() -> str:
    return "".join(chr(c) for c in range(0x110000) if not 0xD800 <= c <= 0xDFFF)


def build_tables(re2: Any) -> tuple[dict[str, list[tuple[int, int]]], list[tuple[int, ...]]]:
    """``(groups, fold orbits)`` read out of the given ``re2`` module."""
    opts = re2.Options()
    opts.log_errors = False
    everything = _all_code_points()
    groups: dict[str, list[tuple[int, int]]] = {}
    for name in CANDIDATE_GROUPS:
        try:
            pattern = re2.compile(r"\p{%s}+" % name, opts)  # noqa: UP031 - braces belong to the pattern
        except Exception:  # noqa: S112 - RE2 does not know this name
            continue
        ranges = []
        for m in pattern.finditer(everything):
            s, e = m.span()
            ranges.append((ord(everything[s]), ord(everything[e - 1])))
        groups[name] = ranges
    # Surrogates are not in the probe string but belong to Cs and C (RE2 tables list them).
    for name in ("Cs", "C"):
        if name in groups:
            merged = sorted([*groups[name], (0xD800, 0xDFFF)])
            out: list[tuple[int, int]] = []
            for lo, hi in merged:
                if out and lo <= out[-1][1] + 1:
                    out[-1] = (out[-1][0], max(hi, out[-1][1]))
                else:
                    out.append((lo, hi))
            groups[name] = out
    # Fold orbits: candidates are code points with any case mapping in Python's data, plus
    # their single-code-point images; RE2 decides which of them fold together.
    cand: set[int] = set()
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        ch = chr(cp)
        images = {ch.lower(), ch.upper(), ch.title(), ch.casefold()}
        if images != {ch}:
            cand.add(cp)
            cand.update(ord(x) for x in images if len(x) == 1)
    cand_text = "".join(chr(c) for c in sorted(cand))
    orbits: set[tuple[int, ...]] = set()
    for cp in sorted(cand):
        pattern = re2.compile(r"(?i)\x{%x}" % cp, opts)  # noqa: UP031
        members = tuple(sorted(ord(m.group()) for m in pattern.finditer(cand_text)))
        if len(members) > 1:
            orbits.add(members)
    return groups, sorted(orbits)


def render_module(re2: Any, source: str) -> str:
    """The module text; ``source`` names the RE2 build, e.g. ``google-re2 1.1.20261208``."""
    groups, orbits = build_tables(re2)
    lines = [
        '"""Unicode tables of :mod:`citeproof.model.re2_fallback`, copied out of',
        f"{source} so that the fallback matches exactly what RE2 matches.",
        "",
        "Generated by ``tests/browser/re2_tables_gen.py`` (checked by",
        "``tests/browser/test_re2_tables.py``); do not edit by hand. ``GROUPS`` holds the general",
        "categories and scripts RE2 knows, ``ORBITS`` the case-fold orbits; both are delta-encoded",
        'base-36 ``gap.length`` pairs."""',
        "",
        "from __future__ import annotations",
        "",
        "from functools import cache",
        "from typing import Final",
        "",
        '__all__ = ["GROUPS", "ORBITS", "SOURCE", "fold_orbits", "group"]',
        "",
        f'SOURCE: Final = "{source}"',
        "",
        "GROUPS: Final[dict[str, str]] = {",
    ]
    for name in sorted(groups):
        text = encode_ranges(groups[name])
        if len(name) + len(text) <= 96:
            lines.append(f'    "{name}": "{text}",')
            continue
        lines.append(f'    "{name}": (')
        lines.extend(f'        "{chunk}"' for chunk in _chunks(text, 96))
        lines.append("    ),")
    lines.append("}")
    lines.append("")
    orbit_text = "|".join(" ".join(_b36(cp) for cp in orbit) for orbit in orbits)
    lines.append("ORBITS: Final = (")
    lines.extend(f'    "{chunk}"' for chunk in _chunks(orbit_text, 100))
    lines.append(")")
    lines.extend(
        [
            "",
            "",
            "def _decode(text: str) -> tuple[tuple[int, int], ...]:",
            "    out: list[tuple[int, int]] = []",
            "    prev = -1",
            "    for pair in text.split():",
            '        gap, length = pair.split(".")',
            "        lo = prev + 1 + int(gap, 36)",
            "        hi = lo + int(length, 36)",
            "        out.append((lo, hi))",
            "        prev = hi",
            "    return tuple(out)",
            "",
            "",
            "@cache",
            "def group(name: str) -> tuple[tuple[int, int], ...] | None:",
            '    """Ranges of a general category or script, or ``None`` when RE2 does not know it."""',
            "    text = GROUPS.get(name)",
            "    return None if text is None else _decode(text)",
            "",
            "",
            "@cache",
            "def fold_orbits() -> tuple[tuple[int, ...], ...]:",
            '    """Sets of code points that ``(?i)`` treats as equal (each sorted; two or more)."""',
            '    return tuple(tuple(int(cp, 36) for cp in orbit.split()) for orbit in ORBITS.split("|"))',
            "",
        ]
    )
    return "\n".join(lines)
