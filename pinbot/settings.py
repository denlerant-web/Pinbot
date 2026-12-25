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
    cfg = load_config()
    if "live" in cfg:  # the tracked config decides, so it can be switched with an update
        return not cfg["live"]
    return env("DRY_RUN", "true").lower() != "false"


def api_base() -> str:
    return ("https://api-sandbox.pinterest.com/v5" if env("PINTEREST_ENV", "sandbox") == "sandbox"
            else "https://api.pinterest.com/v5")


def load_config() -> dict:
    for name in ("config/pinbot.yaml", "config.yaml", "config.example.yaml"):
        path = ROOT / name
        if path.exists():
            break
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        _apply_bot_settings(cfg)
    except Exception:  # a broken override must never stop posting
        pass
    return cfg


def limit_key(acc):
    """Keep earlier manual limits intact when a new posting plan takes effect."""
    key = f"limit:{acc['id']}"
    return key + ":" + acc["plan_since"] if acc.get("plan_since") else key


def _apply_bot_settings(cfg: dict) -> None:
    """Settings changed from the Telegram bot live in the database, so a code update does not reset them:
    extra Pinterest accounts (they copy the main account's boards, link and look), pins per day, A/B on/off."""
    import json
    from . import db
    base = cfg["accounts"][0] if cfg.get("accounts") else {}
    for extra in json.loads(db.get_state("accounts_extra") or "[]"):
        if extra["id"] not in [a["id"] for a in cfg["accounts"]]:
            acc = {k: v for k, v in base.items() if k not in ("ramp", "limit_override")}
            cfg["accounts"].append({**acc, **(cfg.get("new_account") or {}), **extra})
    for acc in cfg.get("accounts", []):
        acc.update((cfg.get("account_overrides") or {}).get(acc["id"], {}))
    ab = db.get_state("ab_hook")
    for acc in cfg.get("accounts", []):
        lim = db.get_state(limit_key(acc))
        if acc.get("plan_since") and lim is None and db.get_state(f"limit:{acc['id']}") == "0":
            lim = 0  # an explicitly disabled account must stay disabled
        if lim not in (None, ""):
            acc["limit_override"] = int(lim)
        if ab == "0":
            acc["ab_test"] = {"prompt": 1}
        elif ab == "1" and not any(k != "prompt" for k in (acc.get("ab_test") or {})):
            acc["ab_test"] = {"prompt": 4, "h1": 1, "h2": 1, "h3": 1, "h4": 1}
