// Canonical form of a pasted reference list: the same function as
// citeproof.formats.reflist.canonical in Python, so the same paste gives the same bytes,
// artifact id and result hash here and in the command line, the web pages and the REST API.
//
// * a leading U+FEFF (byte-order mark) is dropped;
// * CRLF and lone CR become LF;
// * the bytes end with exactly one LF (an empty paste stays empty);
// * UTF-8 without a byte-order mark; a lone surrogate becomes U+FFFD (TextEncoder).
//
// Nothing else changes: no Unicode normalization, white space and typography are kept.
// tests/browser/test_canonical_parity.py pins both versions to the same bytes.

export const PASTED_FILE_NAME = "pasted-references.txt";

export function canonicalText(text) {
  const body = text.startsWith("\uFEFF") ? text.slice(1) : text;
  return body.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
}

export function canonicalBytes(text) {
  const canon = canonicalText(text);
  let end = canon.length;
  while (end > 0 && canon.charCodeAt(end - 1) === 10) end -= 1; // a loop: no regex backtracking
  return new TextEncoder().encode(end ? canon.slice(0, end) + "\n" : "");
}
