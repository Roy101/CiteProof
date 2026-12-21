# The typographic quotes and dashes of the styles are part of the fixtures.
# ruff: noqa: RUF001
"""Reference lists in ten styles and the paste variants the splitter is tested on.

Each style has four references as a word processor or a citation manager prints them, with the
printed label of a numbered style. The paste variants mirror the development measurement
(``citeproof_bench.devtools.paste_measure``): one reference per line, a blank line between
references, ``[n]`` and ``n.<TAB>`` labels, hard-wrapped lines (flush left or with a hanging
indent) and labels glued to the text. The gold boundaries of a paste are the line ranges its
references were written to.
"""

from __future__ import annotations

from dataclasses import dataclass

STYLES: dict[str, list[str]] = {
    "apa": [
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal "
        "of Fluvial Dynamics, 12(3), 145-167. https://doi.org/10.9999/jfd.2019.0145",
        "Brennan, L. T., Ochoa, R., & Sato, H. (2020). Thermal tolerance of intertidal limpets under "
        "repeated heat waves. Marine Ecology Letters, 8(2), 201-219.",
        "World Health Organization. (2019). Global report on drowning prevention in coastal regions. "
        "WHO Press.",
        "van der Berg, A. (2018). Phonological drift in isolated island dialects. Journal of Language "
        "Variation, 30(1), 77-98. https://doi.org/10.9999/jlv.2018.0077",
    ],
    "harvard": [
        "Albrecht, K. and Moreno, P. (2019) 'Sediment transport in braided river channels', Journal "
        "of Fluvial Dynamics, 12(3), pp. 145-167. Available at: https://doi.org/10.9999/jfd.2019.0145.",
        "Brennan, L.T., Ochoa, R. and Sato, H. (2020) 'Thermal tolerance of intertidal limpets under "
        "repeated heat waves', Marine Ecology Letters, 8(2), pp. 201-219.",
        "Castellanos, D. (2018) Phonological drift in isolated island dialects. London: Routledge.",
        "Dvorak, M. et al. (2021) 'Grain boundary diffusion in sintered ceramics', Materials "
        "Interfaces Quarterly, 45(4), pp. 512-530.",
    ],
    "chicago-ad": [
        "Albrecht, Karin, and Pablo Moreno. 2019. “Sediment Transport in Braided River Channels.” "
        "Journal of Fluvial Dynamics 12 (3): 145–67. https://doi.org/10.9999/jfd.2019.0145.",
        "Brennan, Laura T., Rosa Ochoa, and Hiro Sato. 2020. “Thermal Tolerance of Intertidal "
        "Limpets under Repeated Heat Waves.” Marine Ecology Letters 8 (2): 201–19.",
        "Castellanos, Diego. 2018. Phonological Drift in Isolated Island Dialects. Chicago: "
        "University of Chicago Press.",
        "Dvorak, Martin, and Anna Lindqvist. 2021. “Grain Boundary Diffusion in Sintered "
        "Ceramics.” Materials Interfaces Quarterly 45 (4): 512–30.",
    ],
    "chicago-nb": [
        "Albrecht, Karin, and Pablo Moreno. “Sediment Transport in Braided River Channels.” Journal "
        "of Fluvial Dynamics 12, no. 3 (2019): 145–67. https://doi.org/10.9999/jfd.2019.0145.",
        "Brennan, Laura T., Rosa Ochoa, and Hiro Sato. “Thermal Tolerance of Intertidal Limpets "
        "under Repeated Heat Waves.” Marine Ecology Letters 8, no. 2 (2020): 201–19.",
        "Castellanos, Diego. Phonological Drift in Isolated Island Dialects. Chicago: University "
        "of Chicago Press, 2018.",
        "Dvorak, Martin, and Anna Lindqvist. “Grain Boundary Diffusion in Sintered Ceramics.” "
        "Materials Interfaces Quarterly 45, no. 4 (2021): 512–30.",
    ],
    "elsevier-harvard": [
        "Albrecht, K., Moreno, P., 2019. Sediment transport in braided river channels. J. Fluvial "
        "Dyn. 12, 145–167. https://doi.org/10.9999/jfd.2019.0145",
        "Brennan, L.T., Ochoa, R., Sato, H., 2020. Thermal tolerance of intertidal limpets under "
        "repeated heat waves. Mar. Ecol. Lett. 8, 201–219.",
        "Castellanos, D., 2018. Phonological Drift in Isolated Island Dialects. Routledge, London.",
        "Dvorak, M., Lindqvist, A., 2021. Grain boundary diffusion in sintered ceramics. Mater. "
        "Interfaces Q. 45, 512–530.",
    ],
    "mla": [
        "Albrecht, Karin, and Pablo Moreno. “Sediment Transport in Braided River Channels.” Journal "
        "of Fluvial Dynamics, vol. 12, no. 3, 2019, pp. 145-67, https://doi.org/10.9999/jfd.2019.0145.",
        "Brennan, Laura T., et al. “Thermal Tolerance of Intertidal Limpets under Repeated Heat "
        "Waves.” Marine Ecology Letters, vol. 8, no. 2, 2020, pp. 201-19.",
        "Castellanos, Diego. Phonological Drift in Isolated Island Dialects. Routledge, 2018.",
        "Dvorak, Martin, and Anna Lindqvist. “Grain Boundary Diffusion in Sintered Ceramics.” "
        "Materials Interfaces Quarterly, vol. 45, no. 4, 2021, pp. 512-30.",
    ],
    "ieee": [
        "[1] K. Albrecht and P. Moreno, “Sediment transport in braided river channels,” J. Fluvial "
        "Dyn., vol. 12, no. 3, pp. 145–167, 2019, doi: 10.9999/jfd.2019.0145.",
        "[2] L. T. Brennan, R. Ochoa, and H. Sato, “Thermal tolerance of intertidal limpets under "
        "repeated heat waves,” Mar. Ecol. Lett., vol. 8, no. 2, pp. 201–219, 2020.",
        "[3] D. Castellanos, Phonological Drift in Isolated Island Dialects. London, U.K.: Routledge, 2018.",
        "[4] M. Dvorak and A. Lindqvist, “Grain boundary diffusion in sintered ceramics,” Mater. "
        "Interfaces Q., vol. 45, no. 4, pp. 512–530, 2021.",
    ],
    "vancouver": [
        "1. Albrecht K, Moreno P. Sediment transport in braided river channels. J Fluvial Dyn. "
        "2019;12(3):145-67. doi:10.9999/jfd.2019.0145",
        "2. Brennan LT, Ochoa R, Sato H. Thermal tolerance of intertidal limpets under repeated heat "
        "waves. Mar Ecol Lett. 2020;8(2):201-19.",
        "3. Castellanos D. Phonological drift in isolated island dialects. London: Routledge; 2018.",
        "4. Dvorak M, Lindqvist A. Grain boundary diffusion in sintered ceramics. Mater Interfaces Q. "
        "2021;45(4):512-30.",
    ],
    "acm": [
        "[1] Karin Albrecht and Pablo Moreno. 2019. Sediment transport in braided river channels. "
        "Journal of Fluvial Dynamics 12, 3 (2019), 145–167. https://doi.org/10.9999/jfd.2019.0145",
        "[2] Laura T. Brennan, Rosa Ochoa, and Hiro Sato. 2020. Thermal tolerance of intertidal "
        "limpets under repeated heat waves. Marine Ecology Letters 8, 2 (2020), 201–219.",
        "[3] Diego Castellanos. 2018. Phonological Drift in Isolated Island Dialects. Routledge, London.",
        "[4] Martin Dvorak and Anna Lindqvist. 2021. Grain boundary diffusion in sintered ceramics. "
        "Materials Interfaces Quarterly 45, 4 (2021), 512–530.",
    ],
    "springer": [
        "1. Albrecht K, Moreno P (2019) Sediment transport in braided river channels. J Fluvial Dyn "
        "12:145–167. https://doi.org/10.9999/jfd.2019.0145",
        "2. Brennan LT, Ochoa R, Sato H (2020) Thermal tolerance of intertidal limpets under "
        "repeated heat waves. Mar Ecol Lett 8:201–219",
        "3. Castellanos D (2018) Phonological drift in isolated island dialects. Routledge, London",
        "4. Dvorak M, Lindqvist A (2021) Grain boundary diffusion in sintered ceramics. Mater "
        "Interfaces Q 45:512–530",
    ],
}

