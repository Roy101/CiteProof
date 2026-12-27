"""Jinja2 filters of the web UI.

The web pages use the same filters as the static HTML report (:data:`citeproof.report.html_report.FILTERS`:
severity and verdict labels and tones, category labels, locations, anchors) plus a few that only
make sense on a server:

* ``web_href(ref, run_id)``: turns a link of the static report (``#ref-...`` for a record,
  ``#dup-...`` for a duplicate group) into the URL of the matching web page.
* ``record_url(record_id, run_id)`` / ``run_url(run_id)``: page URLs.
* ``when(dt)``: a UTC timestamp as ``2026-12-11 09:00 UTC``.
* ``filesize(n)``: ``12.3 KiB``.
* ``plural(n, word)``: ``1 record`` / ``3 records``.
* ``message_text(text)``: a finding message as shown on a page, without the BibTeX braces
  around a DOI, without an enum name in parentheses and with ``reference 1`` for the quoted key
  ``'1.'`` of a pasted list. The exports keep the message as it is.

Every filter is pure: the same value gives the same text.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Final
from urllib.parse import quote

from markupsafe import Markup, escape

from citeproof.report.html_report import FILTERS as REPORT_FILTERS
from citeproof.report.html_report import VERDICT_LABEL, VERDICT_MEANING, RecordRef
from citeproof.report.html_report import display_path as report_display_path
from citeproof.report.reflist_exports import REGISTRY_NAMES
from citeproof.report.textsafe import CONTROL_PATTERN, escape_controls, has_controls

__all__ = [
    "RUN_STATUS_LABEL",
    "RUN_STATUS_TONE",
    "VERDICT_LABEL_TEXT",
    "WEB_FILTERS",
    "correction_reason",
    "data_text",
    "filesize",
    "input_format_label",
    "message_text",
    "plural",
    "record_url",
    "registry_name",
    "review_reason",
    "run_url",
    "safe_output",
    "web_href",
    "when",
]

#: Text of each run status (always shown next to the status colour).
RUN_STATUS_LABEL: Final[Mapping[str, str]] = {
    "running": "Running",
    "finished": "Finished",
    "failed": "Failed",
}

#: Colour tone of each run status.
RUN_STATUS_TONE: Final[Mapping[str, str]] = {
    "running": "info",
    "finished": "verified",
    "failed": "error",
}

#: Verdict labels by code (``VERIFIED_WITH_CORRECTIONS`` -> ``Verified with corrections``).
VERDICT_LABEL_TEXT: Final[Mapping[str, str]] = {v.value: label for v, label in VERDICT_LABEL.items()}

_RECORD_ANCHOR: Final = re.compile(r"^#ref-([0-9a-f]{16})-([0-9]+)$")
_GROUP_ANCHOR: Final = re.compile(r"^#dup-[A-Za-z0-9_-]+$")


def run_url(run_id: str) -> str:
    """URL of a run's overview page."""
    return f"/runs/{quote(run_id, safe='')}"


def record_url(record_id: str, run_id: str) -> str:
    """URL of the detail page of a record of a run."""
    return f"{run_url(run_id)}/references/{quote(record_id, safe=':')}"


def web_href(ref: RecordRef | None, run_id: str) -> str | None:
    """The web URL for the link of a report reference (``None`` when it is not linkable).

    Record anchors (``#ref-<hash>-<n>``) lead to the reference detail page, duplicate group
    anchors (``#dup-...``) to the duplicates page of the run; any other link is dropped.
    """
    if ref is None or ref.href is None:
        return None
    m = _RECORD_ANCHOR.match(ref.href)
    if m is not None:
        return record_url(f"{m.group(1)}:{m.group(2)}", run_id)
    if _GROUP_ANCHOR.match(ref.href):
        return f"{run_url(run_id)}/duplicates{ref.href}"
    return None


def when(value: datetime | None) -> str:
    """``2026-12-11 09:00 UTC`` (empty for ``None``)."""
    if value is None:
        return ""
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    return value.strftime("%Y-%m-%d %H:%M UTC")


def filesize(n: int | None) -> str:
    """A byte count in binary units with one decimal (``512 B``, ``12.3 KiB``, ``4.5 MiB``);
    whole numbers are written without the decimal (``256 MiB``)."""
    if n is None:
        return ""
    if n < 1024:
        return f"{n} B"
    size = float(n)
    for unit in ("KiB", "MiB", "GiB"):
        size /= 1024
        if size < 1024 or unit == "GiB":
            text = f"{size:.1f}"
            return f"{text.removesuffix('.0')} {unit}"
    return f"{n} B"  # pragma: no cover - the loop always returns


