#!/usr/bin/env bash
#
# vinakit installer for macOS and Linux.
#
#     ./install.sh
#
# Installs Miniforge if no working conda is present, builds the `vinakit`
# environment from environment.yml, installs AutoDock Vina by whichever
# route is correct for this machine, installs vinakit itself, and runs the
# environment check.
#
# The script never calls `conda activate`. That is the single most common
# way this install goes wrong: on a conda that has not been wired into the
# shell, `conda activate` fails with one line that scrolls past, and every
# command after it silently runs against whatever `python` is on PATH --
# producing a second installation in another interpreter that then reports
# missing dependencies which are, in fact, installed. Here every step is
# run through an absolute path into the environment, so there is no shell
# state to get wrong and nothing to forget.
#
# Safe to re-run: an existing environment is updated rather than rebuilt.

set -euo pipefail

ENV_NAME="vinakit"
ENV_FILE=""
EXTRAS="app,analysis"
ASSUME_YES=0
SKIP_VINA=0
ALLOW_ROSETTA=0
MAKE_SHORTCUT=1

REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# --- small helpers -------------------------------------------------------

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
info() { printf '  %s\n' "$*"; }
warn() { printf '\033[33m  ! %s\033[0m\n' "$*" >&2; }
die() { printf '\033[31m\nInstall stopped: %s\033[0m\n' "$*" >&2; exit 1; }

step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

usage() {
    cat <<'EOF'
Usage: ./install.sh [options]

  --name NAME         environment name (default: vinakit)
  --env-file PATH     conda environment file (default: ./environment.yml)
  --extras LIST       pip extras to install (default: app,analysis)
                      use --extras "" for the bare command-line tool
  --skip-vina         do not install AutoDock Vina
  --allow-rosetta     on Apple silicon, accept the x86_64 Vina binary
  --no-shortcut       do not add the app to the application list or desktop
  -y, --yes           do not prompt; install Miniforge if it is missing
  -h, --help          this message

Everything is installed inside the conda environment. Nothing is written
outside it except Miniforge, which goes to ~/miniforge3 if it is needed
and you agree to it, and the launcher, which goes in the application list
and on the desktop unless you pass --no-shortcut.
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --name) ENV_NAME="${2:-}"; shift 2 ;;
        --env-file) ENV_FILE="${2:-}"; shift 2 ;;
        --extras) EXTRAS="${2:-}"; shift 2 ;;
        --skip-vina) SKIP_VINA=1; shift ;;
        --allow-rosetta) ALLOW_ROSETTA=1; shift ;;
        --no-shortcut) MAKE_SHORTCUT=0; shift ;;
        -y|--yes) ASSUME_YES=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown option: $1  (try --help)" ;;
    esac
done

ask() {
    # ask "question" -> 0 for yes
    [ "$ASSUME_YES" = "1" ] && return 0
    [ -t 0 ] || die "$1 -- no terminal to ask on; re-run with --yes"
    printf '  %s [y/N] ' "$1"
    read -r reply
    case "$reply" in [Yy]*) return 0 ;; *) return 1 ;; esac
}

# A tool that is on PATH is not necessarily a tool that runs. A conda
# install moved or half-removed leaves executables and broken symlinks
# behind, and `command -v` is happy with those; running it is the only
# check that means anything.
works() {
    command -v "$1" >/dev/null 2>&1 || return 1
    "$1" --version >/dev/null 2>&1 || return 1
    return 0
}

# --- 0. where are we -----------------------------------------------------

KERNEL="$(uname -s)"
ARCH="$(uname -m)"

case "$KERNEL" in
    Darwin|Linux) ;;
    *) die "this script covers macOS and Linux. On Windows run: powershell -ExecutionPolicy Bypass -File install.ps1" ;;
esac

[ -n "$ENV_FILE" ] || ENV_FILE="$REPO/environment.yml"
[ -f "$ENV_FILE" ] || die "environment file not found: $ENV_FILE"

bold "vinakit installer"
info "$KERNEL $ARCH"
info "repository: $REPO"

# --- 1. a working conda --------------------------------------------------

step "Looking for conda"

CONDA=""
for candidate in mamba conda; do
    if works "$candidate"; then
        CONDA="$candidate"
        info "found $candidate -- $("$candidate" --version 2>&1 | head -1)"
        break
    fi
    if command -v "$candidate" >/dev/null 2>&1; then
        warn "$candidate is on PATH but does not run; ignoring it"
    fi
done

if [ -z "$CONDA" ]; then
    # Look in the usual places before concluding there is none: a conda
    # that was never wired into the shell is invisible to PATH but works
    # perfectly well when called by its full path.
    for guess in "$HOME/miniforge3" "$HOME/miniconda3" "$HOME/anaconda3" \
                 "/opt/homebrew/Caskroom/miniforge/base" "/opt/miniforge3" "/opt/conda"; do
        if [ -x "$guess/bin/conda" ] && "$guess/bin/conda" --version >/dev/null 2>&1; then
            CONDA="$guess/bin/conda"
            info "found an unactivated conda at $CONDA"
            break
        fi
    done
fi

