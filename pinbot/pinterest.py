"""Minimal Pinterest API v5 client with OAuth and automatic token refresh."""
import base64
import time
import urllib.parse

import httpx

from . import db
from .settings import api_base, env

SCOPES = "boards:read,boards:write,pins:read,pins:write,user_accounts:read"


def redirect_uri() -> str:
    return env("PUBLIC_BASE_URL").rstrip("/") + "/oauth/callback"


def authorize_url(state: str) -> str:
    q = {"client_id": env("PINTEREST_APP_ID"), "redirect_uri": redirect_uri(),
         "response_type": "code", "scope": SCOPES, "state": state}
    return "https://www.pinterest.com/oauth/?" + urllib.parse.urlencode(q)


def _basic() -> dict:
    raw = f'{env("PINTEREST_APP_ID")}:{env("PINTEREST_APP_SECRET")}'.encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


def _token_request(data: dict) -> dict:
    r = httpx.post(api_base() + "/oauth/token", data=data, headers=_basic(), timeout=30)
    r.raise_for_status()
    return r.json()


def exchange_code(code: str) -> dict:
    return _token_request({"grant_type": "authorization_code", "code": code,
                           "redirect_uri": redirect_uri(), "continuous_refresh": "true"})


class PinterestError(RuntimeError):
    pass


class Client:
    def __init__(self, account_id: str):
        self.account_id = account_id

    def _access_token(self) -> str:
        t = db.get_tokens(self.account_id)
        if not t:
            raise PinterestError(f"Аккаунт {self.account_id} не подключён: откройте /oauth/start")
        if t["expires_at"] - time.time() < 3 * 86400:  # refresh 3 days before expiry
            tok = _token_request({"grant_type": "refresh_token", "refresh_token": t["refresh"],
                                  "continuous_refresh": "true"})
            db.save_tokens(self.account_id, tok)
            return tok["access_token"]
        return t["access"]

    def _req(self, method: str, path: str, **kw) -> dict:
        for attempt in range(3):
            r = httpx.request(method, api_base() + path, timeout=60,
                              headers={"Authorization": "Bearer " + self._access_token()}, **kw)
            if r.status_code == 429 and attempt < 2:
                time.sleep(30 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise PinterestError(f"{method} {path}: {r.status_code} {r.text[:300]}")
            return r.json() if r.content else {}
        raise PinterestError("rate limited")

    def me(self) -> dict:
        return self._req("GET", "/user_account")

    def boards(self) -> list[dict]:
        items, bookmark = [], None
        while True:
            params = {"page_size": 100, **({"bookmark": bookmark} if bookmark else {})}
            page = self._req("GET", "/boards", params=params)
            items += page.get("items", [])
            bookmark = page.get("bookmark")
            if not bookmark:
                return items

    def create_board(self, name: str, description: str = "") -> dict:
        return self._req("POST", "/boards", json={"name": name, "description": description,
                                                  "privacy": "PUBLIC"})

    def board_id(self, name: str, description: str = "") -> str:
        for b in self.boards():
            if b["name"].strip().lower() == name.strip().lower():
                return b["id"]
        return self.create_board(name, description)["id"]

    def create_pin(self, board_id: str, jpeg: bytes, title: str, description: str,
                   link: str = "", alt_text: str = "") -> dict:
        body = {"board_id": board_id, "title": title[:100], "description": description[:800],
                "alt_text": alt_text[:500],
                "media_source": {"source_type": "image_base64", "content_type": "image/jpeg",
                                 "data": base64.b64encode(jpeg).decode()}}
        if link:
            body["link"] = link
        return self._req("POST", "/pins", json=body)
