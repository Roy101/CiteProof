"""Redaction of third-party text (EVALUATION.md 5.3): body rewriting, id recomputation and
the json-path check."""

from __future__ import annotations

import json
from collections.abc import Callable

from citeproof_bench.snapshots import (
    REDACTED_MEMBERS,
    paths_touching_redacted,
    redact_body,
    redact_bundle,
    replace_exchanges,
)

from citeproof.model.base import sha256_hex
from citeproof.model.snapshot import Exchange
from citeproof.snapshot.bundle import SnapshotBundle, export_bundle, read_bundle


def _fp(label: str) -> str:
    return sha256_hex(label.encode("utf-8"))


def test_crossref_abstract_removed_at_any_depth() -> None:
    body = json.dumps(
        {"message": {"DOI": "10.1/x", "abstract": "a", "reference": [{"abstract": "b"}]}}
    ).encode()
    new, removed = redact_body("crossref", body)
    doc = json.loads(new)
    assert "abstract" not in doc["message"]
    assert doc["message"]["reference"] == [{}]
    assert doc["message"]["DOI"] == "10.1/x"
    assert removed == ("$.message.abstract", "$.message.reference[0].abstract")


def test_openalex_and_datacite_members() -> None:
    oa = json.dumps({"results": [{"id": "W1", "abstract_inverted_index": {"x": [0]}}]}).encode()
    new, removed = redact_body("openalex", oa)
    assert json.loads(new) == {"results": [{"id": "W1"}]}
    assert removed == ("$.results[0].abstract_inverted_index",)
    dc = json.dumps({"data": [{"attributes": {"descriptions": [], "titles": []}}]}).encode()
    new, removed = redact_body("datacite", dc)
    assert json.loads(new) == {"data": [{"attributes": {"titles": []}}]}
    assert removed == ("$.data[0].attributes.descriptions",)


def test_json_key_order_and_unicode_kept() -> None:
    body = '{"z":1,"a":"Größe","abstract":"x","m":[1.5,null,true]}'.encode()
    new, _ = redact_body("crossref", body)
    assert new == '{"z":1,"a":"Größe","m":[1.5,null,true]}'.encode()


def test_unchanged_bodies_are_returned_byte_for_byte() -> None:
    body = b'{ "message" : {"DOI": "10.1/x"} }'
    assert redact_body("crossref", body) == (body, ())
    assert redact_body("dblp", b'{"abstract": "kept for dblp"}') == (b'{"abstract": "kept for dblp"}', ())
    assert redact_body("crossref", b"not json {") == (b"not json {", ())
    assert redact_body("crossref", b"{broken") == (b"{broken", ())
    assert redact_body("crossref", b"") == (b"", ())
    assert redact_body("arxiv", b'{"summary": 1}') == (b'{"summary": 1}', ())


def test_arxiv_summary_cut_without_reserializing() -> None:
    feed = (
        b'<?xml version="1.0"?>\n<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
        b"<summary>Line one\nline &lt;two&gt;</summary><id>x</id></entry>"
        b"<entry><summary type='text'>B</summary><summary/></entry></feed>"
    )
    new, removed = redact_body("arxiv", feed)
    assert new == (
        b'<?xml version="1.0"?>\n<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
        b"<id>x</id></entry><entry></entry></feed>"
    )
    assert removed == ("<summary>", "<summary>", "<summary>")


def test_pubmed_abstract_elements() -> None:
    xml = (
        b"<PubmedArticleSet><Article><ArticleTitle>T</ArticleTitle>"
        b"<Abstract><AbstractText>x</AbstractText></Abstract></Article></PubmedArticleSet>"
    )
    new, removed = redact_body("pubmed", xml)
    assert b"Abstract" not in new.replace(b"ArticleTitle", b"")
    assert b"<ArticleTitle>T</ArticleTitle>" in new
    assert removed == ("<Abstract>",)


def test_every_redacting_provider_has_a_member_list() -> None:
    for provider, spec in REDACTED_MEMBERS.items():
        assert spec, provider
        assert set(spec) <= {"json", "xml"}


def test_paths_touching_redacted() -> None:
    paths = ["$.message.title[0]", "$.message.abstract", "$.results[0].abstract_inverted_index.x"]
    assert paths_touching_redacted("crossref", paths) == ["$.message.abstract"]
    assert paths_touching_redacted("openalex", paths) == ["$.results[0].abstract_inverted_index.x"]
    assert paths_touching_redacted("dblp", paths) == []
    assert paths_touching_redacted("crossref", ["$.message.abstracts"]) == []


def test_redact_bundle_recomputes_ids(sample_bundle: SnapshotBundle) -> None:
    redacted, report = redact_bundle(sample_bundle)
    assert report.exchanges_changed == 4
    assert report.members_removed == {"arxiv": 2, "crossref": 2, "datacite": 1, "openalex": 1}
    assert redacted.snapshot_id != sample_bundle.snapshot_id
    assert redacted.manifest.as_of_date == sample_bundle.manifest.as_of_date
    # unchanged exchanges keep their ids; changed ones get new ids and blobs
    for fingerprint in (_fp("dblp-search"), _fp("ra")):
        assert redacted.exchange(fingerprint) == sample_bundle.exchange(fingerprint)
    cr = redacted.exchange(_fp("cr-work"))
    assert cr is not None and cr.body_sha256 is not None
    assert cr.exchange_id == cr.expected_id()
    assert cr.exchange_id != sample_bundle.exchange(_fp("cr-work")).exchange_id  # type: ignore[union-attr]
    assert b"Third-party" not in redacted.blob(cr.body_sha256)
    assert cr.body_size == len(redacted.blob(cr.body_sha256))
    assert cr.retrieved_at == sample_bundle.exchange(_fp("cr-work")).retrieved_at  # type: ignore[union-attr]
    # the old blobs are gone, and the bundle survives a strict export/import round trip
    assert len(redacted.blobs) == len(sample_bundle.blobs)
    data = export_bundle(redacted)
    again = read_bundle(data)
    assert again.snapshot_id == redacted.snapshot_id
    assert export_bundle(again) == data


def test_redaction_is_deterministic_and_idempotent(sample_bundle: SnapshotBundle) -> None:
    a, _ = redact_bundle(sample_bundle)
    b, _ = redact_bundle(sample_bundle)
    assert export_bundle(a) == export_bundle(b)
    c, report = redact_bundle(a)
    assert report.exchanges_changed == 0
    assert c is a


def test_replace_exchanges_rejects_duplicate_additions(
    sample_bundle: SnapshotBundle, exchange_factory: Callable[..., tuple[Exchange, bytes | None]]
) -> None:
    extra = exchange_factory("crossref", "cr-work", b"{}")
    try:
        replace_exchanges(sample_bundle, {}, [extra])
    except ValueError as exc:
        assert "already" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("a duplicate fingerprint was accepted")
    added = replace_exchanges(sample_bundle, {}, [exchange_factory("crossref", "new", b"[]")])
    assert len(added.manifest.entries) == len(sample_bundle.manifest.entries) + 1
    assert added.exchange(_fp("new")) is not None