if [ -z "$CONDA" ]; then
    info "no working conda found."
    info "Miniforge is the smallest one, and it defaults to conda-forge,"
    info "which is the only channel carrying this whole stack as binaries."
    if ! ask "Install Miniforge to $HOME/miniforge3?"; then
        die "conda is required. Install Miniforge yourself and re-run:
       https://github.com/conda-forge/miniforge"
    fi
    command -v curl >/dev/null 2>&1 || die "curl is needed to download Miniforge"

    url="https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-${KERNEL}-${ARCH}.sh"
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    info "downloading $url"
    curl -fL --progress-bar -o "$tmp/miniforge.sh" "$url" \
        || die "could not download Miniforge for ${KERNEL}-${ARCH}. Install it by hand from https://github.com/conda-forge/miniforge"
    info "installing (this takes a minute)"
    bash "$tmp/miniforge.sh" -b -p "$HOME/miniforge3" >/dev/null
    CONDA="$HOME/miniforge3/bin/conda"
    [ -x "$CONDA" ] || die "Miniforge installed but $CONDA is missing"
    info "installed to $HOME/miniforge3"
    warn "your shell does not know about it yet. To use conda directly later:"
    warn "    $HOME/miniforge3/bin/conda init \"\$(basename \"\$SHELL\")\""
    warn "This script does not need that; it calls conda by its full path."
fi

# Where an environment of this name actually lives.
#
# Not "$(conda info --base)/envs/$NAME": `envs_dirs` in ~/.condarc moves
# environments elsewhere, and then that guess names a directory that is
# never created. Asking conda is the only answer that holds. The name is
# in the first column and the path in the last; the active environment
# carries a `*` between them.
env_prefix() {
    "$CONDA" env list 2>/dev/null | awk -v want="$1" '
        /^#/ { next }
        $1 == want { print $NF }
    ' | head -1
}

# --- 2. the environment --------------------------------------------------

PREFIX="$(env_prefix "$ENV_NAME")"

if [ -n "$PREFIX" ] && [ -d "$PREFIX" ]; then
    step "Updating the '$ENV_NAME' environment"
    info "$PREFIX"
    # No --prune. It would remove anything not named in environment.yml,
    # which on a second run means everything the user installed into this
    # environment themselves. Re-running an installer should not be able to
    # take packages away.
    "$CONDA" env update -n "$ENV_NAME" -f "$ENV_FILE"
else
    step "Creating the '$ENV_NAME' environment"
    info "this is the slow part -- several minutes, mostly solving"
    "$CONDA" env create -n "$ENV_NAME" -f "$ENV_FILE"
    PREFIX="$(env_prefix "$ENV_NAME")"
    [ -n "$PREFIX" ] || die "conda reported no environment named '$ENV_NAME' after creating it"
fi

PY="$PREFIX/bin/python"
[ -x "$PY" ] || die "the environment was created but $PY is missing"

# Prove the interpreter is the one we think it is before installing into
# it. Everything downstream is run through $PY, so if this holds, nothing
# can land in the wrong place.
actual="$("$PY" -c 'import sys; print(sys.executable)')"
case "$actual" in
    "$PREFIX"/*) ;;
    *) die "python in the environment reports a different path: $actual" ;;
esac
info "python $("$PY" -c 'import platform; print(platform.python_version())') at $actual"

# --- 3. AutoDock Vina ----------------------------------------------------

if [ "$SKIP_VINA" = "1" ]; then
    step "Skipping AutoDock Vina (--skip-vina)"
elif [ -x "$PREFIX/bin/vina" ]; then
    step "AutoDock Vina"
    info "already installed: $("$PREFIX/bin/vina" --version 2>&1 | head -1)"
else
    step "Installing AutoDock Vina"
    # conda-forge before conda, deliberately: its package ships the
    # executable and the Python bindings together and is built natively
    # for osx-arm64. The project's own macOS release is x86_64 only, so on
    # Apple silicon it runs under Rosetta 2 -- an install that works today
    # and breaks when Apple retires general-purpose translation.
    if "$CONDA" install -y -n "$ENV_NAME" -c conda-forge vina; then
        info "installed from conda-forge"
    else
        warn "conda-forge's vina would not install here."
        if [ "$KERNEL" = "Darwin" ] && [ "$ARCH" = "arm64" ] && [ "$ALLOW_ROSETTA" != "1" ]; then
            warn "not falling back to the x86_64 release binary on Apple silicon:"
            warn "it needs Rosetta 2, which Apple retires for general use in macOS 28."
            warn "Pass --allow-rosetta if you want it anyway."
        else
            info "falling back to the official release binary"
            args=""
            [ "$ALLOW_ROSETTA" = "1" ] && args="--allow-rosetta"
            "$PY" "$REPO/packaging/install_vina.py" $args || warn "that did not work either"
        fi
    fi
fi

# --- 4. vinakit itself ---------------------------------------------------

step "Installing vinakit"
# conda first, pip second, always. conda does not track pip-installed
# packages, so a conda solve that runs afterwards can overwrite or orphan
# them, and that shows up much later as an import error rather than here.
if [ -n "$EXTRAS" ]; then
    "$PY" -m pip install -e "$REPO[$EXTRAS]"
else
    "$PY" -m pip install -e "$REPO"
fi

# --- 5. a way to start it ------------------------------------------------

# Without this the app can only be started by remembering a command inside
# an activated environment, which is the part people forget. The launcher
# runs the entry point by absolute path, so nothing has to be activated.
if [ "$MAKE_SHORTCUT" -eq 1 ] && [ -n "$EXTRAS" ]; then
    step "Adding it to the application list"
    set +e
    "$PY" -m vinakit shortcut
    set -e
fi

# --- 6. check ------------------------------------------------------------

step "Checking the environment"
set +e
"$PY" -m vinakit doctor
doctor_status=$?
set -e

cat <<EOF

$(bold "Done.")

  Start the app:      $PY -m vinakit app
  Command line:       $PY -m vinakit --help
  Check for updates:  $PY -m vinakit update

  Or, once conda is wired into your shell:
      conda activate $ENV_NAME
      vinakit app

EOF

if [ $doctor_status -ne 0 ]; then
    warn "doctor reported problems above. The app will still start; it says"
    warn "which backends are missing and what each one would have been used for."
fi
