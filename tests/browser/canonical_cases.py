"""The strings that pin the canonical form of pasted text in Python and in the page's
``canonical.js`` to the same bytes (``tests/fixtures/reflist/canonical_parity.json``)."""

from __future__ import annotations

from typing import Final

APA: Final = "Smith, J. (2019). A title. Journal, 1(2), 3-4. https://doi.org/10.1234/abc"
IEEE: Final = '[1] J. Smith, "A title," Journal, vol. 1, no. 2, pp. 3-4, 2019.'

#: 30 inputs: line ends, byte-order marks, final line ends, white space, non-ASCII text,
#: invisible characters and lone surrogates.
CASES: Final[tuple[str, ...]] = (
    "",
    "\n",
    "\n\n\n",
    "\r\n\r\n",
    "\ufeff",
    "a",
    "a\n",
    "a\n\n",
    "a\r\n",
    "a\r",
    "\ufeffa\r\nb\rc\n",
    APA + "\n" + IEEE,
    (APA + "\n" + IEEE + "\n").replace("\n", "\r\n"),
    "\ufeff" + APA + "\r\n\r\n\r\n",
    "  leading spaces kept\n",
    "trailing spaces kept   \n",
    "trailing spaces then line ends   \n\n",
    "\ttab\tinside\n",
    "Müller, K. (2020). Über Straßen. Zeitschrift, 3, 1\u20139.\n",
    "Café is not normalized\n",
    "山田太郎 (2021). 日本語の題名.\n",
    "العربية ‮RLO kept‬\n",
    "zero​width and soft­hyphen\n",
    "a\ufeffb keeps an inner byte-order mark\n",
    "emoji \U0001f600 and math \U0001d49c\n",
    "lone high \ud800 surrogate\n",
    "lone low \udc80 surrogate\n",
    "a\n\nb\n\n\nc\r\n\r\n",
    "\r\r\rx\r\r",
    "no final line end, then CR\r",
)