def display_path(value: str | None) -> str:
    """A stored input path as the user knows it: the folder that keeps the files of one
    upload apart (``uploads/<id>/``) is left out (``uploads/8e81ab0a66fd3f99/refs.bib:2:1``
    is shown as ``refs.bib:2:1``). Any other path is returned unchanged."""
    return report_display_path(value)


def plural(n: int, word: str, many: str | None = None) -> str:
    """``1 record``, ``2 records`` (``many`` overrides the plural form)."""
    return f"{n} {word if n == 1 else (many or word + 's')}"


#: Why a correction is a suggestion and not an automatic fix (``downgraded:<gate>``).
_GATE_TEXT: Final[Mapping[str, str]] = {
    "verdict": "the reference is not verified with certainty",
    "source_format": "it is not a .bib entry",
    "removal": "it removes a value",
    "basis": "the value comes from a duplicate entry or a rule, not from a registry",
    "identifier_lookup": "the value was not found by looking up the entry's identifier",
    "identity_field": "it changes an identifying field without an identifier lookup",
    "inherited": "the value is inherited from a cross-referenced entry",
    "agreement": "not enough independent registries agree on the value",
    "conflict": "the registries disagree on the value",
    "conflict_unknown": "no retrieved record of the work could confirm the value",
    "protection": "writing the value would drop the protection of capital letters",
    "pages_form": "the pages value is not a full page range, it would replace an article number or a "
    "single page, it starts at page 1 where the entry's did not (often the page count of a PDF), "
    "or it only drops or adds a letter of the entry's pages (S57-67)",
    "value_form": "the value is not a plain volume or issue number, or only its notation changes",
    "early_access": "the record is an article published ahead of its issue, whose volume, issue and "
    "pages are placeholders",
    "record_kind": "the record is another kind of publication than the entry (a journal article for "
    "a conference paper, or the reverse)",
}

#: Why an added field is not a safe fix (``fill:<gate>``, VERIFICATION_PROTOCOL.md 14.7).
_FILL_GATE_TEXT: Final[Mapping[str, str]] = {
    "verdict": "the reference is not verified",
    "retraction": "the publication has a retraction or similar notice",
    "source_format": "it is not a .bib entry",
    "extraction": "the entry was not read with high confidence",
    "review": "the entry needs review for another reason (a duplicate or a key rename)",
    "absent": "the entry already has the field under another name",
    "inherited": "the entry inherits fields from a cross-referenced entry",
    "entry_type": "this entry type does not print the field",
    "source": "the value is not a fill from the registry of record (an aggregator's value, a publisher "
    "or a dblp venue name)",
    "version": "the record is another version or kind of publication (preprint or published, journal "
    "or conference)",
    "agreement": "another retrieved record of the work has a different value",
    "basis": "the record was not found by looking up the entry's own identifier",
    "form": "the value does not have the expected form (a page range, a journal issue, the record's own DOI)",
    "writable": "writing the value would drop the protection of capital letters",
    "unique": "another correction proposes a different value for the field",
    "value_source": "the value comes from a duplicate entry or a rule, not from a registry",
}

#: Reasons an entry needs review by hand (``kind:value``).
_REVIEW_TEXT: Final[Mapping[str, str]] = {
    "correction:pending": "a proposed correction waits for a decision",
    "correction:in_list": "a change in the corrected list to look at",
    "correction:by_hand": "a difference not written into the corrected list: compare by hand",
    "correction:shared_parent": "a change would affect every entry sharing the cross-referenced parent",
    "fill:pending": "a missing field added from a registry waits for a decision",
    "fill:added": "a field added from a registry: check it",
    "key:rename": "a key rename is proposed",
}


def correction_reason(reason: str | None) -> str:
    """A correction's reason code as a short sentence (``rule:CP-META-007`` ->
    ``Proposed by rule CP-META-007.``)."""
    if not reason:
        return ""
    head, *notes = reason.split("; ")
    text = _reason_head(head)
    fill = next((n.partition(":")[2] for n in notes if n.startswith(("fill:", "safe:"))), None)
    if fill is not None:
        text += f" Not a safe fix: {_FILL_GATE_TEXT.get(fill, fill.replace('_', ' '))}."
    return text


