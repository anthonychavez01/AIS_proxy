"""Start the shipment map:  python app.py"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    try:
        import openpyxl  # noqa: F401
        import searoute  # noqa: F401
    except ImportError:
        # Use the project's own environment when it exists.
        for python in (ROOT / ".venv/Scripts/python.exe", ROOT / ".venv/bin/python"):
            if python.exists() and Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
                try:
                    raise SystemExit(subprocess.call([str(python), str(ROOT / "app.py"), *sys.argv[1:]]))
                except KeyboardInterrupt:
                    raise SystemExit(0)
        raise SystemExit("Some packages are missing. Run this once, then start again:\n"
                         f'  "{sys.executable}" -m pip install -r "{ROOT / "requirements.txt"}"')

    sys.path.insert(0, str(ROOT))
    from tracker import config
    from tracker.server import serve

    config.load_env()
    if not config.SHIPMENTS.exists():
        raise SystemExit('No shipments yet. Run:  python -m tracker extract "your-file.xlsx"')
    serve(config.env_int("PORT", 8050), open_browser="--no-browser" not in sys.argv)


if __name__ == "__main__":
    main()
