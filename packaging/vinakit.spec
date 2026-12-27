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
# Vina IS bundled, when the build machine has it.
#
# This spec used to leave it out, on the grounds that it is a separate
# executable that the toolkit finds on PATH. For a bundle that reasoning
# is backwards: the bundle exists so that somebody with no Python and no
# install can run the app, and they therefore have no step at which to put
# anything on PATH. A bundle without Vina opens, prepares a receptor,
# prepares ligands and then cannot dock, which is the one thing it was
# handed over to do.
#
# AutoDock Vina is Apache-2.0, so redistribution is allowed with the
# licence carried alongside; the build copies it in next to the executable
# and `deps.find_vina` looks there before PATH.

import os
import shutil as _shutil
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

project_root = Path(SPECPATH).parent

datas = []
binaries = []
hiddenimports = []

# Packages that need everything: submodules, data files and shared objects.
for package in ("rdkit", "MDAnalysis", "prolif", "meeko", "gemmi", "matplotlib"):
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
    "vinakit.alphafold",
    "vinakit.config",
    "vinakit.convert",
    "vinakit.defaults",
    "vinakit.deps",
    "vinakit.export",
    "vinakit.figures",
    "vinakit.interpreters",
    "vinakit.logging_setup",
    "vinakit.modeller_bridge",
    "vinakit.pdbio",
    "vinakit.prompts",
    "vinakit.pubchem",
    # matplotlib picks its backend from a string at runtime, so none of
    # these is a visible import. Agg draws the raster figures; the other
    # three are what the vector export formats go through.
    "matplotlib.backends.backend_agg",
    "matplotlib.backends.backend_pdf",
    "matplotlib.backends.backend_svg",
    "matplotlib.backends.backend_ps",
]

try:
    datas += collect_data_files("dimorphite_dl")
    hiddenimports += collect_submodules("dimorphite_dl")
except Exception:
    pass

# Open Babel, bundled whole.
#
# Open Babel finds its 127 format and forcefield plugins, and its data
# tables, by scanning directories at runtime. PyInstaller collects the
# Python extension module and nothing else, which produces the worst
# possible outcome: `import openbabel` succeeds and then every conversion
# fails with "Unable to find OpenBabel plugins".
#
# The trees live in one of two places, depending on how Open Babel was
# installed:
#
#   * openbabel-wheel keeps a complete installation inside the Python
#     package, so lib/, share/ and bin/ sit next to openbabel/__init__.py;
#   * conda-forge's `openbabel` -- what environment.yml installs, and so
#     what every supported platform actually uses -- puts them in the
#     environment prefix instead: <prefix>/lib and <prefix>/share on macOS
#     and Linux, <prefix>/Library/lib and <prefix>/Library/bin on Windows.
#
# Looking only inside the Python package found nothing on a conda install
# and bundled no plugins at all, silently, because the trees it wanted were
# simply absent. Both layouts are searched now.
#
# The plugins and the command-line tools go in as *binaries*, not data, so
# that PyInstaller follows each one's shared-library imports and collects
# what they need; obabel and obrms are run as subprocesses for conversions
# and for symmetry-aware RMSD. The runtime hook points BABEL_LIBDIR and
# BABEL_DATADIR at the copies and puts bin/ on PATH.
def _openbabel_root():
    """Where Open Babel's lib/share/bin trees live, wheel or conda."""
    roots = []
    try:
        import openbabel as _openbabel

        roots.append(Path(_openbabel.__file__).parent)
    except Exception as exc:
        print(f"[vinakit.spec] openbabel is not importable: {exc}")
    prefix = Path(sys.prefix)
    roots.append(prefix / "Library")  # conda on Windows
    roots.append(prefix)  # conda on macOS and Linux
    for root in roots:
        if (root / "lib" / "openbabel").is_dir():
            return root
    return None


_ob_root = _openbabel_root()
if _ob_root is None:
    print(
        "[vinakit.spec] WARNING: found no Open Babel plugin directory in the "
        "Python package or the environment prefix, so the frozen app will "
        "need an Open Babel installation on PATH."
    )
