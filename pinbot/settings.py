"""Settings: secrets from environment (.env on the server), everything else from config.yaml."""
import os
from pathlib import Path

import yaml

ROOT = Path(os.environ.get("PINBOT_HOME", Path(__file__).resolve().parent.parent))
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def dry_run() -> bool:
    return env("DRY_RUN", "true").lower() != "false"


def api_base() -> str:
    return ("https://api-sandbox.pinterest.com/v5" if env("PINTEREST_ENV", "sandbox") == "sandbox"
            else "https://api.pinterest.com/v5")


def load_config() -> dict:
    path = ROOT / "config.yaml"
    if not path.exists():
        path = ROOT / "config.example.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))
