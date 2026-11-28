#!/usr/bin/env bash
# Remove a per-user BandSleuth installation; shared source-built SDR tools remain intact.
set -euo pipefail
IFS=$'\n\t'

USER_NAME="$(id -un)"
USER_HOME="$(getent passwd "$USER_NAME" | awk -F: '{print $6}')"
PREFIX="$USER_HOME/.local/share/bandsleuth"
REMOVE_DATA=0
REMOVE_CONFIG=0
NON_INTERACTIVE=0

usage() {
    cat <<'EOF'
Usage: ./uninstall.sh [--prefix PATH] [--remove-data] [--remove-config] [--non-interactive]

The application, wrappers, and desktop files are removed. HackRF and rtl_433
installed in /usr/local are shared system dependencies and are left in place.
EOF
}

while (($#)); do
    case "$1" in
        --prefix) (($# >= 2)) || { echo '--prefix needs a path' >&2; exit 1; }; PREFIX="$2"; shift 2 ;;
        --remove-data) REMOVE_DATA=1; shift ;;
        --remove-config) REMOVE_CONFIG=1; shift ;;
        --non-interactive) NON_INTERACTIVE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

(( EUID != 0 )) || { echo 'Run uninstall.sh as the desktop user, not root.' >&2; exit 1; }
PREFIX="$(realpath -m "$PREFIX")"
[[ "$PREFIX" != "$USER_HOME" && "$PREFIX" != / ]] || { echo '--prefix must be an application subdirectory' >&2; exit 1; }
LOCAL_BIN="$USER_HOME/.local/bin/bandsleuth"
APPLICATION="$USER_HOME/.local/share/applications/BandSleuth.desktop"
DESKTOP="$USER_HOME/Desktop/BandSleuth.desktop"
CONFIG_DIR="${XDG_CONFIG_HOME:-$USER_HOME/.config}/rf-spectrum"
DATA_DIR="$USER_HOME/BandSleuth"

confirm() {
    local label="$1" target="$2" answer
    [[ -e "$target" ]] || return 1
    (( NON_INTERACTIVE )) && return 1
    read -r -p "Delete $label at $target? [y/N] " answer
    [[ "$answer" =~ ^[Yy]$ ]]
}

rm -f "$LOCAL_BIN" "$APPLICATION" "$DESKTOP"
if [[ -e /usr/local/bin/bandsleuth ]]; then
    if [[ -w /usr/local/bin/bandsleuth || -O /usr/local/bin/bandsleuth ]]; then
        rm -f /usr/local/bin/bandsleuth
    else
        sudo rm -f /usr/local/bin/bandsleuth
    fi
fi
[[ ! -e "$PREFIX" ]] || rm -rf -- "$PREFIX"

# Interactive removal asks independently for recordings and configuration.
remove_optional() {
    local label="$1" target="$2" requested="$3"
    [[ -e "$target" ]] || return 0
    if (( NON_INTERACTIVE )); then
        if (( requested )); then rm -rf -- "$target"; fi
    elif confirm "$label" "$target"; then
        rm -rf -- "$target"
    fi
    return 0
}
remove_optional 'captures and recordings' "$DATA_DIR" "$REMOVE_DATA"
remove_optional 'BandSleuth RF configuration' "$CONFIG_DIR" "$REMOVE_CONFIG"

printf 'BandSleuth application files removed. Shared HackRF and rtl_433 builds remain installed.\n'
