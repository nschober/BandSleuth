"""Install BandSleuth in an isolated virtual environment on any supported OS."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import venv


def main(argv=None):
    parser = argparse.ArgumentParser(description="Install BandSleuth into a local virtual environment")
    parser.add_argument("--venv", type=Path, default=Path(__file__).resolve().parent / ".venv",
                        help="virtual environment location (default: .venv beside this script)")
    parser.add_argument("--no-deps", action="store_true",
                        help="use only already installed Python dependencies")
    args = parser.parse_args(argv)
    if sys.version_info < (3, 11):
        parser.error("Python 3.11 or newer is required")
    root = Path(__file__).resolve().parent
    environment = args.venv.expanduser().resolve()
    try:
        venv.EnvBuilder(with_pip=True).create(environment)
    except (OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Could not create a virtual environment: {error}\n"
                        "Install the Python venv/ensurepip component for this Python interpreter.\n")
    scripts = "Scripts" if sys.platform == "win32" else "bin"
    python = environment / scripts / ("python.exe" if sys.platform == "win32" else "python")
    try:
        # Build with the interpreter running this installer. On machines with
        # restricted network access, this avoids downloading build tooling
        # into the new environment when it is already installed locally.
        with tempfile.TemporaryDirectory(prefix="bandsleuth-wheel-") as temporary:
            subprocess.run([
                sys.executable, "-m", "pip", "wheel", "--no-deps",
                "--no-build-isolation", "--wheel-dir", temporary, str(root),
            ], check=True)
            wheels = list(Path(temporary).glob("bandsleuth-*.whl"))
            if len(wheels) != 1:
                raise RuntimeError("Expected one BandSleuth wheel after building")
            command = [str(python), "-m", "pip", "install", "--disable-pip-version-check"]
            if args.no_deps:
                command.append("--no-deps")
            command.append(str(wheels[0]))
            subprocess.run(command, check=True)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"BandSleuth installation failed: {error}\n")
    executable = environment / scripts / ("bandsleuth.exe" if sys.platform == "win32" else "bandsleuth")
    doctor = environment / scripts / ("bandsleuth-doctor.exe" if sys.platform == "win32"
                                    else "bandsleuth-doctor")
    print(f"\nInstalled. Start the app with: {executable}")
    print(f"Check optional SDR tools with: {doctor} --devices")
    return 0


if __name__ == "__main__":
    sys.exit(main())
