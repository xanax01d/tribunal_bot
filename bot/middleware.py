"""Rate-limiting middleware to prevent command spam and protect LLM quotas."""

from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.config import is_ignored_chat, is_root_user
from bot.llm import reset_chat_kindness, set_chat_kindness

HEAVY_COMMANDS = {
    "суд", "sud", "court",
    "summary", "саммари", "итоги", "tldr",
    "газета", "news", "чп",
    "подстава", "fake", "фейк",
    "рожа", "ава", "roast_ava",
    "справка", "psycho", "durka",
    "переобулся", "flipflop", "pereobulsya",
    "срач", "бой", "fight",
    "пиздеж", "пиздёж", "перевод", "bs",
    "полиграф", "polygraph",
    "шип", "свадьба", "ship",
    "цитата", "quote", "рандом", "random_quote",
    "хуйня", "доеб", "доёб", "doeb",
    "дуэль", "duel",
    "ограбить", "rob",
    "гороскоп", "horoscope",
    "пародия", "parody", "клон",
    "исповедь", "confess",
    "отмазка", "excuse", "адвокат",
    "рулетка", "roulette", "казино",
    "психотип", "psyche", "портрет",
    "оракул", "oracle", "шар",
    "лотерея", "lottery", "котёл",
    "дилемма", "dilemma", "крыса",
    "барабан", "drum", "курок",
    "лутбокс", "коробка", "lootbox",
    "дебаты", "debate",
    "эпитафия", "rip",
    "взлом", "hack",
    "атмосфера", "климат", "weather",
    "анекдот", "joke",
    "резюме", "hh", "resume",
    "оскар", "oscar",
    "погоняло", "кличка", "nick",
    "подкат", "rizz", "flirt",
    "налог", "фнс", "tax",
    "срочно", "молния", "breaking",
    "таро", "tarot",
    "консилиум", "consilium",
    "стартап", "startup",
    "дворянин", "noble",
    "тост", "toast",
    "скан", "рентген", "scan",
    "кино", "movie", "фильм",
    "проклятие", "curse",
    "книга", "биография", "book",
    "послать", "sendoff",
    "выбор", "wyr",
    "рецепт", "recipe",
    "штраф", "fine",
    "паспорт", "passport",
    "фанфик", "fanfic", "ситком",
    "разбор", "скрин", "фото", "roast_pic",
    "фактчек", "factcheck", "пруф", "факт",
    "вброс", "срачтема", "vbros", "bait",
    "допрос", "интервью", "interrogation",
    "разведка", "intel", "аналитика",
}

_COMMAND_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("рулетка", "roulette", "казино"),
    ("суд", "sud", "court"),
    ("дуэль", "duel"),
    ("ограбить", "rob"),
    ("рейд", "raid"),
    ("шип", "свадьба", "ship"),
    ("анекдот", "joke"),
    ("гороскоп", "horoscope"),
    ("газета", "news", "чп"),
    ("summary", "саммари", "итоги", "tldr"),
    ("подстава", "fake", "фейк"),
    ("рожа", "ава", "roast_ava"),
    ("справка", "psycho", "durka"),
    ("переобулся", "flipflop", "pereobulsya"),
    ("срач", "бой", "fight"),
    ("пиздеж", "пиздёж", "перевод", "bs"),
    ("полиграф", "polygraph"),
    ("цитата", "quote"),
    ("доеб", "хуйня", "доёб", "doeb"),
    ("лотерея", "lottery", "котёл"),
    ("дилемма", "dilemma", "крыса"),
    ("барабан", "drum", "курок"),
    ("лутбокс", "коробка", "lootbox"),
    ("дебаты", "debate"),
    ("взлом", "hack"),
    ("таро", "tarot"),
    ("штраф", "fine"),
    ("паспорт", "passport"),
    ("допрос", "интервью", "interrogation"),
    ("таймаут", "timeout", "кд", "cooldown"),
)

COMMAND_ALIASES: dict[str, str] = {
    alias: group[0]
    for group in _COMMAND_ALIAS_GROUPS
    for alias in group
}

GAME_COMMANDS: set[str] = {
    "рулетка", "дуэль", "ограбить", "взлом", "рейд",
    "ставка", "bet",
    "лотерея", "дилемма", "барабан", "лутбокс", "дебаты",
}


def normalize_command_name(cmd: str) -> str:
    clean = cmd.strip().lstrip("/").split("@")[0].lower()
    return COMMAND_ALIASES.get(clean, clean)


def format_cooldown(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} сек."
    mins, secs = divmod(seconds, 60)
    if mins < 60:
        return f"{mins} мин. {secs} сек." if secs else f"{mins} мин."
    hours, mins = divmod(mins, 60)
    return f"{hours} ч. {mins} мин." if mins else f"{hours} ч."

CHAT_WIDE_COMMANDS = {
    "суд", "sud", "court",
    "summary", "саммари", "итоги", "tldr",
    "газета", "news", "чп",
    "срач", "бой", "fight",
    "лотерея", "lottery", "котёл",
    "дилемма", "dilemma", "крыса",
    "барабан", "drum", "курок",
    "лутбокс", "коробка", "lootbox",
    "дебаты", "debate",
    "атмосфера", "климат", "weather",
    "оскар", "oscar",
    "рейд", "raid",
}


