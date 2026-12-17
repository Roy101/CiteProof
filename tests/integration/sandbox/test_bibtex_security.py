"""bibtex in the sandbox: real renders and the security cases of the rendering design.

bibtex 0.99e ignores ``openin_any`` for its inputs, so an ``.aux`` naming an absolute
``\\bibdata`` path would be read on an unconfined host. These tests show that the sandbox, not
bibtex, stops it; that a looping ``.bst`` times out and an oversized one hits ``RLIMIT_FSIZE``,
with the output discarded in both cases.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.adapters.sandbox.probe import probe_bwrap
from citeproof.adapters.sandbox.runner import Isolation, SandboxStatus
from tests.integration.sandbox.helpers import AUX, BIB, RunnerFactory, bibtex_job, bibtex_tool

pytestmark = [pytest.mark.integration, pytest.mark.tex, pytest.mark.sandbox]

LOOP_BST = b"ENTRY{}{}{}\nFUNCTION{loop}{ { #1 } { skip$ } while$ }\nREAD\nEXECUTE{loop}\n"
BIG_BST = (
    b"ENTRY{}{}{}\nINTEGERS{i}\n"
    b"FUNCTION{big}{ #0 'i := { i #5000000 < } "
    b'{ "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" write$ newline$ i #1 + \'i := } while$ }\n'
    b"READ\nEXECUTE{big}\n"
)
HOST_SECRET = b"@article{hostsecret,\n  author = {Secret, Host},\n  title = {HOST-ONLY-SECRET-TITLE},\n  journal = {J},\n  year = {2001}\n}\n"


def _aux(bibdata: str, bibstyle: str = "style") -> bytes:
    return f"\\relax\n\\citation{{*}}\n\\bibstyle{{{bibstyle}}}\n\\bibdata{{{bibdata}}}\n".encode()


def test_plain_render_is_ok_and_deterministic(make_runner: RunnerFactory) -> None:
    runner = make_runner()
    first = runner.run(bibtex_job())
    second = runner.run(bibtex_job())
    assert first.status is SandboxStatus.OK, first.stderr
    bbl = first.output("job.bbl")
    assert bbl is not None and b"\\bibitem{doe2020}" in bbl and b"Journal of Tests" in bbl
    assert second.output("job.bbl") == bbl
    assert first.output("job.blg") is not None
    info = first.engine_info({"max_print_line": "10000"})
    assert info is not None
    assert info.name == "bibtex" and info.isolation == "bwrap"
    assert info.version == bibtex_tool().version
    assert info.executable_sha256 == bibtex_tool().executable_sha256


def test_max_print_line_reaches_bibtex(make_runner: RunnerFactory) -> None:
    long_title = " ".join(["Word"] * 60)
    bib = f"@article{{k, author={{Doe, Jane}}, title={{{long_title}}}, journal={{J}}, year={{2020}}}}\n"
    wide = make_runner().run(bibtex_job(bib=bib.encode()))
    narrow = make_runner(max_print_line=80).run(bibtex_job(bib=bib.encode()))
    assert wide.status is SandboxStatus.OK and narrow.status is SandboxStatus.OK
    wide_lines = max(len(line) for line in (wide.output("job.bbl") or b"").splitlines())
    narrow_lines = max(len(line) for line in (narrow.output("job.bbl") or b"").splitlines())
    assert wide_lines > 80 >= narrow_lines


def test_absolute_bibdata_cannot_read_host_files(make_runner: RunnerFactory, tmp_path: Path) -> None:
    secret = tmp_path / "hostsecret.bib"
    secret.write_bytes(HOST_SECRET)
    aux = _aux(str(secret.with_suffix("")))
    result = make_runner().run(bibtex_job(aux=aux))
    assert result.status in (SandboxStatus.ERROR, SandboxStatus.FATAL)
    produced = b"".join(data for _name, data in result.outputs) + result.stdout + result.stderr
    assert b"host-only-secret-title" not in produced.lower()
    assert b"I couldn't open database file" in (result.output("job.blg") or b"")


def test_absolute_bibdata_is_read_without_isolation(make_runner: RunnerFactory, tmp_path: Path) -> None:
    """Control: the same .aux leaks the host file when bubblewrap is absent (rlimits only)."""
    secret = tmp_path / "hostsecret.bib"
    secret.write_bytes(HOST_SECRET)
    empty = tmp_path / "no-bwrap"
    empty.mkdir()
    runner = make_runner(bwrap=probe_bwrap(str(empty)), allow_unisolated=True)
    assert runner.isolation()[0] is Isolation.RLIMITS_ONLY
    result = runner.run(bibtex_job(aux=_aux(str(secret.with_suffix("")))))
    assert b"host-only-secret-title" in (result.output("job.bbl") or b"").lower()


@pytest.mark.parametrize(
    "aux", [_aux("/etc/passwd"), _aux("refs", "/etc/passwd"), _aux("../../../../etc/passwd")]
)
def test_etc_passwd_cannot_be_read(make_runner: RunnerFactory, aux: bytes) -> None:
    result = make_runner().run(bibtex_job(aux=aux))
    produced = b"".join(data for _name, data in result.outputs) + result.stdout + result.stderr
    assert b"root:" not in produced
    assert result.status in (SandboxStatus.ERROR, SandboxStatus.FATAL)


def test_looping_bst_times_out_and_output_is_discarded(make_runner: RunnerFactory) -> None:
    result = make_runner(wall_timeout_s=2.0, cpu_s=30).run(bibtex_job(bst=LOOP_BST))
    assert result.status is SandboxStatus.TIMEOUT
    assert result.reason == "bibtex exceeded the wall timeout of 2 s"
    assert result.outputs == () and result.stdout == b""


def test_looping_bst_hits_cpu_limit_when_wall_timeout_is_longer(make_runner: RunnerFactory) -> None:
    result = make_runner(wall_timeout_s=20.0, cpu_s=1).run(bibtex_job(bst=LOOP_BST))
    assert result.status is SandboxStatus.RESOURCE_LIMIT
    assert result.limit == "cpu"
    assert result.outputs == ()


def test_oversized_output_hits_fsize_and_is_discarded(make_runner: RunnerFactory) -> None:
    result = make_runner(wall_timeout_s=30.0, cpu_s=30).run(bibtex_job(bst=BIG_BST))
    assert result.status is SandboxStatus.RESOURCE_LIMIT
    assert result.limit == "fsize"
    assert result.reason == "bibtex hit the fsize resource limit"
    assert result.outputs == ()


def test_bibtex_error_exit_is_error_with_output_kept(make_runner: RunnerFactory) -> None:
    broken = BIB + b"@article{broken, author = {X}, title = {Y} journal = {Z}, year = {2000}}\n"
    result = make_runner().run(bibtex_job(bib=broken))
    assert result.status is SandboxStatus.ERROR
    assert result.exit_code == 2
    assert result.output("job.bbl") is not None
    assert b"doe2020" in (result.output("job.bbl") or b"")


def test_reference_aux_and_bib_are_unchanged() -> None:
    assert AUX.endswith(b"\\bibdata{refs}\n") and BIB.startswith(b"@article{doe2020,")
