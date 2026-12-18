"""Publishing through Composio's managed Pinterest OAuth: no own Pinterest developer app, no passwords.

Each account in config.yaml gets `composio_account: ca_...` (the connected account id in Composio).
GUESS: the exact shape of `media_source` and of list responses is checked on the first real run.
"""
from typing import Any

from .settings import env

_client = None


class ComposioError(RuntimeError):
    pass


def _keys() -> list[str]:
    return [env(n).strip() for n in ("COMPOSIO_PROJECT_KEY", "COMPOSIO_API_KEY") if env(n).strip()]


def project_key() -> str:
    """Developer project key (Hobby plan, ak_...). Anything that is not a ck_ consumer key."""
    return next((k for k in _keys() if not k.startswith("ck_")), "")


def connect_key() -> str:
    """Composio Connect consumer key (ck_...), kept as a fallback."""
    return next((k for k in _keys() if k.startswith("ck_")), "")


def client():
    global _client
    if _client is None:
        from composio import Composio
        _client = Composio(api_key=project_key(), toolkit_versions={"pinterest": "latest"})
    return _client


_resolved: dict[str, tuple[str, str]] = {}


def resolve(acc: dict) -> tuple[str, str]:
    """(connected_account_id, user_id) for an account. `composio_account` may be a ca_ id, an alias,
    or empty when the Composio project has exactly one active Pinterest connection."""
    want = acc.get("composio_account", "")
    if want in _resolved:
        return _resolved[want]
    items = client().connected_accounts.list(toolkit_slugs=["pinterest"], statuses=["ACTIVE"]).items
    match = [i for i in items if want and want in (i.id, i.alias, i.word_id, i.user_id)]
    if not match and len(items) == 1:
        match = items
    if not match:
        raise ComposioError(f"Не нашёл подключение Pinterest '{want}'. Активные: "
                            + ", ".join(f"{i.id} ({i.alias or i.word_id})" for i in items))
    _resolved[want] = (match[0].id, match[0].user_id)
    return _resolved[want]


def _run_project(acc: dict, slug: str, args: dict) -> Any:
    ca_id, user_id = resolve(acc)
    r = client().tools.execute(slug, args, connected_account_id=ca_id, user_id=user_id,
                               dangerously_skip_version_check=True)
    if not r.get("successful"):
        raise ComposioError(f"{slug}: {r.get('error')}")
    return r.get("data") or {}


def _run(acc: dict, slug: str, args: dict) -> Any:
    """Project key first (Hobby plan). If it has no Pinterest connection yet or fails, use Connect."""
    from . import db
    if project_key():
        try:
            data = _run_project(acc, slug, args)
            db.set_state("composio_route", "project")
            db.set_state("composio_project_error", "")
            return data
        except Exception as e:
            if not connect_key():
                raise
            db.set_state("composio_project_error", str(e)[:300])
    from .composio_connect import execute
    data = execute(slug, args)
    db.set_state("composio_route", "connect")
    return data


def _items(data: Any) -> list[dict]:
    """Find the list of objects in a response, wherever Composio nests it."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("items", "response_data", "data"):
            if key in data:
                found = _items(data[key])
                if found:
                    return found
    return []


def board_id(acc: dict) -> str:
    from . import db
    key = f"board_id:{acc['id']}:{acc['board']}"
    cached = db.get_state(key)
    if cached:
        return cached
    bid = _find_or_create_board(acc)
    db.set_state(key, bid)
    return bid


def _find_or_create_board(acc: dict) -> str:
    name = acc["board"].strip().lower()
    for b in _items(_run(acc, "PINTEREST_LIST_BOARDS", {"page_size": 250})):
        if str(b.get("name", "")).strip().lower() == name:
            return str(b["id"])
    created = _run(acc, "PINTEREST_CREATE_BOARD", {"name": acc["board"],
                                                   "description": acc.get("board_description", "")})
    return str(created.get("id") or created.get("response_data", {}).get("id"))


def create_pin(acc: dict, image_url: str, t) -> str:
    board = board_id(acc)
    args = {"board_id": board, "title": t.title[:100], "description": t.description[:800],
            "alt_text": t.alt_text[:500],
            "media_source": {"source_type": "image_url", "url": image_url}}
    if acc.get("link"):
        args["link"] = acc["link"]
    data = _run(acc, "PINTEREST_CREATE_PIN", args)
    pin_id = data.get("id") or (data.get("response_data") or {}).get("id")
    if pin_id:  # Pinterest returned the created pin: that is the confirmation
        return str(pin_id)
    # No id in the answer: look for the pin among the newest pins of the board.
    for p in _items(_run(acc, "PINTEREST_LIST_PINS", {"board_id": board, "page_size": 100})):
        if p.get("title") == args["title"]:
            return str(p["id"])
    raise ComposioError(f"Пин отправлен (ответ {str(data)[:200]}), но на доске его не видно")


def connect_link(account_id: str) -> str:
    """Pinterest login link for one account, through Composio's managed OAuth."""
    # Creates a Composio-managed Pinterest auth config in the project if there is none yet.
    try:
        req = client().toolkits.authorize(user_id=f"pinbot-{account_id}", toolkit="pinterest")
    except Exception as e:
        return f"Ошибка Composio: {type(e).__name__}: {str(e)[:400]}"
    return req.redirect_url