class CooldownMiddleware(BaseMiddleware):
    """Per-user and per-chat command cooldowns with silent duplicate suppression."""

    def __init__(
        self,
        user_heavy_sec: int = 10,
        user_light_sec: int = 3,
        chat_wide_sec: int = 15,
    ) -> None:
        self.user_heavy_sec = user_heavy_sec
        self.user_light_sec = user_light_sec
        self.chat_wide_sec = chat_wide_sec
        self._user_last: dict[tuple[int, int], float] = {}
        self._chat_last: dict[tuple[int, str], float] = {}
        self._custom_last: dict[tuple[int, int, str], float] = {}
        self._warned_until: dict[tuple[int, int], float] = {}

    def check_custom_cooldown(
        self,
        chat_id: int,
        user_id: int,
        cmd: str,
        cooldown_sec: int,
        now: float | None = None,
    ) -> tuple[bool, int]:
        if cooldown_sec <= 0:
            return True, 0
        ts = time.monotonic() if now is None else now
        canonical = normalize_command_name(cmd)
        key = (chat_id, user_id, canonical)
        last = self._custom_last.get(key)
        if last is not None and ts - last < cooldown_sec:
            return False, max(1, int(cooldown_sec - (ts - last)))
        self._custom_last[key] = ts
        return True, 0

    def check_allowed(
        self, chat_id: int, user_id: int, cmd: str, now: float | None = None
    ) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        is_heavy = cmd in HEAVY_COMMANDS
        u_cd = self.user_heavy_sec if is_heavy else self.user_light_sec

        u_key = (chat_id, user_id)
        last_u = self._user_last.get(u_key, 0.0)
        if ts - last_u < u_cd:
            return False, max(1, int(u_cd - (ts - last_u)) + 1)

        if cmd in CHAT_WIDE_COMMANDS:
            c_key = (chat_id, cmd)
            last_c = self._chat_last.get(c_key, 0.0)
            if ts - last_c < self.chat_wide_sec:
                return False, max(1, int(self.chat_wide_sec - (ts - last_c)) + 1)
            self._chat_last[c_key] = ts

        self._user_last[u_key] = ts
        return True, 0

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        db = data.get("db")
        if isinstance(event, CallbackQuery):
            if event.message and is_ignored_chat(event.message.chat):
                return None
            if (
                db is not None
                and event.from_user
                and event.message
                and not is_root_user(event.from_user)
                and await db.is_user_ignored(event.message.chat.id, event.from_user.id)
            ):
                cdata = event.data or ""
                if not cdata.startswith(("vote:", "boost:", "bribe:", "udo:")):
                    try:
                        await event.answer()
                    except Exception:
                        pass
                    return None
            return await handler(event, data)

        if not isinstance(event, Message) or not event.from_user:
            return await handler(event, data)
        if is_ignored_chat(event.chat):
            return None

        raw_text = (event.text or event.caption or "").strip()
        chat_id = event.chat.id
        user_id = event.from_user.id

        kindness_token = None
        if db is not None:
            kindness_token = set_chat_kindness(
                await db.get_effective_kindness(chat_id, user_id)
            )
        try:
            if (
                db is not None
                and not is_root_user(event.from_user)
                and await db.is_user_ignored(chat_id, user_id)
            ):
                if raw_text.startswith("/"):
                    cmd = raw_text[1:].split()[0].split("@")[0].lower()
                    if cmd not in ("суд", "sud", "court"):
                        return None
                else:
                    # Let non-command messages reach on_chat_message only for court defense capture.
                    return await handler(event, data)

            if not event.text:
                return await handler(event, data)

            text = event.text.strip()
            if not text.startswith("/"):
                return await handler(event, data)

            cmd = text[1:].split()[0].split("@")[0].lower()
            now = time.monotonic()

            allowed, left = self.check_allowed(chat_id, user_id, cmd, now=now)
            if allowed:
                canonical = normalize_command_name(cmd)
                if db is not None and canonical in GAME_COMMANDS and await db.is_games_stopped(chat_id):
                    try:
                        await event.reply("🎮 Игры и ставки в этом чате сейчас на паузе (админ включил /стопигры).")
                    except Exception:
                        pass
                    return None
                if db is not None and canonical not in ("рулетка", "таймаут"):
                    custom_cd = await db.get_command_cooldown(chat_id, canonical)
                    if custom_cd is not None and custom_cd > 0:
                        ok_custom, left_custom = self.check_custom_cooldown(
                            chat_id, user_id, canonical, custom_cd, now=now
                        )
                        if not ok_custom:
                            try:
                                await event.reply(
                                    f"⏳ Таймаут на /{cmd}! Подожди ещё {format_cooldown(left_custom)}."
                                )
                            except Exception:
                                pass
                            return None
                return await handler(event, data)

            w_key = (chat_id, user_id)
            if now >= self._warned_until.get(w_key, 0.0):
                self._warned_until[w_key] = now + left
                try:
                    await event.reply(f"⏳ Не части, братан! Подожди ещё {left} сек.")
                except Exception:
                    pass
            return None
        finally:
            if kindness_token is not None:
                reset_chat_kindness(kindness_token)
