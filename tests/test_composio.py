import io, os, tempfile, time, pathlib
os.environ.update(PINBOT_HOME=tempfile.mkdtemp(), PUBLIC_BASE_URL="https://pin.example")
from PIL import Image
from pinbot import composio_publisher as cp
from pinbot.texts import PinText

calls = []
class FakeTools:
    def execute(self, slug, args, **kw):
        calls.append((slug, args, kw))
        if slug == "PINTEREST_LIST_BOARDS":
            return {"successful": True, "data": {"response_data": {"items": [{"id": "77", "name": "Идеи интерьера"}]}}}
        if slug == "PINTEREST_CREATE_PIN":
            return {"successful": True, "data": {"response_data": {"id": "999"}}}
        if slug == "PINTEREST_LIST_PINS":
            return {"successful": True, "data": {"items": [{"id": "999", "title": "T"}]}}
class Item:
    id = "ca_X"; alias = "pinterest_boist-laura"; word_id = None; user_id = "u1"
class FakeAccounts:
    def list(self, **kw):
        return type("R", (), {"items": [Item()]})()
class FakeClient:
    tools = FakeTools(); connected_accounts = FakeAccounts()

def test_composio_create_pin():
    cp._client = FakeClient()
    acc = {"id": "alice_neuro", "board": "идеи интерьера", "composio_account": "pinterest_boist-laura", "link": "https://t.me/x"}
    pin = cp.create_pin(acc, "https://pin.example/img/a.jpg", PinText(title="T", description="D", overlay="O", alt_text="A"))
    assert pin == "999"
    slug, args, kw = calls[1]
    assert slug == "PINTEREST_CREATE_PIN" and args["board_id"] == "77" and kw["connected_account_id"] == "ca_X"
    assert args["media_source"]["url"].endswith("a.jpg") and args["link"] == "https://t.me/x"
