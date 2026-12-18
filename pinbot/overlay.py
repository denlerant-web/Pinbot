"""Crop the photo to the pin canvas and draw the overlay.

Style "prompt" (Denis's sample): big serif title "Prompt" and the prompt text in small white
centered lines below it, over the lower part of the photo.
"""
import io
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .settings import ROOT

FALLBACK_FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                  "/System/Library/Fonts/Supplemental/Arial.ttf", "C:/Windows/Fonts/arial.ttf"]


def _font(path: str, size: int, weight: int | None = None):
    for p in [ROOT / path, *map(Path, FALLBACK_FONTS)] if path else map(Path, FALLBACK_FONTS):
        if p.is_file():
            f = ImageFont.truetype(str(p), size)
            if weight:
                try:  # variable fonts (Playfair, Inter): pick the weight axis
                    axes = f.get_variation_axes()
                    f.set_variation_by_axes([weight if a.get("name") in (b"Weight", "Weight") else a["default"]
                                             for a in axes])
                except Exception:
                    pass
            return f
    return ImageFont.load_default(size)


def _rgba(hex_color: str):
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in range(0, len(h), 2)) + ((255,) if len(h) == 6 else ())


def _wrap(draw, text, font, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if draw.textlength(test, font=font) <= max_w:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _shade_bottom(img: Image.Image, start: float, strength: int) -> Image.Image:
    """Soft dark gradient at the bottom so white text stays readable on light photos."""
    w, h = img.size
    grad = Image.new("L", (1, h), 0)
    y0 = int(h * start)
    for y in range(y0, h):
        k = min(1.0, (y - y0) / max(1, (h - y0) * 0.55))  # reaches full strength under the text
        grad.putpixel((0, y), int(strength * k * k * (3 - 2 * k)))
    mask = grad.resize((w, h))
    return Image.composite(Image.new("RGB", (w, h), (0, 0, 0)), img, mask)


def _justify(draw, line: str, font, x0: int, width: int, y: int, fill, last: bool):
    words = line.split()
    if last or len(words) == 1:
        draw.text((x0 + width // 2, y), line, font=font, anchor="ma", fill=fill)
        return
    words_w = sum(draw.textlength(w, font=font) for w in words)
    gap = (width - words_w) / (len(words) - 1)
    if gap > 2.5 * draw.textlength(" ", font=font):  # too loose: center instead of stretching
        draw.text((x0 + width // 2, y), line, font=font, anchor="ma", fill=fill)
        return
    x = x0
    for w in words:
        draw.text((x, y), w, font=font, anchor="la", fill=fill)
        x += draw.textlength(w, font=font) + gap


def render_prompt(img: Image.Image, title: str, body: str, cfg: dict) -> Image.Image:
    """Like the sample: thin serif title, a small justified prompt block in the lower part,
    white text with a soft shadow instead of a dark plate, so the photo stays clean."""
    w, h = img.size
    img = _shade_bottom(img, cfg.get("shade_from", 0.58), cfg.get("shade_strength", 175))
    margin = int(w * cfg.get("margin_ratio", 0.055))
    text_w = w - 2 * margin
    color = _rgba(cfg.get("color", "#FFFFFF"))
    bottom = h - int(h * cfg.get("bottom_ratio", 0.055))
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    max_body_h = int(h * cfg.get("body_max_height", 0.2))
    size = max(12, int(w * cfg.get("body_size_ratio", 0.0215)))
    while True:
        bf = _font(cfg.get("body_font", "fonts/Inter.ttf"), size, cfg.get("body_weight", 400))
        lines = _wrap(d, body, bf, text_w)
        lh = round(size * 1.38)
        if lh * len(lines) <= max_body_h or size <= 10:
            break
        size -= 1
    body_top = bottom - lh * len(lines)
    tf = _font(cfg.get("title_font", "fonts/PlayfairDisplay.ttf"), int(w * cfg.get("title_size_ratio", 0.135)),
               cfg.get("title_weight", 400))
    d.text((w // 2, body_top - int(h * 0.018)), title, font=tf, anchor="md", fill=color)
    for i, line in enumerate(lines):
        _justify(d, line, bf, margin, text_w, body_top + i * lh, color, last=i == len(lines) - 1)
    # Soft shadow: blurred dark copy of the text under the white text.
    alpha = layer.getchannel("A")
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shadow.putalpha(alpha.filter(ImageFilter.GaussianBlur(max(2, w // 300))).point(lambda a: int(a * 0.75)))
    out = Image.alpha_composite(img.convert("RGBA"), shadow)
    return Image.alpha_composite(out, layer).convert("RGB")


def render_caption(img: Image.Image, text: str, cfg: dict) -> Image.Image:
    w, h = img.size
    size = int(w * cfg.get("size_ratio", 0.075))
    font = _font(cfg.get("font", ""), size)
    margin = int(w * cfg.get("margin_ratio", 0.06))
    lines = textwrap.wrap(text, max(8, int((w - 2 * margin) / (size * 0.55))))
    line_h = int(size * 1.2)
    block_h = line_h * len(lines)
    y0 = {"top": margin, "center": (h - block_h) // 2}.get(cfg.get("position"), h - margin - block_h)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    if cfg.get("box_color"):
        pad = size // 2
        d.rounded_rectangle([margin - pad, y0 - pad, w - margin + pad, y0 + block_h + pad // 2],
                            radius=pad, fill=_rgba(cfg["box_color"]))
    for i, line in enumerate(lines):
        d.text((w // 2, y0 + i * line_h), line, font=font, anchor="ma", fill=_rgba(cfg.get("color", "#FFFFFF")),
               stroke_width=cfg.get("stroke_width", 0), stroke_fill=_rgba(cfg.get("stroke_color", "#000000")))
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


# Headline variants tested against each other. Every one says plainly that the photo is made by AI.
HOOKS = {
    "h1": ("ЭТО ФОТО ИИ", "Хочешь так же?", "Повтори со своим лицом · кнопка «Перейти»"),
    "h2": ("ФОТО СОЗДАНО ИИ", "Это не фотосессия", "Сделай такое по своему селфи · «Перейти»"),
    "h3": ("ЭТО ФОТО ИИ", "А если с твоим лицом?", "Загрузи селфи по кнопке «Перейти»"),
    "h4": ("НЕЙРОФОТО · ЭТО ФОТО ИИ", "Без фотографа", "Такое же фото с тобой · кнопка «Перейти»"),
}


def _spaced(d, xy, text, font, fill, spacing):
    """Letter-spaced small caps line, centred on xy (anchor middle-bottom)."""
    widths = [d.textlength(ch, font=font) for ch in text]
    total = sum(widths) + spacing * (len(text) - 1)
    x = xy[0] - total / 2
    for ch, cw in zip(text, widths):
        d.text((x, xy[1]), ch, font=font, anchor="ls", fill=fill)
        x += cw + spacing


def render_hook(img: Image.Image, kicker: str, title: str, line: str, cfg: dict) -> Image.Image:
    """Hook style: letter-spaced "ЭТО ФОТО ИИ" label, large italic serif headline, thin rule, call to action."""
    w, h = img.size
    img = _shade_bottom(img, 0.6, cfg.get("shade_strength", 175))
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    color = _rgba(cfg.get("color", "#FFFFFF"))
    soft = color[:3] + (215,)
    # call to action at the bottom
    lf = _font(cfg.get("body_font", "fonts/Inter.ttf"), max(14, int(w * 0.034)), 500)
    y = h - int(h * 0.07)
    d.text((w // 2, y), line, font=lf, anchor="ms", fill=soft)
    # thin rule
    y -= int(h * 0.04)
    rw = int(w * 0.09)
    d.line([(w // 2 - rw, y), (w // 2 + rw, y)], fill=soft, width=max(1, w // 600))
    # headline: italic serif, shrinks to fit, wraps to two lines if needed
    y -= int(h * 0.03)
    size = int(w * 0.115)
    tpath = cfg.get("hook_font", "fonts/PlayfairDisplay-Italic.ttf")
    while True:
        tf = _font(tpath, size, 450)
        words, lines = title.split(), [title]
        if d.textlength(title, font=tf) > w * 0.86 and len(words) > 1:
            best = min(range(1, len(words)), key=lambda i: abs(d.textlength(" ".join(words[:i]), font=tf)
                                                                - d.textlength(" ".join(words[i:]), font=tf)))
            lines = [" ".join(words[:best]), " ".join(words[best:])]
        if max(d.textlength(t, font=tf) for t in lines) <= w * 0.86 or size < w * 0.06:
            break
        size = int(size * 0.92)
    lh = int(size * 1.12)
    for t in reversed(lines):
        d.text((w // 2, y), t, font=tf, anchor="ms", fill=color)
        y -= lh
    # letter-spaced label
    kf = _font(cfg.get("body_font", "fonts/Inter.ttf"), max(12, int(w * 0.031)), 600)
    _spaced(d, (w // 2, y + int(lh * 0.05)), kicker, kf, soft, spacing=w * 0.008)
    alpha = layer.getchannel("A")
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    shadow.putalpha(alpha.filter(ImageFilter.GaussianBlur(max(2, w // 250))).point(lambda a: int(a * 0.8)))
    out = Image.alpha_composite(img.convert("RGBA"), shadow)
    return Image.alpha_composite(out, layer).convert("RGB")


def render(image_bytes: bytes, text: str, cfg: dict, body: str = "", variant: str = "prompt") -> bytes:
    cw, ch = cfg.get("canvas", [1000, 1778])
    src = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("RGB")
    # Crop to the canvas aspect without stretching. Scale down large photos; scale small ones up
    # only a little (at most 1.6x), so the text is drawn crisp at a normal pin size without visible blur.
    need = max(cw / src.width, ch / src.height)
    scale = need if need <= 1.0 else min(need, 1.6)
    w = round(min(src.width, src.height * cw / ch) * scale)
    h = round(w * ch / cw)
    img = ImageOps.fit(src, (w, h), Image.LANCZOS)
    if variant in HOOKS or variant == "hook":
        img = render_hook(img, *HOOKS.get(variant, HOOKS["h1"]), cfg)
    elif cfg.get("style") == "prompt" and body:
        img = render_prompt(img, cfg.get("title", "Prompt"), body, cfg)
    elif text:
        img = render_caption(img, text, cfg)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=95, optimize=True, subsampling=0)
    return out.getvalue()
