"""Style resolution: names and families, ``.bst`` via kpsewhich (real and injected), vendored
CSL styles with renamed ids, user and plugin files, dependent CSL styles, locales, config.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from pathlib import Path

import pytest

from citeproof.config.models import StyleConfig
from citeproof.errors import InputError
from citeproof.model.document import StyleRef
from citeproof.model.enums import RenderStatus, StyleKind
from citeproof.render.base import ResolvedStyle, StyleUnavailable
from citeproof.render.styles import (
    CSL_PREFIX,
    KNOWN_UNDISTRIBUTED_BST,
    STYLE_FAMILIES,
    BstLookup,
    PluginStyle,
    StyleResolver,
    default_snapshot,
    family,
    format_style_name,
    kpsewhich_locator,
    parse_style_name,
    plugin_styles,
)

CSL_DIR = Path(__file__).resolve().parents[3] / "src" / "citeproof" / "data" / "csl"
SNAPSHOT_SOURCE = "csl-snapshot@26a1c55f49ab01e215f6cd1aff7ad756ba7f4209"

BST_TEXT = b"""ENTRY { author title } {} { label }
FUNCTION {article} { title write$ newline$ }
READ
ITERATE {call.type$}
"""

DEPENDENT_CSL = b"""<?xml version="1.0" encoding="utf-8"?>
<style xmlns="http://purl.org/net/xbiblio/csl" version="1.0" default-locale="en-GB">
  <info>
    <title>Example Journal of Things</title>
    <id>http://www.zotero.org/styles/example-journal-of-things</id>
    <link href="http://www.zotero.org/styles/example-journal-of-things" rel="self"/>
    <link href="http://www.zotero.org/styles/vancouver" rel="independent-parent"/>
    <updated>2020-01-01T00:00:00+00:00</updated>
    <rights license="http://creativecommons.org/licenses/by-sa/3.0/">CC BY-SA 3.0</rights>
  </info>
</style>
"""


def _independent_csl(title: str = "My Lab Style", locale: str | None = None) -> bytes:
    attr = f' default-locale="{locale}"' if locale else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<style xmlns="http://purl.org/net/xbiblio/csl" class="in-text" version="1.0"{attr}>
  <info><title>{title}</title><id>http://example.org/styles/my-lab</id></info>
  <citation><layout><text variable="citation-number"/></layout></citation>
  <bibliography><layout><text variable="title"/></layout></bibliography>
</style>
""".encode()


class FakeLocator:
    """An injected .bst locator that records every lookup."""

    def __init__(self, files: dict[str, str] | None = None, *, tool_missing: bool = False) -> None:
        self.files = files or {}
        self.tool_missing = tool_missing
        self.calls: list[str] = []

    def __call__(self, name: str) -> BstLookup:
        self.calls.append(name)
        if self.tool_missing:
            return BstLookup(
                None, "kpsewhich is not installed (no TeX installation found)", tool_missing=True
            )
        if name in self.files:
            return BstLookup(self.files[name])
        return BstLookup(None, f"BibTeX style '{name}.bst' is not installed (kpsewhich found no file)")


@pytest.fixture
def bst_file(tmp_path: Path) -> Path:
    path = tmp_path / "tex" / "mystyle.bst"
    path.parent.mkdir()
    path.write_bytes(BST_TEXT)
    return path


# -- names and families ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "kind", "name"),
    [
        ("IEEEtran", StyleKind.BST, "IEEEtran"),
        ("ACM-Reference-Format", StyleKind.BST, "ACM-Reference-Format"),
        ("elsarticle-num", StyleKind.BST, "elsarticle-num"),
        ("csl:ieee", StyleKind.CSL, "ieee"),
        ("csl:nlm-citation-sequence", StyleKind.CSL, "nlm-citation-sequence"),
    ],
)
def test_parse_style_name(spec: str, kind: StyleKind, name: str) -> None:
    assert parse_style_name(spec) == (kind, name)
    assert format_style_name(kind, name) == spec


