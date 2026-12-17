# 09 — Rendering expected references: BibTeX `.bst` sandbox, `.bbl` parsing, CSL processors

Research for CiteProof. Date: 2026-12-11. Host: Linux, TeX Live 2026, Python 3.12.15 (uv venv).
Scope: (a) sandboxed rendering with official `.bst` styles (+ biber/biblatex), (b) parsing `.bbl` to
Unicode text plus normalisation/diffing, (c) CSL rendering with citeproc-py and local alternatives.
Every pipeline here is rule-based and deterministic. Nothing uses ML.

Evidence tags: **[VERIFIED-LIVE]** means I ran it here and the output is shown. **[VERIFIED-DOCS url]** means I read it
in official docs or metadata. **[UNVERIFIED]** means I did not confirm it.

All experiments ran in a local working directory. The scripts
quoted below are the exact files that produced the outputs shown.

---

## 0. TL;DR / decisions

1. **The primary renderer for LaTeX users is BibTeX 0.99e plus the official `.bst`.** It is byte-deterministic (12 styles × 2 runs gave identical
   `.bbl`), takes about 0.17 s per render and runs fine inside `bwrap` with no network and no filesystem access
   **[VERIFIED-LIVE]**.
2. **`openin_any=p` does NOT protect BibTeX reads.** In TL 2026 `bibtex` opens absolute and `../` paths in
   `\bibdata`/`\bibstyle` even with `openin_any=p`. Only `openout_any=p` is enforced **[VERIFIED-LIVE]**. So the
   sandbox must (i) write the `.aux` itself with fixed names, (ii) never pass user paths, and
   (iii) use OS isolation (bubblewrap) plus rlimits. Treat env vars as defence-in-depth only.
3. **BibTeX mangles UTF-8 names.** It produces wrong initials and can even emit *invalid UTF-8* (`�.~Żółć`).
   Escape non-ASCII to LaTeX (`pylatexenc.latexencode`) before rendering **[VERIFIED-LIVE]**.
4. **`.bbl` → text:** split `thebibliography` with a brace-aware scanner, then use pylatexenc `LatexNodes2Text`
   with a CiteProof macro table for bst-emitted macros (`\bibinfo`, `\showarticletitle`, `\APAC…`,
   `\hskip` glue). Report unknown macros instead of guessing. Rendered IEEEtran/splncs04 text matched
   pdflatex+pdftotext output of the same `.bbl` with token ratio 1.0 for 4 of 6 entries. The rest differed only by the page number and one test-harness `\doi` artifact **[VERIFIED-LIVE]**.
5. **Pin pylatexenc.** 2.11 (latest stable) and 3.0b2 give **different output** for `$x^2_i$` (`x^2_i` vs
   `x²ᵢ`) **[VERIFIED-LIVE]**. Pin the exact version in the lockfile and record it in the evidence snapshot.
6. **CSL:** citeproc-py 0.13.1 works on Python 3.12 and is deterministic across `PYTHONHASHSEED`. But compared with
   pandoc's citeproc as a reference it gets **0/3 exact in IEEE, ACM, Chicago and NLM/Vancouver**: no
   punctuation-in-quote, no `second-field-align` separator, ignores `initialize="false"`, `2020Mar`. It drops
   `raw` dates silently, its plain output leaks `<i>` markup, and its BibTeX reader crashes on `\log` **[VERIFIED-LIVE]**.
   Pandoc (`pypandoc_binary` 1.17 → pandoc 3.9, `--sandbox`) matched the expected formatting in every style
   tested. **Recommend pandoc-citeproc as the primary CSL engine and citeproc-py as the pure-Python fallback with
   known-gap suppression.** Node/citeproc-js could not be tested (download blocked in this session).
7. **Graceful degradation:** if `bibtex`/`kpsewhich` is missing, or a style isn't found, emit
   `status="unavailable"` with the reason. Never emulate a `.bst` in Python and never present a CSL rendering as
   "IEEEtran.bst output".

---

## 1. Inventory: official BibTeX styles in TeX Live 2026

Found with `kpsewhich` (TL 2026, `tlmgr` rev 80687). Package revisions and licences come from
`tlmgr info --only-installed`. File-level versions come from the `.bst` headers **[VERIFIED-LIVE]**.

| Requested style | Path (`/usr/local/texlive/2026/texmf-dist/…`) | File version (header) | TL package (rev, cat-version, licence) |
|---|---|---|---|
| `IEEEtran.bst` | `bibtex/bst/ieeetran/IEEEtran.bst` | 1.14 (2015/08/26), © Michael Shell, "LPPL" | ieeetran r79618, 1.8b (cls version), lppl1.3 |
| `ACM-Reference-Format.bst` | `bibtex/bst/acmart/ACM-Reference-Format.bst` | version 2.2, acmart-version 2.19, header licence "public domain" | acmart r80008, 2.20, lppl1.3 |
| `splncs04.bst` | `bibtex/bst/llncs/splncs04.bst` | titto-lncs-02 (2009) derived from merlin.mbs 4.20, header says LPPL | llncs r77682, 2.26, **cc-by-4** (package) |
| `spbasic.bst`, `spmpsci.bst`, `sn-basic.bst`, `sn-mathphys-num.bst` | **not in TL 2026** | — | Distributed in Springer Nature's journal LaTeX template zip, not on CTAN **[UNVERIFIED]** |
| `elsarticle-num.bst` | `bibtex/bst/elsarticle/elsarticle-num.bst` | Version 2.1, © 2007-2026 Elsevier, LPPL 1.3+ | elsarticle r77318, 3.5, lppl1.3 |
| `elsarticle-harv.bst` | `bibtex/bst/elsarticle/elsarticle-harv.bst` | Version 2.1, © 2009-2026 Elsevier, LPPL 1.3+ | (same) |
| `elsarticle-num-names.bst` | `bibtex/bst/elsarticle/elsarticle-num-names.bst` | (same family) | (same) |
| `apalike.bst` | `bibtex/bst/base/apalike.bst` | 0.99a 8-Dec-10, © Patashnik: copy unmodified, rename if modified | bibtex r77830, 0.99e, licence `knuth` |
| `apa.bst` / `apa7.bst` | **not in TL 2026** | — | Use `apacite.bst` (APA 6) or biblatex-apa (`apa.bbx`, 9.20, lppl1.3c) |
| `apacite.bst` | `bibtex/bst/apacite/apacite.bst` | © 1994-2013 Erik Meijer, LPPL 1.3+ | apacite r79618, 6.03, lppl1.3 |
| `plainnat.bst` | `bibtex/bst/natbib/plainnat.bst` | natbst.mbs 1.93 (2007/11/26), © Daly, LPPL | natbib r79618, 8.31b, lppl1 |
| `vancouver.bst` | `bibtex/bst/vancouver/vancouver.bst` | Version 1.0, LPPL 1.3+ | vancouver r76790, 1.0, lppl1.3 |
| (ref) `plain/unsrt.bst` | `bibtex/bst/base/` | 0.99 | bibtex |
| biblatex | `biblatex.sty` | biblatex 3.22a (lppl1.3), biber 2.22 (artistic2) | biblatex-ieee 1.4f, biblatex-apa 9.20, biblatex-chicago, -nature, -vancouver, acmart `acmnumeric.bbx` all present |

Binaries: `bibtex` = "BibTeX 0.99e (TeX Live 2026)", kpathsea 6.4.2; also `bibtex8`, `bibtexu`
("UTF-8 Big BibTeX 0.99d-x4.03"), `biber` 2.22 (32 MB PAR-packed ELF) **[VERIFIED-LIVE]**.

Implementation notes:
* Record `sha256(bst)` plus the `kpsewhich` path, the `tlmgr` revision and the `bibtex --version` line in the evidence snapshot. Same input, same
  `.bst` hash and same binary version gives the same output. IEEEtran sha256 = `314f0ece…a5f`, splncs04 = `f36c3a17…174`.
* Several header licence statements differ from the TL catalogue (acmart's `.bst` says *public domain* but the
  package says LPPL; llncs is CC-BY-4 at package level). CiteProof **does not redistribute** `.bst` files. It
  resolves them from the user's TeX installation, so no licence obligations are triggered. If we ever vendor any,
  `apalike.bst` must stay unmodified or be renamed (its explicit condition).
* Missing Springer journal styles (`spbasic`, `spmpsci`, `sn-*`) should be reported as "style not
  installed: supply the .bst from the publisher template (custom bst)". They must not be substituted.

Default kpathsea settings on this machine are `openout_any=p`, `openin_any=a`, `shell_escape=p` **[VERIFIED-LIVE]**.

---

## 2. Sandboxed BibTeX rendering

### 2.1 Design

* Temp dir per render (`tempfile.TemporaryDirectory`). Copy the bib to `refs.bib` and the bst to `style.bst`, and write
  `job.aux` ourselves: `\citation{*}` or specific keys, `\bibstyle{style}`, `\bibdata{refs}`. **No user-controlled string
  ever reaches argv or `\bibstyle`/`\bibdata`.** Citation keys are validated against `[^{}\\,%\s#~]+`.
* Environment: `env -i` style. `openout_any=p`, `openin_any=p`, `shell_escape=f`, `BIBINPUTS=.`, `BSTINPUTS=.`
  (so the bst cannot pull in other texmf files), `LC_ALL=C`, `max_print_line=10000`.
