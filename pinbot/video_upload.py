"""Manual single-account uploads. Telegram file IDs stay in memory until confirmation."""
from dataclasses import dataclass, field
from html import escape
import secrets
import threading
import time

from . import telegram_bot as tg

DESCRIPTION = """Как сделать? 👇🏽

1️⃣ Перейдите в бот нажав кнопку перейти
2️⃣ Откройте мини апп
3️⃣ Отправьте ваше фото
✅ Наслаждайтесь результатом! #chatgpt #ии #тренд #chatgptprompts #ai #чатgpt #туториал #бот #нейросеть #фотосессия #фото #фотонапаспорт #искуственныйинтеллект"""
LIMIT = 20 * 1024 * 1024
_drafts = {}


@dataclass
class Draft:
    owner: str
    accounts: tuple
    key: str = field(default_factory=lambda: secrets.token_hex(8))
    updated: float = field(default_factory=time.monotonic)
    selected: int = -1
    videos: dict = field(default_factory=dict)
    review: bool = False
    group: str = ""


def identity(a):
    return tuple(a.get(k) for k in ("id","composio_account","board","link"))


def clear(chat):
    _drafts.pop(chat,None)


def button(draft, action, text):
    return {"text":text,"callback_data":f"upload:{draft.key}:{action}"}


def start(chat,mid=None):
    accounts=tuple(identity(a) for a in tg._accounts())
    if not accounts or tg.dry_run():
        return tg.send("Публикация недоступна. Проверь подключение Pinterest и пробный режим.",chat)
    d=_drafts[chat]=Draft(tg.workspace(chat),accounts)
    rows=[[button(d,str(i),a[0])] for i,a in enumerate(accounts)]
    tg._screen(chat,mid,"<b>Pinterest · Загрузить видео</b>\n\nВыбери один аккаунт для всей партии.",
               rows+[[button(d,"cancel","Отмена")]],parse_mode="HTML")


def valid(chat,d):
    return d and d.owner and tg.workspace(chat)==d.owner and time.monotonic()-d.updated<=600


def receive(chat,vid,msg):
    d=_drafts.get(chat)
    if d is None:
        return False
    if not valid(chat,d):
        clear(chat)
        tg.send("Время загрузки истекло. Начни заново через /upload.",chat)
    elif d.selected<0:
        tg.send("Сначала выбери аккаунт, затем пришли ролик ещё раз.",chat)
    elif vid.get("file_size",0)>LIMIT or not vid.get("file_id"):
        tg.send("Файл не добавлен. Пришли видео до 20 МБ.",chat)
    elif (vid.get("mime_type") or "video/mp4").lower()!="video/mp4":
        tg.send("Файл не добавлен. Для Pinterest пришли MP4.",chat)
    else:
        uid=vid.get("file_unique_id") or vid["file_id"]
        if uid in d.videos:
            tg.send("Этот ролик уже добавлен.",chat)
            return True
        if d.review:
            d.key=secrets.token_hex(8)
            d.review=False
        d.updated=time.monotonic()
        name=vid.get("file_name") or f"Видео {len(d.videos)+1} · {vid.get('duration',0)} с"
        d.videos[uid]=(vid["file_id"],name[:80])
        group=msg.get("media_group_id","")
        if not group or group!=d.group:
            d.group=group
            account=escape(d.accounts[d.selected][0])
            info="Принимаю альбом" if group else f"Добавлено видео · {len(d.videos)}"
            tg._screen(chat,None,f"<b>{account}</b> · {info}\nПришли ещё или проверь список после загрузки.",
                       [[button(d,"review","Проверить список"),button(d,"cancel","Отмена")]],parse_mode="HTML")
    return True


def resolve(d):
    if tg.dry_run() or d.selected<0:
        return None
    found=[a for a in tg._accounts() if identity(a)==d.accounts[d.selected]]
    return found[0] if len(found)==1 else None


def click(chat,value,mid):
    d=_drafts.get(chat)
    key,_,action=value.partition(":")
    if not valid(chat,d) or d.key!=key:
        return tg.send("Кнопка устарела. Ничего не отправлено. Для новой загрузки — /upload.",chat)
    if action=="cancel":
        clear(chat)
        return tg._screen(chat,mid,"Загрузка отменена.",[tg._pin_back()])
    if d.selected<0:
        if not action.isdecimal() or len(action)>5 or int(action)>=len(d.accounts):
            return
        d.selected=int(action)
        d.key=secrets.token_hex(8)
        d.updated=time.monotonic()
        profile=escape(d.accounts[d.selected][0])
        return tg._screen(chat,mid,f"<b>Pinterest · {profile}</b>\n\n"
                    "Пришли MP4 по одному или альбомом. До 20 МБ на файл.\n\n"
                    "<i>У всех роликов будет общее описание. Подписи к файлам не используются.</i>",
                    [[button(d,"cancel","Отмена")]],parse_mode="HTML")
    if not d.videos:
        return
    acc=resolve(d)
    if not acc:
        clear(chat)
        return tg.send("Настройки аккаунта изменились. Начни заново через /upload.",chat)
    profile=escape(acc["id"])
    if action=="review":
        d.key=secrets.token_hex(8)
        d.review=True
        d.updated=time.monotonic()
        names=[f"{i}. {escape(name)}" for i,(_,name) in enumerate(d.videos.values(),1)]
        pages=[""]
        for line in names:
            if len(pages[-1])+len(line)>2800:
                pages.append("")
            pages[-1]+=line+"\n"
        for page in pages[:-1]:
            tg.send(page,chat,parse_mode="HTML")
        text=(f"<b>Только {profile} · {len(names)} видео</b>\n\n{pages[-1]}\n"
              f"<b>Описание каждого пина</b>\n{DESCRIPTION}\n\n"
              "<i>Публикация начнётся сразу, независимо от паузы расписания.</i>")
        return tg._screen(chat,mid if len(pages)==1 else None,text,
                  [[button(d,"post",f"Опубликовать · {acc['id']} · {len(names)}")],
                   [button(d,"cancel","Отмена")]],parse_mode="HTML")
    if action!="post" or not d.review:
        return
    clear(chat)
    tg._screen(chat,mid,f"Начинаю публикацию · {profile} · {len(d.videos)} видео.",
               [tg._pin_back()],parse_mode="HTML")
    threading.Thread(target=publish,args=(chat,d),daemon=True).start()


def publish(chat,d):
    for file_id,name in d.videos.values():
        acc=resolve(d)
        if not acc or tg.workspace(chat)!=d.owner:
            if tg.workspace(chat)==d.owner:
                tg.send("Загрузка остановлена. Настройки Pinterest изменились.",chat)
            return
        tg._publish_video(file_id,name,DESCRIPTION,chat,[acc],fixed=True)