#: Styles printed with labels; the others are author-date or author-first styles.
NUMBERED = frozenset({"ieee", "vancouver", "acm", "springer"})

VARIANTS = ("base", "blank", "bracket", "dot-tab", "wrapped", "wrapped-indent", "glued")
#: Variants of a numbered style pasted without its numbers (measured, not required to split).
UNNUMBERED_VARIANTS = ("nolabel", "nolabel-wrapped")

_WIDTH = 60


@dataclass(frozen=True)
class Paste:
    text: str
    spans: tuple[tuple[int, int], ...]


def _label(ref: str) -> tuple[str | None, str]:
    head, _, rest = ref.partition(" ")
    if head.startswith("[") or head.rstrip(".").isdigit():
        return head, rest
    return None, ref


def _wrap(text: str, width: int = _WIDTH) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split(" "):
        candidate = f"{current} {word}" if current else word
        if len(candidate) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def paste(style: str, variant: str) -> Paste:
    """The references of ``style`` pasted as ``variant`` and their gold line ranges."""
    lines: list[str] = []
    spans: list[tuple[int, int]] = []
    for n, ref in enumerate(STYLES[style], 1):
        label, body = _label(ref)
        if variant == "bracket":
            text = f"[{n}] {body}"
        elif variant == "dot-tab":
            text = f"{n}.\t{body}"
        elif variant.startswith("nolabel"):
            text = body
        elif variant == "glued":
            text = f"{label}{body}" if label else f"[{n}]{body}"
        else:
            text = ref
        if variant in ("wrapped", "wrapped-indent", "nolabel-wrapped"):
            physical = _wrap(text)
            if variant == "wrapped-indent":
                physical = [physical[0], *("    " + p for p in physical[1:])]
        else:
            physical = [text]
        first = len(lines) + 1
        lines.extend(physical)
        spans.append((first, len(lines)))
        if variant == "blank":
            lines.append("")
    return Paste("\n".join(lines) + "\n", tuple(spans))
