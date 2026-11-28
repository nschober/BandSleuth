#!/usr/bin/env bash
# Install BandSleuth and its source-built SDR dependencies on Debian-family hosts.
set -euo pipefail
IFS=$'\n\t'

readonly SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
readonly USER_NAME="$(id -un)"
readonly USER_HOME="$(getent passwd "$USER_NAME" | awk -F: '{print $6}')"
readonly DEFAULT_PREFIX="$USER_HOME/.local/share/bandsleuth"
readonly BUILD_ROOT="/opt/bandsleuth-build/src"

PREFIX="$DEFAULT_PREFIX"
REBUILD=0
SKIP_SOURCES=0
NON_INTERACTIVE=0
GROUPS_CHANGED=0

RED=$'\033[0;31m'; GREEN=$'\033[0;32m'; YELLOW=$'\033[1;33m'; BLUE=$'\033[0;34m'; RESET=$'\033[0m'
info() { printf '%s[INFO]%s %s\n' "$BLUE" "$RESET" "$*"; }
success() { printf '%s[SUCCESS]%s %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '%s[WARNING]%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
die() { printf '%s[ERROR]%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
Usage: ./install.sh [--prefix PATH] [--rebuild-sources] [--skip-sources] [--non-interactive]

  --prefix PATH       Install application files here (default: ~/.local/share/bandsleuth)
  --rebuild-sources   Remove CMake build directories before compiling source dependencies
  --skip-sources      Do not compile HackRF or rtl_433; requires /usr/local binaries
  --non-interactive   Choose the first detected HackRF and do not prompt
EOF
}

while (($#)); do
    case "$1" in
        --prefix) (($# >= 2)) || die "--prefix needs a path"; PREFIX="$2"; shift 2 ;;
        --rebuild-sources) REBUILD=1; shift ;;
        --skip-sources) SKIP_SOURCES=1; shift ;;
        --non-interactive) NON_INTERACTIVE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "Unknown option: $1" ;;
    esac
done

(( EUID != 0 )) || die "Run this installer as the desktop user, not root. It uses sudo only for system changes."
[[ -n "$USER_HOME" && -d "$USER_HOME" ]] || die "Could not determine the home directory for $USER_NAME"
[[ -f "$SOURCE_DIR/gui.py" && -f "$SOURCE_DIR/classifier.toml" ]] || die "Run from the BandSleuth source directory"
command -v apt-get >/dev/null || die "This installer requires apt-get"
command -v sudo >/dev/null || die "sudo is required"

PREFIX="$(realpath -m "$PREFIX")"
[[ "$PREFIX" != "$SOURCE_DIR" ]] || die "--prefix must not be the source checkout"
[[ "$PREFIX" != "$USER_HOME" && "$PREFIX" != / ]] || die "--prefix must be an application subdirectory, not a home or root directory"
readonly APP_DIR="$PREFIX"
readonly VENV_DIR="$APP_DIR/.venv"
readonly CONFIG_DIR="${XDG_CONFIG_HOME:-$USER_HOME/.config}/rf-spectrum"
readonly CONFIG_FILE="$CONFIG_DIR/classifier.toml"
readonly DATA_DIR="$USER_HOME/BandSleuth"
readonly CAPTURE_DIR="$DATA_DIR/captures"
readonly LOCAL_BIN="$USER_HOME/.local/bin"
readonly APPLICATIONS_DIR="$USER_HOME/.local/share/applications"
readonly DESKTOP_DIR="$USER_HOME/Desktop"
readonly DESKTOP_FILE="$APPLICATIONS_DIR/BandSleuth.desktop"
readonly DESKTOP_COPY="$DESKTOP_DIR/BandSleuth.desktop"
readonly ICON_FILE="$APP_DIR/bandsleuth.svg"

sudo -v

ensure_writable_dir() {
    local directory="$1"
    if [[ ! -d "$directory" ]]; then
        mkdir -p "$directory" 2>/dev/null || sudo install -d -m 0755 -o "$USER_NAME" -g "$(id -gn)" "$directory"
    fi
    [[ -w "$directory" ]] || die "Not writable by $USER_NAME: $directory"
}

install_system_dependencies() {
    info "Installing compiler, USB, FFTW, Python, and Tk build dependencies"
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends \
        ca-certificates git rsync build-essential cmake pkg-config \
        libusb-1.0-0-dev libfftw3-dev librtlsdr-dev libssl-dev libcurl4-openssl-dev \
        python3 python3-dev python3-pip python3-venv python3-tk
}

sync_application() {
    info "Installing application files in $APP_DIR"
    ensure_writable_dir "$APP_DIR"
    rsync -a --delete --exclude '.git/' --exclude '.venv/' --exclude 'build/' \
        --exclude '__pycache__/' --exclude '*.pyc' --exclude '*.egg-info/' \
        "$SOURCE_DIR/" "$APP_DIR/"
}

update_or_clone() {
    local repository="$1" destination="$2"
    if [[ -d "$destination/.git" ]]; then
        info "Updating $(basename "$destination") source checkout"
        git -C "$destination" fetch --depth 1 origin
        git -C "$destination" pull --ff-only
    elif [[ -e "$destination" ]]; then
        die "Build directory exists but is not a Git checkout: $destination"
    else
        info "Cloning $repository"
        git clone --depth 1 "$repository" "$destination"
    fi
}

build_hackrf() {
    local source="$BUILD_ROOT/hackrf" build="$BUILD_ROOT/hackrf/host/build" rules
    update_or_clone https://github.com/greatscottgadgets/hackrf.git "$source"
    (( REBUILD )) && rm -rf -- "$build"
    info "Building HackRF host utilities and libhackrf from official source"
    cmake -S "$source/host" -B "$build" -DCMAKE_BUILD_TYPE=Release -DINSTALL_UDEV_RULES=ON
    cmake --build "$build" --parallel "$(nproc)"
    sudo cmake --install "$build"
    rules="$(find "$source/host" -type f -name 53-hackrf.rules -print -quit)"
    [[ -n "$rules" ]] || die "Official HackRF checkout lacks 53-hackrf.rules"
    sudo install -D -m 0644 "$rules" /etc/udev/rules.d/53-hackrf.rules
    sudo ldconfig
}

build_rtl_433() {
    local source="$BUILD_ROOT/rtl_433" build="$BUILD_ROOT/rtl_433/build"
    update_or_clone https://github.com/merbanan/rtl_433.git "$source"
    (( REBUILD )) && rm -rf -- "$build"
    info "Building rtl_433 with its standard decoders from official source"
    cmake -S "$source" -B "$build" -DCMAKE_BUILD_TYPE=Release -DENABLE_RTLSDR=ON -DBUILD_TESTING=OFF
    cmake --build "$build" --parallel "$(nproc)"
    sudo cmake --install "$build"
    sudo ldconfig
}

install_sources() {
    if (( SKIP_SOURCES )); then
        local binary
        for binary in hackrf_info hackrf_sweep hackrf_transfer rtl_433; do
            [[ -x "/usr/local/bin/$binary" ]] || die "--skip-sources requires /usr/local/bin/$binary"
        done
        info "Skipping source compilation"
        return
    fi
    ensure_writable_dir "$(dirname "$BUILD_ROOT")"
    ensure_writable_dir "$BUILD_ROOT"
    build_hackrf
    build_rtl_433
}

configure_hardware_access() {
    info "Configuring udev and group access for HackRF"
    sudo groupadd -f plugdev
    sudo groupadd -f dialout
    if ! id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx plugdev || ! id -nG "$USER_NAME" | tr ' ' '\n' | grep -qx dialout; then
        GROUPS_CHANGED=1
    fi
    sudo usermod -aG plugdev,dialout "$USER_NAME"
    sudo udevadm control --reload-rules
    sudo udevadm trigger
    local process
    for process in hackrf_sweep hackrf_transfer rtl_433; do
        if pgrep -x "$process" >/dev/null 2>&1; then
            warn "Stopping orphaned $process processes"
            sudo pkill -TERM -x "$process" || true
        fi
    done
}

create_python_environment() {
    info "Creating Python virtual environment at $VENV_DIR"
    python3 - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit("BandSleuth requires Python 3.11 or newer.")
PY
    python3 -m venv "$VENV_DIR"
    "$VENV_DIR/bin/python" -m pip install --upgrade pip setuptools wheel
    "$VENV_DIR/bin/python" -m pip install --requirement "$APP_DIR/requirements.txt"
    "$VENV_DIR/bin/python" -m pip install --no-deps --editable "$APP_DIR"
    "$VENV_DIR/bin/python" - <<'PY'
import numpy, tkinter, tomlkit
print(f"Python checks passed: numpy {numpy.__version__}; tomlkit {tomlkit.__version__}")
PY
}

create_user_data() {
    mkdir -p "$CONFIG_DIR" "$DATA_DIR" "$CAPTURE_DIR"
    if [[ ! -e "$CONFIG_FILE" ]]; then
        info "Initializing documented configuration at $CONFIG_FILE"
        install -m 0600 "$APP_DIR/classifier.toml" "$CONFIG_FILE"
    else
        info "Preserving existing configuration at $CONFIG_FILE"
    fi
}

write_launchers() {
    info "Installing BandSleuth icon, command wrappers, and desktop launchers"
    cat > "$ICON_FILE" <<'SVG'
<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128"><rect width="128" height="128" rx="20" fill="#101820"/><path d="M20 78C32 40 48 105 62 64S90 32 108 57" fill="none" stroke="#51e3c2" stroke-width="7" stroke-linecap="round"/><circle cx="24" cy="78" r="6" fill="#ffb000"/><circle cx="105" cy="56" r="6" fill="#ffb000"/><text x="64" y="115" text-anchor="middle" fill="#e8f2f0" font-family="sans-serif" font-size="15">BAND</text></svg>
SVG
    mkdir -p "$LOCAL_BIN" "$APPLICATIONS_DIR" "$DESKTOP_DIR"
    cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=BandSleuth
Comment=Receive-only SDR spectrum survey and signal inspection
Exec="$VENV_DIR/bin/python" "$APP_DIR/gui.py"
Path=$APP_DIR
Icon=$ICON_FILE
Terminal=false
Categories=AudioVideo;HamRadio;Utility;
Keywords=SDR;HackRF;RF;Spectrum;
EOF
    cat > "$LOCAL_BIN/bandsleuth" <<EOF
#!/usr/bin/env bash
exec "$VENV_DIR/bin/python" "$APP_DIR/gui.py" "\$@"
EOF
    chmod 0755 "$LOCAL_BIN/bandsleuth" "$DESKTOP_FILE"
    install -m 0755 "$DESKTOP_FILE" "$DESKTOP_COPY"
    command -v gio >/dev/null 2>&1 && gio set "$DESKTOP_COPY" metadata::trusted true 2>/dev/null || true
    sudo install -m 0755 "$LOCAL_BIN/bandsleuth" /usr/local/bin/bandsleuth
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPLICATIONS_DIR" || true
}

choose_hackrf() {
    local output choice
    local -a serials=()
    output="$(/usr/local/bin/hackrf_info 2>&1 || true)"
    mapfile -t serials < <(printf '%s\n' "$output" | sed -nE 's/^Serial number:[[:space:]]*([[:xdigit:]]+)[[:space:]]*$/\1/p')
    if ((${#serials[@]} == 0)); then
        warn "No HackRF detected. Select one later with BandSleuth's receiver control."
        return
    fi
    if (( NON_INTERACTIVE || ${#serials[@]} == 1 )); then
        choice="${serials[0]}"
    else
        printf '\nDetected HackRF devices:\n' >&2
        select choice in "${serials[@]}" "Auto-select in BandSleuth"; do [[ -n "${choice:-}" ]] && break; done
        [[ "$choice" == "Auto-select in BandSleuth" ]] && return
    fi
    "$VENV_DIR/bin/python" - "$CONFIG_FILE" "$choice" <<'PY'
from pathlib import Path
import sys
import tomlkit
path = Path(sys.argv[1]); serial = sys.argv[2]
document = tomlkit.parse(path.read_text(encoding="utf-8"))
if "hackrf" not in document:
    document["hackrf"] = tomlkit.table()
document["hackrf"]["device_serial"] = serial
path.write_text(tomlkit.dumps(document), encoding="utf-8")
PY
    success "Saved default HackRF serial $choice"
}

verify_install() {
    info "Verifying source-built SDR binaries and automated tests"
    local binary hackrf_version rtl_version
    for binary in hackrf_info hackrf_sweep hackrf_transfer rtl_433; do
        [[ -x "/usr/local/bin/$binary" ]] || die "Missing expected source-built binary: /usr/local/bin/$binary"
    done
    hackrf_version="$(/usr/local/bin/hackrf_info --version 2>&1 || true)"
    rtl_version="$(/usr/local/bin/rtl_433 -V 2>&1 || true)"
    printf 'HackRF: %s\n' "$(head -n1 <<<"$hackrf_version")"
    printf 'rtl_433: %s\n' "$(head -n1 <<<"$rtl_version")"
    "$VENV_DIR/bin/python" -m unittest discover -s "$APP_DIR" -p 'test_*.py'
}

summary() {
    printf '\n%sBandSleuth installation summary%s\n' "$GREEN" "$RESET"
    printf '%-21s %s\n' 'Application:' "$APP_DIR"
    printf '%-21s %s\n' 'Virtual environment:' "$VENV_DIR"
    printf '%-21s %s\n' 'Configuration:' "$CONFIG_FILE"
    printf '%-21s %s\n' 'Captures:' "$CAPTURE_DIR"
    printf '%-21s %s\n' 'Launch command:' "$LOCAL_BIN/bandsleuth"
    printf '%-21s %s\n' 'Desktop launcher:' "$DESKTOP_COPY"
    (( GROUPS_CHANGED )) && warn 'Log out and back in before HackRF access without sudo will work.'
    success "Start BandSleuth with 'bandsleuth' or its desktop launcher."
}

install_system_dependencies
sync_application
install_sources
configure_hardware_access
create_python_environment
create_user_data
write_launchers
choose_hackrf
verify_install
summary
