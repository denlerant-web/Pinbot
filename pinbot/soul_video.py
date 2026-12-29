"""Owner-only Reels workflow. Nothing is sent to Codex until the owner selects a mode."""
import base64
import html
import io
import json
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time

import httpx
from PIL import Image, ImageDraw, ImageFont

from . import motion, speech, gemini

SOCKET = "/run/soul/codex.sock"
LIMIT = 20 * 1024 * 1024
_pending = {}
_lock = threading.Lock()
_busy = set()
_last_error = ""
_progress = None
HELP = ("<b>SOUL · Промпт по рилсу</b>\n\nПришли видео файлом или как видео до 60 секунд и 20 МБ. "
        "В подписи можно указать модель и пожелание, например «Seedance 2.5, заменить девушку слева».\n\n"
        "Нажми «Промпт SOUL» и выбери, что загрузишь в генератор. "
        "Подключённая Gemini разбирает видео со звуком. Без неё Codex использует кадры и черновую расшифровку речи.")


class Problem(Exception):
    pass


def rpc(job, timeout):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(timeout)
        conn.connect(SOCKET)
        conn.sendall(json.dumps(job, ensure_ascii=False).encode())
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile("rb") as stream:
            reply = json.loads(stream.read(65536))
    if not isinstance(reply, dict):
        raise Problem("format")
    if reply.get("error"):
        raise Problem(reply["error"])
    return reply


def device_reason(result):
    value=result.get("reason")
    if isinstance(value,str) and re.fullmatch(
            r"http_[45][0-9]{2}|network|tls|timeout|request|protocol|client|disabled|confirmation|expired",value):
        return value
    return None


def diagnostics():
    # Status does not read media or make a model request.
    reason=None
    try:
        result=rpc({"device":"status"}, 3)
        state={"pending":"pending","ready":"ready","idle":"login"}.get(result.get("state"),"offline")
        reason=device_reason(result)
    except Problem as exc:
        state = str(exc) if str(exc) in ("busy","login") else "offline"
    except Exception:
        state = "offline"
    from . import telegram_bot as tg
    current=_progress
    progress={"stage":current[0],"seconds":int(time.monotonic()-current[1])} if current else None
    return {"worker": state, "login_error":reason, "last_error": _last_error, "progress":progress, "gemini":gemini.configured(tg.owner()),
            "gemini_model":gemini.MODEL, "gemini_setup":gemini.setup_status()}


def download(file_id):
    from . import telegram_bot as tg
    info = tg._call("getFile", file_id=file_id)
    path = info.get("file_path","")
    if not re.fullmatch(r"[a-zA-Z0-9_/-]+\.(?:mp4|mov|m4v)", path, re.I):
        raise Problem("file")
    if info.get("file_size",0)>LIMIT:
        raise Problem("limit")
    data = bytearray()
    with httpx.stream("GET", f"https://api.telegram.org/file/bot{tg.token()}/{path}",
                      timeout=35,follow_redirects=False) as response:
        response.raise_for_status()
        for part in response.iter_bytes(65536):
            if len(data)+len(part)>LIMIT:
                raise Problem("limit")
            data.extend(part)
    return data


