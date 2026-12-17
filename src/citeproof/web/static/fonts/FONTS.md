# Fonts of the web interface

The pages served by `citeproof serve` load these fonts from `/static/fonts/` through
`/static/css/fonts.css`. Nothing is loaded from another site; when a file is missing the
stylesheets fall back to the system fonts (`system-ui`, `ui-monospace`). The static HTML
report does not load them (its Content-Security-Policy has `font-src 'none'`) and uses the
system fallback stacks.

| File | Family | Licence | Source |
|---|---|---|---|
| `archivo-latin.woff2` | Archivo, variable (weight 100-900, width 62-125 %), Latin subset | SIL OFL 1.1 (`OFL-Archivo.txt`) | https://fonts.gstatic.com/s/archivo/v25/k3kQo8UDI-1M0wlSfdnoLg.woff2 |
| `archivo-latin-ext.woff2` | Archivo, Latin Extended subset | SIL OFL 1.1 (`OFL-Archivo.txt`) | https://fonts.gstatic.com/s/archivo/v25/k3kQo8UDI-1M0wlSfdfoLnnA.woff2 |
| `jetbrainsmono-latin.woff2` | JetBrains Mono, variable (weight 400-700), Latin subset | SIL OFL 1.1 (`OFL-JetBrainsMono.txt`) | https://fonts.gstatic.com/s/jetbrainsmono/v24/tDbv2o-flEEny0FZhsfKu5WU4zr3E_BX0PnT8RD8yKwBNntkaToggR7BYRbKPxDcwg.woff2 |
| `jetbrainsmono-latin-ext.woff2` | JetBrains Mono, Latin Extended subset | SIL OFL 1.1 (`OFL-JetBrainsMono.txt`) | https://fonts.gstatic.com/s/jetbrainsmono/v24/tDbv2o-flEEny0FZhsfKu5WU4zr3E_BX0PnT8RD8yKwBNntkaToggR7BYRbKPx7cwhsk.woff2 |

Licence texts: https://raw.githubusercontent.com/google/fonts/main/ofl/archivo/OFL.txt and
https://raw.githubusercontent.com/google/fonts/main/ofl/jetbrainsmono/OFL.txt (copied here
unchanged). Upstream projects: https://github.com/Omnibus-Type/Archivo and
https://github.com/JetBrains/JetBrainsMono.

The files are not modified. `tests/e2e/web_a11y/test_fonts.py` checks every file against the
SHA-256 below, so a replaced font needs a new line here.

## SHA-256

```text
e3a28eade21a900c7155a247757f4b2834c07bb7ef07ad7efa55cebaac1e8f5e  archivo-latin.woff2
5717f37059660ca5c899bad6c48ee22c3ac55cb3c484055241689d0f905a1a86  archivo-latin-ext.woff2
83c005d49d8a6a50474c73a5a36ac0468076e9c4a29da7bdb14995d80560a5be  jetbrainsmono-latin.woff2
db5ff4db83e580426280e9337a58dc57d3a83784a1b03ad80914651594441d52  jetbrainsmono-latin-ext.woff2
108b4e57c9c796d3d38d0428ca7ee39de47ad93187302718d9b2d8864b9b716b  OFL-Archivo.txt
b2fe5e8987594e9ffd1d2ca52a2f5d73eb8335243893c5d6254b5ad69269591d  OFL-JetBrainsMono.txt
```