else:
    print(f"[vinakit.spec] Open Babel found under {_ob_root}")

    # Plugins: lib/openbabel/<version>/*.so|.dll|.obf
    for _version_dir in sorted((_ob_root / "lib" / "openbabel").glob("*")):
        if not _version_dir.is_dir():
            continue
        _plugins = [p for p in _version_dir.iterdir() if p.is_file()]
        for _plugin in _plugins:
            binaries.append(
                (str(_plugin), f"openbabel/lib/openbabel/{_version_dir.name}")
            )
        print(
            f"[vinakit.spec]   {len(_plugins)} plugins from "
            f"lib/openbabel/{_version_dir.name}"
        )

    # Data tables: share/openbabel/<version>/
    _ob_share = _ob_root / "share" / "openbabel"
    if _ob_share.is_dir():
        for _version_dir in sorted(_ob_share.glob("*")):
            if _version_dir.is_dir():
                datas.append(
                    (str(_version_dir), f"openbabel/share/openbabel/{_version_dir.name}")
                )
                print(f"[vinakit.spec]   data tables from share/openbabel/{_version_dir.name}")
    else:
        print(
            "[vinakit.spec] WARNING: no share/openbabel data tables beside the "
            "plugins; element and atom-type tables will be missing."
        )

    # The command-line tools.
    _ob_bin = _ob_root / "bin"
    _found_tools = []
    for _tool in ("obabel", "obrms"):
        for _name in ((_tool + ".exe", _tool) if os.name == "nt" else (_tool,)):
            _path = _ob_bin / _name
            if _path.is_file():
                binaries.append((str(_path), "openbabel/bin"))
                _found_tools.append(_name)
                break
    if _found_tools:
        print(f"[vinakit.spec]   tools: {', '.join(_found_tools)}")
    else:
        print(
            "[vinakit.spec] WARNING: neither obabel nor obrms was found in "
            f"{_ob_bin}; conversions that shell out and the symmetry-aware "
            "RMSD cross-check will be unavailable in the bundle."
        )

# AutoDock Vina, copied in beside the executable.

_vina = _shutil.which("vina")
if _vina:
    binaries.append((_vina, "."))
    # Apache-2.0 requires the licence to travel with the binary. Look for
    # one near it; if the build machine has none, say so loudly rather than
    # shipping the binary bare.
    # A binary downloaded from the project's GitHub releases arrives on its
    # own, and conda's package keeps its licence somewhere different again,
    # so the repository carries a copy as the last resort. One of these
    # always exists, and a build that found none would be undistributable.
    _vina_dir = Path(_vina).resolve().parent
    _licence = None
    for _candidate in (
        _vina_dir / "LICENSE",
        _vina_dir.parent / "LICENSE",
        _vina_dir.parent / "share" / "vina" / "LICENSE",
        _vina_dir.parent / "info" / "LICENSE.txt",
        project_root / "licences" / "autodock-vina" / "LICENSE",
    ):
        if _candidate.is_file():
            _licence = _candidate
            break
    if _licence:
        datas.append((str(_licence), "licences/autodock-vina"))
        print(f"[vinakit.spec] vina licence from {_licence}")
        _notice = project_root / "licences" / "autodock-vina" / "NOTICE.txt"
        if _notice.is_file():
            datas.append((str(_notice), "licences/autodock-vina"))
    else:
        raise SystemExit(
            "[vinakit.spec] bundling vina from "
            f"{_vina} but found no LICENSE anywhere, not even the copy this "
            "repository carries at licences/autodock-vina/LICENSE. AutoDock "
            "Vina is Apache-2.0 and the licence has to travel with the "
            "binary, so this build is refused rather than shipped bare."
        )
else:
    print(
        "[vinakit.spec] WARNING: no vina on PATH, so this bundle will not "
        "be able to dock. Install it first: see packaging/install_vina.py."
    )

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
    # matplotlib is NOT excluded, though it is large. Every figure on the
    # analysis page -- the multi-panel journal figures, the interaction
    # heatmap, the per-residue plots -- is drawn with it, so a bundle built
    # without it opens fine and then fails on the one page people build
    # bundles to hand over.
    excludes=["tkinter", "IPython", "pytest", "notebook"],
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
