"""Configuration loaded from environment variables / .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    bot_token: str
    gemini_api_key: str
    gemini_model: str
    gemini_proxy: str
    groq_api_key: str
    groq_model: str
    db_path: str
    openrouter_api_key: str = ""
    openrouter_model: str = "nvidia/nemotron-3.5-lightning:free"
    defense_duration_sec: int = 25
    vote_duration_sec: int = 45
    wiretap_minutes: int = 3
    parrot_minutes: int = 5
    title_minutes: int = 30
    bribe_cost: int = 30
    starting_points: int = 100


def _parse_int_set(raw: str) -> set[int]:
    out: set[int] = set()
    for part in raw.split(","):
        s = part.strip()
        if s.lstrip("-").isdigit():
            out.add(int(s))
    return out


ROOT_USER_IDS: set[int] = _parse_int_set(os.getenv("ROOT_USER_IDS", ""))
ROOT_USERNAMES: set[str] = {
    u.strip().lstrip("@").lower()
    for u in os.getenv("ROOT_USERNAMES", "").split(",")
    if u.strip()
}
IGNORED_CHAT_TITLES: set[str] = {"кабардинцы"}


def is_ignored_chat(chat: object) -> bool:
    if chat is None:
        return False
    title = (getattr(chat, "title", None) or "").strip().lower()
    if title and any(ig in title for ig in IGNORED_CHAT_TITLES):
        return True
    cid = getattr(chat, "id", None)
    extra = {x.strip().lower() for x in os.getenv("IGNORED_CHATS", "").split(",") if x.strip()}
    return (title in extra) or (cid is not None and str(cid) in extra)


def is_root_user(user: object) -> bool:
    if user is None:
        return False
    uid = getattr(user, "id", None)
    if isinstance(uid, int) and uid in ROOT_USER_IDS:
        return True
    uname = (getattr(user, "username", None) or "").lstrip("@").lower()
    return uname in ROOT_USERNAMES


def load_settings() -> Settings:
    return Settings(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3-flash-preview").strip(),
        gemini_proxy=os.getenv("HTTPS_PROXY", "").strip(),
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b").strip(),
        db_path=os.getenv("DB_PATH", "tribunal.db").strip(),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
        openrouter_model=os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3.5-lightning:free").strip(),
    )
