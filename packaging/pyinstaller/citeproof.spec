# PyInstaller build description of the standalone CiteProof program.
#
# Build it with packaging/pyinstaller/build.py, which also checks the environment and packs
# the result; see packaging/pyinstaller/README.md. CiteProof and its runtime dependencies must
# be installed (not in editable mode) in the Python environment that runs PyInstaller.
#
# The result is a folder ("onedir"): the program "citeproof" (citeproof.exe on Windows) next
# to an "_internal" folder with the bundled Python, the libraries and every data file. A folder
# starts faster than a single self-extracting file and lets the CSL renderer run the bundled
# interpreter as a sandboxed subprocess without unpacking anything first.
#
# Data files (rules, schemas, the CSL snapshot, templates, static assets, word lists, venue
# lists) are collected from the installed package and read at run time through
# importlib.resources, never from a source checkout.

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

HERE = Path(SPECPATH)  # noqa: F821 - provided by PyInstaller
NAME = "citeproof"

# Every module of the package: the command modules and plugins are imported by name.
hiddenimports = collect_submodules("citeproof")
# uvicorn picks its event loop, HTTP protocol and lifespan implementations by name.
hiddenimports += collect_submodules("uvicorn")
# The CSL renderer runs citeproc-py in a subprocess of the bundled interpreter; the worker
# imports these modules by name, so nothing in the main program refers to them.
hiddenimports += collect_submodules("citeproc")
hiddenimports += ["lxml.etree", "lxml.objectify"]

datas = []
# Templates, static assets and the data folder; Python sources are compiled into the archive.
datas += collect_data_files("citeproof", include_py_files=False)
# Libraries that read data files from their package folders at run time: citeproc-py (CSL
# schema, default locales), anyascii (transliteration tables), latexcodec (LaTeX symbol table),
# pdfminer.six (character maps) and pypdfium2 (version records of the bundled PDFium).
for package in ("citeproc", "anyascii", "latexcodec", "pdfminer", "pypdfium2", "pypdfium2_raw"):
    datas += collect_data_files(package, include_py_files=False)
# Distribution metadata of CiteProof and of everything it needs: versions recorded in the run
# manifest are read with importlib.metadata, and plugins are found through entry points.
datas += copy_metadata("citeproof", recursive=True)

# Never bundled: GUI toolkits and test frameworks are not used by CiteProof.
excludes = ["tkinter", "_tkinter", "pytest", "IPython", "matplotlib", "PyQt5", "PyQt6", "PySide6"]

a = Analysis(  # noqa: F821
    [str(HERE / "entry.py")],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # a console program: the window shows the address and how to stop CiteProof
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=os.environ.get("CITEPROOF_TARGET_ARCH") or None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=NAME,
)