@pytest.mark.parametrize(
    "spec",
    [
        "",
        "csl:",
        "IEEEtran.bst",
        "csl:ieee.csl",
        "../plain",
        "-plain",
        ".hidden",
        "a b",
        "a/b",
        "csl:x;y",
        "x" * 200,
    ],
)
def test_parse_style_name_rejects_paths_and_junk(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_style_name(spec)


def test_family_table_matches_the_specification() -> None:
    table = {f.name: (f.bst, f.csl) for f in STYLE_FAMILIES}
    assert table == {
        "ieee": (("IEEEtran",), ("ieee",)),
        "acm": (("ACM-Reference-Format",), ("association-for-computing-machinery",)),
        "springer": (
            ("splncs04",),
            ("springer-basic-brackets", "springer-lecture-notes-in-computer-science"),
        ),
        "elsevier": (("elsarticle-num",), ("elsevier-harvard", "elsevier-with-titles", "elsevier-vancouver")),
        "apa": ((), ("apa",)),
        "chicago": ((), ("chicago-author-date", "chicago-notes-bibliography")),
        "harvard": ((), ("harvard-cite-them-right",)),
        "vancouver": ((), ("nlm-citation-sequence",)),
        "custom": ((), ()),
    }


def test_family_lookup_is_case_insensitive() -> None:
    assert family("IEEE") is family("ieee")
    assert family(" Vancouver ").csl == ("nlm-citation-sequence",)
    assert family("springer").style_names() == (
        "splncs04",
        "csl:springer-basic-brackets",
        "csl:springer-lecture-notes-in-computer-science",
    )
    with pytest.raises(KeyError):
        family("mla")


def test_every_family_spelling_is_a_valid_style_config_value() -> None:
    for fam in STYLE_FAMILIES:
        for spec in fam.style_names():
            assert StyleConfig(style=spec).style == spec


# -- CSL from the snapshot ------------------------------------------------------------------------


@pytest.mark.parametrize("style_id", sorted({c for f in STYLE_FAMILIES for c in f.csl}))
def test_every_csl_alias_resolves_from_the_snapshot(style_id: str) -> None:
    result = StyleResolver(bst_locator=FakeLocator()).resolve(CSL_PREFIX + style_id)
    assert isinstance(result, ResolvedStyle)
    data = (CSL_DIR / "styles" / f"{style_id}.csl").read_bytes()
    assert result.ref == StyleRef(
        kind=StyleKind.CSL, name=style_id, sha256=hashlib.sha256(data).hexdigest(), source=SNAPSHOT_SOURCE
    )
    assert result.data == data
    assert result.parent is None
    assert result.location == f"csl/styles/{style_id}.csl"
    assert result.license == "http://creativecommons.org/licenses/by-sa/3.0/"
    assert result.locale is not None and result.locale.tag == "en-US"


@pytest.mark.parametrize(
    ("requested", "canonical"),
    [
        ("vancouver", "nlm-citation-sequence"),
        ("chicago-note-bibliography", "chicago-shortened-notes-bibliography"),
        ("chicago-fullnote-bibliography", "chicago-notes-bibliography"),
        ("harvard1", "harvard-cite-them-right"),
        ("ieee-with-url", "ieee"),
    ],
)
def test_renamed_csl_ids_resolve_to_the_vendored_style(requested: str, canonical: str) -> None:
    result = StyleResolver().resolve(CSL_PREFIX + requested)
    assert isinstance(result, ResolvedStyle)
    assert result.ref.name == canonical
    assert result.requested == requested


def test_renamed_to_a_style_not_vendored_is_unavailable() -> None:
    result = StyleResolver().resolve("csl:vancouver-brackets")
    assert isinstance(result, StyleUnavailable)
    assert result.ref.sha256 is None and result.ref.kind is StyleKind.CSL
    assert "renamed to 'nlm-citation-sequence-brackets'" in result.reason
    out = result.to_result()
    assert out.status is RenderStatus.UNAVAILABLE and out.reason == result.reason and out.entries == ()


def test_missing_csl_style_is_unavailable_and_never_substituted() -> None:
    result = StyleResolver().resolve("csl:modern-language-association")
    assert isinstance(result, StyleUnavailable)
    assert result.ref == StyleRef(
        kind=StyleKind.CSL, name="modern-language-association", source=SNAPSHOT_SOURCE
    )
    assert result.reason == (
        "CSL style 'modern-language-association' is not in the vendored CSL snapshot: "
        "give it as a user style file (style.file)"
    )


def test_csl_locale_choice_and_fallback() -> None:
    resolver = StyleResolver()
    styled = resolver.resolve("csl:apa", locale="de-AT")
    assert isinstance(styled, ResolvedStyle) and styled.locale is not None
    assert styled.locale.tag == "de-AT"
    fallback = resolver.resolve("csl:apa", locale="de-LU")
    assert isinstance(fallback, ResolvedStyle) and fallback.locale is not None
    assert (fallback.locale.tag, fallback.locale.requested) == ("de-DE", "de-LU")
    # no explicit locale: the style's default-locale, else en-US
    assert resolver.resolve("csl:springer-basic-brackets").locale.tag == "en-US"  # type: ignore[union-attr]
    missing = resolver.resolve("csl:apa", locale="xx-YY")
    assert isinstance(missing, StyleUnavailable)
    assert missing.reason == "CSL locale 'xx-YY' is not in the vendored CSL locale snapshot"


def test_resolution_is_deterministic_and_detail_is_sorted() -> None:
    a = StyleResolver().resolve("csl:ieee", locale="en-GB")
    b = StyleResolver().resolve("csl:ieee", locale="en-GB")
    assert isinstance(a, ResolvedStyle) and isinstance(b, ResolvedStyle)
    assert a == b
    detail = a.detail()
    assert list(detail) == sorted(detail)
    assert detail["style"] == "ieee" and detail["style_kind"] == "csl"
    assert detail["style_sha256"] == a.ref.sha256
    assert detail["locale"] == "en-GB"
    assert detail["style_source"] == SNAPSHOT_SOURCE


# -- .bst via an injected locator -----------------------------------------------------------------


def test_bst_found_is_read_and_hashed(bst_file: Path) -> None:
    locator = FakeLocator({"mystyle": str(bst_file)})
    result = StyleResolver(bst_locator=locator).resolve("mystyle")
    assert isinstance(result, ResolvedStyle)
    assert result.ref == StyleRef(
        kind=StyleKind.BST, name="mystyle", sha256=hashlib.sha256(BST_TEXT).hexdigest(), source="kpsewhich"
    )
    assert result.data == BST_TEXT and result.location == str(bst_file)
    assert result.locale is None and result.parent is None
    assert "locale" not in result.detail()
    assert locator.calls == ["mystyle"]


def test_bst_not_installed_is_unavailable() -> None:
    result = StyleResolver(bst_locator=FakeLocator()).resolve("nosuchstyle")
    assert isinstance(result, StyleUnavailable)
    assert result.ref == StyleRef(kind=StyleKind.BST, name="nosuchstyle", source="kpsewhich")
    assert result.reason == "BibTeX style 'nosuchstyle.bst' is not installed (kpsewhich found no file)"


@pytest.mark.parametrize("name", sorted(KNOWN_UNDISTRIBUTED_BST))
def test_publisher_bst_not_in_tex_live_gets_a_specific_reason(name: str) -> None:
    result = StyleResolver(bst_locator=FakeLocator()).resolve(name)
    assert isinstance(result, StyleUnavailable)
    assert "is not part of TeX Live" in result.reason and "style.file" in result.reason


def test_publisher_bst_is_used_when_installed(bst_file: Path) -> None:
    result = StyleResolver(bst_locator=FakeLocator({"spbasic": str(bst_file)})).resolve("spbasic")
    assert isinstance(result, ResolvedStyle)


def test_missing_tex_installation_is_unavailable() -> None:
    result = StyleResolver(bst_locator=FakeLocator(tool_missing=True)).resolve("spbasic")
    assert isinstance(result, StyleUnavailable)
    assert result.reason == "kpsewhich is not installed (no TeX installation found)"


def test_oversized_or_unreadable_bst_is_unavailable(bst_file: Path, tmp_path: Path) -> None:
    small = StyleResolver(bst_locator=FakeLocator({"mystyle": str(bst_file)}), max_style_bytes=10)
    result = small.resolve("mystyle")
    assert isinstance(result, StyleUnavailable) and "size limit" in result.reason
    gone = StyleResolver(bst_locator=FakeLocator({"gone": str(tmp_path / "gone.bst")}))
    result = gone.resolve("gone")
    assert isinstance(result, StyleUnavailable) and result.reason == "BibTeX style 'gone.bst' cannot be read"


def test_bst_engine_names_are_validated_before_lookup() -> None:
    locator = FakeLocator()
    with pytest.raises(ValueError):
        StyleResolver(bst_locator=locator).resolve_bst("../../etc/passwd")
    assert locator.calls == []


# -- kpsewhich_locator with a stand-in executable --------------------------------------------------


def _script(tmp_path: Path, body: str) -> str:
    path = tmp_path / "bin" / "kpsewhich"
    path.parent.mkdir(exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_kpsewhich_locator_reports_a_missing_tool(tmp_path: Path) -> None:
    found = kpsewhich_locator(str(tmp_path / "nope"))("IEEEtran")
    assert found.path is None and found.tool_missing
    assert found.reason == "kpsewhich is not installed (no TeX installation found)"


@pytest.mark.posix
def test_kpsewhich_locator_uses_the_tool_output(tmp_path: Path, bst_file: Path) -> None:
    exe = _script(tmp_path, f'[ "$1" = "mystyle.bst" ] && echo "{bst_file}" && exit 0\nexit 1\n')
    locate = kpsewhich_locator(exe)
    assert locate("mystyle") == BstLookup(str(bst_file))
    missing = locate("other")
    assert missing.path is None and not missing.tool_missing


@pytest.mark.posix
def test_kpsewhich_locator_runs_in_an_empty_directory(tmp_path: Path) -> None:
    # A .bst in the current directory must not shadow the installation: the tool's cwd is empty.
    exe = _script(tmp_path, 'if [ -z "$(ls -A .)" ]; then exit 1; fi\necho ./shadow.bst\n')
    found = kpsewhich_locator(exe)("shadow")
    assert found.path is None


@pytest.mark.posix
def test_kpsewhich_locator_scrubs_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BSTINPUTS", str(tmp_path / "bstin") + ":")
    monkeypatch.setenv("TEXMFHOME", str(tmp_path / "texmf"))
    monkeypatch.setenv("TEXMFCNF", str(tmp_path / "cnf"))
    exe = _script(
        tmp_path,
        f'env | sort > "{tmp_path / "env.txt"}"\nexit 1\n',
    )
    kpsewhich_locator(exe)("plain")
    seen = dict(
        line.split("=", 1)
        for line in (tmp_path / "env.txt").read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert "BSTINPUTS" not in seen and "TEXMFCNF" not in seen
    assert seen["TEXMFHOME"] == seen["HOME"] == seen["TEXMFVAR"] == seen["TEXMFCONFIG"]
    assert str(tmp_path / "texmf") not in seen.values()


@pytest.mark.tex
def test_user_search_paths_never_shadow_the_installed_bst(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    official = StyleResolver().resolve("IEEEtran")
    assert isinstance(official, ResolvedStyle)
    shadow = tmp_path / "bstin"
    shadow.mkdir()
    (shadow / "IEEEtran.bst").write_bytes(BST_TEXT)
    home_bst = tmp_path / "texmf" / "bibtex" / "bst"
    home_bst.mkdir(parents=True)
    (home_bst / "plain.bst").write_bytes(BST_TEXT)
    monkeypatch.setenv("BSTINPUTS", f"{shadow}:")
    monkeypatch.setenv("TEXMFHOME", str(tmp_path / "texmf"))
    again = StyleResolver().resolve("IEEEtran")
    assert isinstance(again, ResolvedStyle)
    assert again.location == official.location and again.ref.sha256 == official.ref.sha256
    plain = StyleResolver().resolve("plain")
    assert isinstance(plain, ResolvedStyle)
    assert not plain.location.startswith(str(tmp_path))


@pytest.mark.posix
def test_kpsewhich_locator_timeout_is_a_reason(tmp_path: Path) -> None:
    exe = _script(tmp_path, "exec sleep 5\n")
    found = kpsewhich_locator(exe, timeout=0.2)("IEEEtran")
    assert found.path is None and found.tool_missing
    assert found.reason == "kpsewhich did not answer within the time limit"


def test_bst_lookup_requires_path_xor_reason() -> None:
    with pytest.raises(ValueError):
        BstLookup(None)
    with pytest.raises(ValueError):
        BstLookup("/x.bst", "both")


# -- the real TeX installation (reference machine) ------------------------------------------------


@pytest.mark.tex
@pytest.mark.parametrize("name", sorted({b for f in STYLE_FAMILIES for b in f.bst}))
def test_every_bst_alias_resolves_with_kpsewhich(name: str) -> None:
    result = StyleResolver().resolve(name)
    assert isinstance(result, ResolvedStyle), getattr(result, "reason", None)
    assert result.ref.source == "kpsewhich"
    assert os.path.isabs(result.location) and result.location.endswith(f"/{name}.bst")
    assert result.ref.sha256 == hashlib.sha256(Path(result.location).read_bytes()).hexdigest()


@pytest.mark.tex
@pytest.mark.parametrize("fam", [f.name for f in STYLE_FAMILIES])
def test_every_family_resolves_completely(fam: str) -> None:
    results = StyleResolver().resolve_family(fam)
    assert len(results) == len(family(fam).style_names())
    assert all(isinstance(r, ResolvedStyle) for r in results), [getattr(r, "reason", None) for r in results]


@pytest.mark.tex
def test_real_kpsewhich_reports_a_missing_style() -> None:
    result = StyleResolver().resolve("citeproof-no-such-style")
    assert isinstance(result, StyleUnavailable)
    assert (
        result.reason
        == "BibTeX style 'citeproof-no-such-style.bst' is not installed (kpsewhich found no file)"
    )


@pytest.mark.tex
def test_real_kpsewhich_ignores_a_bst_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "citeproof-local-only.bst").write_bytes(BST_TEXT)
    monkeypatch.chdir(tmp_path)
    result = StyleResolver().resolve("citeproof-local-only")
    assert isinstance(result, StyleUnavailable)


def test_without_tex_bst_styles_are_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert shutil.which("kpsewhich") is None
    result = StyleResolver().resolve("IEEEtran")
    assert isinstance(result, StyleUnavailable)
    assert result.reason == "kpsewhich is not installed (no TeX installation found)"
    assert result.to_result().status is RenderStatus.UNAVAILABLE


# -- user style files -----------------------------------------------------------------------------


def test_user_bst_file_is_content_hashed() -> None:
    result = StyleResolver(bst_locator=FakeLocator()).resolve_file(BST_TEXT, file_name="styles/custom.bst")
    assert isinstance(result, ResolvedStyle)
    sha = hashlib.sha256(BST_TEXT).hexdigest()
    assert result.ref == StyleRef(
        kind=StyleKind.BST, name="custom", sha256=sha, artifact_id=sha, source="user"
    )
    assert result.location == "styles/custom.bst"


def test_user_independent_csl_uses_its_default_locale() -> None:
    data = _independent_csl(locale="fr-FR")
    result = StyleResolver().resolve_file(data, file_name="my-lab.csl")
    assert isinstance(result, ResolvedStyle)
    assert result.ref.kind is StyleKind.CSL and result.ref.name == "my-lab" and result.ref.source == "user"
    assert result.data == data and result.title == "My Lab Style"
    assert result.default_locale == "fr-FR" and result.locale is not None and result.locale.tag == "fr-FR"
    explicit = StyleResolver().resolve_file(data, file_name="my-lab.csl", locale="en-GB")
    assert isinstance(explicit, ResolvedStyle) and explicit.locale is not None
    assert explicit.locale.tag == "en-GB"


def test_dependent_csl_resolves_its_parent_from_the_snapshot() -> None:
    result = StyleResolver().resolve_file(DEPENDENT_CSL, file_name="example.csl")
    assert isinstance(result, ResolvedStyle)
    parent_bytes = (CSL_DIR / "styles" / "nlm-citation-sequence.csl").read_bytes()
    assert result.ref.sha256 == hashlib.sha256(DEPENDENT_CSL).hexdigest()
    assert result.parent is not None and result.parent.name == "nlm-citation-sequence"
    assert result.data == parent_bytes
    assert result.render_sha256 == hashlib.sha256(parent_bytes).hexdigest()
    assert result.title == "Example Journal of Things"
    assert result.locale is not None and result.locale.tag == "en-GB"
    detail = result.detail()
    assert detail["style_parent"] == "nlm-citation-sequence"
    assert detail["style_parent_sha256"] == result.render_sha256
    assert detail["style_sha256"] == result.ref.sha256


def test_dependent_csl_with_a_parent_outside_the_snapshot_is_unavailable() -> None:
    data = DEPENDENT_CSL.replace(b'styles/vancouver"', b'styles/nature"')
    result = StyleResolver().resolve_file(data, file_name="example.csl")
    assert isinstance(result, StyleUnavailable)
    assert result.reason == (
        "dependent CSL style 'example' needs its parent style 'nature', which is not in the vendored CSL snapshot"
    )


@pytest.mark.parametrize(
    ("data", "name", "reason"),
    [
        (b"just some words\n", "x.txt", "the style file is neither a BibTeX .bst nor a CSL style"),
        (b"@article{a, title={T}}\n", "x.bst", "the style file is neither a BibTeX .bst nor a CSL style"),
        (
            b'<style xmlns="http://purl.org/net/xbiblio/csl"><info/>',
            "broken.csl",
            "the CSL style file is not a valid CSL style",
        ),
        (
            b'<style xmlns="http://purl.org/net/xbiblio/csl" version="1.0"><info><title>T</title></info></style>',
            "empty.csl",
            "the CSL style file is not a valid CSL style",
        ),
    ],
)
def test_invalid_user_style_files_are_unavailable(data: bytes, name: str, reason: str) -> None:
    result = StyleResolver().resolve_file(data, file_name=name)
    assert isinstance(result, StyleUnavailable)
    assert result.reason == reason


def test_xml_entities_are_not_expanded() -> None:
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE style [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        b'<style xmlns="http://purl.org/net/xbiblio/csl" version="1.0"><info><title>&x;</title></info>'
        b"<bibliography><layout/></bibliography></style>"
    )
    result = StyleResolver().resolve_file(evil, file_name="evil.csl")
    if isinstance(result, ResolvedStyle):
        assert result.title is None or "root:" not in result.title


def test_oversized_user_style_is_unavailable() -> None:
    result = StyleResolver(max_style_bytes=16).resolve_file(BST_TEXT, file_name="big.bst")
    assert isinstance(result, StyleUnavailable) and "size limit" in result.reason


def test_resolve_path_reads_below_the_project_root(tmp_path: Path) -> None:
    (tmp_path / "styles").mkdir()
    (tmp_path / "styles" / "lab.csl").write_bytes(_independent_csl())
    result = StyleResolver().resolve_path(tmp_path, "styles/lab.csl")
    assert isinstance(result, ResolvedStyle) and result.location == "styles/lab.csl"
    with pytest.raises(InputError):
        StyleResolver().resolve_path(tmp_path, "styles/missing.csl")
    with pytest.raises(InputError):
        StyleResolver().resolve_path(tmp_path / "styles", "../outside.csl")


# -- configuration --------------------------------------------------------------------------------


def test_resolve_config_prefers_file_then_name_then_detected(tmp_path: Path, bst_file: Path) -> None:
    (tmp_path / "lab.bst").write_bytes(BST_TEXT)
    resolver = StyleResolver(bst_locator=FakeLocator({"mystyle": str(bst_file)}))
    by_file = resolver.resolve_config(StyleConfig(file="lab.bst"), project_root=tmp_path)
    assert isinstance(by_file, ResolvedStyle) and by_file.ref.source == "user"
    by_name = resolver.resolve_config(StyleConfig(style="csl:apa", locale="en-GB"), project_root=tmp_path)
    assert isinstance(by_name, ResolvedStyle) and by_name.locale is not None and by_name.locale.tag == "en-GB"
    detected = StyleRef(kind=StyleKind.BST, name="mystyle", source="kpsewhich")
    by_detection = resolver.resolve_config(StyleConfig(), project_root=tmp_path, detected=detected)
    assert isinstance(by_detection, ResolvedStyle) and by_detection.ref.name == "mystyle"
    assert resolver.resolve_config(StyleConfig(), project_root=tmp_path) is None


def test_resolve_config_takes_a_detected_input_style_from_the_inputs(tmp_path: Path) -> None:
    sha = hashlib.sha256(BST_TEXT).hexdigest()
    detected = StyleRef(kind=StyleKind.BST, name="lab", artifact_id=sha, source="user")
    resolver = StyleResolver(bst_locator=FakeLocator())
    found = resolver.resolve_config(
        StyleConfig(), project_root=tmp_path, detected=detected, style_inputs={sha: ("lab.bst", BST_TEXT)}
    )
    assert isinstance(found, ResolvedStyle) and found.ref.artifact_id == sha
    missing = resolver.resolve_config(StyleConfig(), project_root=tmp_path, detected=detected)
    assert isinstance(missing, StyleUnavailable)
    assert missing.reason == "the detected style file is not among the run's inputs"


# -- plugins --------------------------------------------------------------------------------------


class _Obj:
    def __init__(self, kind: object, data: object) -> None:
        self.kind = kind
        self.data = data


def test_plugin_styles_are_validated_and_sorted() -> None:
    loaded = plugin_styles(
        [("zeta", _Obj("csl", _independent_csl())), ("alpha", lambda: _Obj(StyleKind.BST, BST_TEXT))]
    )
    assert [(p.kind, p.name) for p in loaded] == [(StyleKind.BST, "alpha"), (StyleKind.CSL, "zeta")]
    for bad in ([("x", _Obj("pdf", b"x"))], [("x", _Obj("bst", ""))], [("../x", _Obj("bst", b"x"))]):
        with pytest.raises(ValueError):
            plugin_styles(bad)
    with pytest.raises(ValueError, match="twice"):
        plugin_styles([("x", _Obj("bst", b"a")), ("x", _Obj("bst", b"b"))])


def test_plugin_styles_fill_in_only_when_no_builtin_exists() -> None:
    plugins = (
        PluginStyle("journal-x", StyleKind.BST, BST_TEXT),
        PluginStyle("lab", StyleKind.CSL, _independent_csl()),
        PluginStyle("ieee", StyleKind.CSL, _independent_csl("shadow")),
    )
    resolver = StyleResolver(bst_locator=FakeLocator(), plugins=plugins)
    bst = resolver.resolve("journal-x")
    assert (
        isinstance(bst, ResolvedStyle)
        and bst.ref.source == "plugin:journal-x"
        and bst.ref.artifact_id is None
    )
    csl = resolver.resolve("csl:lab")
    assert isinstance(csl, ResolvedStyle) and csl.ref.source == "plugin:lab" and csl.location == "plugin:lab"
    builtin = resolver.resolve("csl:ieee")
    assert isinstance(builtin, ResolvedStyle) and builtin.ref.source == SNAPSHOT_SOURCE


def test_plugin_with_the_wrong_kind_is_unavailable() -> None:
    plugins = (PluginStyle("liar", StyleKind.BST, _independent_csl()),)
    result = StyleResolver(bst_locator=FakeLocator(), plugins=plugins).resolve("liar")
    assert isinstance(result, StyleUnavailable)
    assert result.reason == "style plugin 'liar' provides a different style kind"


def test_default_snapshot_is_shared() -> None:
    assert StyleResolver().snapshot is default_snapshot()
