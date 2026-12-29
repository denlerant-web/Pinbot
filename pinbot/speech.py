"""Russian Telegram voice notes. Decode in memory with bounded, local child processes."""
import json
from pathlib import Path
import re
import subprocess

import httpx
from . import motion

ROOT = Path("/opt/tinyasr")
LIMIT = 4 * 1024 * 1024
SECONDS = 90


def download(file_id):
    from . import telegram_bot as tg
    info = tg._call("getFile", file_id=file_id)
    path = info.get("file_path", "")
    if (info.get("file_size", 0) > LIMIT or not re.fullmatch(r"[a-zA-Z0-9_/-]+\.(?:oga|ogg|opus)", path)):
        raise ValueError("voice file")
    data = bytearray()
    with httpx.stream("GET", f"https://api.telegram.org/file/bot{tg.token()}/{path}",
                      timeout=20, follow_redirects=False) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes(65536):
            if len(data) + len(chunk) > LIMIT:
                raise ValueError("voice size")
            data.extend(chunk)
    return bytes(data)


def _run(args, data, timeout):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=True, timeout=timeout, env={"LANG":"C.UTF-8"}).stdout


def _recognize(pcm, timeout=45):
    return _run([ROOT/"recognize", ROOT/"en-ru-uk.tzf", ROOT/"silero_vad.onnx"], pcm, timeout)


def check():
    _recognize(b"", timeout=12)
    _run([motion.decoder(), "-version"], b"", 8)


def transcribe(data):
    if len(data) > LIMIT or not data.startswith(b"OggS") or b"OpusHead" not in data[:512]:
        raise ValueError("expected Ogg Opus")
    pcm = _run([motion.decoder(), "-v","error","-nostdin","-xerror","-protocol_whitelist","pipe",
                "-max_alloc","33554432","-threads","1","-f","ogg","-i","pipe:0","-map","0:a:0",
                "-t",str(SECONDS+2),"-ac","1","-ar","16000","-f","f32le","pipe:1"], data, 15)
    if len(pcm) > (SECONDS+1) * 64000:
        raise ValueError("voice too long")
    parts = []
    # Keep short commands audible to VAD without extending the final word.
    for line in _recognize(bytes(6400) + pcm + bytes(25600)).decode("utf-8").splitlines():
        for word in json.loads(line):
            if not word.get("join"):
                parts.append(" ")
            parts.append(word["text"])
    return " ".join("".join(parts).split())
