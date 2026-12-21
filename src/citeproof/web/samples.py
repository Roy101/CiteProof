"""The sample reference list offered by the paste box ("Use a sample list").

One list, the same in the web app and the browser edition (``site/browser/index.html`` carries
a copy; ``tests/integration/test_surface_parity.py`` fails when the two differ). Every entry is
a real, published work written in APA style, so a check of the sample shows what CiteProof
does with real references, with and without a DOI. Nothing is checked until the person starts
the check.
"""

from __future__ import annotations

from typing import Final

__all__ = ["SAMPLE_LIST", "SAMPLE_PLACEHOLDER"]

#: Four real works in APA style; the second has no DOI on purpose.
SAMPLE_LIST: Final = (
    "LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature, 521(7553), 436\u2013444. "
    "https://doi.org/10.1038/nature14539\n"
    "Shannon, C. E. (1948). A mathematical theory of communication. Bell System Technical Journal, "
    "27(3), 379\u2013423.\n"
    "Hirsch, J. E. (2005). An index to quantify an individual's scientific research output. "
    "Proceedings of the National Academy of Sciences, 102(46), 16569\u201316572. "
    "https://doi.org/10.1073/pnas.0507655102\n"
    "He, K., Zhang, X., Ren, S., & Sun, J. (2016). Deep residual learning for image recognition. In "
    "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition (pp. 770\u2013778). "
    "https://doi.org/10.1109/CVPR.2016.90\n"
)

#: The grey example inside the empty paste box: the first reference of the sample, so the box
#: shows a real reference, not a made-up one (web app, browser edition and home page).
SAMPLE_PLACEHOLDER: Final = SAMPLE_LIST.splitlines()[0]