def transcript(args):
    try:
        pcm = subprocess.run(args+["-map","0:a:0","-t","60","-ac","1","-ar","16000","-f","f32le","pipe:1"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=16,
                             env={"LANG":"C.UTF-8"}).stdout
        if not pcm:
            return ""
        lines = speech._recognize(bytes(6400)+pcm+bytes(25600)).decode().splitlines()
        words = "".join(("" if w.get("join") else " ")+w["text"] for line in lines for w in json.loads(line))
        return " ".join(words.split())[:2200]
    except Exception:
        return ""


def extract(data):
    """Four time-labelled samples per second; a bounded, seekable file for MP4 with moov at EOF."""
    if not data or len(data)>LIMIT:
        raise Problem("limit")
    w,h = 320,416
    size = w*h*3
    with tempfile.TemporaryDirectory(prefix="soul-") as root:
        src, raw = Path(root)/"clip.mp4", Path(root)/"frames.rgb"
        src.write_bytes(data)
        args=[motion.decoder(),"-nostdin","-v","error","-xerror","-protocol_whitelist","file",
              "-max_alloc","67108864","-threads","1","-filter_threads","1","-f","mov",
              "-enable_drefs","0","-i",str(src)]
        vf=(f"fps=4:start_time=0:round=up,scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=rgb24")
        subprocess.run(args+["-map","0:v:0","-an","-sn","-dn","-vf",vf,"-frames:v","241",
                             "-threads","1","-f","rawvideo",str(raw)],
                       check=True,timeout=45,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       env={"LANG":"C.UTF-8"})
        count=raw.stat().st_size//size
        if count>240:
            raise Problem("limit")
        if count<2 or raw.stat().st_size%size:
            raise Problem("file")
        sheets=[]
        font=ImageFont.load_default(size=17)
        with raw.open("rb") as stream:
            for start in range(0,count,16):
                cells=min(16,count-start)
                sheet=Image.new("RGB",(w*4,(h+24)*((cells+3)//4)),(21,21,21))
                draw=ImageDraw.Draw(sheet)
                for i in range(cells):
                    x,y=(i%4)*w,(i//4)*(h+24)
                    draw.text((x+7,y+1),f"{(start+i)/4:.2f} s",fill="white",font=font)
                    sheet.paste(Image.frombytes("RGB",(w,h),stream.read(size)),(x,y+24))
                buf=io.BytesIO()
                sheet.save(buf,"JPEG",quality=82,optimize=True)
                sheets.append(base64.b64encode(buf.getvalue()).decode())
        return {"seconds":count/4, "sheets":sheets, "speech":transcript(args)}


def model_for(caption):
    if re.search(r"seedance|сиданс|сидэнс",caption,re.I):
        return "Seedance 2.5"
    if re.search(r"happy\s*wan|хэппи\s*ван",caption,re.I):
        return "HappyWan"
    if re.search(r"\bwan\b|ван\s*3",caption,re.I):
        return "Wan 3.0"
    return "SOUL"


def render(answer,mode,model,caption):
    if question:=answer.get("question_ru","").strip():
        return html.escape(question[:350])+"\n\n<i>Пришли ролик ещё раз с уточнением в подписи.</i>"
    prompt=answer.get("prompt_en","").strip()
    observation=answer.get("observation_ru","").strip()
    sources=answer.get("sources_ru","").strip()
    space={"SOUL":"","HappyWan":"","Wan 3.0":" ","Seedance 2.5":" "}[model]
    expected={("" if model=="Wan 3.0" else "@")+kind+space+"1" for kind in
              (["Image","Video"] if mode=="reference" else ["Image"])}
    found=set(re.findall(r"@?(?:Image|Video|Audio)\s*\d+",prompt,re.I))
    if (not prompt or not observation or not sources or expected!=found or "~~~" in prompt
            or chr(96)*3 in prompt or (mode=="photo" and re.search(r"\b(?:reference|source|original) (?:clip|video)\b",prompt,re.I))):
        raise Problem("format")
    block="<pre>"+html.escape(prompt,quote=False)+"</pre>"
    if re.search(r"только промпт",caption,re.I):
        result=block
    else:
        inputs="портрет и ролик" if mode=="reference" else "только портрет"
        result=(f"<b>{model} · {inputs}</b>\n\n{html.escape(observation,quote=False)}\n\n"
                f"{block}\n\n<i>{html.escape(sources,quote=False)}</i>")
    if len(result)>3800:
        raise Problem("format")
    return result



def clear(chat):
    _pending.pop(chat,None)


def offer(chat,vid,caption,nonce):
    from . import telegram_bot as tg
    clear(chat)
    if vid.get("file_size",0)>LIMIT or vid.get("duration",0)>60 or not vid.get("file_id"):
        return []
    _pending[chat]=(nonce,time.monotonic(),tg.workspace(chat),vid["file_id"],caption,"offer")
    return [("🎬 Промпт SOUL","soul:choose:"+nonce)]


def click(chat,value,mid):
    from . import telegram_bot as tg
    mode,_,nonce=value.partition(":")
    job=_pending.get(chat)
    owner=tg.workspace(chat)
    if not job or not owner or job[0]!=nonce or job[2]!=owner or time.monotonic()-job[1]>600:
        return tg.send("Кнопка устарела. Пришли видео ещё раз.",chat)
    if mode=="choose" and job[-1]=="offer":
        pending=tg._pending.get(chat)
        if pending and pending[0]==nonce:
            tg._pending.pop(chat)
        key=secrets.token_hex(8)
        native=gemini.configured(owner)
        _pending[chat]=(key,*job[1:-1],"gemini" if native else "choose")
        notice=("Gemini получит ролик со звуком и подпись. Google может использовать материалы для улучшения продуктов. Выбирай только несекретные видео."
                if native else "Codex получит кадры, подпись и черновую расшифровку речи. Для видео со звуком доступна настройка /gemini.")
        rows=tg._inline([("Только фото","soul:photo:"+key)],
                        [("Фото и ролик","soul:reference:"+key)],
                        [("Отмена","soul:cancel:"+key)])["inline_keyboard"]
        return tg._screen(chat,mid,
            f"<b>{model_for(job[4])} · Что загрузишь в генератор?</b>\n\n"
            "Только фото — опишу всю сцену словами.\nФото и ролик — задам, что перенести и сохранить.\n\n"
            f"<i>{notice} "
            "Публикации в Pinterest не будет.</i>",rows,parse_mode="HTML")
    if mode not in ("photo","reference","cancel") or job[-1] not in ("choose","gemini"):
        return
    if mode=="cancel":
        clear(chat)
        return tg._screen(chat,mid,"Разбор отменён.",[[tg.main_button()]])
    native=job[-1]=="gemini"
    if native!=gemini.configured(owner):
        clear(chat)
        return tg.send(gemini.ERRORS["changed"],chat)
    with _lock:
        busy=bool(_busy)
        if not busy:
            _busy.add(chat)
    if busy:
        return tg.send("Ещё разбираю предыдущий ролик. Нажми кнопку чуть позже.",chat)
    clear(chat)
    try:
        args=(chat,owner,job[3],job[4],mode)
        threading.Thread(target=process,args=args+(True,) if native else args,
                         kwargs={"mid":mid},daemon=True).start()
    except Exception:
        with _lock:
            _busy.discard(chat)
        raise


def process(chat,owner,file_id,caption,mode,native=False,mid=None):
    from . import telegram_bot as tg
    global _last_error, _progress
    started=time.monotonic()
    def update(stage,label):
        global _progress
        _progress=(stage,started)
        if mid and tg.workspace(chat)==owner:
            try:
                tg._call("editMessageText", chat_id=chat, message_id=mid, text=label,
                         reply_markup={"inline_keyboard":[]})
            except Exception:
                pass  # A missed intermediate update must not abort the video job.

    def finish(message):
        if tg.workspace(chat)!=owner:
            return
        if mid:
            try:
                tg._call("editMessageText",chat_id=chat,message_id=mid,text=message,
                         disable_web_page_preview=True,parse_mode="HTML",
                         reply_markup={"inline_keyboard":[[tg.main_button()]]})
                return
            except Exception:
                pass
        tg.send(message,chat,parse_mode="HTML",protect_content=False)
    errors={**gemini.ERRORS,
        "login":"Для Codex нужен вход. Открой /codex с основного аккаунта. Видео не отправлено.",
        "busy":"Codex занят другим роликом. Попробуй позже.",
        "limit":"Пришли ролик до 60 секунд и 20 МБ.",
        "file":"Не смог прочитать видео. Пришли его в формате MP4.",
        "format":"Сервис не вернул готовый промпт по правилам SOUL. Пришли ролик повторно с уточнением.",
        "offline":"Обработчик Codex пока недоступен. Попробуй позже.",
        "codex_timeout":"Codex не успел завершить разбор за 3 мин 30 с. Попробуй прислать более короткий фрагмент.",
        "codex_network":"Во время разбора прервалась связь с Codex. Попробуй позже.",
        "codex_limit":"Codex сообщил о лимите запросов. Проверь доступные лимиты и повтори позже.",
        "codex_access":"Сервис отклонил запрос Codex. Проверь доступ к Codex в своём аккаунте.",
        "codex_auth":"Сервис отклонил авторизацию Codex. Проверь состояние входа в /codex.",
        "codex_model":"Модель Codex недоступна для этого аккаунта. Нужно проверить настройки обработчика.",
        "codex_size":"Codex не принял кадры ролика. Попробуй более короткий фрагмент.",
        "codex_config":"Не удалось запустить анализ. Нужно проверить параметры Codex на сервере.",
        "codex_resource":"На сервере не хватило ресурсов для обработки ролика. Попробуй более короткий фрагмент.",
        "codex_stopped":"Сервер остановил обработку Codex до завершения разбора.",
        "codex":"Codex завершил работу без результата. Причину определить не удалось."
    }
    stage="offline"
    try:
        if not owner or tg.workspace(chat)!=owner:
            return
        _last_error=""
        update("download","1 из 3 · Получаю ролик из Telegram…")
        model=model_for(caption)
        if native:
            if not gemini.configured(owner):
                raise Problem("missing")
            stage="file"
            data=download(file_id)
            update("prepare","2 из 3 · Подготавливаю видео и звук…")
            video=gemini.prepare(data)
            if tg.workspace(chat)!=owner:
                return
            stage="provider"
            update("gemini","3 из 3 · Gemini разбирает ролик…")
            answer=gemini.analyze(owner,video,mode,model,caption)
        else:
            if not rpc({"status": True},12).get("ready"):
                raise Problem("offline")
            stage="file"
            data=download(file_id)
            update("prepare","2 из 3 · Выбираю кадры и распознаю речь…")
            content=extract(data)
            if tg.workspace(chat)!=owner:
                return
            stage="codex"
            update("codex","3 из 3 · Codex разбирает кадры и пишет промпт SOUL.\n\nЭто может занять несколько минут. Повторно отправлять ролик не нужно.")
            try:
                answer=rpc(dict(content,mode=mode,model=model,caption=caption),245)
            except TimeoutError:
                raise Problem("codex_timeout") from None
            except (OSError,ValueError):
                raise Problem("offline") from None
        stage="format"
        text=render(answer,mode,model,caption)
        _last_error=""
        finish(text)
        return
    except Exception as exc:
        _last_error=str(exc) if isinstance(exc,(Problem,gemini.Failure)) and str(exc) in errors else stage
        finish(errors[_last_error])
    finally:
        _progress=None
        with _lock:
            _busy.discard(chat)
