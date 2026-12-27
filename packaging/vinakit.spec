# PyInstaller spec for the vinakit desktop app.
#
#     pip install pyinstaller
#     pyinstaller packaging/vinakit.spec
#
# Read this before relying on it
# ------------------------------
#
# A frozen bundle is the convenient way to hand the app to someone who does
# not have a Python environment, and it is the fragile way to install a
# scientific Python stack. RDKit, MDAnalysis and ProLIF all load data files
# and submodules at runtime by name, which static analysis cannot see; each
# needs collecting explicitly, and a version bump can add another. The
# conda install in environment.yml is the supported path and the one to use
# when a bundle misbehaves.
#
# What this spec handles, because each broke a build:
#
#   * RDKit ships its data directory (atom type tables, the SA_Score
#     contrib model, the PAINS/BRENK filter catalogues) outside the Python
#     package tree. Without it, descriptors still compute but structural
#     alerts silently return nothing.
#   * MDAnalysis and ProLIF resolve analysis classes by string name through
#     entry points, so their submodules are never imported statically.
#   * uvicorn loads its protocol implementations by name from config
#     strings, so none of them is a visible import.
#   * The built interface under vinakit/app/static must be included as data;
#     without it the window opens on the placeholder page.
#
# Architecture: a bundle is built for the machine that builds it. There is
# no cross-building here and no universal2 target, so macOS needs a build
# on each architecture, and Windows needs an x64 build -- which is also the
# right one for ARM64 Windows, where the whole stack runs under x64
# emulation because RDKit has no ARM64 Windows wheel. Do not try to build
# this on an ARM64 Windows Python: the dependencies will not install.
#
# Vina itself is deliberately NOT bundled. It is a separate executable with
# its own licence, and the toolkit finds it on PATH; see
# packaging/install_vina.py.

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

project_root = Path(SPECPATH).parent

datas = []
binaries = []
hiddenimports = []

# Packages that need everything: submodules, data files and shared objects.
for package in ("rdkit", "MDAnalysis", "prolif", "meeko", "gemmi"):
    try:
        package_datas, package_binaries, package_hidden = collect_all(package)
    except Exception as exc:  # a package that is not installed is optional
        print(f"[vinakit.spec] skipping {package}: {exc}")
        continue
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

# Loaded by name from configuration rather than imported.
hiddenimports += collect_submodules("uvicorn")
hiddenimports += [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "fastapi",
    "multipart",
    # The app launches pipeline stages as `python -m vinakit`, so every
    # pipeline module has to be present even though nothing imports them
    # from the GUI entry point.
    "vinakit.cli",
    "vinakit.pipeline",
    "vinakit.receptor",
    "vinakit.ligprep",
    "vinakit.docking",
    "vinakit.gridbox",
    "vinakit.interactions",
    "vinakit.validate",
    "vinakit.report",
    "vinakit.admet",
    "vinakit.poses",
    "vinakit.variants",
    "vinakit.hostinfo",
    "vinakit.depict",
]

try:
    datas += collect_data_files("dimorphite_dl")
    hiddenimports += collect_submodules("dimorphite_dl")
except Exception:
    pass

# Open Babel, bundled whole.
#
# The `openbabel-wheel` distribution carries a complete Open Babel 3.1
# installation inside the Python package: the shared libraries, the 127
# format and forcefield plugins, the data tables, and the command-line
# tools. PyInstaller collects the Python extension module and nothing else,
# which produces the worst possible outcome: `import openbabel` succeeds and
# then every conversion fails with "Unable to find OpenBabel plugins",
# because the plugins are loaded by scanning a directory at runtime.
#
# Copying the lib/, share/ and bin/ trees verbatim keeps that layout intact.
# The executables locate libopenbabel through an RPATH of $ORIGIN/../lib, so
# bin/ and lib/ have to stay siblings; the runtime hook points BABEL_LIBDIR
# and BABEL_DATADIR at the copies and puts bin/ on PATH. The result is that
# a frozen bundle carries its own Open Babel and does not ask the person to
# install one, which matters most on Windows where there is no package
# manager to install it from.
try:
    import openbabel as _openbabel

    _ob_root = Path(_openbabel.__file__).parent
    for _subdir in ("lib", "share", "bin"):
        _source = _ob_root / _subdir
        if _source.is_dir():
            datas.append((str(_source), f"openbabel/{_subdir}"))
    if not (_ob_root / "lib" / "openbabel").is_dir():
        print(
            "[vinakit.spec] WARNING: the installed openbabel has no bundled "
            "plugin directory, so the frozen app will need an Open Babel "
            "installation on PATH."
        )
except Exception as exc:
    print(f"[vinakit.spec] Open Babel not bundled: {exc}")

# The built user interface.
static = project_root / "vinakit" / "app" / "static"
if (static / "index.html").exists():
    datas.append((str(static), "vinakit/app/static"))
else:
    print(
        "[vinakit.spec] WARNING: vinakit/app/static/index.html is missing. "
        "Run `npm install && npm run build` in frontend/ first, or the "
        "bundle will open on the placeholder page."
    )

analysis = Analysis(
    [str(project_root / "vinakit" / "app" / "launcher.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[str(project_root / "packaging" / "runtime_openbabel.py")],
    # Matplotlib and friends arrive as transitive dependencies and add
    # roughly 100 MB that nothing in this app draws with.
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "notebook"],
    noarchive=False,
)

pyz = PYZ(analysis.pure)

executable = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="vinakit",
    debug=False,
    strip=False,
    upx=False,  # UPX corrupts some RDKit shared objects
    console=False,
)

collection = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="vinakit",
)

if sys.platform == "darwin":
    app = BUNDLE(
        collection,
        name="vinakit.app",
        bundle_identifier="org.vinakit.app",
        info_plist={
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            # The app writes runs under the user's home directory and talks
            # only to the loopback interface; declaring no other
            # entitlements keeps Gatekeeper's prompt minimal.
            "NSHumanReadableCopyright": "vinakit",
        },
    )
