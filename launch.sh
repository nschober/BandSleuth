#!/bin/bash
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python_bin="$script_dir/.venv/bin/python"
if [[ ! -x "$python_bin" ]]; then
    python_bin="$(command -v python3 || command -v python)"
fi
if [[ -z "$python_bin" ]]; then
    printf '%s\n' 'Python 3.11 or newer is required.' >&2
    exit 1
fi
printf '%s\n' 'Presets: sub-ghz (default), 2.4-ghz, 5-ghz, wide' 'Or enter a custom range in MHz, such as 400:500.'
read -r -p 'Range: ' band || exit 0
"$python_bin" "$script_dir/scan.py" "${band:-sub-ghz}"
status=$?
if (( status != 0 )); then
    printf '%s\n' 'If the HackRF is busy, close the other scanner first.'
    read -r -p 'Press Enter to close.' _
fi
exit "$status"