def _reason_head(reason: str) -> str:
    kind, _, value = reason.partition(":")
    if kind == "rule":
        return f"Proposed by rule {value}."
    if kind == "verdict":
        label = VERDICT_LABEL_TEXT.get(value, value.replace("_", " ").lower())
        return f"The registries' record of this work differs from the entry ({label})."
    if kind == "consolidation":
        return "Copies values from a duplicate of this entry into the entry that is kept."
    if kind == "downgraded":
        gate = value.split(":", 1)[0]
        return f"A suggestion, not an automatic fix: {_GATE_TEXT.get(gate, gate.replace('_', ' '))}."
    return reason


def registry_name(provider: str | None) -> str:
    """A provider id as people know it (``crossref`` -> ``Crossref``)."""
    if not provider:
        return ""
    return REGISTRY_NAMES.get(provider, provider)


def review_reason(reason: str) -> str:
    """A review-required reason code as text (``verdict:UNVERIFIED`` -> ``verdict: Unverified``)."""
    if reason in _REVIEW_TEXT:
        return _REVIEW_TEXT[reason]
    kind, _, value = reason.partition(":")
    if kind == "verdict":
        return "verdict: " + VERDICT_LABEL_TEXT.get(value, value)
    if kind == "retraction":
        return "retraction status: " + value.replace("_", " ")
    if kind == "duplicate":
        return f"{value.replace('_', ' ')} duplicate of another entry"
    if kind == "extraction":
        return f"read from the input with {value} confidence"
    return reason.replace("_", " ").replace(":", ": ")


_DOC_REF: Final = re.compile(
    r"\s*\((?:see )?(?:docs/)?[A-Z_]+\.md(?: section [0-9.]+)?\)"
    r"|\s*\b(?:docs/)?[A-Z_]+\.md(?: section [0-9.]+)?"
)


#: ``'{10.1000/x}'`` -> ``'10.1000/x'``: BibTeX braces around a DOI shown in a message.
_BRACED_DOI: Final = re.compile(r"\{(10\.[0-9]{4,9}/[^{}\s]+)\}")
#: `` (LIKELY_FABRICATED)``: an enum name in parentheses at the end of a sentence.
_ENUM_NAME: Final = re.compile(r" \((?:[A-Z]+_)+[A-Z]+\)(?=[.;,:]?(?:\s|$))")
#: ``'12.'``, or ``12.`` after "with": the key of an entry of a pasted numbered list.
_LIST_KEY: Final = re.compile(r"'([0-9]{1,4})\.'|(?<=\bwith )([0-9]{1,4})\.(?= but\b)")


def message_text(text: str | None) -> str:
    """A finding message for a page: ``DOI '{10.1/x}' of '3.' ... (LIKELY_FABRICATED).``
    becomes ``DOI '10.1/x' of reference 3 ...``. Only the display changes."""
    if not text:
        return ""
    out = _BRACED_DOI.sub(r"\1", text)
    out = _ENUM_NAME.sub("", out)
    out = _LIST_KEY.sub(lambda m: f"reference {m.group(1) or m.group(2)}", out)
    if out.startswith("reference "):
        out = "R" + out[1:]
    return out.replace("Reference reference ", "Reference ")


def user_text(text: str | None) -> str:
    """Text of a definition without references to the project's own documents
    (``(docs/STATISTICS.md section 2.1)``)."""
    if not text:
        return ""
    return _DOC_REF.sub("", text).strip()


def percent(value: str | None) -> str:
    """A ratio written with 6 decimals (``0.875000``) as a percentage (``87.5 %``)."""
    if value is None:
        return ""
    try:
        number = Decimal(value)
    except ArithmeticError:
        return value
    text = f"{(number * 100).quantize(Decimal('0.1'), rounding=ROUND_HALF_EVEN):f}"
    return f"{text.removesuffix('.0')} %"


_CODE_PAREN: Final = re.compile(r"\s*\([^()]*(?:[a-z0-9]_[a-z0-9]|[a-z]\.[a-z_]|[A-Z]{2,}_[A-Z])[^()]*\)")
_CONSTANT: Final = re.compile(r"\b[A-Z]{2,}(?:_[A-Z]+)+\b")
#: Upper-case words that are code values (verdicts, decisions, levels), not acronyms.
_CODE_WORDS: Final = re.compile(
    r"\b(?:MATCH|POSSIBLE|AMBIGUOUS|UNVERIFIED|UNRESOLVED|VERIFIED|STRONG|MODERATE|WEAK|HIGH|MEDIUM|LOW|NOT)\b"
)
_VERDICT_LEAD: Final = re.compile(r"^Verdict ([a-z][a-z ]*?)\s*(?::|\s-)\s*")
_ABBREVIATIONS: Final = ("e.g", "i.e", "vs", "etc", "cf")


