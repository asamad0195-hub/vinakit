<#
    vinakit installer for Windows.

        powershell -ExecutionPolicy Bypass -File install.ps1

    Installs Miniforge if no working conda is present, builds the `vinakit`
    environment from environment.yml, installs AutoDock Vina, installs
    vinakit itself, and runs the environment check.

    The script never calls `conda activate`. That is the single most common
    way this install goes wrong: on a conda that has not been wired into the
    shell, activation fails with one line that scrolls past, and every
    command after it silently runs against whatever `python` is on PATH --
    producing a second installation in another interpreter that then reports
    missing dependencies which are, in fact, installed. Here every step runs
    through an absolute path into the environment, so there is no shell
    state to get wrong and nothing to forget.

    Safe to re-run: an existing environment is updated rather than rebuilt.
#>

[CmdletBinding()]
param(
    [string]$Name = "vinakit",
    [string]$EnvFile = "",
    [string]$Extras = "app,analysis",
    [switch]$SkipVina,
    [switch]$NoShortcut,
    [switch]$Yes,
    [switch]$Help
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $MyInvocation.MyCommand.Path

function Write-Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Write-Info($text) { Write-Host "  $text" }
function Write-Warn($text) { Write-Host "  ! $text" -ForegroundColor Yellow }
function Stop-Install($text) {
    Write-Host "`nInstall stopped: $text" -ForegroundColor Red
    exit 1
}

if ($Help) {
    @"
Usage: powershell -ExecutionPolicy Bypass -File install.ps1 [options]

  -Name NAME        environment name (default: vinakit)
  -EnvFile PATH     conda environment file (default: .\environment.yml)
  -Extras LIST      pip extras to install (default: app,analysis)
                    use -Extras "" for the bare command-line tool
  -SkipVina         do not install AutoDock Vina
  -NoShortcut       do not add the app to the Start Menu or desktop
  -Yes              do not prompt; install Miniforge if it is missing
  -Help             this message

Everything is installed inside the conda environment. Nothing is written
outside it except Miniforge, which goes to %USERPROFILE%\miniforge3 if it
is needed and you agree to it.
"@ | Write-Host
    exit 0
}

function Confirm-Step($question) {
    if ($Yes) { return $true }
    $reply = Read-Host "  $question [y/N]"
    return $reply -match '^[Yy]'
}

# A tool on PATH is not necessarily a tool that runs: a conda install that
# was moved or half-removed leaves executables behind that Get-Command is
# perfectly happy with. Running it is the only check that means anything.
function Test-Works($exe) {
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { return $false }
    try {
        & $exe --version *> $null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

# --- 0. where are we -----------------------------------------------------

Write-Host "vinakit installer" -ForegroundColor White
$arch = $env:PROCESSOR_ARCHITECTURE
Write-Info "Windows $arch"
Write-Info "repository: $Repo"

if (-not $EnvFile) { $EnvFile = Join-Path $Repo "environment.yml" }
if (-not (Test-Path $EnvFile)) {
    Stop-Install "environment file not found: $EnvFile"
}

# --- 1. a working conda --------------------------------------------------

Write-Step "Looking for conda"

$conda = $null
foreach ($candidate in @("mamba", "conda")) {
    if (Test-Works $candidate) {
        $conda = (Get-Command $candidate).Source
        Write-Info "found $candidate"
        break
    }
    if (Get-Command $candidate -ErrorAction SilentlyContinue) {
        Write-Warn "$candidate is on PATH but does not run; ignoring it"
    }
}

if (-not $conda) {
    # A conda that was never wired into the shell is invisible to PATH but
    # works perfectly well when called by its full path.
    $guesses = @(
        "$env:USERPROFILE\miniforge3\Scripts\conda.exe",
        "$env:USERPROFILE\miniconda3\Scripts\conda.exe",
        "$env:USERPROFILE\anaconda3\Scripts\conda.exe",
        "$env:LOCALAPPDATA\miniforge3\Scripts\conda.exe",
        "C:\ProgramData\miniforge3\Scripts\conda.exe"
    )
    foreach ($guess in $guesses) {
        if (Test-Path $guess) {
            & $guess --version *> $null
            if ($LASTEXITCODE -eq 0) {
                $conda = $guess
                Write-Info "found an unactivated conda at $conda"
                break
            }
        }
    }
}

if (-not $conda) {
    Write-Info "no working conda found."
    Write-Info "Miniforge is the smallest one, and it defaults to conda-forge,"
    Write-Info "which is the only channel carrying this whole stack as binaries."
    $target = "$env:USERPROFILE\miniforge3"
    if (-not (Confirm-Step "Install Miniforge to ${target}?")) {
        Stop-Install "conda is required. Install Miniforge yourself and re-run: https://github.com/conda-forge/miniforge"
    }

    # Miniforge publishes an x86_64 installer only. On an ARM64 machine
    # that is also the one to use: RDKit has no win_arm64 wheel and
    # conda-forge's win-arm64 channel carries neither RDKit nor Open Babel,
    # so an ARM64-native Python cannot install this stack at all. Windows'
    # x64 emulation is current strategy, not a transition measure, so
    # unlike the Rosetta case there is no deadline on it.
    $url = "https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Windows-x86_64.exe"
    $installer = Join-Path $env:TEMP "Miniforge3-Windows-x86_64.exe"
    Write-Info "downloading $url"
    try {
        Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
    } catch {
        Stop-Install "could not download Miniforge. Install it by hand from https://github.com/conda-forge/miniforge"
    }
    Write-Info "installing (this takes a minute)"
    $proc = Start-Process -FilePath $installer `
        -ArgumentList "/S", "/InstallationType=JustMe", "/AddToPath=0", "/D=$target" `
        -Wait -PassThru
    Remove-Item $installer -ErrorAction SilentlyContinue
    $conda = "$target\Scripts\conda.exe"
    if (-not (Test-Path $conda)) {
        Stop-Install "Miniforge installer finished (code $($proc.ExitCode)) but $conda is missing"
    }
    Write-Info "installed to $target"
    Write-Warn "your shell does not know about it yet; this script does not need it to."
}

# Where an environment of this name actually lives.
#
# Not "$(conda info --base)\envs\$Name": envs_dirs in .condarc moves
# environments elsewhere, and then that guess names a directory that is
# never created. Asking conda is the only answer that holds. The name is
# in the first column and the path in the last; the active environment
# carries a `*` between them.
function Get-EnvPrefix($wanted) {
    foreach ($line in (& $conda env list)) {
        if ($line -match '^\s*#') { continue }
        $parts = @($line -split '\s+' | Where-Object { $_ -ne '' -and $_ -ne '*' })
        if ($parts.Count -ge 2 -and $parts[0] -eq $wanted) { return $parts[-1] }
    }
    return $null
}

# --- 2. the environment --------------------------------------------------

$prefix = Get-EnvPrefix $Name

if ($prefix -and (Test-Path $prefix)) {
    Write-Step "Updating the '$Name' environment"
    Write-Info $prefix
    # No --prune. It would remove anything not named in environment.yml,
    # which on a second run means everything the user installed into this
    # environment themselves. Re-running an installer should not be able to
    # take packages away.
    & $conda env update -n $Name -f $EnvFile
} else {
    Write-Step "Creating the '$Name' environment"
    Write-Info "this is the slow part -- several minutes, mostly solving"
    & $conda env create -n $Name -f $EnvFile
    if ($LASTEXITCODE -ne 0) { Stop-Install "conda could not build the environment" }
    $prefix = Get-EnvPrefix $Name
    if (-not $prefix) { Stop-Install "conda reported no environment named '$Name' after creating it" }
}
if ($LASTEXITCODE -ne 0) { Stop-Install "conda could not build the environment" }

$py = Join-Path $prefix "python.exe"
if (-not (Test-Path $py)) { Stop-Install "the environment was created but $py is missing" }

# Prove the interpreter is the one we think it is before installing into
# it. Everything downstream runs through $py, so if this holds, nothing can
# land in the wrong place.
$actual = (& $py -c "import sys; print(sys.executable)").Trim()
if (-not $actual.ToLower().StartsWith($prefix.ToLower())) {
    Stop-Install "python in the environment reports a different path: $actual"
}
$version = (& $py -c "import platform; print(platform.python_version())").Trim()
Write-Info "python $version at $actual"

# --- 3. AutoDock Vina ----------------------------------------------------

if ($SkipVina) {
    Write-Step "Skipping AutoDock Vina (-SkipVina)"
} else {
    Write-Step "Installing AutoDock Vina"
    # conda-forge's vina package has no Windows build, which is exactly why
    # it is not listed in environment.yml: putting it there would work on
    # macOS and Linux and fail here with an opaque solver error. The helper
    # fetches the official release binary and puts it beside the
    # interpreter, which is where the app looks.
    & $py (Join-Path $Repo "packaging\install_vina.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "AutoDock Vina was not installed. Everything else works;"
        Write-Warn "docking itself will not run until it is present."
    }
}

# --- 4. vinakit itself ---------------------------------------------------

Write-Step "Installing vinakit"
# conda first, pip second, always. conda does not track pip-installed
# packages, so a conda solve running afterwards can overwrite or orphan
# them, and that surfaces much later as an import error rather than here.
if ($Extras) {
    & $py -m pip install -e "$Repo[$Extras]"
} else {
    & $py -m pip install -e $Repo
}
if ($LASTEXITCODE -ne 0) { Stop-Install "pip could not install vinakit" }

# --- 5. a way to start it ------------------------------------------------

# Without this the app can only be started by remembering a command inside
# an activated environment, which is the part people forget. The shortcut
# runs the entry point by absolute path, so nothing has to be activated.
if (-not $NoShortcut -and $Extras) {
    Write-Step "Adding it to the Start Menu"
    & $py -m vinakit shortcut
}

# --- 6. check ------------------------------------------------------------

Write-Step "Checking the environment"
& $py -m vinakit doctor
$doctorStatus = $LASTEXITCODE

Write-Host "`nDone." -ForegroundColor Green
Write-Host ""
Write-Host "  Start the app:      $py -m vinakit app"
Write-Host "  Command line:       $py -m vinakit --help"
Write-Host "  Check for updates:  $py -m vinakit update"
Write-Host ""
Write-Host "  From any shell, without activating:"
Write-Host "      conda.bat run -n $Name vinakit app"
Write-Host ""
Write-Host "  'conda activate $Name' also works, but only once conda has been"
Write-Host "  wired into your shell AND PowerShell's execution policy permits"
Write-Host "  conda's hook script. Where it does not, activation fails quietly"
Write-Host "  and plain 'python' falls through to whichever Python is on PATH,"
Write-Host "  which is the mix-up this installer exists to avoid."
Write-Host "  'conda.bat run' is not affected by execution policy."
Write-Host ""

if ($doctorStatus -ne 0) {
    Write-Warn "doctor reported problems above. The app will still start; it says"
    Write-Warn "which backends are missing and what each one would have been used for."
}
