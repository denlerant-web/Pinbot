"""Unique pin texts per account, so accounts never publish identical text (anti-spam)."""
import random

from pydantic import BaseModel, Field

from .settings import env

MODEL = env("PINBOT_MODEL", "claude-opus-5-5")  # set claude-haiku-5-5 to make it ~40x cheaper


class PinText(BaseModel):
    title: str = Field(description="Pin title, max 90 characters")
    description: str = Field(description="Pin description, 200-450 characters, ends with hashtags if asked")
    overlay: str = Field(description="Short text drawn on the image, max 45 characters")
    alt_text: str = Field(description="What is in the photo, for accessibility, max 200 characters")


PROMPT = """Write Pinterest pin texts for one photo.
Source text for the photo (usually the AI image-generation prompt that made this photo; may be empty): {caption}
The pin shares this prompt so people can make a similar photo. Title and description should make people want to save it and try the prompt.
Account language: {language}. Tone: {tone}. Hashtags at the end of the description: {hashtags}.
Board: {board}.
Make the wording clearly different from these texts already used on other accounts or earlier pins:
{avoid}
Do not copy the caption word for word. No prices, no promises you cannot know are true, no links."""


def generate(photo_caption: str, account: dict, avoid: list[str]) -> PinText:
    if not env("ANTHROPIC_API_KEY"):
        return _fallback(photo_caption, account)
    import anthropic
    client = anthropic.Anthropic()
    resp = client.messages.parse(
        model=MODEL, max_tokens=2000, output_config={"effort": "low"},
        messages=[{"role": "user", "content": PROMPT.format(
            caption=photo_caption or "(none)", language=account.get("language", "ru"),
            tone=account.get("tone", "neutral"), hashtags=account.get("hashtags", 0),
            board=account.get("board", ""), avoid="\n".join(f"- {a}" for a in avoid[-15:]) or "(none)")}],
        output_format=PinText,
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        return _fallback(photo_caption, account)
    return resp.parsed_output


# Used when no API key is set: random combinations so texts still differ between accounts.
_OPEN = {"ru": ["Идея на заметку", "Сохраните себе", "Вдохновение дня", "Смотрите, как красиво", "Попробуйте так"],
         "en": ["Save this idea", "Daily inspiration", "Worth a look", "Try this", "Love this look"]}
_END = {"ru": ["Сохраняйте, чтобы не потерять.", "Больше идей на доске.", "Какая деталь нравится вам?"],
        "en": ["Save it for later.", "More ideas on the board.", "Which detail do you like most?"]}


_P_TITLE = ["Промпт для нейрофото: фотосессия в нейросети", "Готовый промпт для AI-фото по своему фото",
            "Нейрофотосессия по промпту: повторите это фото", "Промпт для фото в нейросети — копируйте",
            "AI фотосессия: готовый промпт для нейросети", "Промпт для нейрофотосессии со своим лицом"]
_P_INTRO = ["Готовый промпт для нейрофото 👇", "Промпт для AI фотосессии, чтобы сделать такое же фото 📸",
            "Копируйте промпт для нейросети и пробуйте со своим фото ✨",
            "Такую нейрофотосессию можно сделать по этому промпту 👇"]
_P_CTA = ["👉 Нажмите «Перейти», чтобы сделать такое фото со своим лицом в Telegram-боте.",
          "👉 Жмите «Перейти»: в Telegram-боте можно создать такое нейрофото по своему фото.",
          "👉 Нажмите «Перейти» и сделайте свою AI фотосессию по этому промпту в Telegram.",
          "👉 Хотите такое же фото? Нажмите «Перейти» — бот сделает его по вашему селфи."]
_KEYWORDS = ["нейрофото", "нейрофотосессия", "промпт для фото", "промпты для нейросети", "AI фотосессия",
             "фото в нейросети", "ИИ фото", "генерация фото", "фотосессия без фотографа", "аватарка нейросеть",
             "идеи для фотосессии", "нейросеть по фото"]
_TAGS = ["#нейрофото", "#промпт", "#aiфото", "#нейросеть", "#промптыдляфото", "#нейрофотосессия",
         "#aiфотосессия", "#идеидляфото", "#фотосессия"]


def _fallback(caption: str, account: dict) -> PinText:
    if account.get("prompt_texts", True) and caption:
        tags = " ".join(random.sample(_TAGS, min(max(account.get("hashtags", 0), 5), len(_TAGS))))
        keys = ", ".join(random.sample(_KEYWORDS, 6)); keys = keys[0].upper() + keys[1:] + "."
        head = random.choice(_P_INTRO)
        cta = random.choice(_P_CTA)
        tail = f"{cta}\n\n{keys}\n{tags}"
        room = 800 - len(head) - len(tail) - 6
        body = caption if len(caption) <= room else caption[:room - 1].rsplit(" ", 1)[0] + "…"
        return PinText(title=random.choice(_P_TITLE)[:100], description=f"{head}\n{body}\n\n{tail}",
                       overlay="Prompt", alt_text=("Нейрофото по промпту: " + caption)[:200])
    return _fallback_generic(caption, account)


def _fallback_generic(caption: str, account: dict) -> PinText:
    lang = "ru" if account.get("language", "ru") == "ru" else "en"
    head = random.choice(_OPEN[lang])
    body = (caption[:300] + " ") if caption else ""
    return PinText(title=f'{head}: {account.get("board", "")}'[:90],
                   description=(body + random.choice(_END[lang]))[:800],
                   overlay=head, alt_text=(caption or account.get("board", ""))[:200])