def _first_sentence_end(text: str) -> int:
    """Index of the end of the first sentence (a ``.``, ``;`` or ``:`` followed by a space,
    outside parentheses and not ending an abbreviation such as "e.g.")."""
    depth = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch in ".;:" and depth == 0 and (i + 1 == len(text) or text[i + 1] == " "):
            word = text[:i].rsplit(" ", 1)[-1].lower()
            if ch == "." and word.lstrip("(") in _ABBREVIATIONS:
                continue
            if ch == ":" and i < 40:
                continue  # a short lead-in ("Verdict X: ...") belongs to the sentence
            return i
    return len(text)


def rule_summary(description: str | None) -> str:
    """The first sentence of a rule description, for the rule list: parentheses that name
    internal codes are left out and verdict codes are written as words; the rule page keeps
    the full text."""
    if not description:
        return ""
    text = " ".join(description.split())
    text = _CODE_PAREN.sub("", text)
    text = _CONSTANT.sub(lambda m: m.group(0).replace("_", " ").lower(), text)
    text = _CODE_WORDS.sub(lambda m: m.group(0).lower(), text)
    text = _VERDICT_LEAD.sub(lambda m: f"Verdict \u201c{m.group(1)}\u201d: ", text)
    text = text[: _first_sentence_end(text)].strip().rstrip(",")
    return text + "." if text else ""


def data_text(value: Any) -> Markup:
    """The user's own text where it is data rather than display (the corrected list to copy,
    the ``data-*`` attributes it is rebuilt from, a paste shown again in its box): HTML-escaped,
    with every direction control and control character written as a character reference
    (``&#x200F;``). The browser reads the reference back to the same character, so the value
    equals the user's text, and :func:`safe_output` (which shows those characters as codes in
    displayed text, also inside macro output) has nothing to replace."""
    text = "" if value is None else str(value)
    escaped = str(escape(text))
    if has_controls(escaped):
        escaped = CONTROL_PATTERN.sub(lambda m: f"&#x{ord(m.group(0)):X};", escaped)
    return Markup(escaped)  # noqa: S704 - escaped above


#: How a reference list input is named, by file extension.
_LIST_KINDS: Final[Mapping[str, str]] = {"txt": ".txt", "docx": ".docx", "odt": ".odt"}


def input_format_label(artifact: Any) -> str:
    """The format of an input as people name it: ``Reference list (pasted)``, ``Reference
    list (.docx)``; other formats by their name (``bibtex``, ``latex``)."""
    fmt = getattr(artifact.format, "value", str(artifact.format))
    if fmt != "reflist":
        return str(fmt)
    path = str(artifact.path).replace("\\", "/")
    if path.rsplit("/", 1)[-1] == "pasted-references.txt":
        return "Reference list (pasted)"
    suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return f"Reference list ({_LIST_KINDS[suffix]})" if suffix in _LIST_KINDS else "Reference list"


#: Every filter of the web pages: the report filters plus the web-only ones.
WEB_FILTERS: Final[Mapping[str, Callable[..., Any]]] = {
    **REPORT_FILTERS,
    "web_href": web_href,
    "record_url": record_url,
    "run_url": run_url,
    "when": when,
    "filesize": filesize,
    "display_path": display_path,
    "plural": plural,
    "run_status_label": lambda s: RUN_STATUS_LABEL.get(s, s),
    "run_status_tone": lambda s: RUN_STATUS_TONE.get(s, "neutral"),
    "verdict_meaning": lambda v: VERDICT_MEANING.get(v, ""),
    "verdict_meaning_code": lambda code: next((m for v, m in VERDICT_MEANING.items() if v.value == code), ""),
    "correction_reason": correction_reason,
    "registry_name": registry_name,
    "review_reason": review_reason,
    "user_text": user_text,
    "message_text": message_text,
    "data_text": data_text,
    "input_format_label": input_format_label,
    "percent": percent,
    "rule_summary": rule_summary,
}


def safe_output(value: Any) -> Any:
    """Template ``finalize`` hook: every printed string shows direction controls and control
    characters as codes (:func:`~citeproof.report.textsafe.escape_controls`); safe markup stays
    safe markup. Other values are printed as they are."""
    if isinstance(value, str) and has_controls(value):
        escaped = escape_controls(value)
        return Markup(escaped) if isinstance(value, Markup) else escaped  # noqa: S704 - codes only
    return value