* Process limits: wall timeout, plus `RLIMIT_CPU`, `RLIMIT_FSIZE` (caps `.bbl`/`.blg`) and `RLIMIT_AS`. Do **not** set
  `RLIMIT_NPROC`: it counts all of the user's processes, and bwrap then fails with `Creating new namespace failed:
  Resource temporarily unavailable` **[VERIFIED-LIVE]**.
* OS isolation when `bwrap` exists (bubblewrap 0.11.1 here): `--unshare-all` (no network, pid, ipc), read-only bind
  of the TeX tree and `/usr`, rw bind of the temp dir only, and `--clearenv`. Overhead is negligible: 10 renders took 1.74 s
  with bwrap vs 1.64 s without **[VERIFIED-LIVE]**.
* Status mapping (observed TL 2026, not documented): exit 0 = ok, *including warnings*. Exit 2 = error messages
  (`.bbl` may still be complete). Exit 1 = fatal (e.g. output refused). Signal / 128+n = resource limit.
  Always parse the `.blg`: `Warning--…` lines and errors (the line before `---line N of file`).

### 2.2 Gotchas found while building it

* `max_print_line=100000` → bibtex exits 1 with "`3 is a bad bad`" and writes **no `.bbl`**. 10000 works.
  Values ≤79 reproduce BibTeX's classic hard wrapping. Larger values reduce, but do not completely remove,
  wrapping (1567 vs 1563 bytes at 200 vs 1000) **[VERIFIED-LIVE]**. The `.bbl` parser must therefore treat newlines
  as spaces anyway.
* **File access controls (security test, [VERIFIED-LIVE]):**

  | `.aux` content | `openin_any=p` | result |
  |---|---|---|
  | `\bibdata{/abs/path/sample}` | p / r / a | **read OK** in all three modes |
  | `\bibdata{../data/sample}` | p / r / a | **read OK** |
  | `\bibdata{.hidden/x}` | p | **read OK** |
  | `\bibstyle{/usr/…/plain}` (abs) | p | **read OK** |
  | `\bibdata{/etc/hostname}` | p | fails only because `.bib` is appended |
  | `\@input{/etc/x.aux}` | p | file not found (not a policy refusal) |
  | job name `/abs/path/abs` (output) | `openout_any=p` | **refused**: "Not writing to …abs.blg (openout_any = p)" |
  | (same) | `openout_any=a` | written |

  Conclusion: bibtex 0.99e in TL 2026 does not call the `openin_any` check for its inputs. The real protection
  is that **we author the `.aux`**. A `.bst` program has no file-open primitive: its only outputs are
  `write$` to the `.bbl` and `warning$`/`top$` to the log, and it has no shell escape. The remaining risks from custom
  `.bst` are DoS (infinite loop, huge output), and the limits handle those:
  * `loop.bst` (`{ #1 } { skip$ } while$`) → `status=timeout` after 3.01 s.
  * `big.bst` (2 M lines) → `RLIMIT_FSIZE` kills it (`SIGXFSZ`, rc 153) at 5 MiB → `status=resource-limit`.
    (Discard the truncated `.bbl` in that case.)
* `vancouver.bst` raises a BibTeX *error* (rc 2) for an `@article` without `journal`:
  "`journal' is a missing field, not a string" at line 1983 of the bst. The `.bbl` is still complete. Report it as a
  style-level error and keep the output.
* Missing key → `Warning--I didn't find a database entry for "nope"` with rc 0. That is useful for CiteProof's
  "cited but not in bib" check.
* **UTF-8 in `.bib`:** BibTeX 0.99e is byte-oriented ([VERIFIED-LIVE], IEEEtran):
  * `Lukasz Żółć` → `L.~Żółć` (OK)
  * `Łukasz Zolc` → `Łukasz Zolc` (**not abbreviated**: a name starting with a non-ASCII byte isn't seen as
    a capitalised word)
  * `Żółć, Łukasz` → `�.~Żółć` (**invalid UTF-8**: `text.prefix$` cut a 2-byte character)
  * `bibtexu` gave the same unabbreviated `Łukasz Żółć` on the same input.
  * After `pylatexenc.latexencode.UnicodeToLatexEncoder(non_ascii_only=True, replacement_latex_protection='braces-all')`:
    `{\L}.~{\.Z}{\'o}{\l}{\'c}, {\'E}.~{\r{A}}ngstr{\"o}m, and {\O}.~{\O}stby, ``{\"U}ber stra{\ss}e,''` (correct).

  → **Always LaTeX-escape non-ASCII before BibTeX**, and record that transformation in the evidence trail.

### 2.3 Code (final version, run as shown)

```python
"""Deterministic, sandboxed BibTeX rendering for CiteProof (no network, no shell, confined I/O)."""
from __future__ import annotations
import hashlib, os, re, resource, shutil, subprocess, tempfile, sys, json
from dataclasses import dataclass, asdict, field
from pathlib import Path

@dataclass
class TexEnv:
    available: bool
    bibtex: str | None = None
    kpsewhich: str | None = None
    bibtex_version: str | None = None
    bwrap: str | None = None
    reason: str | None = None

def detect_tex() -> TexEnv:
    bt, kp = shutil.which("bibtex"), shutil.which("kpsewhich")
    if not bt:
        return TexEnv(False, reason="bibtex not found on PATH: BST rendering UNAVAILABLE (not emulated)")
    try:
        v = subprocess.run([bt, "--version"], capture_output=True, text=True, timeout=5).stdout.splitlines()[0]
    except Exception as e:  # broken install
        return TexEnv(False, bt, kp, reason=f"bibtex not runnable: {e}")
    return TexEnv(True, bt, kp, v, shutil.which("bwrap"))

def locate_bst(name: str, env: TexEnv) -> Path | None:
    if not env.kpsewhich or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        return None
    p = subprocess.run([env.kpsewhich, name + ".bst"], capture_output=True, text=True, timeout=10).stdout.strip()
    return Path(p) if p else None

@dataclass
class RenderResult:
    status: str                    # ok | bibtex-error | timeout | resource-limit | unavailable
    returncode: int | None
    bbl: str = ""
    blg: str = ""
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    bst_sha256: str = ""
    bibtex_version: str = ""
    sandbox: str = ""

_KEY_OK = re.compile(r"[^{}\\,%\s#~]+")

def _limits(cpu_s: int, fsize: int, mem: int):
    def f():
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))   # caps .bbl/.blg size
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        os.setsid()
    return f

def render(bib: Path, bst: Path, keys: list[str] | None = None, *, timeout: float = 20.0,
           max_out_bytes: int = 20 * 2**20, max_mem: int = 1 * 2**30, use_bwrap: bool = True,
           env_info: TexEnv | None = None) -> RenderResult:
    tex = env_info or detect_tex()
    if not tex.available:
        return RenderResult("unavailable", None, errors=[tex.reason or "unavailable"])
    bst_bytes = Path(bst).read_bytes()
    bst_hash = hashlib.sha256(bst_bytes).hexdigest()
    for k in keys or []:
        if not _KEY_OK.fullmatch(k):
            raise ValueError(f"unsafe citation key {k!r}")
    with tempfile.TemporaryDirectory(prefix="citeproof-bst-") as td:
        td = Path(td)
        # Fixed neutral names: user-controlled names never reach argv or the .aux file.
        shutil.copyfile(bib, td / "refs.bib")
        (td / "style.bst").write_bytes(bst_bytes)
        cites = "\n".join(f"\\citation{{{k}}}" for k in (keys or ["*"]))
        (td / "job.aux").write_text(f"\\relax\n{cites}\n\\bibstyle{{style}}\n\\bibdata{{refs}}\n", encoding="utf-8")
        env = {
            "PATH": os.path.dirname(tex.bibtex), "HOME": str(td), "LC_ALL": "C", "LANG": "C",
            "openout_any": "p", "openin_any": "p", "shell_escape": "f",
            "BIBINPUTS": ".", "BSTINPUTS": ".", "TEXMFOUTPUT": "",
            "max_print_line": "10000",     # avoid bibtex's 79-col hard wrapping; >~65000 is rejected ("bad")
        }
        cmd = [tex.bibtex, "-terse", "job"]
        sandbox = "rlimits+env"
        if use_bwrap and tex.bwrap:
            texroot = str(Path(tex.bibtex).resolve().parents[2])       # .../texlive/2026
            cmd = [tex.bwrap, "--unshare-all", "--die-with-parent", "--new-session",
                   "--ro-bind", texroot, texroot, "--ro-bind", "/usr", "/usr",
                   "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
                   "--bind", str(td), str(td), "--chdir", str(td), "--clearenv",
                   *sum((["--setenv", k, v] for k, v in env.items()), []), *cmd]
            sandbox = "bwrap(no-net,no-fs)+rlimits"
        try:
            p = subprocess.run(cmd, cwd=td, env=env, capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL,
                               preexec_fn=_limits(int(timeout) + 1, max_out_bytes, max_mem))
        except subprocess.TimeoutExpired:
            return RenderResult("timeout", None, errors=[f"bibtex exceeded {timeout}s"],
                                bst_sha256=bst_hash, bibtex_version=tex.bibtex_version, sandbox=sandbox)
        rd = lambda n: (td / n).read_text(encoding="utf-8", errors="replace") if (td / n).exists() else ""
        bbl, blg = rd("job.bbl"), rd("job.blg")
    lines = blg.splitlines()
    warns = [l for l in lines if l.startswith("Warning--")]
    errs = [l for i, l in enumerate(lines) if (i + 1 < len(lines) and lines[i + 1].startswith(("---line", "while executing---line")))
            or l.startswith(("I couldn't", "I found no", "Sorry---"))]
    if p.returncode < 0 or p.returncode in (137, 153):
        status = "resource-limit"
    else:
        status = "ok" if p.returncode == 0 else "bibtex-error"   # observed TL2026: 0 = ok or warnings only, 2 = error messages, 1 = fatal (e.g. cannot open output)
    return RenderResult(status, p.returncode, bbl, blg, warns, errs, bst_hash, tex.bibtex_version, sandbox)

if __name__ == "__main__":
    r = render(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:] or None)
    print(json.dumps({k: v for k, v in asdict(r).items() if k not in ("bbl", "blg")}, indent=1))
    print("----- BBL -----"); print(r.bbl)
```

Driver used for the style sweep:

```python
import sys, subprocess, hashlib
sys.path.insert(0, sys.argv[1])
from sandbox_bibtex import render
from pathlib import Path
bib = Path(sys.argv[2])
for st in ["IEEEtran","ACM-Reference-Format","splncs04","elsarticle-num","elsarticle-harv","elsarticle-num-names","apalike","apacite","plainnat","vancouver","unsrt","plain"]:
    bst = subprocess.run(["kpsewhich", st+".bst"], capture_output=True, text=True).stdout.strip()
    r1 = render(bib, Path(bst)); r2 = render(bib, Path(bst))
    same = hashlib.sha256(r1.bbl.encode()).hexdigest() == hashlib.sha256(r2.bbl.encode()).hexdigest()
    print(f"{st:22s} status={r1.status} rc={r1.returncode} bbl_bytes={len(r1.bbl)} deterministic={same} warnings={r1.warnings}")
```

Result **[VERIFIED-LIVE]** (sample.bib = 3 good entries + 1 `@article` without journal):

```
IEEEtran               status=ok rc=0 bbl_bytes=1628 deterministic=True warnings=['Warning--empty journal in incomplete']
ACM-Reference-Format   status=ok rc=0 bbl_bytes=3809 deterministic=True warnings=['Warning--no journal in incomplete', 'Warning--no number and no volume in incomplete', 'Warning--page numbers missing in both pages and numpages fields in incomplete', 'Warning--empty address in goedel2020']
splncs04               status=ok rc=0 bbl_bytes=849 deterministic=True warnings=['Warning--empty journal in incomplete']
elsarticle-num         status=ok rc=0 bbl_bytes=1009 deterministic=True warnings=['Warning--empty journal in incomplete']
elsarticle-harv        status=ok rc=0 bbl_bytes=2084 deterministic=True warnings=['Warning--empty journal in incomplete']
elsarticle-num-names   status=ok rc=0 bbl_bytes=2056 deterministic=True warnings=['Warning--empty journal in incomplete']
apalike                status=ok rc=0 bbl_bytes=857 deterministic=True warnings=['Warning--empty journal in incomplete']
apacite                status=ok rc=0 bbl_bytes=2396 deterministic=True warnings=['Warning--No journal in incomplete']
plainnat               status=ok rc=0 bbl_bytes=1285 deterministic=True warnings=['Warning--empty journal in incomplete']
vancouver              status=bibtex-error rc=2 bbl_bytes=702 deterministic=True warnings=['Warning--empty journal in incomplete']
unsrt                  status=ok rc=0 bbl_bytes=825 deterministic=True warnings=['Warning--empty journal in incomplete']
plain                  status=ok rc=0 bbl_bytes=825 deterministic=True warnings=['Warning--empty journal in incomplete']
```

### 2.4 Actual output: IEEEtran and splncs04 (keys `vaswani2017 goedel2020 knuth1984`)

Sample entries (`sample.bib`): an 8-author NeurIPS paper with `{\L}ukasz`; a fictional inproceedings with
`G{\"o}del`, `$\mathcal{O}(n \log n)$`, `\&` and a DOI; Knuth's *The {\TeX}book*.

IEEEtran `.bbl` (preamble shortened):
```latex
% Generated by IEEEtran.bst, version: 1.14 (2015/08/26)
\begin{thebibliography}{1}
\providecommand{\url}[1]{#1}
... (\providecommand block for \BIBentryALTinterwordspacing, \BIBforeignlanguage, \BIBdecl)
\BIBdecl

\bibitem{vaswani2017}
A.~Vaswani, N.~Shazeer, N.~Parmar, J.~Uszkoreit, L.~Jones, A.~N. Gomez, {\L}.~Kaiser, and I.~Polosukhin, ``Attention is all you need,'' \emph{Advances in Neural Information Processing Systems}, vol.~30, pp. 5998--6008, 2017.

\bibitem{goedel2020}
K.~G{\"o}del, J.~M{\"u}ller, and S.~O'Brien, ``On {B}ayesian inference for $\mathcal{O}(n \log n)$ sorting \& search,'' in \emph{Proceedings of the 12th International Conference on Learning Representations ({ICLR})}.\hskip 1em plus 0.5em minus 0.4em\relax Springer, 2020, pp. 101--115.

\bibitem{knuth1984}
D.~E. Knuth, \emph{The {\TeX}book}.\hskip 1em plus 0.5em minus 0.4em\relax Reading, MA: Addison-Wesley, 1984.

\end{thebibliography}
```
Note that IEEEtran ignores `doi` for `@inproceedings`.

splncs04 `.bbl`:
```latex
\begin{thebibliography}{1}
\providecommand{\url}[1]{\texttt{#1}}
\providecommand{\urlprefix}{URL }
\providecommand{\doi}[1]{https://doi.org/#1}

\bibitem{goedel2020}
G{\"o}del, K., M{\"u}ller, J., O'Brien, S.: On {B}ayesian inference for $\mathcal{O}(n \log n)$ sorting \& search. In: Proceedings of the 12th International Conference on Learning Representations ({ICLR}). pp. 101--115. Springer (2020). \doi{10.1007/978-3-030-00000-0_7}

\bibitem{knuth1984}
Knuth, D.E.: The {\TeX}book. Addison-Wesley, Reading, MA (1984)

\bibitem{vaswani2017}
Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A.N., Kaiser, {\L}., Polosukhin, I.: Attention is all you need. Advances in Neural Information Processing Systems  \textbf{30},  5998--6008 (2017)

\end{thebibliography}
```
splncs04 sorts alphabetically and IEEEtran keeps citation order. The "1" in `{thebibliography}{1}` is the widest label.

### 2.5 Optional: typeset to get final text (pdflatex + pdftotext)

For macro-heavy styles (apacite, biblatex), typesetting is the most faithful renderer. Use
`pdflatex -no-shell-escape -interaction=nonstopmode` on a wrapper that `\input`s the `.bbl` (or a biblatex
document), then `pdftotext -enc UTF-8`. Findings **[VERIFIED-LIVE]**:
* The PDF is byte-identical across runs with `SOURCE_DATE_EPOCH=0 FORCE_SOURCE_DATE=1` (md5 `219578c0…`).
* With the default page width you get hyphenation and line breaks ("Infor-\nmation", "doi: 10.\n1007/…"). A wide page
  (`\usepackage[paperwidth=200cm,paperheight=100cm,margin=1cm]{geometry}`, `\hyphenpenalty=10000`,
  `\exhyphenpenalty=10000`, `\pagestyle{empty}`) gives one line per entry:
  `K. Gödel, J. Müller, and S. O’Brien, “On Bayesian inference for O(n log n) sorting & search,” in Proceedings … (ICLR), Springer, 2020, pp. 101–115. doi: 10.1007/978-3-030-00000-0_7`
* Artifacts: `The TEXbook` (the TeX logo's lowered E is extracted as an uppercase E), math italics lose markup, and the page number leaks
  (`\pagestyle{empty}` fixes that).
* **The document class matters.** My wrapper used `article`, so splncs04's fallback `\providecommand{\doi}[1]{https://doi.org/#1}`
  was used and `_7` became a subscript (`…00000-07`). Real `llncs.cls` 2.26 defines
  `\def\doi#1{https://doi.org/\detokenize{#1}}` (line 911), which avoids that. Typesetting must therefore use the
  venue's class when available, and otherwise prefer the bbl→text path below.

---

## 3. biber / biblatex

* **Installed:** `biber` 2.22 and biblatex 3.22a **[VERIFIED-LIVE]**. Biber needs a `.bcf` (control file), and only
  LaTeX+biblatex produces one, so a biblatex pipeline is `pdflatex → biber → (pdflatex)`. The test ran pdflatex in 0.55 s and
  biber in 1.0 s.
* **Deterministic:** two biber runs gave the same `.bbl` md5 (`adcec83c…`), also inside bwrap **[VERIFIED-LIVE]**.
* **Sandbox:** biber is a PAR-packed Perl binary that unpacks itself to `/tmp/par-<hex>` on first run. With a fresh
  `--tmpfs /tmp` in bwrap each run costs about 5 s. Bind a persistent per-version cache dir instead (set `PAR_GLOBAL_TMPDIR`
  **[UNVERIFIED]** variable name per PAR docs). Use `--unshare-net`, because biblatex supports remote resources
  (`\addbibresource[location=remote]`). Useful flags: `--input-directory`, `--output-directory`, `--dieondatamodel`,
  `--isbn-normalise`, `--nolog`/`--onlylog`, and `--tool` mode for bib→bib processing **[VERIFIED-LIVE `biber --help`]**.

### 3.1 biblatex `.bbl` format ("biblatex bbl format version 3.3")

It is a data structure, not typeset text **[VERIFIED-LIVE]**:
```latex
% $ biblatex bbl format version 3.3 $
\refsection{0}
  \datalist[entry]{none/global//global/global/global}
    \entry{goedel2020}{inproceedings}{}{}
      \name{author}{3}{}{%
        {{hash=741b5eae8f0486fe4cfb19725eb596a0}{%
           family={Gödel},
           familyi={G\bibinitperiod},
           given={Kurt},
           giveni={K\bibinitperiod}}}%
        ...
      }
      \list{publisher}{1}{%
        {Springer}%
      }
      \strng{namehash}{6bfca4d3862feb096526280a3ebf618c}
      \field{sortinit}{3}
      \field{labelnamesource}{author}
      \field{booktitle}{Proceedings of the 12th International Conference on Learning Representations ({ICLR})}
      \field{title}{On {B}ayesian Inference for $\mathcal{O}(n \log n)$ Sorting \& Search}
      \field{year}{2020}
      \true{nocite}
      \field{pages}{101\bibrangedash 115}
      \range{pages}{15}
      \verb{doi}
      \verb 10.1007/978-3-030-00000-0_7
      \endverb
    \endentry
```
Elements: `\entry{key}{type}{options}{…}` … `\endentry`. `\name{role}{count}{opts}{ {{hash=…}{family=…,familyi=…,given=…,giveni=…[,prefix=,suffix=]}} … }`.
`\list{publisher|location|institution}{n}{ {…} … }`. `\field{name}{value}`. `\strng{…}` holds hashes. `\range{pages}{n}`.
`\verb{doi|url|eprint}` … `\endverb` holds verbatim values. `\true{flag}`. biber converts `G{\"o}del` → `Gödel` (UTF-8 output) and
keeps `{\L}ukasz` as `{Ł}ukasz`. Name parts and delimiters use `\bibnamedelima`, `\bibinitperiod` and `\bibrangedash`.
Because this is structured, CiteProof can read *field-level* data from a user's biblatex `.bbl` with no TeX at all.
That makes it a strong extraction source for LaTeX manuscripts.

### 3.2 Parser (run)

```python
"""Parse biblatex/biber .bbl (format 3.x) datalists into plain dicts (deterministic, no TeX needed)."""
from __future__ import annotations
import re

def _group(s: str, i: int) -> tuple[str, int]:
    """Read one balanced {...} group starting at s[i] (skipping whitespace / '%\\n')."""
    while i < len(s) and (s[i].isspace() or s[i] == '%'):
        i = s.index('\n', i) + 1 if s[i] == '%' else i + 1
    if s[i] != '{':
        raise ValueError(f'expected {{ at {i}: {s[i:i+30]!r}')
    depth, j = 0, i
    while True:
        c = s[j]
        if c == '\\': j += 2; continue
        if c == '{': depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0: return s[i + 1:j], j + 1
        j += 1

_KV = re.compile(r'(\w+)=\{')
def _name_parts(blob: str) -> dict:
    out, i = {}, 0
    while (m := _KV.search(blob, i)):
        val, i = _group(blob, m.end() - 1)
        out[m.group(1)] = val
    return out

def parse_biblatex_bbl(bbl: str) -> dict:
    ver = re.search(r'biblatex bbl format version (\S+)', bbl)
    entries, pos = {}, 0
    while (m := re.compile(r'\\entry\{').search(bbl, pos)):
        key, i = _group(bbl, m.end() - 1)
        etype, i = _group(bbl, i)
        opts, i = _group(bbl, i)
        end = bbl.index(r'\endentry', i)
        body, pos = bbl[i:end], end + 9
        e = {'key': key, 'type': etype, 'options': opts, 'fields': {}, 'names': {}, 'lists': {}, 'verb': {}, 'flags': []}
        j = 0
        while (t := re.compile(r'\\(field|strng|name|list|range|verb|true|keyw)\b').search(body, j)):
            kind = t.group(1)
            if kind == 'verb':                        # \verb{doi}\n \verb 10.1/x\n \endverb
                fname, k = _group(body, t.end())
                vm = re.compile(r'\\verb (.*?)\n\s*\\endverb', re.S).match(body, body.index(r'\verb ', k))
                e['verb'][fname] = vm.group(1).strip(); j = vm.end(); continue
            name, k = _group(body, t.end())
            if kind in ('field', 'strng', 'range'):
                val, j = _group(body, k)
                if kind == 'field':
                    e['fields'][name] = val
                else:
                    e.setdefault(kind, {})[name] = val
            elif kind == 'name':                      # \name{author}{N}{opts}{ {{hash=..}{family={..},..}} ... }
                count, k = _group(body, k); nopts, k = _group(body, k); blob, j = _group(body, k)
                people, q = [], 0
                while q < len(blob) and '{' in blob[q:]:
                    one, q = _group(blob, q)       # {{hash=...}{family=...}}
                    meta, r = _group(one, 0); parts, _ = _group(one, r)
                    people.append({**_name_parts(parts), 'meta': meta})
                    if not blob[q:].strip(' \n%'): break
                e['names'][name] = people
            elif kind == 'list':
                count, k = _group(body, k); blob, j = _group(body, k)
                items, q = [], 0
                while blob[q:].strip(' \n%'):
                    it, q = _group(blob, q); items.append(it)
                e['lists'][name] = items
            elif kind == 'true':
                e['flags'].append(name); j = k
            else:
                j = k
        entries[key] = e
    return {'format_version': ver.group(1) if ver else None, 'entries': entries}

if __name__ == '__main__':
    import sys, json
    print(json.dumps(parse_biblatex_bbl(open(sys.argv[1], encoding='utf-8').read()), indent=1, ensure_ascii=False)[:2500])
```
Output on the biber `.bbl` (fields passed through `latex_to_text`, §4) **[VERIFIED-LIVE]**:
```
vaswani2017 | Vaswani, Ashish; Shazeer, Noam; Parmar, Niki; Uszkoreit, Jakob; Jones, Llion; Gomez, Aidan N.; Kaiser, Łukasz; Polosukhin, Illia | Attention Is All You Need | 5998–6008 | []
goedel2020 | Gödel, Kurt; Müller, José; O'Brien, Seán | On Bayesian Inference for 𝒪(n log n) Sorting & Search | 101–115 | ['Springer']
knuth1984 | Knuth, Donald E. | The TeXbook |  | ['Addison-Wesley']
incomplete | Doe, Jane | A Paper with No Journal |  | []
```

---

## 4. Parsing `thebibliography` `.bbl` files and LaTeX → Unicode

### 4.1 Structure handled
* `\begin{thebibliography}{widest}` … `\end{thebibliography}`. Everything before the first `\bibitem` is preamble
  (`\providecommand`, `\BIBdecl`, `\expandafter\ifx\csname natexlab…`) and is ignored.
* `\bibitem[optional label]{key}`. The label may contain braces and nested brackets:
  * natbib/plainnat: `[G{\"o}del et~al.(2020)G{\"o}del, M{\"u}ller, and O'Brien]` = `Short(Year)Long`
  * elsarticle-harv: the same, wrapped in an extra brace group `[{Knuth(1984)}]`
  * ACM: `\bibitem[G{\"o}del et~al\mbox{.}(2020)]%\n        {goedel2020}`, where the `%`+newline must be removed
    *together with the newline and following indentation* (TeX comment semantics)
  * apacite: `[\protect\citeauthoryear{…}{…}{{\protect\APACyear{2020}}}]`
* `\newblock` separates logical blocks (title / venue / doi) and becomes a space in text. Keep the raw LaTeX too, so
  block boundaries can be used for field alignment.
* TeX comments: elsarticle emits `%Type = Inproceedings` lines.
* Glue: IEEEtran emits `\hskip 1em plus 0.5em minus 0.4em\relax` and plainnat emits `\penalty0`. Without stripping,
  pylatexenc prints "1em plus…" or leaves a stray `0` (`30:0 5998`) **[VERIFIED-LIVE]**.

### 4.2 pylatexenc versions
PyPI: **2.11 is the latest stable** (2.10 is often cited). Pre-releases go up to **3.0b2**
**[VERIFIED-DOCS https://pypi.org/pypi/pylatexenc/json]**. The same code runs on both. The full style sweep output was identical,
but `$x^2_i$` renders `x^2_i` (2.11) vs `x²ᵢ` (3.0b2) **[VERIFIED-LIVE]**. Pin it.

Settings chosen **[VERIFIED-LIVE]**:
* `strict_latex_spaces='except-in-equations'`. With `True`, `$\mathcal{O}(n \log n)$` → `𝒪(n logn)`, and with
  `'based-on-source'`, `\emph{a} \textit{b}c` → `abc`.
* `math_mode='text'` (→ `𝒪(n log n)`, `α`). Other modes: `verbatim` keeps `$…$`, `with-delimiters`, and `remove` (drops math).
  For comparison against PDF text, `'text'` is closest. Record the mode in the evidence.
* Default pylatexenc drops `\TeX` (→ `book`), so add `TeX/LaTeX/BibTeX` replacements.
* Unknown macros are silently dropped (`\unknownmacro{arg} text` → `arg text`, and `Smith\protect\BIBand Jones` →
  `SmithJones` before adding `\BIBand`). Hence `unknown_macros()`, which walks the node tree and lists macros with no text rule, so the
  report can say "rendering approximate: unknown macros [...]".

### 4.3 Code (final, run)

```python
"""Deterministic .bbl (thebibliography) parser + LaTeX->Unicode + normalization + token diff."""
from __future__ import annotations
import re, unicodedata, difflib
from dataclasses import dataclass
from pylatexenc.latexwalker import LatexWalker, get_default_latex_context_db as walker_db
from pylatexenc.latex2text import LatexNodes2Text, MacroTextSpec, get_default_latex_context_db as l2t_db

@dataclass
class BblItem:
    key: str
    label: str | None      # optional [label] (natbib: "Author(Year)Full", elsarticle: {...})
    latex: str             # raw LaTeX body with \newblock kept
    text: str              # plain Unicode rendering

# ---------- 1. split thebibliography into items ----------
def _strip_comments(s: str) -> str:
    # remove TeX comments: unescaped % to end of line, INCLUDING the newline (TeX semantics)
    return re.sub(r'(?<!\\)%[^\n]*\n[ \t]*', '', s)

def _read_balanced(s: str, i: int, open_: str, close: str) -> tuple[str, int]:
    assert s[i] == open_
    depth, j = 0, i
    while j < len(s):
        c = s[j]
        if c == '\\':
            j += 2; continue
        if c == '{' and open_ != '{':
            # brackets inside braces don't count: skip brace group
            _, j = _read_balanced(s, j, '{', '}'); continue
        if c == open_: depth += 1
        elif c == close:
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j + 1
        j += 1
    raise ValueError(f"unbalanced {open_}{close} at {i}")

BIBITEM = re.compile(r'\\bibitem\s*')
def split_thebibliography(bbl: str) -> list[tuple[str, str | None, str]]:
    s = _strip_comments(bbl)
    m = re.search(r'\\begin\{thebibliography\}\s*\{', s)
    if not m:
        raise ValueError("no thebibliography environment")
    _, start = _read_balanced(s, m.end() - 1, '{', '}')      # skip {widest-label}
    end = s.find(r'\end{thebibliography}', start)
    body = s[start:end if end >= 0 else len(s)]
    out = []
    pos = [mm.start() for mm in BIBITEM.finditer(body)]
    for n, p in enumerate(pos):
        chunk_end = pos[n + 1] if n + 1 < len(pos) else len(body)
        i = BIBITEM.match(body, p).end()
        label = None
        if i < len(body) and body[i] == '[':
            label, i = _read_balanced(body, i, '[', ']')
            while body[i].isspace(): i += 1
        key, i = _read_balanced(body, i, '{', '}')
        out.append((key.strip(), label, body[i:chunk_end].strip()))
    return out

# ---------- 2. LaTeX -> Unicode text ----------
# Argument specs so the walker consumes arguments of bst-emitted macros
_EXTRA_ARGS = {
    'bibinfo': '{{', 'bibfield': '{{', 'showarticletitle': '{', 'showISBNx': '{', 'showISSN': '{',
    'showDOI': '{', 'showURL': '{', 'href': '{{', 'doi': '{', 'url': '{', 'urldef': '{{', 'nolinkurl': '{',
    'natexlab': '{', 'BIBforeignlanguage': '{{', 'path': '{', 'Pubmed': '{', 'APACrefatitle': '{{',
    'APACrefbtitle': '{{', 'APACrefYearMonthDay': '{{{', 'APACaddressPublisher': '{{', 'mbox': '{',
    'APACrefYear': '{', 'APACinsertmetastar': '{', 'PrintBackRefs': '{', 'BOthers': '{', 'APACjournalVolNumPages': '{{{{',
    'citeauthoryear': '{{{', 'APACyear': '{', 'penalty': '', 
    'hskip': '', 'urlprefix': '', 'DOIprefix': '', 'newblock': '', 'bibrangedash': '',
}
def _apac_jvnp(n, l2tobj):
    a = [l2tobj.nodelist_to_text([x]).strip() if x is not None else '' for x in n.nodeargd.argnlist]
    out = a[0]
    if a[1]: out += ', ' + a[1]
    if a[2]: out += '(' + a[2] + ')'
    if a[3]: out += ', ' + a[3]
    return out

_TEXT = {
    'bibinfo': '%(2)s', 'bibfield': '%(2)s', 'showarticletitle': '%(1)s', 'showDOI': '%(1)s', 'showURL': '%(1)s',
    'href': '%(2)s', 'doi': 'doi:%(1)s', 'url': '%(1)s', 'nolinkurl': '%(1)s', 'natexlab': '%(1)s',
    'BIBforeignlanguage': '%(2)s', 'path': '%(1)s', 'APACrefatitle': '%(2)s', 'APACrefbtitle': '%(2)s',
    'APACrefYearMonthDay': '(%(1)s)', 'APACrefYear': '(%(1)s)', 'APACinsertmetastar': '', 'PrintBackRefs': '',
    'BOthers': 'et al.', 'APACjournalVolNumPages': _apac_jvnp, 'CurrentBib': '', 'BPBI': '. ', 'BDBL': ', … ', 'APACaddressPublisher': '%(1)s %(2)s', 'mbox': '%(1)s',
    'newblock': ' ', 'urlprefix': 'URL ', 'DOIprefix': '', 'bibrangedash': '–',
    'BIBentryALTinterwordspacing': '', 'BIBentrySTDinterwordspacing': '', 'relax': '',
    'bibnamedelima': ' ', 'bibnamedelimb': ' ', 'bibnamedelimc': ' ', 'bibnamedelimd': ' ', 'bibnamedelimi': ' ',
    'bibinitperiod': '.', 'bibinitdelim': ' ', 'bibinithyphendelim': '.-', 'bibdatedash': '–',
    'TeX': 'TeX', 'LaTeX': 'LaTeX', 'BibTeX': 'BibTeX', 'BIBand': ' and ', 'protect': '',
    'BBA': '&', 'BBAA': '&', 'BBOQ': '', 'BBCQ': '', 'BIn': 'In', 'BPGS': 'pp.', 'BCBL': ',', 'BHBI': '',
    'em': '', 'it': '', 'bf': '', 'sl': '', 'sc': '', 'rm': '', 'tt': '', 'sf': '', 'unskip': '', 'penalty': '',
    'citeauthoryear': '', 'APACyear': '%(1)s',
}

def _make_converter(math_mode: str = 'text') -> tuple[dict, LatexNodes2Text]:
    wdb = walker_db()
    wdb.add_context_category('citeproof-bst', prepend=True,
        macros=[_macro(name, spec) for name, spec in _EXTRA_ARGS.items()])
    tdb = l2t_db()
    tdb.add_context_category('citeproof-bst', prepend=True,
        macros=[MacroTextSpec(name, simplify_repl=repl) for name, repl in _TEXT.items()])
    return wdb, LatexNodes2Text(latex_context=tdb, math_mode=math_mode, strict_latex_spaces='except-in-equations',
                                keep_braced_groups=False)

def _macro(name, spec):
    from pylatexenc.macrospec import MacroSpec
    return MacroSpec(name, spec)

_WDB, _L2T = _make_converter()

_GLUE = re.compile(r'\\hskip\s*[-\d.]+\s*\w+(\s*plus\s*[-\d.]+\s*\w+)?(\s*minus\s*[-\d.]+\s*\w+)?|\\penalty\s*-?\d+')
def _pre(s: str) -> str:
    return _GLUE.sub(' ', s)

def unknown_macros(s: str) -> list[str]:
    """Macros the converter has no text rule for (they would be silently dropped) -> report them."""
    from pylatexenc.latexwalker import LatexMacroNode, LatexGroupNode, LatexMathNode, LatexEnvironmentNode
    tdb = _L2T.latex_context
    s = _pre(s)
    found, stack = set(), list(LatexWalker(s, latex_context=_WDB, tolerant_parsing=True).get_latex_nodes()[0])
    while stack:
        n = stack.pop()
        if n is None: continue
        if isinstance(n, LatexMacroNode):
            if tdb.get_macro_spec(n.macroname) is None or (tdb.get_macro_spec(n.macroname).macroname == ''):
                found.add(n.macroname)
            if n.nodeargd: stack.extend(x for x in n.nodeargd.argnlist if x is not None)
        elif isinstance(n, (LatexGroupNode, LatexMathNode, LatexEnvironmentNode)):
            stack.extend(n.nodelist)
    return sorted(m for m in found if m.strip())   # '\\ ' and '\\<newline>' are just spaces

def latex_to_text(s: str) -> str:
    # strip TeX glue like "\hskip 1em plus 0.5em minus 0.4em\relax" which pylatexenc would print literally
    s = _pre(s)
    nodes = LatexWalker(s, latex_context=_WDB, tolerant_parsing=True).get_latex_nodes()[0]
    t = _L2T.nodelist_to_text(nodes)
    return re.sub(r'\s+', ' ', t).strip()

def parse_bbl(bbl: str) -> list[BblItem]:
    return [BblItem(k, lab, body, latex_to_text(body)) for k, lab, body in split_thebibliography(bbl)]

# ---------- 3. normalization for comparison ----------
_DASHES = dict.fromkeys(map(ord, '\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u00ad'), '-')
_QUOTES = {**dict.fromkeys(map(ord, '\u2018\u2019\u201a\u201b\u2032\u00b4`'), "'"),
           **dict.fromkeys(map(ord, '\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb'), '"')}
_NONDECOMP = str.maketrans({'ł': 'l', 'Ł': 'L', 'ø': 'o', 'Ø': 'O', 'đ': 'd', 'Đ': 'D', 'ß': 'ss',
                            'æ': 'ae', 'Æ': 'AE', 'œ': 'oe', 'Œ': 'OE', 'ı': 'i', 'þ': 'th'})

def normalize(s: str, *, strip_diacritics: bool = True, casefold: bool = True, join_hyphenation: bool = True) -> str:
    s = unicodedata.normalize('NFKC', s)              # ligatures ﬁ->fi, fullwidth, NBSP->space, etc.
    s = s.translate(_DASHES).translate(_QUOTES)
    s = s.replace("''", '"').replace('``', '"')       # TeX-style quotes that survived
    if join_hyphenation:
        s = re.sub(r'(\w)-\s*\n\s*(\w)', r'\1\2', s)  # PDF line-end hyphenation (only across newlines)
    # canonical DOI form: https://doi.org/X, http://dx.doi.org/X, DOI: X, doi:X -> doi:X
    s = re.sub(r'(?i)(?:https?://(?:dx\.)?doi\.org/|\bdoi:\s*)(10\.\d{4,9}/\S+)', r'doi:\1', s)
    s = re.sub(r'(?i)\bdoi:\s*doi:', 'doi:', s)
    if strip_diacritics:
        s = s.translate(_NONDECOMP)
        s = ''.join(c for c in unicodedata.normalize('NFKD', s) if not unicodedata.combining(c))
        s = unicodedata.normalize('NFC', s)
    if casefold:
        s = s.casefold()
    s = re.sub(r'\s+', ' ', s).strip()
    return s

_TOKEN = re.compile(r"\w+(?:[-'.]\w+)*|[^\w\s]", re.UNICODE)
def tokens(s: str) -> list[str]:
    return _TOKEN.findall(s)

def token_diff(expected: str, actual: str, **norm):
    a, b = tokens(normalize(expected, **norm)), tokens(normalize(actual, **norm))
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    ops = [(tag, ' '.join(a[i1:i2]), ' '.join(b[j1:j2])) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != 'equal']
    return round(sm.ratio(), 4), ops

# ---------- natbib labels ----------
_NATLAB = re.compile(r'^\{?(?P<short>.*?)\((?P<year>[^()]*)\)(?P<long>.*?)\}?$', re.S)
def parse_natbib_label(label: str) -> dict | None:
    """natbib optional arg: 'Short(Year)Long' (Long optional). Returns plain-text parts."""
    m = _NATLAB.match(label.strip())
    if not m:
        return None
    return {k: latex_to_text(v) for k, v in m.groupdict().items()}
```

LaTeX→text test cases (`test_l2t.py`, pylatexenc 2.11) **[VERIFIED-LIVE]**:
```
'G{\\"o}del'                                            -> 'Gödel'
'G\\"odel'                                              -> 'Gödel'
'Jos{\\\'e} M\\"{u}ller'                                -> 'José Müller'
'{\\L}ukasz'                                            -> 'Łukasz'
'Erd\\H{o}s'                                            -> 'Erdős'
'\\c{C}etin'                                            -> 'Çetin'
'Sorting \\& Search'                                    -> 'Sorting & Search'
'$\\mathcal{O}(n \\log n)$'                             -> '𝒪(n log n)'
'$\\alpha$-stable $x^2_i$'                              -> 'α-stable x^2_i'
'\\emph{Proc.} and \\textit{Nature} \\textbf{30}'       -> 'Proc. and Nature 30'
'pp.~101--115---ok'                                     -> 'pp. 101–115—ok'
"``quoted''"                                            -> '“quoted”'
'{\\TeX}book'                                           -> 'TeXbook'
'50\\% \\_x \\# \\$'                                    -> '50% _x # $'
'\\url{https://x.org/a_b}'                              -> 'https://x.org/a_b'
'\\bibinfo{title}{Hello} \\newblock \\bibinfo{year}{2020}' -> 'Hello 2020'
'\\href{https://doi.org/10.1/x}{doi:\\nolinkurl{10.1/x}}' -> 'doi:10.1/x'
'\\unknownmacro{arg} text'                              -> 'arg text'
'Smith\\protect\\BIBand Jones'                          -> 'Smith and Jones'
'{\\o}ster {\\aa}s {\\ss}'                              -> 'øster ås ß'
'\\v{S}koda \\u{a} \\={a} \\.{z}'                       -> 'Škoda ă ā ż'
'Na\\"{\\i}ve'                                          -> 'Naïve'
```

### 4.4 Results across styles (bbl → plain text), keys `vaswani2017 goedel2020 knuth1984`

```
===== IEEEtran (ok)
  [vaswani2017] label=None
     A. Vaswani, N. Shazeer, N. Parmar, J. Uszkoreit, L. Jones, A. N. Gomez, Ł. Kaiser, and I. Polosukhin, “Attention is all you need,” Advances in Neural Information Processing Systems, vol. 30, pp. 5998–6008, 2017.
  [goedel2020] label=None
     K. Gödel, J. Müller, and S. O'Brien, “On Bayesian inference for 𝒪(n log n) sorting & search,” in Proceedings of the 12th International Conference on Learning Representations (ICLR). Springer, 2020, pp. 101–115.
  [knuth1984] label=None
     D. E. Knuth, The TeXbook. Reading, MA: Addison-Wesley, 1984.
===== ACM-Reference-Format (ok)
  [goedel2020] label='G{\\"o}del et~al\\mbox{.}(2020)'
     Kurt Gödel, José Müller, and Seán O'Brien. 2020. On Bayesian Inference for 𝒪(n log n) Sorting & Search. In Proceedings of the 12th International Conference on Learning Representations (ICLR). Springer, 101–115. doi:10.1007/978-3-030-00000-0_7
  [knuth1984] label='Knuth(1984)'
     Donald E. Knuth. 1984. The TeXbook. Addison-Wesley, Reading, MA.
  [vaswani2017] label='Vaswani et~al\\mbox{.}(2017)'
     Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Łukasz Kaiser, and Illia Polosukhin. 2017. Attention Is All You Need. Advances in Neural Information Processing Systems 30 (2017), 5998–6008.
===== splncs04 (ok)
  [goedel2020] label=None
     Gödel, K., Müller, J., O'Brien, S.: On Bayesian inference for 𝒪(n log n) sorting & search. In: Proceedings of the 12th International Conference on Learning Representations (ICLR). pp. 101–115. Springer (2020). doi:10.1007/978-3-030-00000-0_7
  [knuth1984] label=None
     Knuth, D.E.: The TeXbook. Addison-Wesley, Reading, MA (1984)
  [vaswani2017] label=None
     Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A.N., Kaiser, Ł., Polosukhin, I.: Attention is all you need. Advances in Neural Information Processing Systems 30, 5998–6008 (2017)
===== elsarticle-num (ok)
  [vaswani2017] label=None
     A. Vaswani, N. Shazeer, N. Parmar, J. Uszkoreit, L. Jones, A. N. Gomez, Ł. Kaiser, I. Polosukhin, Attention is all you need, Advances in Neural Information Processing Systems 30 (2017) 5998–6008.
  [goedel2020] label=None
     K. Gödel, J. Müller, S. O'Brien, On Bayesian inference for 𝒪(n log n) sorting & search, in: Proceedings of the 12th International Conference on Learning Representations (ICLR), Springer, 2020, pp. 101–115. doi:10.1007/978-3-030-00000-0_7.
  [knuth1984] label=None
     D. E. Knuth, The TeXbook, Addison-Wesley, Reading, MA, 1984.
===== elsarticle-harv (ok)
  [goedel2020] label='{G{\\"o}del et~al.(2020)G{\\"o}del, M{\\"u}ller and O\'Brien}'
     Gödel, K., Müller, J., O'Brien, S., 2020. On Bayesian inference for 𝒪(n log n) sorting & search, in: Proceedings of the 12th International Conference on Learning Representations (ICLR), Springer. pp. 101–115. doi:10.1007/978-3-030-00000-0_7.
  [knuth1984] label='{Knuth(1984)}'
     Knuth, D.E., 1984. The TeXbook. Addison-Wesley, Reading, MA.
  [vaswani2017] label='{Vaswani et~al.(2017)Vaswani, Shazeer, Parmar, Uszkoreit, Jones, Gomez, Kaiser and Polosukhin}'
     Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A.N., Kaiser, Ł., Polosukhin, I., 2017. Attention is all you need. Advances in Neural Information Processing Systems 30, 5998–6008.
===== apalike (ok)
  [goedel2020] label='G{\\"o}del et~al., 2020'
     Gödel, K., Müller, J., and O'Brien, S. (2020). On Bayesian inference for 𝒪(n log n) sorting & search. In Proceedings of the 12th International Conference on Learning Representations (ICLR), pages 101–115. Springer.
  [knuth1984] label='Knuth, 1984'
     Knuth, D. E. (1984). The TeXbook. Addison-Wesley, Reading, MA.
  [vaswani2017] label='Vaswani et~al., 2017'
     Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N., Kaiser, Ł., and Polosukhin, I. (2017). Attention is all you need. Advances in Neural Information Processing Systems, 30:5998–6008.
===== apacite (ok)
  [goedel2020] label='\\protect \\citeauthoryear {G{\\"o}del, M{\\"u}ller\\BCBL {}\\ \\BBA {} O\'Brien}{G{\\"o}del\\ \\protect \\BOthers {.}}{{\\protect \\APACyear {2020}}}'
     Gödel, K., Müller, J., & O'Brien, S. (2020). On Bayesian inference for 𝒪(n log n) sorting & search. In Proceedings of the 12th international conference on learning representations (ICLR) (pp. 101–115). Springer. doi:10.1007/978-3-030-00000-0_7
  [knuth1984] label='\\protect \\citeauthoryear {Knuth}{Knuth}{{\\protect \\APACyear {1984}}}'
     Knuth, D. E. (1984). The TeXbook. Reading, MA Addison-Wesley.
  [vaswani2017] label='\\protect \\citeauthoryear {Vaswani\\ \\protect \\BOthers {.}}{Vaswani\\ \\protect \\BOthers {.}}{{\\protect \\APACyear {2017}}}'
     Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N., … Polosukhin, I. (2017). Attention is all you need. Advances in Neural Information Processing Systems, 30, 5998–6008.
===== plainnat (ok)
  [goedel2020] label='G{\\"o}del et~al.(2020)G{\\"o}del, M{\\"u}ller, and O\'Brien'
     Kurt Gödel, José Müller, and Seán O'Brien. On Bayesian inference for 𝒪(n log n) sorting & search. In Proceedings of the 12th International Conference on Learning Representations (ICLR), pages 101–115. Springer, 2020. doi:10.1007/978-3-030-00000-0_7.
  [knuth1984] label='Knuth(1984)'
     Donald E. Knuth. The TeXbook. Addison-Wesley, Reading, MA, 1984.
  [vaswani2017] label='Vaswani et~al.(2017)Vaswani, Shazeer, Parmar, Uszkoreit, Jones, Gomez, Kaiser, and Polosukhin'
     Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Łukasz Kaiser, and Illia Polosukhin. Attention is all you need. Advances in Neural Information Processing Systems, 30: 5998–6008, 2017.
===== vancouver (ok)
  [vaswani2017] label=None
     Vaswani A, Shazeer N, Parmar N, Uszkoreit J, Jones L, Gomez AN, et al. Attention Is All You Need. Advances in Neural Information Processing Systems. 2017;30:5998-6008.
  [goedel2020] label=None
     Gödel K, Müller J, O'Brien S. On Bayesian Inference for 𝒪(n log n) Sorting & Search. In: Proceedings of the 12th International Conference on Learning Representations (ICLR). Springer; 2020. p. 101-15.
  [knuth1984] label=None
     Knuth DE. The TeXbook. Reading, MA: Addison-Wesley; 1984.
```
Assessment:
* IEEEtran, ACM, splncs04, elsarticle-num/harv, apalike, plainnat and vancouver render cleanly and keep natbib labels.
  `parse_natbib_label` gives `{'short': 'Gödel et al.', 'year': '2020', 'long': "Gödel, Müller, and O'Brien"}`.
* apacite is **best effort**. Its macros have conditional semantics (`\APACjournalVolNumPages{j}{v}{n}{p}` emits
  separators only for non-empty args, which needed a Python callable). `\APACaddressPublisher` loses the colon
  ("Reading, MA Addison-Wesley"). For apacite, prefer the typesetting route (§2.5) or the APA CSL.
* `elsarticle-harv` emits `\DOIprefix\doi{…}`, which gave `doi:doi:…` until `\DOIprefix` was mapped to '' and DOI forms were
  canonicalised in `normalize()`.

### 4.5 Normalisation + token diff (expected vs extracted)

`normalize()` steps (order matters, all deterministic):
1. NFKC: ligatures `ﬁ`→`fi`, NBSP (`~`)→space, full-width forms.
2. Dashes U+2010–2015, U+2212 and soft hyphen → `-`. Quotes `‘’‚‛′´\`` → `'` and `“”„‟″«»` → `"`. TeX ` `` `/`''` → `"`.
3. Join PDF line-end hyphenation `(\w)-\s*\n\s*(\w)`, only across newlines, so real hyphens in `5998-6008` survive.
   This is lossy for genuine hyphenated compounds broken at line end. Keep a second, non-joined variant and accept either.
4. DOI canonicalisation: `https://doi.org/X`, `http://dx.doi.org/X` and `DOI: X` → `doi:X`.
5. Optional diacritic folding: explicit map for non-decomposable letters (`ł ø đ ß æ œ ı þ`) then NFKD minus combining
   marks. Optional casefold. Whitespace collapse.

`normalize('Proceedings of the ﬁrst “Workshop” – Łódź, Gödel & Erdős,  pp. 12—15, https://doi.org/10.1/ABC')` →
`'proceedings of the first "workshop" - lodz, godel & erdos, pp. 12-15, https://doi.org/10.1/abc'`. (The DOI regex
requires the `10.NNNN/` registrant form, so the toy `10.1/` is left alone, as intended.)

Token diff: `difflib.SequenceMatcher(None, a, b, autojunk=False)` on regex tokens `\w+(?:[-'.]\w+)*|[^\w\s]`.
`autojunk=False` matters for long references (>200 tokens), where the default heuristic would treat frequent tokens like "," as junk.

End-to-end check: render bbl → text, typeset the same `.bbl` with pdflatex → pdftotext, split on `[n]`, then diff. I also
injected a dropped author and a transposed page number **[VERIFIED-LIVE]**:
```
===== IEEEtran
  [1] vaswani2017: ratio=1.0 diffs=[]
  [2] goedel2020: ratio=1.0 diffs=[]
  [3] knuth1984: ratio=0.9714 diffs=[('insert', '', '1')]
  INJECTED vs vaswani2017: ratio=0.9483 diffs=[('delete', ', n . shazeer', ''), ('replace', '5998-6008', '5989-6008')]
===== splncs04
  [1] goedel2020: ratio=0.9828 diffs=[('replace', '978-3-030-00000-0_7', '978-3-030-00000-07')]
  [2] knuth1984: ratio=1.0 diffs=[]
  [3] vaswani2017: ratio=0.9915 diffs=[('insert', '', '1')]
  INJECTED vs vaswani2017: ratio=0.9286 diffs=[('delete', '. , shazeer , n', ''), ('replace', '5998-6008', '5989-6008'), ('insert', '', '1')]
{'short': 'Gödel et al.', 'year': '2020', 'long': "Gödel, Müller, and O'Brien"}
{'short': 'Knuth', 'year': '1984', 'long': ''}
'proceedings of the first "workshop" - lodz, godel & erdos, pp. 12-15, https://doi.org/10.1/abc'
```
The stray `'1'` is the page number from pdftotext. Strip page furniture before diffing. The `_7` difference is the
`article`-class `\doi` artifact explained in §2.5. Both injected defects are found exactly
(`delete ', n . shazeer'`, `replace '5998-6008' → '5989-6008'`).

---

## 5. CSL rendering

### 5.1 Inputs
Styles were downloaded from `citation-style-language/styles` master at commit `26a1c55f49ab01e215f6cd1aff7ad756ba7f4209`
and locales from `citation-style-language/locales` at `1d8cae8dcf374f0afc637d4b2085ccba99efde97` (2026-12-11) **[VERIFIED-LIVE]**.
All are CC BY-SA 3.0 and CSL 1.0 (the `<updated>` stamps: ieee 2024-03-27, acm 2024-01-24,
springer-basic-brackets 2016-03-04, elsevier-harvard 2014-03-04, apa 2026-02-07, chicago-author-date 2025-02-09,
harvard-cite-them-right 2026-12-07). `locales-en-US.xml` `<updated>` is 2026-01-10, identical to the copy bundled in
citeproc-py 0.13.1.
* **`vancouver.csl` no longer exists at the repo root** (404). `https://www.zotero.org/styles/vancouver` redirects to
  **`nlm-citation-sequence.csl`** ("NLM/Vancouver: Citing Medicine 2nd edition (citation-sequence)", updated 2026-01-07).
  `dependent/vancouver-nlm.csl` points to it as independent parent **[VERIFIED-LIVE]**. CiteProof's style registry
  should map the alias `vancouver` → `nlm-citation-sequence` and resolve dependent styles to their parent.
* All 8 styles pass citeproc-py's bundled RelaxNG validation (`validate=True`).
* Ship styles and locales as a pinned, hashed snapshot inside the evidence bundle. Never fetch at runtime.

Test items (CSL-JSON): `paper-conference` (8 authors incl. Łukasz, publisher-place), `article-journal` (Gödel/Müller/O'Brien,
issue, month, DOI, `container-title-short`), `book` (Knuth).

### 5.2 citeproc-py 0.13.1 (released 2026-12-10, BSD-2-Clause-Views, needs Python ≥3.11, depends on lxml 6.2.1)
Repo moved to `github.com/citeproc-py/citeproc-py` **[VERIFIED-DOCS https://pypi.org/pypi/citeproc-py/json]**.
Its README says it passes "about 60%" of the CSL test-suite. Missing features listed there: disambiguation/year-suffix,
et-al-subsequent, collapsing, punctuation-in-quote, display. Also missing: raw dates, static-ordering and literal names.
The 0.13.0 changelog shows year-suffix/disambiguation work.

```python
import sys, json, warnings, hashlib, traceback
from pathlib import Path
import citeproc.frontend
from citeproc import CitationStylesStyle, CitationStylesBibliography, Citation, CitationItem, formatter
from citeproc.source.json import CiteProcJSON
dl, items_path = Path(sys.argv[1]), Path(sys.argv[2])
# pin the locale to the downloaded snapshot instead of the one bundled in the wheel
citeproc.frontend.LOCALES_PATH = str(dl)
items = json.loads(items_path.read_text(encoding='utf-8'))
styles = sys.argv[3:]
for st in styles:
    print(f'===== {st}')
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter('always')
        try:
            style = CitationStylesStyle(str(dl / f'{st}.csl'), validate=False)
            outs = []
            for fmt in (formatter.plain, formatter.html):
                src = CiteProcJSON(items)
                bib = CitationStylesBibliography(style, src, fmt)
                cits = [Citation([CitationItem(it['id'])]) for it in items]
                for c in cits: bib.register(c)
                cite_txt = [bib.cite(c, lambda ci: print('   MISSING', ci.key)) for c in cits]
                bib.sort()
                outs.append((cite_txt, [str(x) for x in bib.bibliography()]))
            for c in outs[0][0]: print('  cite:', c)
            for b in outs[0][1]: print('  bib :', b)
            print('  html[0]:', outs[1][1][0][:300])
            print('  sha256(plain):', hashlib.sha256('\n'.join(outs[0][1]).encode()).hexdigest()[:16])
        except Exception as e:
            print('  FAILED:', type(e).__name__, e); traceback.print_exc(limit=2)
        for x in w: print('  WARNING:', x.category.__name__, str(x.message)[:160])
```
Output **[VERIFIED-LIVE]** (identical sha256 under `PYTHONHASHSEED` 0, 1, 42 and random; about 0.25 s per process incl. import):
```
===== ieee
  cite: [1]
  cite: [2]
  cite: [3]
  bib : [1]A. Vaswani et al., “Attention is all you need”, in Advances in Neural Information Processing Systems, Red Hook, NY: Curran Associates, Inc., 2017, pp. 5998–6008.
  bib : [2]K. Gödel, J. Müller, and S. O'Brien, “On Bayesian inference for sorting & search”, J. Mach. Learn. Res., vol. 21, no. 4, pp. 101–115, Mar. 2020, doi: 10.1007/978-3-030-00000-0_7.
  bib : [3]D. E. Knuth, The TeXbook. Reading, MA: Addison-Wesley, 1984.
  html[0]: [1]A. Vaswani <i>et al.</i>, “Attention is all you need”, in <i>Advances in Neural Information Processing Systems</i>, Red Hook, NY: Curran Associates, Inc., 2017, pp. 5998–6008.
  sha256(plain): 9d15ec1d0cbd2b93
===== association-for-computing-machinery
  cite: [1]
  cite: [2]
  cite: [3]
  bib : [1]Kurt Gödel, José Müller, and Seán O'Brien. 2020. On Bayesian inference for sorting & search. J. Mach. Learn. Res. 21, 4 (March 2020), 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
  bib : [2]Donald E. Knuth. 1984. The TeXbook. Addison-Wesley, Reading, MA.
  bib : [3]Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Łukasz Kaiser, and Illia Polosukhin. 2017. Attention is all you need. In Advances in Neural Information Processing Systems, 2017. Curran Associates, Inc., Red Hook, NY, 5998–6008.
  html[0]: [1]Kurt Gödel, José Müller, and Seán O'Brien. 2020. On Bayesian inference for sorting & search. <i>J. Mach. Learn. Res.</i> 21, 4 (March 2020), 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
  sha256(plain): d40f5f0ba2d3eef9
===== springer-basic-brackets
  cite: [1]
  cite: [2]
  cite: [3]
  bib : 1. Vaswani A, Shazeer N, Parmar N, et al (2017) Attention is all you need. In: Advances in Neural Information Processing Systems. Curran Associates, Inc., Red Hook, NY, pp 5998–6008
  bib : 2. Gödel K, Müller J, O'Brien S (2020) On Bayesian inference for sorting & search. J Mach Learn Res 21:101–115. https://doi.org/10.1007/978-3-030-00000-0_7
  bib : 3. Knuth DE (1984) The TeXbook. Addison-Wesley, Reading, MA
  html[0]: 1. Vaswani A, Shazeer N, Parmar N, et al (2017) Attention is all you need. In: Advances in Neural Information Processing Systems. Curran Associates, Inc., Red Hook, NY, pp 5998–6008
  sha256(plain): 14ba1919431eb358
===== elsevier-harvard
  cite: (Vaswani et al., 2017)
  cite: (Gödel et al., 2020)
  cite: (Knuth, 1984)
  bib : Gödel, K., Müller, J., O'Brien, S., 2020. On Bayesian inference for sorting & search. J. Mach. Learn. Res. 21, 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
  bib : Knuth, D.E., 1984. The TeXbook. Addison-Wesley, Reading, MA.
  bib : Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A.N., Kaiser, Ł., Polosukhin, I., 2017. Attention is all you need, in: Advances in Neural Information Processing Systems. Curran Associates, Inc., Red Hook, NY, pp. 5998–6008.
  html[0]: Gödel, K., Müller, J., O'Brien, S., 2020. On Bayesian inference for sorting & search. J. Mach. Learn. Res. 21, 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
  sha256(plain): 3a90fb68580617f5
===== apa
  cite: (Vaswani et al., 2017)
  cite: (Gödel et al., 2020)
  cite: (Knuth, 1984)
  bib : Gödel, K., Müller, J., & O'Brien, S. (2020). On Bayesian inference for sorting & search. Journal of Machine Learning Research, 21(4), 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
  bib : Knuth, D. E. (1984). The TeXbook. Addison-Wesley.
  bib : Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N., Kaiser, Ł., & Polosukhin, I. (2017). Attention is all you need. Advances in Neural Information Processing Systems, 30, 5998–6008.
  html[0]: Gödel, K., Müller, J., &amp; O'Brien, S. (2020). On Bayesian inference for sorting & search. <i>Journal of Machine Learning Research</i>, <i>21</i>(4), 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
  sha256(plain): 8a2034fe462c4ec1
===== chicago-author-date
  cite: (Vaswani et al. 2017)
  cite: (Gödel et al. 2020)
  cite: (Knuth 1984)
  bib : Gödel, K., J. Müller, and S. O'Brien. 2020. “On Bayesian Inference for Sorting & Search”. Journal of Machine Learning Research 21 (4): 101–15. https://doi.org/10.1007/978-3-030-00000-0_7.
  bib : Knuth, D. E. 1984. The TeXbook. Addison-Wesley.
  bib : Vaswani, A., N. Shazeer, N. Parmar, et al. 2017. “Attention Is All You Need”. Advances in Neural Information Processing Systems (Red Hook, NY) 30: 5998–6008.
  html[0]: Gödel, K., J. Müller, and S. O'Brien. 2020. “On Bayesian Inference for Sorting & Search”. <i>Journal of Machine Learning Research</i> 21 (4): 101–15. https://doi.org/10.1007/978-3-030-00000-0_7.
  sha256(plain): d5754c2648377e99
===== harvard-cite-them-right
  cite: (Vaswani et al., 2017)
  cite: (Gödel, Müller and O'Brien, 2020)
  cite: (Knuth, 1984)
  bib : Gödel, K., Müller, J. and O'Brien, S. (2020) “On Bayesian inference for sorting & search”, Journal of Machine Learning Research, 21(4), pp. 101–115. Available at: https://doi.org/10.1007/978-3-030-00000-0_7.
  bib : Knuth, D.E. (1984) The TeXbook. Reading, MA: Addison-Wesley.
  bib : Vaswani, A. et al. (2017) “Attention is all you need”, Advances in Neural Information Processing Systems. Red Hook, NY: Curran Associates, Inc., pp. 5998–6008.
  html[0]: Gödel, K., Müller, J. and O'Brien, S. (2020) “On Bayesian inference for sorting & search”, <i>Journal of Machine Learning Research</i>, 21(4), pp. 101–115. Available at: https://doi.org/10.1007/978-3-030-00000-0_7.
  sha256(plain): b461fded7763a7ff
===== nlm-citation-sequence
  cite: (1)
  cite: (2)
  cite: (3)
  bib : 1.Vaswani A, Shazeer N, Parmar N, Uszkoreit J, Jones L, Gomez AN, et al. Attention is all you need. In: Advances in Neural Information Processing Systems. Red Hook, NY: Curran Associates, Inc.; 2017. p. 5998–6008.
  bib : 2.Gödel K, Müller J, O'Brien S. On Bayesian inference for sorting & search. J Mach Learn Res. 2020Mar;21(4):101–15. doi:10.1007/978-3-030-00000-0_7
  bib : 3.Knuth DE. The TeXbook. Reading, MA: Addison-Wesley; 1984.
  html[0]: 1.Vaswani A, Shazeer N, Parmar N, Uszkoreit J, Jones L, Gomez AN, et al. Attention is all you need. In: Advances in Neural Information Processing Systems. Red Hook, NY: Curran Associates, Inc.; 2017. p. 5998–6008.
  sha256(plain): 79601710a26a1a75
```

### 5.3 Reference comparison with pandoc's citeproc
pandoc's Haskell `citeproc` library is a mature, deterministic CSL 1.0.2 implementation. I installed it with
`uv pip install pypandoc_binary` (1.17 → **pandoc 3.9**, a 162 MB static binary, GPL-2.0-or-later). Latest upstream is 3.14
(2026-11-12) **[VERIFIED-LIVE GitHub API]**. Invocation (also accepts `.bib` directly):
```bash
printf -- '---\nnocite: "@*"\n---\n' | pandoc --sandbox --citeproc --bibliography=items.json \
    --csl=dl/ieee.csl -f markdown -t plain --wrap=none
```
`--sandbox` works with `--citeproc` (files named on the command line are still readable). Runs are byte-identical, at about 0.14 s
per call **[VERIFIED-LIVE]**. Pandoc output:
```
===== ieee
[1] A. Vaswani et al., “Attention is all you need,” in Advances in Neural Information Processing Systems, Red Hook, NY: Curran Associates, Inc., 2017, pp. 5998–6008.
[2] K. Gödel, J. Müller, and S. O’Brien, “On Bayesian inference for sorting & search,” J. Mach. Learn. Res., vol. 21, no. 4, pp. 101–115, Mar. 2020, doi: 10.1007/978-3-030-00000-0_7.
[3] D. E. Knuth, The TeXbook. Reading, MA: Addison-Wesley, 1984.
===== association-for-computing-machinery
[1] Kurt Gödel, José Müller, and Seán O’Brien. 2020. On Bayesian inference for sorting & search. J. Mach. Learn. Res. 21, 4 (March 2020), 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
[2] Donald E. Knuth. 1984. The TeXbook. Addison-Wesley, Reading, MA.
[3] Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Łukasz Kaiser, and Illia Polosukhin. 2017. Attention is all you need. In Advances in Neural Information Processing Systems, 2017. Curran Associates, Inc., Red Hook, NY, 5998–6008.
===== springer-basic-brackets
1. Vaswani A, Shazeer N, Parmar N, et al (2017) Attention is all you need. In: Advances in Neural Information Processing Systems. Curran Associates, Inc., Red Hook, NY, pp 5998–6008
2. Gödel K, Müller J, O’Brien S (2020) On Bayesian inference for sorting & search. J Mach Learn Res 21:101–115. https://doi.org/10.1007/978-3-030-00000-0_7
3. Knuth DE (1984) The TeXbook. Addison-Wesley, Reading, MA
===== elsevier-harvard
Gödel, K., Müller, J., O’Brien, S., 2020. On Bayesian inference for sorting & search. J. Mach. Learn. Res. 21, 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
Knuth, D.E., 1984. The TeXbook. Addison-Wesley, Reading, MA.
Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A.N., Kaiser, Ł., Polosukhin, I., 2017. Attention is all you need, in: Advances in Neural Information Processing Systems. Curran Associates, Inc., Red Hook, NY, pp. 5998–6008.
===== apa
Gödel, K., Müller, J., & O’Brien, S. (2020). On Bayesian inference for sorting & search. Journal of Machine Learning Research, 21(4), 101–115. https://doi.org/10.1007/978-3-030-00000-0_7
Knuth, D. E. (1984). The TeXbook. Addison-Wesley.
Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N., Kaiser, Ł., & Polosukhin, I. (2017). Attention is all you need. Advances in Neural Information Processing Systems, 30, 5998–6008.
===== chicago-author-date
Gödel, Kurt, José Müller, and Seán O’Brien. 2020. “On Bayesian Inference for Sorting & Search.” Journal of Machine Learning Research 21 (4): 101–15. https://doi.org/10.1007/978-3-030-00000-0_7.
Knuth, Donald E. 1984. The TeXbook. Addison-Wesley.
Vaswani, Ashish, Noam Shazeer, Niki Parmar, et al. 2017. “Attention Is All You Need.” Advances in Neural Information Processing Systems (Red Hook, NY) 30: 5998–6008.
===== harvard-cite-them-right
Gödel, K., Müller, J. and O’Brien, S. (2020) “On Bayesian inference for sorting & search,” Journal of Machine Learning Research, 21(4), pp. 101–115. Available at: https://doi.org/10.1007/978-3-030-00000-0_7.
Knuth, D.E. (1984) The TeXbook. Reading, MA: Addison-Wesley.
Vaswani, A. et al. (2017) “Attention is all you need,” Advances in Neural Information Processing Systems. Red Hook, NY: Curran Associates, Inc., pp. 5998–6008.
===== nlm-citation-sequence
1. Vaswani A, Shazeer N, Parmar N, Uszkoreit J, Jones L, Gomez AN, et al. Attention is all you need. In: Advances in Neural Information Processing Systems. Red Hook, NY: Curran Associates, Inc.; 2017. p. 5998–6008.
2. Gödel K, Müller J, O’Brien S. On Bayesian inference for sorting & search. J Mach Learn Res. 2020 Mar;21(4):101–15. doi:10.1007/978-3-030-00000-0_7
3. Knuth DE. The TeXbook. Reading, MA: Addison-Wesley; 1984.
```

Diff of citeproc-py vs pandoc (token diff after quote/dash/space normalisation, no case or diacritic folding):
```
ieee: exact=0/3
   ratio=0.9767 [('insert', '', '"'), ('delete', '"', '')]
   ratio=0.9825 [('insert', '', '"'), ('delete', '"', '')]
association-for-computing-machinery: exact=0/3
springer-basic-brackets: exact=2/3
elsevier-harvard: exact=2/3
apa: exact=2/3
chicago-author-date: exact=0/3
   ratio=0.8706 [('replace', 'Kurt', 'K .'), ('replace', 'José', 'J .'), ('replace', 'Seán', 'S .'), ('insert', '', '"'), ('delete', '"', '')]
   ratio=0.88 [('replace', 'Donald', 'D .')]
   ratio=0.8642 [('replace', 'Ashish', 'A .'), ('replace', 'Noam', 'N .'), ('replace', 'Niki', 'N .'), ('insert', '', '"'), ('delete', '"', '')]
harvard-cite-them-right: exact=1/3
   ratio=0.9804 [('insert', '', '"'), ('delete', '"', '')]
   ratio=0.975 [('insert', '', '"'), ('delete', '"', '')]
nlm-citation-sequence: exact=0/3
   ratio=0.963 [('replace', '1 . Vaswani', '1.Vaswani')]
   ratio=0.9067 [('replace', '2 . Gödel', '2.Gödel'), ('replace', '2020 Mar', '2020Mar')]
   ratio=0.8667 [('replace', '3 . Knuth', '3.Knuth')]
```
"exact=0/3" with no token ops means the remaining difference is invisible after normalisation: `[1]A.` vs `[1] A.`,
and `'` vs `’`.

**citeproc-py defects confirmed [VERIFIED-LIVE] (per style):**

| Style | citeproc-py result | Defect |
|---|---|---|
| ieee | `[1]A. Vaswani et al., “Attention is all you need”, in …` | no `second-field-align` gap; **punctuation-in-quote** missing (`need,”` expected) |
| association-for-computing-machinery | `[1]Kurt Gödel, …` | `second-field-align` gap only; content identical |
| springer-basic-brackets | identical text | none (apostrophe only) |
| elsevier-harvard | identical | none (apostrophe only) |
| apa | identical | none (apostrophe only); 25-author rule (19 … last) correct |
| chicago-author-date | `Gödel, K., J. Müller…`, `“…Search”.` | **ignores `initialize="false"`** (should be full given names); punctuation-in-quote |
| harvard-cite-them-right | `“On Bayesian inference for sorting & search”,` | punctuation-in-quote (style has no default-locale → en-US) |
| nlm-citation-sequence (Vancouver) | `1.Vaswani…`, `2020Mar;21(4)` | missing separator after number; **date-part delimiter dropped** (`2020 Mar` expected) |

Additional probes (`gaps.py`, [VERIFIED-LIVE]):
* year-suffix: `(Smith, 2020a)`, `(Smith, 2020b)`: **works** in 0.13.1 (contrary to the README list).
* literal names `{"literal": "World Health Organization"}`: **works**.
* `issued: {"raw": "2020-03-15"}`: **date silently dropped** (`(Doe)`, `Doe, J. T. J.`). Pre-convert raw dates to `date-parts`.
* Rich text: plain formatter **leaks `<i>…</i>`** from titles. The html formatter does not escape `&` in titles but does escape
  it in names (`&amp;`). Strip CSL-JSON pseudo-HTML ourselves before plain rendering.
* Page-range formats: chicago `321–28`, nlm `321–8` and apa `321–328` are all correct.
Probe script and raw output:

```python
import sys, json, warnings
from pathlib import Path
import citeproc.frontend
from citeproc import CitationStylesStyle, CitationStylesBibliography, Citation, CitationItem, formatter
from citeproc.source.json import CiteProcJSON
dl = Path(sys.argv[1]); citeproc.frontend.LOCALES_PATH = str(dl)
def run(style, items, fmt=formatter.plain, cites=None):
    st = CitationStylesStyle(str(dl / f'{style}.csl'), validate=False)
    b = CitationStylesBibliography(st, CiteProcJSON(items), fmt)
    cs = [Citation([CitationItem(i) for i in grp]) for grp in (cites or [[it['id']] for it in items])]
    for c in cs: b.register(c)
    out_c = [b.cite(c, lambda x: None) for c in cs]
    b.sort()
    return out_c, [str(x) for x in b.bibliography()]
A = lambda f, g: {'family': f, 'given': g}
smith = [{'id': 'sa', 'type': 'article-journal', 'author': [A('Smith', 'John')], 'title': 'Alpha', 'container-title': 'J', 'issued': {'date-parts': [[2020]]}},
         {'id': 'sb', 'type': 'article-journal', 'author': [A('Smith', 'John')], 'title': 'Beta', 'container-title': 'J', 'issued': {'date-parts': [[2020]]}}]
print('1 year-suffix (apa):', run('apa', smith))
print('2 collapsing (ieee [1],[2] in one cite):', run('ieee', smith, cites=[['sa', 'sb']])[0])
lit = [{'id': 'who', 'type': 'report', 'author': [{'literal': 'World Health Organization'}], 'title': 'Report', 'issued': {'date-parts': [[2021]]}}]
try: print('3 literal name (apa):', run('apa', lit))
except Exception as e: print('3 literal name FAILED', type(e).__name__, e)
raw = [{'id': 'r', 'type': 'article-journal', 'author': [A('Doe', 'J')], 'title': 'T', 'container-title': 'J', 'issued': {'raw': '2020-03-15'}}]
try: print('4 raw date (apa):', run('apa', raw))
except Exception as e: print('4 raw date FAILED', type(e).__name__, e)
rich = [{'id': 'e', 'type': 'article-journal', 'author': [A('Doe', 'J')], 'title': 'Growth of <i>E. coli</i> in <span class="nocase">pH</span> 7 & beyond', 'container-title': 'J', 'issued': {'date-parts': [[2020]]}}]
print('5 rich text plain (chicago):', run('chicago-author-date', rich)[1])
print('5 rich text html  (chicago):', run('chicago-author-date', rich, formatter.html)[1])
pq = [{'id': 'q', 'type': 'article-journal', 'author': [A('Doe', 'J')], 'title': 'Quoted title', 'container-title': 'J', 'volume': '1', 'page': '1-2', 'issued': {'date-parts': [[2020]]}}]
print('6 punctuation-in-quote (ieee):', run('ieee', pq)[1])
print('7 second-field-align (ieee, html):', run('ieee', pq, formatter.html)[1])
dm = [{'id': 'd', 'type': 'article-journal', 'author': [A('Doe', 'J')], 'title': 'T', 'container-title': 'J', 'volume': '1', 'issue': '2', 'page': '1-2', 'issued': {'date-parts': [[2020, 3, 15]]}}]
print('8 month date (nlm):', run('nlm-citation-sequence', dm)[1])
many = [{'id': 'm', 'type': 'article-journal', 'author': [A(f'Au{i}', 'X') for i in range(25)], 'title': 'Big', 'container-title': 'J', 'issued': {'date-parts': [[2020]]}}]
print('9 apa 25 authors (APA7: first 19 ... last):', run('apa', many)[1])
print('10 page ranges:', [run(s, [dict(pq[0], page='321-328')])[1][0][-40:] for s in ['chicago-author-date', 'nlm-citation-sequence', 'apa']])
```
```
1 year-suffix (apa): (['(Smith, 2020a)', '(Smith, 2020b)'], ['Smith, J. (2020a). Alpha. J.', 'Smith, J. (2020b). Beta. J.'])
2 collapsing (ieee [1],[2] in one cite): ['[1], [2]']
3 literal name (apa): (['(World Health Organization, 2021)'], ['World Health Organization. (2021). Report.'])
4 raw date (apa): (['(Doe)'], ['Doe, J. T. J.'])
5 rich text plain (chicago): ['Doe, J. 2020. “Growth of <i>E. Coli</i> in pH 7 & Beyond”. J.']
5 rich text html  (chicago): ['Doe, J. 2020. “Growth of <i>E. Coli</i> in pH 7 & Beyond”. <i>J</i>.']
6 punctuation-in-quote (ieee): ['[1]J. Doe, “Quoted title”, J, vol. 1, pp. 1–2, 2020.']
7 second-field-align (ieee, html): ['[1]J. Doe, “Quoted title”, <i>J</i>, vol. 1, pp. 1–2, 2020.']
8 month date (nlm): ['1.Doe J. T. J. 2020Mar15;1(2):1–2.']
9 apa 25 authors (APA7: first 19 ... last): ['Au0, X., Au1, X., Au2, X., Au3, X., Au4, X., Au5, X., Au6, X., Au7, X., Au8, X., Au9, X., Au10, X., Au11, X., Au12, X., Au13, X., Au14, X., Au15, X., Au16, X., Au17, X., Au18, X., … Au24, X. (2020). Big. J.']
10 page ranges: ['e, J. 2020. “Quoted Title”. J 1: 321–28.', '1.Doe J. Quoted title. J. 2020;1:321–8.', ' J. (2020). Quoted title. J, 1, 321–328.']
```

* `citeproc.source.bibtex.BibTeX` **crashes** (`KeyError: 'log'`) on `$\mathcal{O}(n \log n)$`. Do our own
  BibTeX→CSL-JSON conversion with pylatexenc instead.

### 5.4 Other local, deterministic CSL processors
| Engine | Status here | Notes |
|---|---|---|
| **pandoc/citeproc (Haskell)** | **[VERIFIED-LIVE]** via `pypandoc_binary` wheel | Best fidelity in this test. Single binary, so it can be an optional extra (`citeproof[pandoc]`). Invoke as a subprocess (GPL code stays out of process). |
| citeproc-js 2.5.0 (npm `citeproc`, licence `CPAL-1.0 OR AGPL-1.0`) | **[VERIFIED-DOCS registry.npmjs.org/citeproc/latest]**, not run | Reference implementation used by Zotero. Node is not installed. Downloading a Node runtime (v26.15.0 LTS per nodejs.org index.json) was **blocked by this session's permission policy**, so it is untested. A bundled Node (~30–50 MB) is technically feasible but adds a JS runtime and AGPL/CPAL obligations **[UNVERIFIED]**. |
| hayagriva 0.10.1 (Rust, Typst; crates.io 2026-06-14) | **[VERIFIED-LIVE API]**: GitHub release has **no binary assets** | Needs `cargo install hayagriva --features cli`. No Rust toolchain here, so untested **[UNVERIFIED]**. |
| citeproc-rs (Zotero) | not checked | Believed unmaintained **[UNVERIFIED]**. |

---

## 6. Recommended strategy for CiteProof

```
style requested ──► is it a .bst (name or user file)?
   │ yes                                   │ no (CSL id / name)
   ▼                                       ▼
detect_tex(): bibtex+kpsewhich?         CSL engine order: pandoc(--sandbox) if present
   │ no → status=UNAVAILABLE              → else citeproc-py (+known-gap suppression list)
   │       ("TeX not installed; rendering   → style from pinned snapshot (alias vancouver→nlm-citation-sequence)
   │        for '<style>.bst' skipped")    → locale pinned (en-US, snapshot hash)
   ▼ yes
locate_bst (kpsewhich, or user path) → missing → UNAVAILABLE("style not installed")
   ▼
LaTeX-escape non-ASCII in bib → sandbox render (bwrap if present, else rlimits+env) → .bbl/.blg
   ▼
parse_bbl → latex_to_text (+unknown macro list) → normalize → token diff vs extracted reference
   ▼
findings: field-level (author list, pages, year, venue, DOI) + style-level (punctuation, order, abbreviations)
evidence: {engine, engine_version, style sha256, locale sha256, pylatexenc version, math_mode, input hash}
```

Rules:
1. **Never fake a renderer.** If TeX is absent, BST-based checks report `unavailable` and say why. CSL rendering may
   still run for CSL-named styles, but it must be labelled as CSL and never substituted for a `.bst` style (e.g. `ieee.csl` ≠
   `IEEEtran.bst`: IEEEtran omits the DOI for `@inproceedings` and differs in publisher placement).
2. **Engine-gap suppression:** when citeproc-py is the engine, don't raise style findings in the categories it is
   known to get wrong (punctuation-in-quote, label separators, `initialize="false"` styles, NLM month spacing). Mark
   them "not checked (engine limitation)" instead.
3. **Comparison tolerance:** compare at two levels. (a) Strict: NFKC + quote/dash/space normalisation only. Use this for
   style-compliance findings. (b) Loose: + casefold + diacritic folding + DOI canonicalisation. Use this for "same reference?"
   identity checks. Report token-level ops as the evidence.
4. **Determinism controls:** pin bibtex/pandoc/citeproc-py/pylatexenc versions, style and locale hashes, and `max_print_line`.
   Use `LC_ALL=C` and `SOURCE_DATE_EPOCH`. Verify by running twice in CI under different `PYTHONHASHSEED`.
5. **Security:** never let user paths reach `.aux`. Use bwrap `--unshare-all` when available, wall timeout plus CPU, FSIZE and AS
   limits, and discard output on limit hits. For pandoc use `--sandbox`. For biber use `--unshare-net` and a dedicated cache dir.

## 7. Open items
* Test citeproc-js (needs an approved Node runtime) and hayagriva (needs cargo) against the same items.
* Run the official CSL test-suite through citeproc-py and pandoc to get a per-feature pass matrix for the gap list.
* Get the Springer Nature template `.bst` files (`sn-*.bst`, `spbasic.bst`) and test them as "custom bst".
* Confirm the PAR cache env var for biber (`PAR_GLOBAL_TMPDIR`) and measure warm-cache sandboxed runtime.

---

## Corrections

Added in the completeness review of 2026-12-11.

1. **§4.2, pinning pylatexenc.** The choice is forced. bibtexparser 2.1.0 declares `pylatexenc~=2.10` [VERIFIED-LIVE PyPI JSON], so pin **2.11**. 3.0b2 cannot be installed alongside it.
2. **§0.6 / §6, "pandoc-citeproc as the primary CSL engine".** This conflicts with 06, which recommends citeproc-py. The two are reconciled in 00-SUMMARY.md:
   - citeproc-py is the **always-available core** (pure Python, BSD).
   - pandoc is an **optional extra**, preferred when installed.
   - Every finding records which engine produced it.

   Reasons: pandoc is GPL-2.0+ and `pypandoc_binary` ships the GPL pandoc binary inside the wheel. Making it a hard dependency would put a GPL binary in every default install, and a sub-process boundary does not change what is distributed [UNVERIFIED legal interpretation; get counsel before shipping it as a default].
