import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
ISSUES = ROOT / "issues"
PUBLIC = ROOT / "public"


def load_config() -> dict:
    with open(ROOT / "config.toml", "rb") as f:
        return tomllib.load(f)


def load_sources() -> dict:
    with open(ROOT / "sources.toml", "rb") as f:
        return tomllib.load(f)
