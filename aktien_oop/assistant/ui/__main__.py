"""Start the assistant UI bound to 127.0.0.1 without usage statistics (plan v4 §4, MR6).

    python -m aktien_oop.assistant.ui [--data-dir DIR] [--port 8501]

Needs ``aktien_oop/requirements-ui.txt``. The data directory defaults to
``%LOCALAPPDATA%\\aktien_oop_assistant``; MR6 uses only its ``demo``
subdirectory with synthetic data.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

from ..app_service import BIND_ADDRESS, DATA_DIR_ENV
from ..repository import check_storage_location


def command(port: int) -> list[str]:
    app = Path(__file__).resolve().parent / "app.py"
    return [sys.executable, "-m", "streamlit", "run", str(app),
            f"--server.address={BIND_ADDRESS}", f"--server.port={port}",
            "--browser.gatherUsageStats=false", "--browser.serverAddress=127.0.0.1",
            "--server.headless=true", "--global.developmentMode=false"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aktien_oop.assistant.ui")
    parser.add_argument("--data-dir", help="Datenverzeichnis außerhalb des Repositorys")
    parser.add_argument("--port", type=int, default=8501)
    args = parser.parse_args(argv)
    env = dict(os.environ)
    if args.data_dir:
        check_storage_location(Path(args.data_dir) / "assistant.db")
        env[DATA_DIR_ENV] = str(Path(args.data_dir).resolve())
    root = str(Path(__file__).resolve().parents[3])
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [root, env.get("PYTHONPATH")]))
    print(f"Portfolio-Assistent (Prototyp): http://{BIND_ADDRESS}:{args.port}")
    return subprocess.call(command(args.port), env=env)


if __name__ == "__main__":
    raise SystemExit(main())
