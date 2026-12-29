"""Command line entry point.

  python run.py fetch        pull sources, dedupe, sort into the queue
  python run.py rebuild      the same, but first re-sort every story the editor hasn't handled
  python run.py due          print true if no fetch has worked in the last 10 hours
  python run.py archive      save a copy of every issue on the public site to issues/
  python run.py web          run the site and editor at http://localhost:5050 (editor at /editor/)
"""

import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit


def load_env() -> None:
    """Read KEY=value lines from .env next to this file into this process only,
    so keys stay out of your system environment."""
    env = Path(__file__).resolve().parent / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip().strip('"')
            if value:
                os.environ.setdefault(key.strip(), value)


def hide_secrets() -> None:
    """GitHub shows a public repository's logs to everyone. It blanks out the whole database address
    on its own; this also blanks its parts, which error messages like to quote."""
    if os.environ.get("GITHUB_ACTIONS") and os.environ.get("DATABASE_URL"):
        url = urlsplit(os.environ["DATABASE_URL"])
        host = url.hostname or ""
        for part in {host, host.split(".")[0], host.replace("-pooler", ""), url.username, url.password, unquote(url.password or "")}:
            if part:
                print(f"::add-mask::{part}", file=sys.stderr)


def main() -> None:
    load_env()
    hide_secrets()
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "due":
        from newsletter.pipeline import due
        print("true" if due() else "false")
    elif cmd in ("fetch", "rebuild"):
        from newsletter.pipeline import run
        run(rebuild=cmd == "rebuild")
    elif cmd == "archive":
        from newsletter.config import ROOT, load_config
        from newsletter.db import connect
        from newsletter.issue import save_copies
        save_copies(connect(), load_config(), ROOT / "issues")
    elif cmd == "web":
        from web.app import app
        app.run(host="127.0.0.1", port=5050, debug=False)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
