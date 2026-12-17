"""adapters.data: packaged data access and hashes for the manifest ."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from citeproof.adapters import data
from citeproof.errors import InputError
from citeproof.model.manifest import SoftwareVersions

PACKAGE_DIR = Path(data.__file__).resolve().parents[1] / "data"


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "pkgdata"
    (root / "rules").mkdir(parents=True)
    (root / "rules" / "b.yaml").write_bytes(b"rules: []\n")
    (root / "rules" / "a.yaml").write_bytes(b"rules: [x]\n")
    (root / "rules" / "notes.txt").write_bytes(b"not a rule\n")
    (root / "rules" / ".gitkeep").write_bytes(b"")
    (root / "rules" / "__pycache__").mkdir()
    (root / "rules" / "__pycache__" / "x.pyc").write_bytes(b"junk")
    (root / "metrics").mkdir()
    (root / "metrics" / ".gitkeep").write_bytes(b"")
    (root / "csl" / "styles").mkdir(parents=True)
    (root / "csl" / "styles" / "ieee.csl").write_bytes(b"<style/>")
    (root / "top.yaml").write_bytes(b"k: v\n")
    (root / "__init__.py").write_bytes(b'"""x"""\n')
    return root


def test_listing_ignores_plumbing(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert data.list_files("rules", root=root) == ("rules/a.yaml", "rules/b.yaml", "rules/notes.txt")
    assert data.list_files("rules", suffixes=data.RULE_SUFFIXES, root=root) == (
        "rules/a.yaml",
        "rules/b.yaml",
    )
    assert data.list_files("csl", root=root) == ("csl/styles/ieee.csl",)
    assert data.list_files("metrics", root=root) == ()
    assert data.list_files("missing", root=root) == ()
    assert data.list_files(root=root) == (
        "csl/styles/ieee.csl",
        "rules/a.yaml",
        "rules/b.yaml",
        "rules/notes.txt",
        "top.yaml",
    )


def test_read_and_bad_names(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert data.read_bytes("rules/a.yaml", root=root) == b"rules: [x]\n"
    assert data.read_text("top.yaml", root=root) == "k: v\n"
    with pytest.raises(FileNotFoundError):
        data.read_bytes("rules/zzz.yaml", root=root)
    for bad in (
        "",
        "/etc/passwd",
        "../x",
        "rules/../top.yaml",
        "rules\\a.yaml",
        "__init__.py",
        "rules/.gitkeep",
    ):
        with pytest.raises(ValueError):
            data.read_bytes(bad, root=root)


def test_tree_hash_definition_and_stability(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    expected = hashlib.sha256(
        json.dumps(
            [
                ["a.yaml", hashlib.sha256(b"rules: [x]\n").hexdigest()],
                ["b.yaml", hashlib.sha256(b"rules: []\n").hexdigest()],
                ["notes.txt", hashlib.sha256(b"not a rule\n").hexdigest()],
            ],
            separators=(",", ":"),
        ).encode()
        + b"\n"
    ).hexdigest()
    assert data.tree_hash("rules", root=root) == expected
    # plumbing changes do not matter; content changes do
    (root / "rules" / ".gitkeep").write_bytes(b"changed")
    assert data.tree_hash("rules", root=root) == expected
    (root / "rules" / "a.yaml").write_bytes(b"rules: [y]\n")
    assert data.tree_hash("rules", root=root) != expected


def test_data_hashes_shape(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    hashes = data.data_hashes(root=root)
    assert list(hashes) == ["csl", "metrics", "rules", "top.yaml"]
    assert hashes["top.yaml"] == hashlib.sha256(b"k: v\n").hexdigest()
    assert hashes["metrics"] == hashlib.sha256(b"[]\n").hexdigest()  # empty directory
    # moving the tree does not change the hashes
    moved = tmp_path / "elsewhere" / "pkgdata"
    moved.parent.mkdir()
    root.rename(moved)
    assert data.data_hashes(root=moved) == hashes


def test_packaged_data_hashes_cover_the_shipped_package() -> None:
    hashes = data.data_hashes()
    for expected in ("rules", "verification"):
        assert expected in hashes
    assert "__init__.py" not in hashes
    assert data.data_hashes() == hashes  # deterministic
    versions = SoftwareVersions(
        citeproof="0", python="3.12.0", unicodedata="15.1.0", packages={}, data=hashes
    )
    assert versions.data == hashes
    relevance = data.read_bytes("verification/provider_relevance.yaml")
    assert relevance == (PACKAGE_DIR / "verification" / "provider_relevance.yaml").read_bytes()
    assert data.file_sha256("verification/provider_relevance.yaml") == hashlib.sha256(relevance).hexdigest()


def test_builtin_rule_files_match_the_package() -> None:
    files = data.builtin_rule_files()
    on_disk = sorted(p.name for p in (PACKAGE_DIR / "rules").glob("*.yaml"))
    assert [name for name, _ in files] == [f"builtin:rules/{n}" for n in on_disk]
    for name, blob in files:
        assert blob == (PACKAGE_DIR / name.removeprefix("builtin:")).read_bytes()


def test_rules_hash_order_independent_and_content_sensitive() -> None:
    files = data.builtin_rule_files()
    h = data.rules_hash(files)
    assert h == data.rules_hash(reversed(files))
    assert len(h) == 64
    changed = [(files[0][0], files[0][1] + b"\n# edit\n"), *files[1:]]
    assert data.rules_hash(changed) != h
    renamed = [("builtin:rules/other.yaml", files[0][1]), *files[1:]]
    assert data.rules_hash(renamed) != h
    assert data.rules_hash([]) == hashlib.sha256(b"[]\n").hexdigest()


@pytest.mark.posix
def test_user_rule_files(tmp_path: Path) -> None:
    a = tmp_path / "a" / "proj"
    b = tmp_path / "b"
    for root, sub in ((a, "rules"), (b, "elsewhere/deeper")):
        (root / sub).mkdir(parents=True)
        (root / sub / "local.yaml").write_bytes(b"rules: []\n")
    fa = data.user_rule_files(a, ["rules/local.yaml"])
    fb = data.user_rule_files(b, ["elsewhere/deeper/local.yaml"])
    assert fa == fb == (("user:local.yaml", b"rules: []\n"),)
    builtin = data.builtin_rule_files()
    assert data.rules_hash((*builtin, *fa)) == data.rules_hash((*fb, *builtin))
    assert data.rules_hash((*builtin, *fa)) != data.rules_hash(builtin)
    # user rule files go through the input checks (no symlink escape)
    (tmp_path / "secret.yaml").write_bytes(b"x")
    (a / "rules" / "evil.yaml").symlink_to(tmp_path / "secret.yaml")
    with pytest.raises(InputError):
        data.user_rule_files(a, ["rules/evil.yaml"])
