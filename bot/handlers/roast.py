"""BS-translator, polygraph, criminal dossier, and active curse interceptor."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import html
import io
import json
import logging
import random
import re
import time
from typing import Optional
from urllib.parse import quote_plus

import aiohttp

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    FSInputFile,
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputSticker,
    Message,
    ReactionTypeEmoji,
    User,
)

from bot.config import is_ignored_chat, is_root_user
from bot.db import Database
from bot.handlers.chaos import capture_interrogation_answer
from bot.handlers.court import (
    _apply_chat_title,
    _fetch_avatar_bytes,
    capture_defense,
    restore_chat_tag,
)
from bot.handlers.games import capture_debate_arg
from bot.images import (
    generate_fake_dm_screenshot,
    generate_marriage_cert,
    generate_newspaper,
    generate_polygraph,
    generate_psych_note,
    generate_quote_card,
    generate_shame_poster,
    generate_weekly_poster,
    quote_image_to_sticker_png,
)
from bot.llm import (
    CHAT_FALLBACK_REPLY,
    FALLBACK_TITLES,
    TribunalBrain,
    _should_use_web_search,
    extract_text_from_document,
    mock_parrot_text,
)

router = Router(name="roast")
_POINTS_LAST_EARNED: dict[tuple[int, int], float] = {}
_MENTION_REPLY_LAST: dict[tuple[int, int], float] = {}
MENTION_COOLDOWN_SEC = 4.0
MENTION_COALESCE_SEC = 1.5
MENTION_COALESCE_MAX_ITEMS = 6
_REACTION_LAST_AT: dict[int, float] = {}
_MEMORY_TRIGGER_LAST: dict[tuple[int, int], float] = {}
_EVENT_TRIGGER_LAST: dict[tuple[int, int], float] = {}
_TIKTOK_LAST_AT: dict[int, float] = {}
_TIKTOK_URL_RE = re.compile(
    r"https?://(?:(?:www|m|vm|vt)\.)?tiktok\.com/[^\s<>\"'\)\]]+",
    flags=re.IGNORECASE,
)
_SOCIAL_VIDEO_URL_RE = re.compile(
    r"https?://(?:"
    r"(?:(?:www|m|vm|vt)\.)?tiktok\.com/[^\s<>\"'\)\]]+"
    r"|(?:www\.|m\.)?instagram\.com/(?:reel|reels|p|share/reel)/[^\s<>\"'\)\]]+"
    r"|instagr\.am/(?:reel|p)/[^\s<>\"'\)\]]+"
    r"|(?:www\.|m\.)?youtube\.com/shorts/[^\s<>\"'\)\]]+"
    r"|(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/[^/\s]+/status/\d+[^\s<>\"'\)\]]*"
    r")",
    flags=re.IGNORECASE,
)


def _extract_tiktok_url(text: str) -> str:
    m = _TIKTOK_URL_RE.search(text or "")
    return m.group(0).rstrip(".,;:!?") if m else ""


def _extract_social_video_url(text: str) -> str:
    m = _SOCIAL_VIDEO_URL_RE.search(text or "")
    return m.group(0).rstrip(".,;:!?") if m else ""


def _parse_tiktok_universal_images(page_html: str) -> list[str]:
    """Extract image URLs from TikTok __UNIVERSAL_DATA_FOR_REHYDRATION__ JSON if present."""
    if not page_html:
        return []
    m = re.search(
        r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
        page_html,
        flags=re.I | re.S,
    )
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except Exception:
        return []
    scope = data.get("__DEFAULT_SCOPE__") or {}
    item = (
        (scope.get("webapp.video-detail") or {}).get("itemInfo", {}).get("itemStruct")
        or {}
    )
    imgs = (item.get("imagePost") or {}).get("images") or []
    urls: list[str] = []
    for im in imgs:
        url_list = (im.get("imageURL") or {}).get("urlList") or []
        if url_list:
            urls.append(str(url_list[0]))
    return urls


async def _fetch_tiktok_slideshow(url: str) -> list[str]:
    """Fetch slideshow image URLs for a TikTok photo post via tikwm API or HTML fallback."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    }
    timeout = aiohttp.ClientTimeout(total=10.0, connect=4.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            api_url = f"https://www.tikwm.com/api/?url={quote_plus(url)}"
            try:
                async with session.get(api_url, headers=headers) as resp:
                    if resp.status == 200:
                        payload = await resp.json(content_type=None)
                        imgs = ((payload or {}).get("data") or {}).get("images") or []
                        clean_imgs = [str(u).strip() for u in imgs if str(u).strip().startswith("http")]
                        if clean_imgs:
                            return clean_imgs
            except Exception as exc:
                logger.debug("tikwm slideshow lookup skipped for %s: %s", url, exc)

            try:
                async with session.get(url, headers=headers, allow_redirects=True) as resp:
                    if resp.status < 400:
                        html_body = await resp.text(errors="ignore")
                        parsed = _parse_tiktok_universal_images(html_body)
                        if parsed:
                            return parsed
            except Exception as exc:
                logger.debug("TikTok HTML slideshow fallback skipped for %s: %s", url, exc)
    except Exception as exc:
        logger.debug("TikTok slideshow session failed: %s", exc)
    return []


async def _send_tiktok_slideshow(
    bot: Bot, chat_id: int, image_urls: list[str], caption: str
) -> bool:
    """Download TikTok slideshow images and send them as photo or media group(s)."""
    if not image_urls:
        return False
    timeout = aiohttp.ClientTimeout(total=12.0, connect=4.0)
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    async def _dl(session: aiohttp.ClientSession, img_url: str) -> Optional[bytes]:
        try:
            async with session.get(img_url, headers=headers) as resp:
                if resp.status >= 400:
                    return None
                raw = await resp.content.read(10 * 1024 * 1024)
                return raw if raw else None
        except Exception:
            return None

    async with aiohttp.ClientSession(timeout=timeout) as session:
        downloaded = await asyncio.gather(*(_dl(session, u) for u in image_urls[:20]))

    blobs = [b for b in downloaded if b]
    if not blobs:
        return False
    if len(blobs) == 1:
        await bot.send_photo(
            chat_id=chat_id,
            photo=BufferedInputFile(blobs[0], filename="slide_1.jpg"),
            caption=caption,
        )
        return True

    for batch_start in range(0, len(blobs), 10):
        chunk = blobs[batch_start : batch_start + 10]
        media = [
            InputMediaPhoto(
                media=BufferedInputFile(b, filename=f"slide_{batch_start + idx + 1}.jpg"),
                caption=caption if (batch_start == 0 and idx == 0) else None,
            )
            for idx, b in enumerate(chunk)
        ]
        await bot.send_media_group(chat_id=chat_id, media=media)
    return True


def _extract_og_video_url(page_html: str) -> str:
    """Extract direct MP4 video URL from og:video / twitter:player:stream meta tags."""
    if not page_html:
        return ""
    for pat in (
        r'<meta[^>]+property=["\']og:video(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:video(?::secure_url)?["\']',
        r'<meta[^>]+name=["\']twitter:player:stream["\'][^>]+content=["\']([^"\']+)["\']',
        r'"video_url"\s*:\s*"(https:[^"]+)"',
    ):
        m = re.search(pat, page_html, flags=re.I)
        if m:
            candidate = html.unescape(m.group(1)).replace("\\u0026", "&").replace("\\/", "/").strip()
            if candidate.startswith(("http://", "https://")):
                return candidate
    return ""


async def _fetch_instagram_reel_bytes(url: str) -> Optional[bytes]:
    """Fallback Instagram Reels downloader via public embed/mirror hosts (vxinstagram/kkinstagram/ddinstagram)."""
    from urllib.parse import urlparse

    parsed = urlparse(url)
    path_q = parsed.path or ""
    if parsed.query:
        path_q = f"{path_q}?{parsed.query}"
    mirrors = [
        f"https://www.vxinstagram.com{path_q}",
        f"https://www.kkinstagram.com{path_q}",
        f"https://ddinstagram.com{path_q}",
    ]
    headers = {
        "User-Agent": "TelegramBot (like TwitterBot)",
        "Accept": "text/html,application/xhtml+xml,*/*",
    }
    timeout = aiohttp.ClientTimeout(total=15.0, connect=5.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for m_url in mirrors:
                try:
                    async with session.get(m_url, headers=headers, allow_redirects=True) as resp:
                        if resp.status >= 400:
                            continue
                        ctype = (resp.headers.get("Content-Type") or "").lower()
                        if "video/" in ctype:
                            raw = await resp.content.read(48 * 1024 * 1024)
                            if len(raw) > 10_000:
                                return raw
                            continue
                        page = await resp.text(errors="ignore")
                        vid_url = _extract_og_video_url(page)
                        if not vid_url:
                            continue
                        async with session.get(
                            vid_url,
                            headers={"User-Agent": "Mozilla/5.0"},
                            allow_redirects=True,
                        ) as vresp:
                            if vresp.status < 400:
                                raw = await vresp.content.read(48 * 1024 * 1024)
                                if len(raw) > 10_000:
                                    return raw
                except Exception as exc:
                    logger.debug("IG mirror %s failed: %s", m_url, exc)
    except Exception as exc:
        logger.debug("IG fallback session failed: %s", exc)
    return None


async def _download_and_send_tiktok(
    message: Message, bot: Bot, url: str, explicit_cmd: bool = False
) -> None:
    import os
    import shutil
    import tempfile

    ytdlp = shutil.which("yt-dlp") or "/usr/local/bin/yt-dlp"
    if not os.path.exists(ytdlp):
        if explicit_cmd:
            await message.reply("На сервере не найден `yt-dlp`.")
        return

    chat_id = message.chat.id
    author = (
        _display_name(message.from_user.username, message.from_user.full_name)
        if message.from_user
        else "Участник"
    )
    raw_txt = (message.text or message.caption or "").strip()
    extra_note = raw_txt.replace(url, "").strip()
    if explicit_cmd:
        for cmd_prefix in ("/tiktok", "/тикток", "/tt", "/reels", "/shorts", "/video", "/видео"):
            if extra_note.lower().startswith(cmd_prefix):
                extra_note = extra_note[len(cmd_prefix):].strip()
                break
    caption = f"🎬 {author}" + (f": {extra_note[:200]}" if extra_note else "")

    try:
        await message.delete()
    except Exception:
        pass

    try:
        await bot.send_chat_action(chat_id, "upload_photo" if "/photo/" in url.lower() else "upload_video")
    except Exception:
        pass

    is_tiktok = bool(_extract_tiktok_url(url))
    if is_tiktok and "/photo/" in url.lower():
        slides = await _fetch_tiktok_slideshow(url)
        if slides and await _send_tiktok_slideshow(bot, chat_id, slides, caption):
            return
        if explicit_cmd:
            await bot.send_message(chat_id, "Не удалось вытянуть слайдшоу из TikTok.")
        return

    with tempfile.TemporaryDirectory() as tmpdir:
        out_tpl = os.path.join(tmpdir, "tt.%(ext)s")
        base_args = [
            ytdlp,
            "--no-playlist",
            "--max-filesize",
            "48M",
            "-S",
            "vcodec:h264,res:720,ext:mp4:m4a",
            "-f",
            "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
            "--merge-output-format",
            "mp4",
            "-o",
            out_tpl,
        ]
        err_b = b""
        try:
            proc = await asyncio.create_subprocess_exec(
                *base_args,
                url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, err_b = await asyncio.wait_for(proc.communicate(), timeout=55.0)
        except Exception as exc:
            logger.debug("Social video download timeout/error for %s: %s", url, exc)

        video_exts = (".mp4", ".mov", ".webm", ".mkv", ".m4v")
        files = [
            os.path.join(tmpdir, fn)
            for fn in os.listdir(tmpdir)
            if not fn.endswith(".part") and os.path.isfile(os.path.join(tmpdir, fn))
        ]
        video_files = [f for f in files if f.lower().endswith(video_exts)]

        # Retry YouTube Shorts with android/ios player_client if default failed
        if not video_files and "youtube.com/shorts/" in url.lower():
            try:
                proc2 = await asyncio.create_subprocess_exec(
                    *base_args,
                    "--extractor-args",
                    "youtube:player_client=android,ios",
                    url,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, err_b = await asyncio.wait_for(proc2.communicate(), timeout=45.0)
                files = [
                    os.path.join(tmpdir, fn)
                    for fn in os.listdir(tmpdir)
                    if not fn.endswith(".part") and os.path.isfile(os.path.join(tmpdir, fn))
                ]
                video_files = [f for f in files if f.lower().endswith(video_exts)]
            except Exception as exc:
                logger.debug("YouTube Shorts android fallback failed for %s: %s", url, exc)

        if not video_files:
            if is_tiktok:
                slides = await _fetch_tiktok_slideshow(url)
                if slides and await _send_tiktok_slideshow(bot, chat_id, slides, caption):
                    return
            if "instagram.com" in url.lower() or "instagr.am" in url.lower():
                ig_bytes = await _fetch_instagram_reel_bytes(url)
                if ig_bytes:
                    try:
                        await bot.send_video(
                            chat_id=chat_id,
                            video=BufferedInputFile(ig_bytes, filename="reel.mp4"),
                            caption=caption,
                            supports_streaming=True,
                        )
                        return
                    except Exception as exc:
                        logger.warning("IG send_video failed: %s", exc)
            err_s = err_b.decode("utf-8", errors="ignore")[:160] if err_b else ""
            logger.debug("Social video no output file for %s: %s", url, err_s)
            if explicit_cmd:
                await bot.send_message(chat_id, "Не получилось вытянуть видео или слайдшоу (возможно, приватное или > 48 МБ).")
            return

        video_path = max(video_files, key=os.path.getsize)
        if os.path.getsize(video_path) > 49 * 1024 * 1024:
            if explicit_cmd:
                await bot.send_message(chat_id, "Видео тяжелее 49 МБ — Telegram не пропустит.")
            return

        try:
            await bot.send_video(
                chat_id=chat_id,
                video=FSInputFile(video_path),
                caption=caption,
                supports_streaming=True,
            )
        except Exception as exc:
            logger.warning("TikTok send_video failed: %s", exc)
            if explicit_cmd:
                await bot.send_message(chat_id, "Видео скачалось, но не отправилось в чат.")
_FUTURE_EVENT_RE = re.compile(
    r"\b(завтра|послезавтра)\s+(?:у\s+меня\s+)?(?:будет\s+)?(собес\w*|интервью|экзамен\w*|зач[её]т\w*|поездк\w*|рейс\w*|пол[её]т\w*|защит\w*|встреч\w*|свидани\w*|операци\w*|др|день\s+рождения|выступлени\w*|турнир\w*|тест\w*|переезд\w*)",
    flags=re.IGNORECASE,
)
_IMPORTANT_FACT_RE = re.compile(
    r"(?:\bя\s+(?:купил|купила|устроился|устроилась|переехал|переехала|бросил|бросила|поступил|поступила|завёл|завела|уволился|уволилась|женюсь|выхожу\s+замуж|сдал|сдала)\b|\bу\s+меня\s+(?:др|день\s+рождения|новая\s+работа|новая\s+тачка|интервью|собес|экзамен)\b)",
    flags=re.IGNORECASE,
)
REACTION_COOLDOWN_SEC = 900.0
REACTION_CHANCE = 0.08
logger = logging.getLogger(__name__)


def _display_name(username: Optional[str], full_name: Optional[str]) -> str:
    if username:
        return f"@{username}"
    return full_name or "Безымянный"


def _extract_mentions(text: str) -> list[str]:
    return re.findall(r"@([A-Za-z0-9_]{3,})", text or "")


async def _require_admin(message: Message, bot: Bot) -> bool:
    if not message.from_user:
        return False
    if is_root_user(message.from_user):
        return True
    if message.chat.type in ("group", "supergroup"):
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status not in ("administrator", "creator"):
            await message.reply("⚖️ Эта команда доступна только админам чата!")
            return False
    return True


_HELP_SECTIONS: dict[str, tuple[str, str]] = {
    "home": (
        "⚖️ <b>ТРИБУНАЛ ЧАТА — НАВИГАТОР</b>",
        "<blockquote>💬 Просто тегни бота или ответь реплаем — он понимает текст, фото, стикеры, гифки, голосовые, документы, ссылки и умеет сам искать в архиве и интернете.</blockquote>\n\n"
        "<b>Выбери раздел ниже:</b>\n"
        "• ⚖️ <b>Суд и кары</b> — суд присяжных, фактчек, полиграф, досье\n"
        "• 🔎 <b>Ассистент и память</b> — веб-поиск, YouTube, PDF/DOCX, дайджест, память\n"
        "• 🔥 <b>Прожарка и фан</b> — цитаты, переводы, срачи, карточки, нейро-сценки\n"
        "• 🎮 <b>Экономика и игры</b> — дуэли, рулетка, ограбления, магазин, выписка\n"
        "• 🛡 <b>Админка и LLM</b> — пульт, диагностика, ротация моделей, модерация",
    ),
    "court": (
        "⚖️ <b>СУД, КАРЫ И ДОСЬЕ</b>",
        "<blockquote><b>Основные команды:</b></blockquote>\n"
        "• <code>/суд</code> — завести дело с магшотом, 25с оправдания и присяжными\n"
        "• <code>/стопсуд</code> — принудительно закрыть зависшее заседание (адм.)\n"
        "• <code>/пиздеж</code> — переводчик с пиздабольского (реплаем)\n"
        "• <code>/фактчек</code> — проверка утверждения через поиск\n"
        "• <code>/полиграф</code> — детектор лжи с графиком (реплаем)\n"
        "• <code>/дело</code> — личное дело, ходки и баллы\n"
        "• <code>/помиловать</code> — снять прослушку/клоуна/тег (адм.)",
    ),
    "ai": (
        "🔎 <b>АССИСТЕНТ, ПОИСК И ПАМЯТЬ</b>",
        "<blockquote><b>Полезные LLM-инструменты:</b></blockquote>\n"
        "• <code>/найди [запрос]</code> — живой веб-поиск с ответом и ссылками\n"
        "• <code>/ссылка</code> / <code>/yt</code> — пересказ статьи, поста или YouTube-ролика\n"
        "• <code>/документ [вопрос]</code> — разбор PDF, DOCX, TXT и кода (реплаем на файл)\n"
        "• <code>/чтопропустил [N]</code> — чистый дайджест пропущенного без стёба\n"
        "• <code>/запомни [факт]</code> / <code>/забудь [слово]</code> — 2-уровневая память\n"
        "• <code>/память</code> — досье и глубокий архив фактов участника\n"
        "• <code>/расшифруй</code> — расшифровка голосового или кружка\n"
        "• <code>/переведи</code> — адаптивный перевод текста и мемов с фото\n"
        "• <code>/видео</code> (<code>/tt</code>, <code>/reels</code>, <code>/shorts</code>) — скачивание TikTok (видео и слайдшоу), Instagram Reels, YouTube Shorts и X (работает и по прямой ссылке в чате)",
    ),
    "fun": (
        "🔥 <b>ПРОЖАРКА, КАРТОЧКИ И ФАН</b>",
        "<blockquote><b>Контент и нейро-генераторы:</b></blockquote>\n"
        "• <code>/рожа</code> | <code>/разбор</code> — прожарка аватарки и разбор фото/скрина\n"
        "• <code>/цитата</code> | <code>/цитаты</code> — карточка цитаты и цитатник чата\n"
        "• <code>/переобулся</code> | <code>/срач</code> | <code>/хуйня</code> — конфликты и доёбы\n"
        "• <code>/чтобыло</code> | <code>/сценка</code> | <code>/совет_ии</code> — хроника и 3-LLM совет\n"
        "• <code>/помирить</code> | <code>/шип</code> | <code>/погоняло</code> — дипломатия и ЗАГС\n"
        "• <code>/справка</code> | <code>/паспорт</code> | <code>/резюме</code> | <code>/книга</code> | <code>/штраф</code> | <code>/эпитафия</code>\n"
        "• <code>/газета</code> | <code>/срочно</code> | <code>/подстава</code> | <code>/фанфик</code> | <code>/допрос</code>\n"
        "• <code>/психотип</code> | <code>/таро</code> | <code>/гороскоп</code> | <code>/оракул</code> | <code>/консилиум</code>",
    ),
    "econ": (
        "🎮 <b>ЭКОНОМИКА, PVP И ИГРЫ</b>",
        "<blockquote><b>Баланс, игры и /магазин:</b></blockquote>\n"
        "• <code>/баланс</code> | <code>/бонус</code> | <code>/выписка</code> — кошелёк, стрик и история баллов\n"
        "• <code>/магазин</code> — перки в БД, иммунитеты, страховка 3д, VIP-магнат 7д\n"
        "• <code>/передать</code> — перевод баллов (комиссия 5% в общак, 0% для VIP)\n"
        "• <code>/рулетка [ставка]</code> | <code>/ограбить</code> | <code>/взлом</code> (20 б.)\n"
        "• <code>/дуэль</code> | <code>/выбор</code> | <code>/ставка</code> | <code>/ачивки</code> | <code>/топ</code>\n"
        "• <code>/общак</code> | <code>/рейд</code> — казна чата (рейд от 100 б. в общаке)\n"
        "• <code>/дебаты</code> | <code>/барабан</code> | <code>/дилемма</code> | <code>/лутбокс</code> | <code>/лотерея</code> (адм.)",
    ),
    "admin": (
        "🛡 <b>АДМИНИСТРАЦИЯ И LLM</b>",
        "<blockquote><b>Управление чатом и диагностика:</b></blockquote>\n"
        "• <code>/админка</code> — пульт управления чатом/юзером в ЛС\n"
        "• <code>/health</code> / <code>/статус</code> — диагностика БД, RAG, аптайма и моделей\n"
        "• <code>/модель</code> | <code>/сброскд</code> | <code>/болталка</code> — настройка LLM\n"
        "• <code>/класс</code> | <code>/трейлер</code> | <code>/совместимость</code> | <code>/конституция</code> | <code>/доверие</code>\n"
        "• <code>/совет</code> | <code>/репорт</code> | <code>/состав</code> | <code>/разведка</code> — совет и отчёты\n"
        "• <code>/налог</code> | <code>/заказ</code> | <code>/казнь</code> | <code>/облава</code> | <code>/амнистия</code>\n"
        "• <code>/тихо</code> | <code>/лимит</code> | <code>/таймаут</code> | <code>/игнорировать</code> | <code>/all</code>\n"
        "• <code>/выдать</code> | <code>/списать</code> | <code>/логи</code> (рут)",
    ),
}


def _build_help_kb(owner_id: int, active: str = "home") -> InlineKeyboardMarkup:
    if active != "home":
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="⚖️ Суд", callback_data=f"help:cat:court:{owner_id}"),
                    InlineKeyboardButton(text="🔎 Ассистент", callback_data=f"help:cat:ai:{owner_id}"),
                    InlineKeyboardButton(text="🔥 Фан", callback_data=f"help:cat:fun:{owner_id}"),
                ],
                [
                    InlineKeyboardButton(text="🎮 Экономика", callback_data=f"help:cat:econ:{owner_id}"),
                    InlineKeyboardButton(text="🛡 Админка", callback_data=f"help:cat:admin:{owner_id}"),
                ],
                [
                    InlineKeyboardButton(text="◀️ Главная", callback_data=f"help:cat:home:{owner_id}"),
                ],
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚖️ Суд и кары", callback_data=f"help:cat:court:{owner_id}"),
                InlineKeyboardButton(text="🔎 Ассистент и память", callback_data=f"help:cat:ai:{owner_id}"),
            ],
            [
                InlineKeyboardButton(text="🔥 Прожарка и фан", callback_data=f"help:cat:fun:{owner_id}"),
                InlineKeyboardButton(text="🎮 Экономика и игры", callback_data=f"help:cat:econ:{owner_id}"),
            ],
            [
                InlineKeyboardButton(text="🛡 Админка и управление LLM", callback_data=f"help:cat:admin:{owner_id}"),
            ],
        ]
    )


@router.message(Command("start", "help"))
async def cmd_help(message: Message) -> None:
    uid = message.from_user.id if message.from_user else 0
    title, body = _HELP_SECTIONS["home"]
    await message.reply(
        f"{title}\n\n{body}",
        parse_mode="HTML",
        reply_markup=_build_help_kb(uid, active="home"),
    )


@router.callback_query(F.data.startswith("help:cat:"))
async def cb_help_category(callback: CallbackQuery) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer()
        return
    section = parts[2]
    try:
        owner_id = int(parts[3])
    except ValueError:
        owner_id = 0
    if owner_id and callback.from_user.id != owner_id:
        await callback.answer("Вызови свой /help, чтобы листать разделы!", show_alert=True)
        return
    title, body = _HELP_SECTIONS.get(section, _HELP_SECTIONS["home"])
    try:
        await callback.message.edit_text(
            f"{title}\n\n{body}",
            parse_mode="HTML",
            reply_markup=_build_help_kb(owner_id, active=section),
        )
    except Exception:
        pass
    await callback.answer()


@router.message(Command("помиловать", "pardon"))
async def cmd_pardon(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    if message.chat.type in ("group", "supergroup") and not is_root_user(message.from_user):
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status not in ("administrator", "creator"):
            await message.reply("⚖️ Помиловать может только админ чата, не выёбывайся.")
            return

    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            "🕊 Реплайни <code>/помиловать</code> на сообщение того, с кого снять прослушку/клоуна.",
            parse_mode="HTML",
        )
        return

    target = message.reply_to_message.from_user
    if target.id == message.from_user.id:
        await message.reply("🤡 Самого себя миловать нельзя! Проси другого админа или откупайся в /магазин.")
        return

    await db.upsert_user(
        message.chat.id, target.id, target.username or "", target.full_name
    )
    curse = await db.get_active_curse(message.chat.id, target.id)
    await db.clear_curse(message.chat.id, target.id)
    has_title, prev_tag = await db.clear_title_and_get_prev(message.chat.id, target.id)

    tag_restored = False
    if message.chat.type in ("group", "supergroup") and (has_title or prev_tag is not None):
        tag_restored = await restore_chat_tag(bot, message.chat.id, target.id, prev_tag)

    if not curse and not has_title and not tag_restored:
        await message.reply("🤷‍♂️ На этом персонаже и так нет ни прослушки, ни позорного тега.")
        return

    name = _display_name(target.username, target.full_name)
    extra = (
        f" (вернул старый тег «{html.escape(prev_tag)}»)"
        if tag_restored and prev_tag
        else (" (тег очищен)" if tag_restored else "")
    )
    await message.reply(
        f"🕊 <b>Помилован!</b> По указу админа с {html.escape(name)} сняты прослушка, клоун и позорный тег{extra}.",
        parse_mode="HTML",
    )


@router.message(Command("хуйня", "доеб", "доёб", "doeb"))
async def cmd_doeb(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    me = await bot.get_me()

    if message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message.from_user
        target_uid = target.id
        author_name = _display_name(target.username, target.full_name)
        target_text = (
            message.reply_to_message.text or message.reply_to_message.caption or ""
        ).strip() or "[просто существует в чате]"
        reply_to_id = message.reply_to_message.message_id
    else:
        args = (message.text or "").split()[1:]
        mentions = [a for a in args if a.startswith("@")]
        picked = (
            await db.get_user_by_username(chat_id, mentions[0])
            if mentions
            else None
        )
        if not picked:
            pair = await db.get_two_random_users(chat_id, exclude_ids=(me.id,))
            picked = pair[0] if pair else None
        if not picked:
            await message.reply("🤷‍♂️ Не до кого доебаться — в базе пока никого нет!")
            return
        target_uid = picked[0]
        author_name = picked[1]
        quotes = await db.get_user_old_quotes(chat_id, picked[0], limit=1)
        target_text = quotes[0] if quotes else "просто сидит молчит в чате"
        reply_to_id = message.message_id

    context = await db.get_user_context(chat_id, target_uid, limit=12)
    doeb = await brain.generate_doeb(author_name, target_text, context)
    await message.reply(
        f"🤨 <b>ДОЁБ С НИХУЯ // {html.escape(author_name)}</b>\n\n{html.escape(doeb)}",
        parse_mode="HTML",
        reply_to_message_id=reply_to_id,
    )


@router.message(Command("summary", "саммари", "итоги", "tldr"))
async def cmd_summary(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    parts = (message.text or "").split()
    arg = parts[1].strip().lower() if len(parts) > 1 else ""

    if arg.endswith(("м", "m")) and arg[:-1].isdigit():
        mins = max(5, min(180, int(arg[:-1])))
        seconds_ago = mins * 60
        period_label = f"за последние {mins} мин."
    else:
        raw_h = arg[:-1] if arg.endswith(("ч", "h")) else arg
        hours = max(1, min(24, int(raw_h))) if raw_h.isdigit() else 1
        seconds_ago = hours * 3600
        if hours == 1:
            period_label = "за последний 1 час"
        elif 2 <= hours <= 4:
            period_label = f"за последние {hours} часа"
        else:
            period_label = f"за последние {hours} часов"

    context = await db.get_context_since(message.chat.id, seconds_ago=seconds_ago, limit=250)
    if len(context) < 3:
        await message.reply(f"📝 {period_label.capitalize()} в чате почти никто не писал!")
        return

    wait_msg = await message.reply(f"📝 Читаю сообщения {period_label}...")
    summary = await brain.summarize_chat(context)

    try:
        await wait_msg.delete()
    except Exception:
        pass

    await message.reply(
        f"📝 <b>ЧЁ ПРОИСХОДИЛО В ЧАТЕ ({period_label})</b>\n\n"
        f"{html.escape(summary)}",
        parse_mode="HTML",
    )


@router.message(Command("подстава", "fake", "фейк"))
async def cmd_fake_dm(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    me = await bot.get_me()
    args = (message.text or "").split()[1:]
    mentions = [a for a in args if a.startswith("@")]

    id1: Optional[int] = None
    name1 = ""
    id2: Optional[int] = None
    name2 = ""

    if len(mentions) >= 2:
        u1 = await db.get_user_by_username(chat_id, mentions[0])
        u2 = await db.get_user_by_username(chat_id, mentions[1])
        if u1 and u2 and u1[0] != u2[0]:
            (id1, name1), (id2, name2) = u1, u2
    elif len(mentions) == 1 and message.from_user:
        u2 = await db.get_user_by_username(chat_id, mentions[0])
        if u2 and u2[0] != message.from_user.id:
            id1, name1 = message.from_user.id, _display_name(
                message.from_user.username, message.from_user.full_name
            )
            id2, name2 = u2
    elif message.reply_to_message and message.reply_to_message.from_user and message.from_user:
        u1 = message.from_user
        u2 = message.reply_to_message.from_user
        if u1.id != u2.id and u2.id != me.id:
            id1, name1 = u1.id, _display_name(u1.username, u1.full_name)
            id2, name2 = u2.id, _display_name(u2.username, u2.full_name)

    if id1 is None or id2 is None:
        pair = await db.get_two_random_users(chat_id, exclude_ids=(me.id,))
        if len(pair) < 2:
            await message.reply("🕵️‍♂️ Маловато людей в базе чата — попишите сначала пару сообщений или тегните @двух кентов!")
            return
        (id1, name1), (id2, name2) = pair[0], pair[1]

    context = await db.get_user_context(chat_id, id1, id2, limit=16)
    dm_messages = await brain.generate_fake_dm(name1, name2, context)
    ava1 = await _fetch_avatar_bytes(bot, id1)
    ava2 = await _fetch_avatar_bytes(bot, id2)
    shot = generate_fake_dm_screenshot(ava1, name1, ava2, name2, dm_messages)

    await message.answer_photo(
        photo=BufferedInputFile(shot, filename="leak_dm.png"),
        caption=f"🕵️‍♂️ <b>СЛИВ ЛИЧКИ:</b> {html.escape(name1)} ↔️ {html.escape(name2)}",
        parse_mode="HTML",
    )


@router.message(Command("рожа", "ава", "roast_ava"))
async def cmd_roast_avatar(
    message: Message, bot: Bot, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    target_user = (
        message.reply_to_message.from_user
        if message.reply_to_message and message.reply_to_message.from_user
        else message.from_user
    )
    if not target_user:
        return

    name = _display_name(target_user.username, target_user.full_name)
    avatar_bytes = await _fetch_avatar_bytes(bot, target_user.id)
    if not avatar_bytes:
        await message.reply(
            f"🕵️‍♂️ У {html.escape(name)} даже аватарки нет (или скрыта приватностью — стыдно показывать?).",
            parse_mode="HTML",
        )
        return

    roast = await brain.roast_avatar(name, avatar_bytes)
    await message.answer_photo(
        photo=BufferedInputFile(avatar_bytes, filename="ava.jpg"),
        caption=f"👀 <b>РАЗБОР АВЫ // {html.escape(name)}</b>\n\n{html.escape(roast)}",
        parse_mode="HTML",
        reply_to_message_id=(
            message.reply_to_message.message_id
            if message.reply_to_message
            else message.message_id
        ),
    )


@router.message(Command("разбор", "скрин", "фото", "roast_pic"))
async def cmd_roast_photo(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    target_msg = message.reply_to_message if message.reply_to_message else message
    file_id: Optional[str] = None
    mime_type = "image/jpeg"

    if target_msg.photo:
        file_id = target_msg.photo[-1].file_id
        mime_type = "image/jpeg"
    elif (
        target_msg.sticker
        and not target_msg.sticker.is_animated
        and not target_msg.sticker.is_video
    ):
        file_id = target_msg.sticker.file_id
        mime_type = "image/webp"
    elif (
        target_msg.document
        and target_msg.document.mime_type
        and target_msg.document.mime_type.startswith("image/")
    ):
        file_id = target_msg.document.file_id
        mime_type = target_msg.document.mime_type

    if not file_id:
        await message.reply(
            "🔍 Реплайни <code>/разбор</code> на любую фотку, скриншот или обычный стикер (или отправь фото с подписью <code>/разбор</code>)!",
            parse_mode="HTML",
        )
        return

    buf = io.BytesIO()
    await bot.download(file_id, destination=buf)
    image_bytes = buf.getvalue()
    if not image_bytes:
        await message.reply("Не удалось скачать картинку из Telegram.")
        return

    author = target_msg.from_user or message.from_user
    author_name = (
        _display_name(author.username, author.full_name) if author else "Неизвестный"
    )
    caption = (target_msg.caption or "").strip() if target_msg is not message else ""
    parts = (message.text or message.caption or "").split(maxsplit=1)
    user_question = parts[1].strip() if len(parts) > 1 else ""

    context = (
        await db.get_user_context(message.chat.id, author.id, limit=15)
        if author
        else []
    )
    roast = await brain.roast_photo(
        author_name=author_name,
        image_bytes=image_bytes,
        caption=caption,
        user_question=user_question,
        context_messages=context,
        mime_type=mime_type,
    )
    await message.reply(
        f"🔍 <b>РАЗБОР КАРТИНКИ // {html.escape(author_name)}</b>\n\n{html.escape(roast)}",
        parse_mode="HTML",
        reply_to_message_id=target_msg.message_id,
    )


@router.message(Command("топ", "top"))
async def cmd_top(message: Message, db: Database) -> None:
    board = await db.get_chat_leaderboard(message.chat.id)
    total_cases, total_quotes = await db.get_chat_summary_stats(message.chat.id)

    def _fmt_list(items: list[tuple[str, int]], unit: str) -> str:
        if not items:
            return "  <i>пока пусто</i>"
        medals = ["🥇", "🥈", "🥉"]
        return "\n".join(
            f"  {medals[i]} {html.escape(name)} — <b>{val}</b> {unit}"
            for i, (name, val) in enumerate(items)
        )

    text = (
        "🏆 <b>ДОСКА ПОЗОРА И БОГАЧЕЙ ЧАТА</b>\n\n"
        "⚖️ <b>Рецидивисты (ходки):</b>\n"
        f"{_fmt_list(board['convictions'], 'суд.')}\n\n"
        "🤡 <b>Главные пиздаболы:</b>\n"
        f"{_fmt_list(board['bs'], 'раз')}\n\n"
        "💰 <b>Олигархи (баллы на взятки):</b>\n"
        f"{_fmt_list(board['points'], 'б.')}\n\n"
        "💬 <b>Золотой цитатник (мемы):</b>\n"
        f"{_fmt_list(board['quotes'], 'цит.')}\n\n"
        f"📊 <i>Всего в чате: {total_cases} суд. | {total_quotes} сохр. цитат</i>"
    )
    await message.reply(text, parse_mode="HTML")


@router.message(Command("газета", "news", "чп"))
async def cmd_newspaper(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    context = await db.get_recent_context_with_ids(chat_id, limit=25)
    if not context:
        await message.reply("📰 В чате пока пусто — нечего печатать в газету!")
        return

    content = await brain.generate_newspaper_content(
        [{"username": str(m["username"]), "text": str(m["text"])} for m in context]
    )

    hero_id: Optional[int] = None
    hero_norm = content.hero_name.lstrip("@").lower()
    for m in reversed(context):
        uname = str(m["username"]).lstrip("@").lower()
        if uname == hero_norm or hero_norm in uname:
            hero_id = int(m["user_id"])
            break

    ava_bytes = await _fetch_avatar_bytes(bot, hero_id) if hero_id else None
    img = generate_newspaper(
        hero_avatar_bytes=ava_bytes,
        hero_name=content.hero_name,
        headline=content.headline,
        summary=content.summary,
        quote=content.quote,
    )
    await message.answer_photo(
        photo=BufferedInputFile(img, filename="newspaper.png"),
        caption="📰 <b>Свежий выпуск «ВЕЧЕРНИЙ ПИЗДЁЖ»!</b>",
        parse_mode="HTML",
    )


@router.message(Command("шип", "свадьба", "ship"))
async def cmd_ship(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    me = await bot.get_me()

    if message.reply_to_message and message.reply_to_message.from_user and message.from_user:
        u1 = message.from_user
        u2 = message.reply_to_message.from_user
        if u1.id == u2.id:
            await message.reply("💍 Жениться на самом себе нельзя, ищи кента или реплайни на бота!")
            return
        id1, name1 = u1.id, _display_name(u1.username, u1.full_name)
        id2, name2 = u2.id, _display_name(u2.username, u2.full_name)
    else:
        raw_args = (message.text or "").split(maxsplit=1)
        mentions = _extract_mentions(raw_args[1]) if len(raw_args) > 1 else []
        resolved: list[tuple[int, str]] = []
        bot_uname = (me.username or "").lower()
        for m in mentions[:2]:
            if bot_uname and m.lower() == bot_uname:
                resolved.append((me.id, _display_name(me.username, me.full_name)))
            else:
                found = await db.get_user_by_username(chat_id, m)
                if found:
                    resolved.append((found[0], found[1]))

        if len(resolved) == 2:
            (id1, name1), (id2, name2) = resolved[0], resolved[1]
            if id1 == id2:
                await message.reply("💍 Женить человека на самом себе нельзя!")
                return
        elif len(resolved) == 1 and message.from_user:
            id1, name1 = message.from_user.id, _display_name(
                message.from_user.username, message.from_user.full_name
            )
            id2, name2 = resolved[0]
            if id1 == id2:
                await message.reply("💍 Жениться на самом себе нельзя!")
                return
        elif mentions:
            await message.reply("💍 Не нашёл указанного участника в базе чата — пусть сначала напишет пару сообщений.")
            return
        else:
            pair = await db.get_two_random_users(chat_id, exclude_ids=(me.id,))
            if len(pair) < 2:
                await message.reply("💍 В базе пока меньше двух участников — пообщайтесь чуть-чуть!")
                return
            (id1, name1), (id2, name2) = pair[0], pair[1]

    context = await db.get_user_context(chat_id, id1, id2, limit=16)
    reason = await brain.generate_marriage_reason(name1, name2, context)
    ava1 = await _fetch_avatar_bytes(bot, id1)
    ava2 = await _fetch_avatar_bytes(bot, id2)
    cert = generate_marriage_cert(ava1, name1, ava2, name2, reason)

    await message.answer_photo(
        photo=BufferedInputFile(cert, filename="marriage.png"),
        caption=(
            f"💍 <b>ОБЪЯВЛЯЕМ ВАС МУЖЕМ И ЖЕНОЙ!</b>\n"
            f"👰‍♀️🤵‍♂️ {html.escape(name1)} + {html.escape(name2)}\n"
            f"<i>{html.escape(reason)}</i>"
        ),
        parse_mode="HTML",
    )


@router.message(Command("справка", "spravka", "psycho", "durka"))
async def cmd_psych_note(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            "🏥 Реплайни <code>/справка</code> на шизовое сообщение, чтобы выписать направление в дурку.",
            parse_mode="HTML",
        )
        return

    target = message.reply_to_message
    author = target.from_user
    text = (target.text or target.caption or "").strip()
    if not text:
        await message.reply("Там даже текста нет — пациент молчит и пускает слюни.")
        return

    chat_id = message.chat.id
    author_name = _display_name(author.username, author.full_name)
    await db.upsert_user(chat_id, author.id, author.username or "", author.full_name)

    context = await db.get_user_context(chat_id, author.id, limit=15)
    note = await brain.analyze_psych_note(author_name, text, context)
    avatar_bytes = await _fetch_avatar_bytes(bot, author.id)
    img = generate_psych_note(avatar_bytes, author_name, note.diagnosis, note.recipe)

    await message.answer_photo(
        photo=BufferedInputFile(img, filename="spravka.png"),
        caption=f"🏥 <b>Выписка из ПНД №69 для {html.escape(author_name)}</b>",
        parse_mode="HTML",
        reply_to_message_id=target.message_id,
    )


@router.message(Command("срач", "бой", "fight"))
async def cmd_fight(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    context = await db.get_recent_context_with_ids(chat_id, limit=15)
    distinct_speakers = {str(m["username"]) for m in context}
    if len(distinct_speakers) < 2:
        await message.reply("🥊 Маловато бойцов в последних сообщениях — дайте им сначала посраться!")
        return

    res = await brain.commentate_fight(context)

    loser_id: Optional[int] = None
    loser_norm = res.loser_name.lstrip("@").lower()
    for m in reversed(context):
        uname = str(m["username"]).lstrip("@").lower()
        if uname == loser_norm or loser_norm in uname:
            loser_id = int(m["user_id"])
            break

    punish_note = ""
    if loser_id:
        await db.set_curse(chat_id, loser_id, "parrot", 3)
        punish_note = f"\n🦜 <i>{html.escape(res.loser_name)} отправляется в режим клоуна на 3 мин.!</i>"

    text = (
        f"🥊 <b>ОКТАГОН ЧАТА // СЧЁТ {html.escape(res.score)}</b>\n"
        f"🏆 <b>Победитель:</b> {html.escape(res.winner_name)}\n"
        f"💀 <b>Попущен:</b> {html.escape(res.loser_name)}\n\n"
        f"{html.escape(res.commentary)}"
        f"{punish_note}"
    )
    await message.reply(text, parse_mode="HTML")


def _quote_keyboard(
    quote_id: int,
    saved: bool = False,
    sticker_added: bool = False,
    pack_name: Optional[str] = None,
) -> InlineKeyboardMarkup:
    save_label = "✅ В цитатнике" if saved else "💾 В цитатник"
    stick_label = "✅ В стикерпаке" if sticker_added else "🎭 В стикерпак"
    row1 = [
        InlineKeyboardButton(text=save_label, callback_data=f"qsave:{quote_id}"),
        InlineKeyboardButton(text=stick_label, callback_data=f"qstick:{quote_id}"),
    ]
    row2 = [InlineKeyboardButton(text="📩 Себе в ЛС", callback_data=f"qdm:{quote_id}")]
    if pack_name:
        row2.append(
            InlineKeyboardButton(
                text="🧩 Открыть стикерпак",
                url=f"https://t.me/addstickers/{pack_name}",
            )
        )
    return InlineKeyboardMarkup(inline_keyboard=[row1, row2])


def _build_sticker_pack_name(chat_id: int, pack_index: int, bot_username: str) -> str:
    prefix = f"qm{abs(chat_id)}" if chat_id < 0 else f"q{chat_id}"
    suffix = f"_by_{bot_username}"
    mid = f"_{pack_index}" if pack_index > 1 else ""
    base = f"{prefix}{mid}"[: max(1, 64 - len(suffix))]
    return f"{base}{suffix}"


def _quotes_nav_keyboard(
    target_uid: int,
    index: int,
    total: int,
    quote_id: int,
    pack_name: Optional[str] = None,
) -> InlineKeyboardMarkup:
    nav_row: list[InlineKeyboardButton] = []
    if total > 1:
        prev_idx = (index - 1) % total
        next_idx = (index + 1) % total
        nav_row.append(
            InlineKeyboardButton(text="⬅️", callback_data=f"qpage:{target_uid}:{prev_idx}")
        )
        nav_row.append(
            InlineKeyboardButton(text=f"{index + 1}/{total}", callback_data="qnoop")
        )
        nav_row.append(
            InlineKeyboardButton(text="➡️", callback_data=f"qpage:{target_uid}:{next_idx}")
        )

    action_row = [
        InlineKeyboardButton(text="📩 В ЛС", callback_data=f"qdm:{quote_id}"),
        InlineKeyboardButton(text="🗑", callback_data=f"qdel:{target_uid}:{quote_id}"),
    ]
    if pack_name:
        action_row.append(
            InlineKeyboardButton(
                text="🎭 Стикерпак",
                url=f"https://t.me/addstickers/{pack_name}",
            )
        )
    rows = [nav_row, action_row] if nav_row else [action_row]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("цитата", "quote", "рандом", "random_quote"))
async def cmd_quote(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    sticker_bytes: Optional[bytes] = None
    if message.reply_to_message and message.reply_to_message.from_user:
        target = message.reply_to_message
        author = target.from_user
        text = (target.text or target.caption or "").strip()
        if not text and target.sticker:
            dl_id = None
            if not target.sticker.is_animated and not target.sticker.is_video:
                dl_id = target.sticker.file_id
            elif target.sticker.thumbnail:
                dl_id = target.sticker.thumbnail.file_id
            if dl_id:
                try:
                    stream = io.BytesIO()
                    await bot.download(dl_id, destination=stream)
                    sticker_bytes = stream.getvalue()
                except Exception:
                    sticker_bytes = None
            if sticker_bytes:
                text = f"[стикер {target.sticker.emoji or ''}]".strip()
        elif not text and target.photo:
            try:
                stream = io.BytesIO()
                await bot.download(target.photo[-1].file_id, destination=stream)
                sticker_bytes = stream.getvalue()
            except Exception:
                sticker_bytes = None
            if sticker_bytes:
                text = "[фото]"
        if not text:
            await message.reply("Там нет текста, фото или подходящего стикера — нечего увековечивать.")
            return
        author_id = author.id
        author_name = _display_name(author.username, author.full_name)
        reply_to_id = target.message_id
    else:
        args = (message.text or "").split()[1:]
        mentions = [a for a in args if a.startswith("@")]
        target_uid: Optional[int] = None
        if mentions:
            found = await db.get_user_by_username(chat_id, mentions[0])
            if not found:
                await message.reply(f"🤷‍♂️ Не нашёл {html.escape(mentions[0])} в базе чата.", parse_mode="HTML")
                return
            target_uid = found[0]

        entry = await db.get_random_quote_entry(chat_id, user_id=target_uid)
        if not entry:
            await message.reply("🤷‍♂️ В базе пока маловато цитат — пообщайтесь чуть-чуть!")
            return
        author_id, author_name, text = entry
        reply_to_id = message.message_id

    avatar_bytes = await _fetch_avatar_bytes(bot, author_id)
    card = generate_quote_card(avatar_bytes, author_name, text, sticker_bytes=sticker_bytes)
    sent = await message.answer_photo(
        photo=BufferedInputFile(card, filename="quote.png"),
        reply_to_message_id=reply_to_id,
    )
    if sent.photo:
        file_id = sent.photo[-1].file_id
        qid = await db.save_quote_cache(
            chat_id=chat_id,
            author_id=author_id,
            author_name=author_name,
            text=text,
            file_id=file_id,
            saved_by=message.from_user.id if message.from_user else 0,
            is_saved=False,
        )
        pack = await db.get_latest_sticker_pack(chat_id)
        try:
            await sent.edit_reply_markup(
                reply_markup=_quote_keyboard(
                    qid,
                    saved=False,
                    sticker_added=False,
                    pack_name=str(pack["pack_name"]) if pack else None,
                )
            )
        except Exception:
            pass


@router.callback_query(F.data == "qnoop")
async def cb_quote_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data.startswith("qsave:"))
async def cb_quote_save(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.from_user:
        return
    qid = int(callback.data.split(":", 1)[1])
    found, already, q = await db.mark_quote_saved(qid, callback.from_user.id)
    if not found or not q:
        await callback.answer("Цитата не найдена в кэше.", show_alert=True)
        return
    if already:
        await callback.answer("✅ Эта цитата уже сохранена в цитатнике!")
        return

    pack = await db.get_latest_sticker_pack(int(q["chat_id"]))
    if callback.message:
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_quote_keyboard(
                    qid,
                    saved=True,
                    sticker_added=bool(q["sticker_added"]),
                    pack_name=str(pack["pack_name"]) if pack else None,
                )
            )
        except Exception:
            pass
    await callback.answer("💾 Сохранено в цитатник! Смотреть: /цитаты")


@router.callback_query(F.data.startswith("qdm:"))
async def cb_quote_dm(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    if not callback.data or not callback.from_user:
        return
    qid = int(callback.data.split(":", 1)[1])
    q = await db.get_quote_by_id(qid)
    if not q:
        await callback.answer("Цитата не найдена.", show_alert=True)
        return
    try:
        await bot.send_photo(
            chat_id=callback.from_user.id,
            photo=str(q["file_id"]),
            caption=f"💬 <b>{html.escape(str(q['author_name']))}</b>:\n«{html.escape(str(q['text'])[:300])}»",
            parse_mode="HTML",
        )
        await callback.answer("📩 Отправил в личку — можешь переслать в Избранное!")
    except Exception:
        await callback.answer(
            "Сначала нажми /start у меня в личке, чтобы я мог присылать туда цитаты!",
            show_alert=True,
        )


@router.callback_query(F.data.startswith("qstick:"))
async def cb_quote_sticker(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    qid = int(callback.data.split(":", 1)[1])
    q = await db.get_quote_by_id(qid)
    if not q:
        await callback.answer("Цитата не найдена.", show_alert=True)
        return

    chat_id = int(q["chat_id"])
    pack = await db.get_latest_sticker_pack(chat_id)
    if pack and not await db.try_claim_quote_sticker(qid):
        await callback.answer("🎭 Эта цитата уже добавлена в стикерпак чата!", show_alert=True)
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_quote_keyboard(
                    qid,
                    saved=bool(q["is_saved"]),
                    sticker_added=True,
                    pack_name=str(pack["pack_name"]),
                )
            )
        except Exception:
            pass
        return
    if pack is None and not await db.try_claim_quote_sticker(qid):
        await callback.answer("🎭 Эта цитата уже добавляется!", show_alert=True)
        return

    await callback.answer("🎭 Добавляю в стикерпак...")
    buf = io.BytesIO()
    await bot.download(str(q["file_id"]), destination=buf)
    sticker_png = quote_image_to_sticker_png(buf.getvalue())
    sticker = InputSticker(
        sticker=BufferedInputFile(sticker_png, filename="quote.png"),
        format="static",
        emoji_list=["💬"],
    )

    me = await bot.get_me()
    bot_username = me.username or "tribunal_bot"
    chat_title = (getattr(callback.message.chat, "title", None) or "Чат").strip()[:40]

    pack_name: str
    try:
        if pack is None:
            pack_index = 1
            pack_name = _build_sticker_pack_name(chat_id, pack_index, bot_username)
            pack_title = f"Цитаты: {chat_title} (@{bot_username})"[:64]
            await bot.create_new_sticker_set(
                user_id=callback.from_user.id,
                name=pack_name,
                title=pack_title,
                stickers=[sticker],
                sticker_format="static",
            )
            await db.upsert_sticker_pack(
                chat_id, pack_index, pack_name, callback.from_user.id, 1
            )
        else:
            pack_index = int(pack["pack_index"])
            pack_name = str(pack["pack_name"])
            owner_id = int(pack["owner_id"])
            count = int(pack["sticker_count"])
            try:
                await bot.add_sticker_to_set(
                    user_id=owner_id,
                    name=pack_name,
                    sticker=sticker,
                )
                await db.upsert_sticker_pack(
                    chat_id, pack_index, pack_name, owner_id, count + 1
                )
            except Exception as exc:
                if "STICKERS_TOO_MUCH" in str(exc) or count >= 120:
                    pack_index += 1
                    pack_name = _build_sticker_pack_name(chat_id, pack_index, bot_username)
                    pack_title = f"Цитаты: {chat_title} #{pack_index}"[:64]
                    await bot.create_new_sticker_set(
                        user_id=callback.from_user.id,
                        name=pack_name,
                        title=pack_title,
                        stickers=[sticker],
                        sticker_format="static",
                    )
                    await db.upsert_sticker_pack(
                        chat_id, pack_index, pack_name, callback.from_user.id, 1
                    )
                else:
                    raise

        await db.mark_quote_saved(qid, callback.from_user.id)
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_quote_keyboard(
                    qid,
                    saved=True,
                    sticker_added=True,
                    pack_name=pack_name,
                )
            )
        except Exception:
            pass
    except Exception as exc:
        await db.unclaim_quote_sticker(qid)
        await callback.message.answer(
            f"❌ Не удалось добавить стикер: <code>{html.escape(str(exc)[:180])}</code>",
            parse_mode="HTML",
        )


@router.message(Command("цитаты", "цитатник", "quotes"))
async def cmd_saved_quotes(message: Message, db: Database) -> None:
    chat_id = message.chat.id
    args = (message.text or "").split()[1:]
    target_uid = 0
    header_name = "чата"

    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        target_uid = u.id
        header_name = _display_name(u.username, u.full_name)
    elif args and args[0].startswith("@"):
        found = await db.get_user_by_username(chat_id, args[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл {html.escape(args[0])} в базе чата.", parse_mode="HTML")
            return
        target_uid, header_name = found
    elif args and args[0].lower() in ("чат", "все", "all", "chat"):
        target_uid = 0
        header_name = "чата"
    elif message.from_user:
        user_quotes = await db.get_saved_quotes(chat_id, author_id=message.from_user.id, limit=50)
        if user_quotes:
            target_uid = message.from_user.id
            header_name = _display_name(message.from_user.username, message.from_user.full_name)
        else:
            target_uid = 0
            header_name = "чата"

    quotes = await db.get_saved_quotes(
        chat_id, author_id=target_uid if target_uid != 0 else None, limit=50
    )
    if not quotes:
        await message.reply(
            "📚 В цитатнике пока пусто!\n"
            "Сделай <code>/цитата</code> (реплаем на сообщение) и нажми «💾 В цитатник» или «🎭 В стикерпак».",
            parse_mode="HTML",
        )
        return

    q = quotes[0]
    pack = await db.get_latest_sticker_pack(chat_id)
    pack_name = str(pack["pack_name"]) if pack else None
    caption = (
        f"📚 <b>Цитатник {html.escape(header_name)}</b> (1/{len(quotes)})\n"
        f"✍️ Автор: {html.escape(str(q['author_name']))}"
    )
    await message.answer_photo(
        photo=str(q["file_id"]),
        caption=caption,
        parse_mode="HTML",
        reply_markup=_quotes_nav_keyboard(
            target_uid=target_uid,
            index=0,
            total=len(quotes),
            quote_id=int(q["id"]),
            pack_name=pack_name,
        ),
    )


@router.callback_query(F.data.startswith("qpage:"))
async def cb_quotes_page(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.message:
        return
    _, uid_raw, idx_raw = callback.data.split(":", 2)
    target_uid = int(uid_raw)
    idx = int(idx_raw)
    chat_id = callback.message.chat.id
    quotes = await db.get_saved_quotes(
        chat_id, author_id=target_uid if target_uid != 0 else None, limit=50
    )
    if not quotes:
        await callback.answer("Цитаты не найдены.", show_alert=True)
        return

    idx = idx % len(quotes)
    q = quotes[idx]
    pack = await db.get_latest_sticker_pack(chat_id)
    pack_name = str(pack["pack_name"]) if pack else None
    label = str(q["author_name"]) if target_uid != 0 else "чата"
    caption = (
        f"📚 <b>Цитатник {html.escape(label)}</b> ({idx + 1}/{len(quotes)})\n"
        f"✍️ Автор: {html.escape(str(q['author_name']))}"
    )
    try:
        await callback.message.edit_media(
            media=InputMediaPhoto(
                media=str(q["file_id"]),
                caption=caption,
                parse_mode="HTML",
            ),
            reply_markup=_quotes_nav_keyboard(
                target_uid=target_uid,
                index=idx,
                total=len(quotes),
                quote_id=int(q["id"]),
                pack_name=pack_name,
            ),
        )
    except Exception:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith("qdel:"))
async def cb_quote_delete(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    _, uid_raw, qid_raw = callback.data.split(":", 2)
    target_uid = int(uid_raw)
    qid = int(qid_raw)
    chat_id = callback.message.chat.id

    q = await db.get_quote_by_id(qid)
    if not q or not q["is_saved"]:
        await callback.answer("Цитата уже удалена.", show_alert=True)
        return

    uid = callback.from_user.id
    allowed = is_root_user(callback.from_user) or uid in (int(q["author_id"]), int(q["saved_by"]))
    if not allowed:
        try:
            m = await bot.get_chat_member(chat_id, uid)
            allowed = m.status in ("creator", "administrator")
        except Exception:
            allowed = False
    if not allowed:
        await callback.answer("Удалить может автор цитаты, сохранивший или админ.", show_alert=True)
        return

    await db.delete_saved_quote(qid)
    quotes = await db.get_saved_quotes(
        chat_id, author_id=target_uid if target_uid != 0 else None, limit=50
    )
    if not quotes:
        try:
            await callback.message.delete()
        except Exception:
            pass
        await callback.answer("🗑 Удалено! В этом цитатнике больше нет цитат.")
        return

    q0 = quotes[0]
    pack = await db.get_latest_sticker_pack(chat_id)
    pack_name = str(pack["pack_name"]) if pack else None
    label = str(q0["author_name"]) if target_uid != 0 else "чата"
    caption = (
        f"📚 <b>Цитатник {html.escape(label)}</b> (1/{len(quotes)})\n"
        f"✍️ Автор: {html.escape(str(q0['author_name']))}"
    )
    try:
        await callback.message.edit_media(
            media=InputMediaPhoto(
                media=str(q0["file_id"]),
                caption=caption,
                parse_mode="HTML",
            ),
            reply_markup=_quotes_nav_keyboard(
                target_uid=target_uid,
                index=0,
                total=len(quotes),
                quote_id=int(q0["id"]),
                pack_name=pack_name,
            ),
        )
    except Exception:
        pass
    await callback.answer("🗑 Цитата удалена из цитатника.")


@router.callback_query(F.data.startswith("qopen:"))
async def cb_quote_open(callback: CallbackQuery, db: Database) -> None:
    if not callback.data or not callback.message:
        return
    target_uid = int(callback.data.split(":", 1)[1])
    chat_id = callback.message.chat.id
    quotes = await db.get_saved_quotes(chat_id, author_id=target_uid, limit=50)
    if not quotes:
        await callback.answer("Сохранённых цитат пока нет.", show_alert=True)
        return
    q = quotes[0]
    pack = await db.get_latest_sticker_pack(chat_id)
    pack_name = str(pack["pack_name"]) if pack else None
    caption = (
        f"📚 <b>Цитатник {html.escape(str(q['author_name']))}</b> (1/{len(quotes)})\n"
        f"✍️ Автор: {html.escape(str(q['author_name']))}"
    )
    await callback.message.answer_photo(
        photo=str(q["file_id"]),
        caption=caption,
        parse_mode="HTML",
        reply_markup=_quotes_nav_keyboard(
            target_uid=target_uid,
            index=0,
            total=len(quotes),
            quote_id=int(q["id"]),
            pack_name=pack_name,
        ),
    )
    await callback.answer()


@router.message(Command("переобулся", "flipflop", "pereobulsya"))
async def cmd_flipflop(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            "👟 Реплайни <code>/переобулся</code> на громкое заявление кента — поищу компромат в архиве.",
            parse_mode="HTML",
        )
        return

    target = message.reply_to_message
    author = target.from_user
    text = (target.text or target.caption or "").strip()
    if not text:
        await message.reply("Там даже текста нет, не с чем сравнивать.")
        return

    chat_id = message.chat.id
    author_name = _display_name(author.username, author.full_name)
    await db.upsert_user(chat_id, author.id, author.username or "", author.full_name)

    recent_archive = await db.get_user_message_archive(
        chat_id, author.id, exclude_text=text, limit=30
    )
    saved_archive = await db.get_user_saved_quote_texts(
        chat_id, author.id, exclude_text=text, limit=15
    )
    archive = list(dict.fromkeys([*saved_archive, *recent_archive]))
    roast = await brain.detect_flipflop(author_name, text, archive)
    await message.reply(
        f"👟 <b>ДЕТЕКТОР ПЕРЕОБУВАНИЯ // {html.escape(author_name)}</b>\n\n{html.escape(roast)}",
        parse_mode="HTML",
        reply_to_message_id=target.message_id,
    )


@router.message(Command("пиздеж", "пиздёж", "перевод", "bs"))
async def cmd_bs_translate(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            "🤡 Реплайни <code>/пиздеж</code> на чьё-то сообщение, чтобы перевести на человеческий.",
            parse_mode="HTML",
        )
        return

    target = message.reply_to_message
    author = target.from_user
    text = (target.text or target.caption or "").strip()
    if not text:
        await message.reply("Там даже текста нет, переводить нечего.")
        return

    chat_id = message.chat.id
    author_name = _display_name(author.username, author.full_name)
    await db.upsert_user(chat_id, author.id, author.username or "", author.full_name)
    await db.increment_bs(chat_id, author.id)

    context = await db.get_user_context(chat_id, author.id, limit=12)
    translation = await brain.translate_bs(author_name, text, context)

    await message.reply(
        f"🤡 <b>Перевод с пиздабольского ({html.escape(author_name)}):</b>\n"
        f"<i>{html.escape(translation)}</i>",
        parse_mode="HTML",
        reply_to_message_id=target.message_id,
    )


@router.message(Command("фактчек", "factcheck", "пруф", "факт"))
async def cmd_factcheck(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    parts = (message.text or "").split(maxsplit=1)
    arg_claim = parts[1].strip() if len(parts) > 1 else ""

    if message.reply_to_message:
        target = message.reply_to_message
        claim = (target.text or target.caption or arg_claim).strip()
        author = target.from_user
        author_name = (
            _display_name(author.username, author.full_name) if author else "Участник"
        )
        reply_id = target.message_id
    else:
        claim = arg_claim
        author = message.from_user
        author_name = (
            _display_name(author.username, author.full_name) if author else "Участник"
        )
        reply_id = message.message_id

    if not claim:
        await message.reply(
            "🔎 Реплайни <code>/фактчек</code> на спорное утверждение или напиши: <code>/фактчек правда ли, что...</code>",
            parse_mode="HTML",
        )
        return

    context = await db.get_recent_context(message.chat.id, limit=10)
    verdict, explanation = await brain.fact_check(claim, author_name, context)
    emoji = {"ПРАВДА": "✅", "ПИЗДЁЖ": "❌", "ЧАСТИЧНО": "⚠️", "СПОРНО": "🤔"}.get(
        verdict, "🔎"
    )
    await message.reply(
        f"🔎 <b>ФАКТЧЕК // {emoji} {html.escape(verdict)}</b>\n"
        f"📌 <i>«{html.escape(claim[:200])}»</i>\n\n"
        f"{html.escape(explanation)}",
        parse_mode="HTML",
        reply_to_message_id=reply_id,
    )


@router.message(Command("полиграф", "polygraph"))
async def cmd_polygraph(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            "📈 Реплайни <code>/полиграф</code> на отмазку, чтобы проверить на пиздёж.",
            parse_mode="HTML",
        )
        return

    target = message.reply_to_message
    author = target.from_user
    text = (target.text or target.caption or "").strip()
    if not text:
        await message.reply("Нужен текст, чтобы подключить датчики к этому пиздаболу.")
        return

    chat_id = message.chat.id
    author_name = _display_name(author.username, author.full_name)
    await db.upsert_user(chat_id, author.id, author.username or "", author.full_name)

    context = await db.get_user_context(chat_id, author.id, limit=12)
    result = await brain.analyze_polygraph(author_name, text, context)
    if result.lie_percent >= 65:
        await db.increment_bs(chat_id, author.id)

    chart = generate_polygraph(author_name, result.lie_percent)
    caption = (
        f"📈 <b>ЭКСПЕРТИЗА ПОЛИГРАФА // {html.escape(author_name)}</b>\n"
        f"🎯 <b>Вероятность пиздежа:</b> {result.lie_percent}%\n\n"
        f"{html.escape(result.verdict)}"
    )
    await message.answer_photo(
        photo=BufferedInputFile(chart, filename="polygraph.png"),
        caption=caption,
        parse_mode="HTML",
        reply_to_message_id=target.message_id,
    )


@router.message(Command("дело", "dossier"))
async def cmd_dossier(message: Message, db: Database) -> None:
    target_user = (
        message.reply_to_message.from_user
        if message.reply_to_message and message.reply_to_message.from_user
        else message.from_user
    )
    if not target_user:
        return

    chat_id = message.chat.id
    await db.upsert_user(
        chat_id, target_user.id, target_user.username or "", target_user.full_name
    )
    profile = await db.get_user_profile(chat_id, target_user.id)
    if not profile:
        return

    quotes = await db.get_user_old_quotes(chat_id, target_user.id, limit=1)
    extras = await db.get_user_dossier_extras(chat_id, target_user.id)
    name = _display_name(profile.username, profile.full_name)
    title_str = profile.title or "Чистый (пока что)"
    if extras["title_left_min"] and profile.title:
        title_str = f"{title_str} (ещё ~{extras['title_left_min']} мин.)"
    last_art = profile.last_article or "Не привлекался"
    quote_str = f"«{html.escape(quotes[0])}»" if quotes else "Компромата пока нет"

    curse_line = ""
    if extras["active_curse"]:
        curse_label = "прослушка" if extras["active_curse"] == "wiretap" else "клоун-попугай"
        curse_line = f"🪄 <b>Активное проклятие:</b> {curse_label} (~{extras['curse_left_min']} мин.)\n"

    saved_cnt = int(extras["saved_quotes_count"])
    prom_cnt = int(extras["promises_count"])
    unlocked, locked = await db.get_user_achievements(chat_id, target_user.id)
    total_ach = len(unlocked) + len(locked)
    ach_preview = ", ".join(t for t, _ in unlocked[:3]) if unlocked else "пока нет"

    text = (
        f"🗂 <b>ЛИЧНОЕ ДЕЛО: {html.escape(name)}</b>\n"
        f"🏷 <b>Погоняло:</b> {html.escape(title_str)}\n"
        f"{curse_line}"
        f"⚖️ <b>Судимостей (ходок):</b> {profile.convictions}\n"
        f"🤡 <b>Пойман на пиздеже:</b> {profile.bs_caught} раз(а)\n"
        f"💰 <b>Баллы (на взятки):</b> {profile.points}\n"
        f"📚 <b>Цитат в цитатнике:</b> {saved_cnt} | 🤝 <b>Обещаний:</b> {prom_cnt}\n"
        f"🏅 <b>Ачивки ({len(unlocked)}/{total_ach}):</b> {html.escape(ach_preview)}\n"
        f"📜 <b>Последняя статья:</b> <code>{html.escape(last_art)}</code>\n"
        f"💬 <b>Цитата из архива:</b> <i>{quote_str}</i>"
    )
    kb = None
    if saved_cnt > 0:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"📚 Открыть цитатник ({saved_cnt})",
                        callback_data=f"qopen:{target_user.id}",
                    )
                ]
            ]
        )
    await message.reply(text, parse_mode="HTML", reply_markup=kb)


@router.message(Command("тихо", "quiet", "ночь"))
async def cmd_quiet(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    parts = (message.text or "").split()[1:]
    if not parts:
        cur = await db.get_quiet_hours(chat_id)
        if cur:
            active_now = " (сейчас активен)" if await db.is_quiet_now(chat_id) else ""
            await message.reply(
                f"🌙 <b>Тихий режим:</b> <code>{html.escape(cur)}</code>{active_now}\n"
                "<i>В это время бот не лезет с автоответами в болталке.</i>\n"
                "Изменить: <code>/тихо 23:00-09:00</code> или <code>/тихо выкл</code>",
                parse_mode="HTML",
            )
        else:
            await message.reply(
                "☀️ <b>Тихий режим выключен.</b>\n"
                "Включить по расписанию: <code>/тихо 23:00-09:00</code>",
                parse_mode="HTML",
            )
        return

    arg = parts[0].strip().lower()
    if arg in ("выкл", "off", "0", "нет", "сброс", "reset"):
        await db.set_quiet_hours(chat_id, "")
        await message.reply("☀️ Тихий режим выключен.")
        return

    import re
    m = re.fullmatch(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", arg)
    if not m:
        await message.reply(
            "❌ Формат: <code>/тихо 23:00-09:00</code> или <code>/тихо выкл</code>",
            parse_mode="HTML",
        )
        return
    sh, sm, eh, em = (int(x) for x in m.groups())
    if not (0 <= sh <= 23 and 0 <= eh <= 23 and 0 <= sm <= 59 and 0 <= em <= 59):
        await message.reply("❌ Неверное время. Часы 0–23, минуты 00–59.")
        return
    norm = f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}"
    await db.set_quiet_hours(chat_id, norm)
    await message.reply(
        f"🌙 <b>Тихий режим включён:</b> <code>{norm}</code>\n"
        "<i>В эти часы бот не отвечает на упоминания/болталку (команды работают как обычно).</i>",
        parse_mode="HTML",
    )


@router.message(Command("стопигры", "stopgames"))
async def cmd_stop_games(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    parts = (message.text or "").split()[1:]
    if parts:
        arg = parts[0].strip().lower()
        if arg in ("вкл", "on", "1", "да", "пауза", "стоп"):
            new_st = True
        elif arg in ("выкл", "off", "0", "нет", "старт"):
            new_st = False
        else:
            await message.reply("🎮 Используй <code>/стопигры</code>, <code>/стопигры вкл</code> или <code>/стопигры выкл</code>.", parse_mode="HTML")
            return
    else:
        new_st = not await db.is_games_stopped(chat_id)
    await db.set_games_stopped(chat_id, new_st)
    if new_st:
        await message.reply("🛑 Игры и ставки в этом чате поставлены на паузу!")
    else:
        await message.reply("🎮 Игры и ставки в этом чате снова разрешены!")


@router.message(Command("all", "все", "общийсбор"))
async def cmd_all(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    me = await bot.get_me()
    members = await db.get_chat_members_known(chat_id, exclude_ids=(me.id,))
    if not members:
        await message.reply("🤷‍♂️ Я пока никого из участников этого чата не запомнил.")
        return

    parts = (message.text or "").split(maxsplit=1)
    note = parts[1].strip() if len(parts) > 1 else ""
    header = f"📢 <b>{html.escape(note)}</b>\n" if note else "📢 <b>ОБЩИЙ СБОР!</b>\n"

    mentions: list[str] = []
    for uid, uname, fname in members:
        if uname:
            mentions.append(f"@{html.escape(uname)}")
        else:
            label = html.escape(fname or f"Участник {uid}")
            mentions.append(f'<a href="tg://user?id={uid}">{label}</a>')

    chunk_size = 25
    for idx in range(0, len(mentions), chunk_size):
        chunk = " ".join(mentions[idx : idx + chunk_size])
        prefix = header if idx == 0 else ""
        await message.answer(f"{prefix}{chunk}", parse_mode="HTML")


@router.message(Command("разборка", "ктоправ", "суть", "conflict"))
async def cmd_conflict_breakdown(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    parts = (message.text or "").split()[1:]
    limit = 100
    if parts and parts[0].isdigit():
        limit = max(20, min(250, int(parts[0])))

    focus_text = ""
    if message.reply_to_message:
        focus_text = (
            message.reply_to_message.text or message.reply_to_message.caption or ""
        ).strip()

    context = await db.get_recent_context(chat_id, limit=limit)
    if len(context) < 3:
        await message.reply("🤷‍♂️ Мало сообщений в истории для разбора срача.")
        return

    wait_msg = await message.reply("⚖️ Поднимаю переписку и разбираю срач...")
    res = await brain.analyze_conflict(context, focus_text=focus_text)
    out = (
        f"⚖️ <b>РАЗБОР СРАЧА</b> (последние {len(context)} сообщ.)\n\n"
        f"🔥 <b>Кто начал:</b> {html.escape(res['instigator'])}\n"
        f"⚔️ <b>Суть претензий:</b> {html.escape(res['sides'])}\n"
        f"🤡 <b>Кто не прав:</b> {html.escape(res['wrong'])}\n"
        f"📌 <b>Вердикт админу:</b> {html.escape(res['verdict'])}"
    )
    await wait_msg.edit_text(out, parse_mode="HTML")


@router.message(Command("поиск", "search", "логи", "история"))
async def cmd_search_messages(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    raw_args = (message.text or "").split(maxsplit=1)
    arg_str = raw_args[1].strip() if len(raw_args) > 1 else ""

    target_id: Optional[int] = None
    target_label = "весь чат"
    query = arg_str

    if message.reply_to_message and message.reply_to_message.from_user:
        ru = message.reply_to_message.from_user
        target_id = ru.id
        target_label = _display_name(ru.username, ru.full_name)
    elif arg_str.startswith("@"):
        parts = arg_str.split(maxsplit=1)
        found = await db.get_user_by_username(chat_id, parts[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл в чате пользователя {html.escape(parts[0])}.")
            return
        target_id, target_label = found
        query = parts[1].strip() if len(parts) > 1 else ""

    if target_id is None and not query:
        await message.reply(
            "🔍 <b>Поиск по сохранённым сообщениям (для админов):</b>\n"
            "• <code>/поиск @ник слово</code> — найти сообщения юзера\n"
            "• <code>/поиск @ник</code> — последние 15 сообщений юзера\n"
            "• <code>/поиск слово</code> — поиск по всему чату\n"
            "• реплаем <code>/поиск [запрос]</code> — поиск по автору сообщения",
            parse_mode="HTML",
        )
        return

    import datetime

    hits = await db.search_messages(chat_id, user_id=target_id, query=query, limit=15)
    if hits:
        title = (
            f"🔍 <b>Поиск по {html.escape(target_label)}</b>"
            + (f" («{html.escape(query)}»)" if query else " (последние)")
        )
        lines = [title + ":\n"]
        for item in hits:
            ts = float(item["created_at"])  # type: ignore[arg-type]
            t_str = datetime.datetime.fromtimestamp(ts).strftime("%d.%m %H:%M") if ts else "--:--"
            uname = str(item["username"])
            txt = str(item["text"]).replace("\n", " ")
            if len(txt) > 160:
                txt = txt[:157] + "..."
            prefix = f"<code>{t_str}</code>" if target_id is not None else f"<code>{t_str}</code> <b>{html.escape(uname)}</b>"
            lines.append(f"• {prefix}: {html.escape(txt)}")
        out = "\n".join(lines)
        if len(out) > 3900:
            out = out[:3890] + "\n..."
        await message.reply(out, parse_mode="HTML")
        return

    # Fallback to smart LLM search if substring had 0 hits and query is descriptive.
    if query and (len(query.split()) >= 2 or "?" in query):
        recent = await db.search_messages(chat_id, user_id=target_id, query="", limit=120)
        if recent:
            wait_msg = await message.reply("🔍 Точных совпадений нет, ищу по смыслу через нейронку...")
            formatted = [
                {
                    "time": datetime.datetime.fromtimestamp(float(m["created_at"])).strftime("%d.%m %H:%M")
                    if m["created_at"]
                    else "--:--",
                    "username": str(m["username"]),
                    "text": str(m["text"]),
                }
                for m in reversed(recent)
            ]
            ans = await brain.search_messages_smart(target_label, query, formatted)
            await wait_msg.edit_text(
                f"🔍 <b>Умный поиск по {html.escape(target_label)}:</b>\n\n{html.escape(ans)}",
                parse_mode="HTML",
            )
            return

    await message.reply(
        f"🤷‍♂️ По запросу «{html.escape(query)}» у {html.escape(target_label)} ничего не найдено в базе."
    )


async def _refresh_chat_summary_bg(
    db: Database, brain: TribunalBrain, chat_id: int
) -> None:
    try:
        recent = await db.get_recent_context(chat_id, limit=35)
        if not recent:
            return
        existing = await db.get_chat_rolling_summary(chat_id)
        existing_gloss = await db.get_chat_glossary(chat_id)
        updated, updated_gloss = await brain.summarize_rolling_and_glossary(
            existing, existing_gloss, recent
        )
        if updated and updated != existing:
            await db.set_chat_rolling_summary(chat_id, updated)
        if updated_gloss and updated_gloss != existing_gloss:
            await db.set_chat_glossary(chat_id, updated_gloss)
    except Exception:
        pass


async def _refresh_user_memory_bg(
    db: Database, brain: TribunalBrain, chat_id: int, user_id: int, author_name: str
) -> str:
    try:
        if not brain.can_run_background():
            return ""
        rows = await db.get_user_context(chat_id, user_id, limit=30)
        texts = [str(r["text"]) for r in rows if str(r.get("text") or "").strip()]
        if not texts:
            return ""
        existing = await db.get_user_memory(chat_id, user_id)
        existing_rel = await db.get_user_relations(chat_id, user_id)
        updated, updated_rel = await brain.extract_user_memory_and_relations(
            author_name, existing, existing_rel, texts
        )
        if updated and updated != existing:
            await db.set_user_memory(chat_id, user_id, updated)
            for raw_line in re.split(r"[\n•]+", updated):
                fact_item = raw_line.strip().lstrip("•-* ").strip()
                if len(fact_item) >= 8:
                    fvec = await brain.embed_text(fact_item)
                    await db.save_fact_archive(chat_id, user_id, fact_item, vec=fvec)
        if updated_rel and updated_rel != existing_rel:
            await db.set_user_relations(chat_id, user_id, updated_rel)
        return updated
    except Exception:
        return ""


@router.message(Command("память", "memory", "досье"))
async def cmd_user_memory(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    user = message.from_user
    parts = (message.text or "").split()[1:]

    target_id = user.id
    target_name = _display_name(user.username, user.full_name)
    op = ""

    if message.reply_to_message and message.reply_to_message.from_user:
        ru = message.reply_to_message.from_user
        await db.upsert_user(chat_id, ru.id, ru.username or "", ru.full_name)
        target_id = ru.id
        target_name = _display_name(ru.username, ru.full_name)
        op = parts[0].strip().lower() if parts else ""
    elif parts and parts[0].startswith("@"):
        found = await db.get_user_by_username(chat_id, parts[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл в чате пользователя {html.escape(parts[0])}.")
            return
        target_id, target_name = found
        op = parts[1].strip().lower() if len(parts) > 1 else ""
    elif parts:
        op = parts[0].strip().lower()

    if op in ("обновить", "refresh", "update"):
        if not await _require_admin(message, bot):
            return
        wait_msg = await message.reply(f"🧠 Обновляю долгосрочную память о {html.escape(target_name)}...", parse_mode="HTML")
        facts = await _refresh_user_memory_bg(db, brain, chat_id, target_id, target_name)
        if facts:
            await wait_msg.edit_text(
                f"🧠 <b>Память о {html.escape(target_name)} обновлена:</b>\n\n{html.escape(facts)}",
                parse_mode="HTML",
            )
        else:
            await wait_msg.edit_text("🤷‍♂️ Пока мало сообщений для формирования досье.")
        return

    if op in ("сброс", "забыть", "reset", "clear"):
        if not await _require_admin(message, bot):
            return
        await db.set_user_memory(chat_id, target_id, "")
        await message.reply(f"🧹 Память о {html.escape(target_name)} очищена.", parse_mode="HTML")
        return

    facts = await db.get_user_memory(chat_id, target_id)
    deep_list = await db.get_fact_archive_list(chat_id, target_id, limit=15)
    if not facts and not deep_list:
        await message.reply(
            f"🧠 Про {html.escape(target_name)} пока ничего не записано в долгосрочную память "
            f"(обновляется каждые 25 сообщений или командой <code>/память @ник обновить</code>).",
            parse_mode="HTML",
        )
        return
    body = html.escape(facts) if facts else "<i>(основной профиль пуст)</i>"
    extra_arch = [f for f in deep_list if f.lower() not in (facts or "").lower()]
    if extra_arch:
        body += "\n\n🗄 <b>Глубокий архив фактов:</b>\n" + "\n".join(
            f"• {html.escape(f)}" for f in extra_arch[:8]
        )
    await message.reply(
        f"🧠 <b>Долгосрочная память про {html.escape(target_name)}:</b>\n\n{body}",
        parse_mode="HTML",
    )


@router.message(Command("неделя", "week", "итоги_недели"))
async def cmd_weekly_summary(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    chat_title = getattr(message.chat, "title", None) or "Чат"
    wait_msg = await message.reply("📊 Собираю итоги недели по базе...")
    stats = await db.get_weekly_summary(chat_id)
    digest = await brain.generate_weekly_digest(chat_title, stats)
    poster = generate_weekly_poster(chat_title, stats, digest)
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await message.reply_photo(
        photo=BufferedInputFile(poster, filename="weekly_summary.png"),
        caption=(
            f"📊 <b>ИТОГИ НЕДЕЛИ // {html.escape(chat_title)}</b>\n"
            f"💬 Сообщений: <b>{stats['msg_count']}</b> | ⚖️ Судов: <b>{stats['cases_count']}</b> | "
            f"🏦 Общак: <b>{stats['treasury']} б.</b>"
        ),
        parse_mode="HTML",
    )


@router.message(Command("ачивки", "достижения", "achievements"))
async def cmd_achievements(message: Message, db: Database) -> None:
    chat_id = message.chat.id
    args = (message.text or "").split()[1:]
    target_id: Optional[int] = None
    name = ""

    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        target_id = u.id
        name = _display_name(u.username, u.full_name)
        await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
    elif args and args[0].startswith("@"):
        found = await db.get_user_by_username(chat_id, args[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл {html.escape(args[0])} в базе чата.", parse_mode="HTML")
            return
        target_id, name = found
    elif message.from_user:
        u = message.from_user
        target_id = u.id
        name = _display_name(u.username, u.full_name)
        await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)

    if target_id is None:
        return

    unlocked, locked = await db.get_user_achievements(chat_id, target_id)
    total = len(unlocked) + len(locked)
    lines = [f"🏅 <b>АЧИВКИ: {html.escape(name)} ({len(unlocked)}/{total})</b>\n"]
    if unlocked:
        lines.append("<b>Открыто:</b>")
        for t, d in unlocked:
            lines.append(f"✅ <b>{html.escape(t)}</b> — {html.escape(d)}")
    else:
        lines.append("<i>Пока ни одной ачивки — пора нарушать или фармить /бонус!</i>")

    if locked:
        lines.append("\n<b>Ближайшие цели:</b>")
        for t, d in locked[:4]:
            lines.append(f"🔒 {html.escape(t)} — <i>{html.escape(d)}</i>")

    await message.reply("\n".join(lines), parse_mode="HTML")


@router.message(Command("болталка", "автоответ", "chatter", "reply_mode"))
async def cmd_toggle_chatter(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    if message.chat.type in ("group", "supergroup") and not is_root_user(message.from_user):
        member = await bot.get_chat_member(chat_id, message.from_user.id)
        if member.status not in ("administrator", "creator"):
            await message.reply("⚖️ Переключать режим болталки могут только админы чата.")
            return

    args = (message.text or "").split()[1:]
    arg = args[0].lower() if args else ""
    if arg in ("on", "вкл", "1", "да"):
        new_state = True
    elif arg in ("off", "выкл", "0", "нет"):
        new_state = False
    else:
        new_state = not await db.is_auto_reply_enabled(chat_id)

    await db.set_auto_reply(chat_id, new_state)
    if new_state:
        await message.reply(
            "🗣 <b>Режим болталки ВКЛЮЧЁН!</b> Теперь бот отвечает на реплаи к его сообщениям и @упоминания (выкл: <code>/болталка</code>).",
            parse_mode="HTML",
        )
    else:
        await message.reply(
            "🔇 <b>Режим болталки ВЫКЛЮЧЕН!</b> Бот больше не лезет в ответы на реплаи и теги (вкл: <code>/болталка</code>).",
            parse_mode="HTML",
        )


@router.message(Command("статус", "status", "пинг"))
async def cmd_status(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return

    import os

    chat_id = message.chat.id
    t0 = time.monotonic()
    cur = await db.conn.execute("SELECT COUNT(*) as cnt FROM messages WHERE chat_id = ?", (chat_id,))
    row = await cur.fetchone()
    msg_cnt = int(row["cnt"]) if row else 0
    db_ms = int((time.monotonic() - t0) * 1000)

    db_size_kb = 0
    if db.path != ":memory:" and os.path.exists(db.path):
        db_size_kb = int(os.path.getsize(db.path) / 1024)

    treasury = await db.get_treasury(chat_id)
    chatter_on = await db.is_auto_reply_enabled(chat_id)

    args = (message.text or "").split()[1:]
    do_ping = bool(args and args[0].lower() in ("тест", "test", "ping", "пинг"))
    ping_lines: list[str] = []
    if do_ping:
        res = await brain.ping_models()
        for m, ok, note in res:
            ping_lines.append(f"  {'✅' if ok else '❌'} <code>{html.escape(m)}</code> — {html.escape(note)}")

    rep = brain.get_status_report()
    up = int(rep["uptime_sec"])
    hrs, rem = divmod(up, 3600)
    mins = rem // 60
    uptime_str = f"{hrs}ч {mins}м" if hrs > 0 else f"{mins}м {up % 60}с"

    def _fmt_model(m: str) -> Optional[str]:
        st = rep["stats"].get(m)
        cd_sec = rep.get("cooldowns", {}).get(m, 0)
        if not st and cd_sec <= 0:
            return None
        st = st or {}
        ok_cnt = int(st.get("ok", 0))
        err_cnt = int(st.get("err", 0))
        last_ok = float(st.get("last_ok", 0.0))
        last_err = float(st.get("last_err", 0.0))
        last_msg = str(st.get("last_msg", ""))
        total_ms = int(st.get("total_ms", 0))
        avg_str = f" {total_ms // ok_cnt}мс" if ok_cnt > 0 and total_ms > 0 else ""
        cd_str = f" ⏳{cd_sec}с" if cd_sec > 0 else ""
        if last_err > last_ok and last_err > 0:
            ago = max(1, int((time.time() - last_err) // 60))
            low_msg = last_msg.lower()
            if "402" in low_msg or "insufficient credits" in low_msg or "more credits" in low_msg:
                reason = "402 нет баланса"
                icon = "🔴"
            elif "429" in low_msg or "rate limit" in low_msg:
                reason = "429 лимит"
                icon = "🟠"
            elif "404" in low_msg or "unavailable for free" in low_msg:
                reason = "404 недоступна"
                icon = "🔴"
            elif "502" in low_msg or "503" in low_msg or "bad gateway" in low_msg:
                reason = "502/503 шлюз"
                icon = "🔴"
            elif "timeout" in low_msg or "таймаут" in low_msg:
                reason = "таймаут"
                icon = "🔴"
            elif last_msg.strip():
                reason = last_msg.strip()[:28]
                icon = "🔴"
            else:
                reason = "сбой"
                icon = "🔴"
            return f"  {icon} <code>{html.escape(m)}</code> — {ok_cnt}/{err_cnt}{avg_str}{cd_str} ({html.escape(reason)}, {ago}м)"
        return f"  🟢 <code>{html.escape(m)}</code> — {ok_cnt}/{err_cnt}{avg_str}{cd_str}"

    all_models = (
        list(rep["gemini_models"])
        + list(rep["groq_models"])
        + list(rep.get("openrouter_models", []))
    )
    active_lines: list[str] = []
    idle_count = 0
    for m in all_models:
        line = _fmt_model(m)
        if line is None:
            idle_count += 1
        else:
            active_lines.append(line)
    if active_lines:
        if idle_count > 0:
            active_lines.append(f"  ⚪ <i>Резерв: {idle_count} мод.</i>")
        models_block = "\n".join(active_lines)
    elif all_models:
        models_block = f"  ⚪ <i>В ожидании: {idle_count} мод. (ещё не вызывались)</i>"
    else:
        models_block = "  🔴 Ключи API не заданы"

    total_req = int(rep.get("total_requests", 0))
    fb_uses = int(rep.get("fallback_uses", 0))
    fb_pct = int((fb_uses * 100) / total_req) if total_req > 0 else 0
    hedged_wins = int(rep.get("hedged_wins", 0))
    truncs = int(rep.get("truncations", 0))
    rag_indexed, rag_total = await db.get_embedding_stats(chat_id)

    balance_line = ""
    if message.chat.type == "private" and message.from_user and is_root_user(message.from_user.id):
        cr = await brain.get_openrouter_credits()
        if cr is not None:
            balance_line = (
                f"\n💳 <b>Баланс OpenRouter:</b> <b>${cr['remaining']:.3f}</b> "
                f"(потрачено ${cr['used']:.4f} из ${cr['total']:.2f})"
            )

    ping_block = ("\n\n<b>Живой пинг:</b>\n" + "\n".join(ping_lines)) if ping_lines else "\n\n<i>Для живой проверки квот: <code>/статус тест</code></i>"

    await message.reply(
        f"🩺 <b>СТАТУС БОТА</b>\n"
        f"🟢 <b>Состояние:</b> работает | ⏱ <b>Аптайм:</b> {uptime_str}\n"
        f"🗄 <b>БД:</b> {db_ms} мс ({db_size_kb} КБ) | 💬 Сообщ. (24ч): {msg_cnt}\n"
        f"🏦 <b>Общак:</b> {treasury} б. | 🗣 <b>Болталка:</b> {'ВКЛ' if chatter_on else 'ВЫКЛ'}\n"
        f"📊 <b>Качество LLM:</b> запр. {total_req} | фолбэк {fb_uses} ({fb_pct}%) | hedge {hedged_wins} | обрыв {truncs}\n"
        f"🧬 <b>RAG-индекс:</b> {rag_indexed}/{rag_total} сообщ.{balance_line}\n\n"
        f"🧠 <b>Нейронки и лимиты:</b>\n{models_block}{ping_block}",
        parse_mode="HTML",
    )


@router.message(Command("баланс", "balance"))
async def cmd_openrouter_balance(message: Message, brain: TribunalBrain) -> None:
    """Show OpenRouter credit balance only in private chat to root users."""
    if message.chat.type != "private":
        await message.reply("🔒 Баланс OpenRouter показываю только в личке с ботом.")
        return
    if not message.from_user or not is_root_user(message.from_user.id):
        await message.reply("⛔ Только для владельца бота.")
        return
    cr = await brain.get_openrouter_credits()
    if cr is None:
        await message.reply("⚠️ Не удалось получить баланс OpenRouter (ключ не задан или API недоступен).")
        return
    await message.reply(
        f"💳 <b>OpenRouter баланс</b>\n"
        f"• Остаток: <b>${cr['remaining']:.3f}</b>\n"
        f"• Потрачено: <b>${cr['used']:.4f}</b>\n"
        f"• Всего пополнено: <b>${cr['total']:.2f}</b>",
        parse_mode="HTML",
    )


@router.message(Command("совет_ии", "ai_council", "консилиум_ии"))
async def cmd_ai_council(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    parts = (message.text or "").split(maxsplit=1)
    question = parts[1].strip() if len(parts) > 1 else ""
    if not question and message.reply_to_message:
        question = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
    if not question:
        await message.reply("Напиши вопрос после команды или ответь реплаем на сообщение: <code>/совет_ии вопрос</code>", parse_mode="HTML")
        return
    wait_msg = await message.reply("🧠 Созываю совет трёх нейронок (OpenRouter + Gemini + Groq)…")
    ctx = await db.get_recent_context(message.chat.id, limit=10)
    res = await brain.council_of_three_llms(question, ctx)
    out = (
        f"🧠 <b>СОВЕТ ТРЁХ НЕЙРОНОК</b>\n\n"
        f"⚖️ <b>Вердикт:</b> {html.escape(res['verdict'])}\n\n"
        f"⚔️ <b>Где разошлись:</b> {html.escape(res['clash'])}\n\n"
        f"📋 <b>Позиции моделей:</b>\n{html.escape(res['opinions'])}"
    )
    try:
        await wait_msg.edit_text(out, parse_mode="HTML")
    except Exception:
        await message.reply(out, parse_mode="HTML")


@router.message(Command("сценка", "пьеса", "skit"))
async def cmd_chat_skit(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    msgs = await db.get_recent_context(chat_id, limit=40)
    if len(msgs) < 5:
        await message.reply("Мало материала для постановки — нужно хотя бы 5 сообщений в чате.")
        return
    wait_msg = await message.reply("🎭 Ставлю мини-пьесу по вашему чату…")
    mems = await db.get_all_chat_memories(chat_id, limit=4)
    res = await brain.generate_chat_skit(message.chat.title or "Чат", mems, msgs)
    out = (
        f"🎭 <b>{html.escape(res['title'])}</b>\n\n"
        f"{html.escape(res['script'])}\n\n"
        f"🎬 <i>{html.escape(res['moral'])}</i>"
    )
    try:
        await wait_msg.edit_text(out, parse_mode="HTML")
    except Exception:
        await message.reply(out, parse_mode="HTML")


@router.message(Command("tiktok", "тикток", "tt", "reels", "shorts", "video", "видео"))
async def cmd_tiktok(message: Message, bot: Bot) -> None:
    parts = (message.text or "").split(maxsplit=1)
    probe = parts[1].strip() if len(parts) > 1 else ""
    if not probe and message.reply_to_message:
        probe = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
    url = _extract_social_video_url(probe)
    if not url:
        await message.reply(
            "Кинь ссылку на TikTok, Reels, Shorts или X после команды (или реплаем): <code>/tt https://...</code>",
            parse_mode="HTML",
        )
        return
    await _download_and_send_tiktok(message, bot, url, explicit_cmd=True)


@router.message(Command("ссылка", "url", "tldr"))
async def cmd_read_url(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    raw_arg = parts[1].strip() if len(parts) > 1 else ""
    reply_txt = ""
    if message.reply_to_message:
        reply_txt = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()

    probe = raw_arg or reply_txt
    if "http://" not in probe.lower() and "https://" not in probe.lower():
        if raw_arg and reply_txt:
            probe = f"{raw_arg}\n{reply_txt}"
        else:
            await message.reply(
                "Кинь ссылку после команды или ответь реплаем на сообщение со ссылкой: <code>/ссылка https://...</code>",
                parse_mode="HTML",
            )
            return

    wait_msg = await message.reply("🔗 Открываю ссылку и читаю содержимое…")
    url_context = await brain.fetch_url_preview(probe)
    if not url_context:
        try:
            await wait_msg.edit_text("Не удалось прочитать ссылку (закрыта, не текст или таймаут).")
        except Exception:
            pass
        return

    question = raw_arg if ("http://" not in raw_arg.lower() and "https://" not in raw_arg.lower() and raw_arg) else ""
    reply_text = await brain.summarize_url_content(url_context, question=question)
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await _send_smooth_reply(message, reply_text)


@router.message(Command("чтобыло", "хроника", "catchup"))
async def cmd_chronicle(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    chat_id = message.chat.id
    msgs = await db.get_recent_context(chat_id, limit=120)
    if len(msgs) < 5:
        await message.reply("Слишком тихо — хроника собирается минимум от 5 сообщений.")
        return
    wait_msg = await message.reply("📜 Собираю хронику безумия…")
    chat_title = message.chat.title or "Чат"
    res = await brain.generate_chronicle(chat_title, msgs)
    text_out = (
        f"📜 <b>ХРОНИКА БЕЗУМИЯ: {html.escape(res['headline'])}</b>\n\n"
        f"👥 <b>Персонажи:</b>\n{html.escape(res['characters'])}\n\n"
        f"🔥 <b>Замес:</b> {html.escape(res['beef'])}\n"
        f"💬 <b>Цитата выпуска:</b> <i>{html.escape(res['best_quote'])}</i>\n"
        f"🏁 <b>Итог:</b> {html.escape(res['outcome'])}"
    )
    try:
        await wait_msg.edit_text(text_out, parse_mode="HTML")
    except Exception:
        await message.reply(text_out, parse_mode="HTML")


@router.message(Command("модель", "model"))
async def cmd_model(message: Message, bot: Bot, brain: TribunalBrain) -> None:
    if not await _require_admin(message, bot):
        return
    args = (message.text or "").split(maxsplit=1)
    if len(args) < 2 or not args[1].strip():
        await message.reply(
            "🤖 <b>Текущие основные модели:</b>\n"
            f"• OpenRouter: <code>{html.escape(brain.openrouter_model)}</code>\n"
            f"• Gemini: <code>{html.escape(brain.model)}</code>\n"
            f"• Groq: <code>{html.escape(brain.groq_model)}</code>\n\n"
            "Сменить: <code>/модель &lt;модель_или_алиас&gt;</code>\n"
            "Алиасы: <code>meta</code>, <code>nemotron</code>, <code>gemma</code>, <code>gemini</code>, <code>groq</code>, <code>сброс</code>",
            parse_mode="HTML",
        )
        return
    ok, msg = brain.set_primary_model(args[1].strip())
    if ok:
        await brain.flush_stats()
    await message.reply(("✅ " if ok else "❌ ") + html.escape(msg), parse_mode="HTML")


@router.message(Command("сброскд", "resetcd"))
async def cmd_reset_cooldowns(message: Message, bot: Bot, brain: TribunalBrain) -> None:
    if not await _require_admin(message, bot):
        return
    cleared = brain.reset_cooldowns()
    await message.reply(f"✅ Сброшено кулдаунов моделей: <b>{cleared}</b>.", parse_mode="HTML")


@router.message(Command("игнорировать", "игнор", "ignore"))
async def cmd_ignore(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    args = (message.text or "").split()[1:]
    mentions = [a for a in args if a.startswith("@")]

    target_id: Optional[int] = None
    target_name = ""
    target_obj: object = None

    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        target_id = u.id
        target_name = _display_name(u.username, u.full_name)
        target_obj = u
        await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
    elif mentions:
        found = await db.get_user_by_username(chat_id, mentions[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл {html.escape(mentions[0])} в базе чата.", parse_mode="HTML")
            return
        target_id, target_name = found
        target_obj = type("U", (), {"id": target_id, "username": target_name.lstrip("@")})()

    if target_id is None:
        ignored = await db.get_ignored_users(chat_id)
        if ignored:
            lst = "\n".join(f"• {html.escape(n)}" for n in ignored)
            await message.reply(
                f"🔇 <b>В тотальном игноре (кроме /суд):</b>\n{lst}\n\n"
                f"<i>Чтобы добавить/снять — реплайни <code>/игнорировать</code> на юзера или укажи <code>@username</code>.</i>",
                parse_mode="HTML",
            )
        else:
            await message.reply(
                "🔊 Список игнора пуст.\n"
                "Реплайни <code>/игнорировать</code> на сообщение юзера или напиши <code>/игнорировать @username</code>.",
                parse_mode="HTML",
            )
        return

    me = await bot.get_me()
    if target_id == me.id:
        await message.reply("🤡 Себя я игнорировать не буду.")
        return
    if is_root_user(target_obj):
        await message.reply("👑 Нельзя закинуть рут-админа в игнор!")
        return

    mode_arg = next((a.lower() for a in args if not a.startswith("@")), "")
    if mode_arg in ("on", "вкл", "1", "да"):
        new_state = True
    elif mode_arg in ("off", "выкл", "0", "нет"):
        new_state = False
    else:
        new_state = not await db.is_user_ignored(chat_id, target_id)

    await db.set_user_ignored(chat_id, target_id, new_state)
    if new_state:
        await message.reply(
            f"🔇 <b>{html.escape(target_name)} отправлен в тотальный игнор!</b>\n"
            f"Бот больше не реагирует на него (работает только <code>/суд</code>). Снять: <code>/игнорировать</code>.",
            parse_mode="HTML",
        )
    else:
        await message.reply(
            f"🔊 <b>{html.escape(target_name)} вытащен из игнора!</b> Бот снова его видит.",
            parse_mode="HTML",
        )


async def _adjust_target_points(
    message: Message, bot: Bot, db: Database, sign: int
) -> None:
    if not message.from_user or not is_root_user(message.from_user):
        cmd_name = "/выдать" if sign > 0 else "/списать"
        await message.reply(f"🔒 Команда <code>{cmd_name}</code> доступна только рут-админу бота.", parse_mode="HTML")
        return
    chat_id = message.chat.id
    args = (message.text or "").split()[1:]
    amount: Optional[int] = None
    for a in args:
        if a.isdigit():
            amount = int(a)
            break

    if not amount or amount <= 0 or amount > 100000:
        verb = "выдать" if sign > 0 else "списать"
        await message.reply(
            f"💰 Укажи сумму (1..100000): <code>/{verb} @user 100</code>, реплаем <code>/{verb} 100</code> или <code>/{verb} общак 100</code>.",
            parse_mode="HTML",
        )
        return

    delta = amount * sign
    if any(a.lower() in ("общак", "казна", "treasury") for a in args):
        new_t = await db.adjust_treasury(chat_id, delta)
        action_word = "пополнен на" if sign > 0 else "уменьшен на"
        await message.reply(
            f"🏦 Общак чата {action_word} <b>{amount} б.</b> (теперь в казне: <b>{new_t} б.</b>).",
            parse_mode="HTML",
        )
        return

    target_id: Optional[int] = None
    target_name = ""
    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        target_id = u.id
        target_name = _display_name(u.username, u.full_name)
        await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
    else:
        mentions = [a for a in args if a.startswith("@")]
        if mentions:
            found = await db.get_user_by_username(chat_id, mentions[0])
            if not found:
                await message.reply(f"🤷‍♂️ Не нашёл {html.escape(mentions[0])} в базе чата.", parse_mode="HTML")
                return
            target_id, target_name = found

    if target_id is None:
        await message.reply("Укажи цель реплаем или `@username` (или `общак`).", parse_mode="HTML")
        return

    new_bal = await db.adjust_points(chat_id, target_id, delta)
    if sign > 0:
        await message.reply(
            f"💸 Выдано <b>+{amount} б.</b> для {html.escape(target_name)} (баланс: <b>{new_bal} б.</b>).",
            parse_mode="HTML",
        )
    else:
        await message.reply(
            f"💸 Списано <b>-{amount} б.</b> у {html.escape(target_name)} (баланс: <b>{new_bal} б.</b>).",
            parse_mode="HTML",
        )


@router.message(Command("выдать", "начислить", "give"))
async def cmd_give_points(message: Message, bot: Bot, db: Database) -> None:
    await _adjust_target_points(message, bot, db, sign=1)


@router.message(Command("списать", "забрать", "take"))
async def cmd_take_points(message: Message, bot: Bot, db: Database) -> None:
    await _adjust_target_points(message, bot, db, sign=-1)


@router.message(Command("наказанные", "punished"))
async def cmd_punished(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    rows = await db.get_punished_users(message.chat.id)
    if not rows:
        await message.reply("🕊 В чате сейчас все чистые — ни прослушек, ни позорных тегов, ни игнора.")
        return

    lines = ["⛓ <b>СЕЙЧАС ПОД САНКЦИЯМИ:</b>\n"]
    for r in rows:
        bits: list[str] = []
        if r["curse"]:
            bits.append("прослушка" if r["curse"] == "wiretap" else "клоун")
        if r["title"]:
            bits.append(f"тег «{html.escape(str(r['title']))}»")
        if r["ignored"]:
            bits.append("тотальный игнор")
        lines.append(f"• {html.escape(str(r['name']))}: {', '.join(bits)}")
    await message.reply("\n".join(lines), parse_mode="HTML")


@router.message(Command("амнистия", "amnesty"))
async def cmd_amnesty(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    cleared_cnt, to_restore = await db.amnesty_chat(chat_id)
    restored_tags = 0
    if message.chat.type in ("group", "supergroup"):
        for uid, prev_tag in to_restore:
            if await restore_chat_tag(bot, chat_id, uid, prev_tag):
                restored_tags += 1

    if cleared_cnt == 0:
        await message.reply("🕊 В чате и так некого амнистировать — все чисты.")
        return
    await message.reply(
        f"🕊 <b>ВСЕОБЩАЯ АМНИСТИЯ!</b>\n"
        f"Сняты все прослушки, клоуны и позорные теги с <b>{cleared_cnt}</b> чел. (восстановлено тегов в чате: {restored_tags}).",
        parse_mode="HTML",
    )


@router.message(Command("логи", "logs"))
async def cmd_logs(message: Message, bot: Bot) -> None:
    if not message.from_user or not is_root_user(message.from_user):
        await message.reply("🔒 Команда <code>/логи</code> доступна только рут-админу бота.", parse_mode="HTML")
        return

    args = (message.text or "").split()[1:]
    n = 25
    if args and args[0].isdigit():
        n = max(5, min(60, int(args[0])))

    try:
        proc = await asyncio.create_subprocess_exec(
            "journalctl",
            "-u",
            "tribunal-bot",
            "-n",
            str(n),
            "--no-pager",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        raw = (stdout or stderr).decode("utf-8", errors="replace").strip()
        if not raw:
            raw = "(лог пуст)"
    except Exception as exc:
        raw = f"Не удалось прочитать journalctl: {exc}"

    if len(raw) > 3500:
        raw = "...\n" + raw[-3500:]
    payload = f"📜 <b>Логи сервиса (последние {n} строк):</b>\n<pre>{html.escape(raw)}</pre>"

    if message.chat.type == "private":
        await message.reply(payload, parse_mode="HTML")
        return

    try:
        await bot.send_message(
            chat_id=message.from_user.id,
            text=payload,
            parse_mode="HTML",
        )
        await message.reply("📩 Логи отправил тебе в личку!")
    except Exception:
        await message.reply(
            "📩 Не могу написать в ЛС — открой диалог со мной и нажми /start, потом повтори <code>/логи</code>.",
            parse_mode="HTML",
        )


async def _confiscate_leaver_points(
    bot: Bot, db: Database, chat_id: int, user: object
) -> None:
    if getattr(user, "is_bot", False):
        return
    uid = getattr(user, "id", None)
    if not isinstance(uid, int):
        return
    prof = await db.get_user_profile(chat_id, uid)
    amount = prof.points if prof and prof.points > 0 else 0
    if amount > 0:
        await db.adjust_points(chat_id, uid, -amount)
        treasury = await db.adjust_treasury(chat_id, amount)
        name = _display_name(getattr(user, "username", None), getattr(user, "full_name", None))
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"🚪 <b>{html.escape(name)} свалил из чата!</b>\n"
                    f"💸 Все его баллы (<b>{amount} б.</b>) конфискованы в /общак (казна: <b>{treasury} б.</b>)."
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
    if prof is not None:
        await db.remove_chat_user(chat_id, uid)


@router.message(F.left_chat_member)
async def on_left_chat_member(message: Message, bot: Bot, db: Database) -> None:
    if message.left_chat_member:
        await _confiscate_leaver_points(bot, db, message.chat.id, message.left_chat_member)


@router.chat_member()
async def on_chat_member_update(event: ChatMemberUpdated, bot: Bot, db: Database) -> None:
    if is_ignored_chat(event.chat):
        return
    old_st = event.old_chat_member.status
    new_st = event.new_chat_member.status
    if old_st == "administrator" and new_st != "administrator":
        perms = _extract_admin_perms(event.old_chat_member)
        title = getattr(event.old_chat_member, "custom_title", None) or None
        await db.save_admin_perms(event.chat.id, event.new_chat_member.user.id, perms, title)
    if old_st in ("member", "administrator", "restricted") and new_st in ("left", "kicked"):
        await _confiscate_leaver_points(bot, db, event.chat.id, event.new_chat_member.user)


async def _send_intel_to_dm(
    bot: Bot, db: Database, brain: TribunalBrain, chat_id: int, chat_title: str, admin_id: int
) -> tuple[bool, str]:
    context = await db.get_recent_context(chat_id, limit=150)
    if len(context) < 3:
        return False, "В чате пока мало сообщений для разведки."

    report = await brain.generate_intel_report(chat_title, context)
    treasury = await db.get_treasury(chat_id)
    punished = await db.get_punished_users(chat_id)
    ignored = await db.get_ignored_users(chat_id)

    payload = (
        f"🕵️ <b>РАЗВЕДКА // {html.escape(chat_title)}</b>\n"
        f"📊 Проанализировано: <b>{len(context)}</b> сообщ.\n"
        f"🏦 Общак: <b>{treasury} б.</b> | ⛓ Под карами: {len(punished)} | 🔇 В игноре: {len(ignored)}\n\n"
        f"{html.escape(report)}"
    )
    try:
        await bot.send_message(chat_id=admin_id, text=payload, parse_mode="HTML")
        return True, "🕵️ Отчёт разведки отправлен тебе в личку!"
    except Exception:
        return False, "Не могу написать в ЛС — открой диалог со мной и нажми /start."


@router.message(Command("разведка", "intel", "аналитика"))
async def cmd_intel(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.from_user:
        return
    chat_title = getattr(message.chat, "title", None) or "Чат"
    ok, note = await _send_intel_to_dm(
        bot, db, brain, message.chat.id, chat_title, message.from_user.id
    )
    await message.reply(note)


async def _admin_chat_kb(db: Database, chat_id: int) -> InlineKeyboardMarkup:
    chatter_on = await db.is_auto_reply_enabled(chat_id)
    chatter_lbl = "🗣 Болталка: ВКЛ" if chatter_on else "🔇 Болталка: ВЫКЛ"
    kindness = await db.get_kindness(chat_id)
    quiet = await db.get_quiet_hours(chat_id)
    quiet_lbl = f"🌙 Тихо: {quiet}" if quiet else "🌙 Тихо: ВЫКЛ"
    games_stopped = await db.is_games_stopped(chat_id)
    games_lbl = "🎮 Игры: ПАУЗА" if games_stopped else "🎮 Игры: ВКЛ"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=chatter_lbl, callback_data=f"adm:c:{chat_id}:chatter"),
                InlineKeyboardButton(text="🕵️ Разведка в ЛС", callback_data=f"adm:c:{chat_id}:intel"),
            ],
            [
                InlineKeyboardButton(
                    text=f"💖 Доброта: {kindness}/100",
                    callback_data=f"adm:c:{chat_id}:kindness_menu",
                ),
                InlineKeyboardButton(text="⏱ Таймауты", callback_data=f"adm:c:{chat_id}:cd_menu"),
                InlineKeyboardButton(text=quiet_lbl, callback_data=f"adm:c:{chat_id}:quiet_toggle"),
            ],
            [
                InlineKeyboardButton(text=games_lbl, callback_data=f"adm:c:{chat_id}:games_toggle"),
                InlineKeyboardButton(text="🛑 Стоп-суд", callback_data=f"adm:c:{chat_id}:stopcourt"),
            ],
            [
                InlineKeyboardButton(text="🕊 Амнистия", callback_data=f"adm:c:{chat_id}:amnesty"),
                InlineKeyboardButton(text="⛓ Наказанные", callback_data=f"adm:c:{chat_id}:punished"),
                InlineKeyboardButton(text="🔇 Игнор-лист", callback_data=f"adm:c:{chat_id}:ignored"),
            ],
            [
                InlineKeyboardButton(text="🩺 Статус", callback_data=f"adm:c:{chat_id}:status"),
                InlineKeyboardButton(text="🏦 Общак", callback_data=f"adm:c:{chat_id}:treasury"),
                InlineKeyboardButton(text="🏆 Итоги позора", callback_data=f"adm:c:{chat_id}:shame"),
            ],
            [
                InlineKeyboardButton(text="📋 Состав админов", callback_data=f"adm:c:{chat_id}:staff"),
            ],
        ]
    )


def _admin_chat_kindness_kb(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="😈 0", callback_data=f"adm:c:{chat_id}:kset_0"),
                InlineKeyboardButton(text="😏 25", callback_data=f"adm:c:{chat_id}:kset_25"),
                InlineKeyboardButton(text="🙂 50", callback_data=f"adm:c:{chat_id}:kset_50"),
                InlineKeyboardButton(text="🥰 75", callback_data=f"adm:c:{chat_id}:kset_75"),
                InlineKeyboardButton(text="🕊 100", callback_data=f"adm:c:{chat_id}:kset_100"),
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm:c:{chat_id}:back")],
        ]
    )


def _admin_chat_cd_kb(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎰 5м", callback_data=f"adm:c:{chat_id}:rcd_300"),
                InlineKeyboardButton(text="🎰 15м", callback_data=f"adm:c:{chat_id}:rcd_900"),
                InlineKeyboardButton(text="🎰 30м", callback_data=f"adm:c:{chat_id}:rcd_1800"),
                InlineKeyboardButton(text="🎰 1ч", callback_data=f"adm:c:{chat_id}:rcd_3600"),
            ],
            [
                InlineKeyboardButton(text="🔓 Рулетка 0", callback_data=f"adm:c:{chat_id}:rcd_0"),
                InlineKeyboardButton(text="♻️ Сброс рулетки", callback_data=f"adm:c:{chat_id}:rcd_reset"),
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm:c:{chat_id}:back")],
        ]
    )


def _admin_user_kindness_kb(chat_id: int, target_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="😈 0", callback_data=f"adm:u:{chat_id}:{target_id}:kset_0"),
                InlineKeyboardButton(text="🙂 50", callback_data=f"adm:u:{chat_id}:{target_id}:kset_50"),
                InlineKeyboardButton(text="🥰 80", callback_data=f"adm:u:{chat_id}:{target_id}:kset_80"),
                InlineKeyboardButton(text="🕊 100", callback_data=f"adm:u:{chat_id}:{target_id}:kset_100"),
            ],
            [
                InlineKeyboardButton(text="♻️ Сброс к чату", callback_data=f"adm:u:{chat_id}:{target_id}:kset_reset"),
                InlineKeyboardButton(text="⬅️ Назад", callback_data=f"adm:u:{chat_id}:{target_id}:back"),
            ],
        ]
    )


async def _admin_user_kb(
    db: Database, chat_id: int, target_id: int, is_root: bool
) -> InlineKeyboardMarkup:
    ignored = await db.is_user_ignored(chat_id, target_id)
    ign_lbl = "🔊 Снять игнор" if ignored else "🔇 В игнор"
    slow_sec = await db.get_user_slowmode(chat_id, target_id)
    slow_lbl = f"🐇 Снять лимит ({slow_sec}с)" if slow_sec > 0 else "🐢 Слоумод 30с"
    eff_k = await db.get_effective_kindness(chat_id, target_id)
    rows = [
        [
            InlineKeyboardButton(text="🤡 Прослушка 5м", callback_data=f"adm:u:{chat_id}:{target_id}:wiretap"),
            InlineKeyboardButton(text="🦜 Клоун 5м", callback_data=f"adm:u:{chat_id}:{target_id}:parrot"),
        ],
        [
            InlineKeyboardButton(text=ign_lbl, callback_data=f"adm:u:{chat_id}:{target_id}:ignore"),
            InlineKeyboardButton(text="🎡 Колесо казни", callback_data=f"adm:u:{chat_id}:{target_id}:exec"),
            InlineKeyboardButton(text="🕊 Помиловать", callback_data=f"adm:u:{chat_id}:{target_id}:pardon"),
        ],
        [
            InlineKeyboardButton(text=slow_lbl, callback_data=f"adm:u:{chat_id}:{target_id}:slow"),
            InlineKeyboardButton(
                text=f"💖 Доброта: {eff_k}/100",
                callback_data=f"adm:u:{chat_id}:{target_id}:kindness_menu",
            ),
        ],
        [
            InlineKeyboardButton(text="👑 Настроить админку", callback_data=f"adm:u:{chat_id}:{target_id}:makeadmin"),
        ],
    ]
    if is_root:
        rows.append(
            [
                InlineKeyboardButton(text="💸 +50 б.", callback_data=f"adm:u:{chat_id}:{target_id}:give"),
                InlineKeyboardButton(text="💸 -50 б.", callback_data=f"adm:u:{chat_id}:{target_id}:take"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


_ADMIN_PERM_FIELDS = (
    "can_manage_chat",
    "can_delete_messages",
    "can_manage_video_chats",
    "can_restrict_members",
    "can_promote_members",
    "can_change_info",
    "can_invite_users",
    "can_post_stories",
    "can_edit_stories",
    "can_delete_stories",
    "can_pin_messages",
    "can_manage_topics",
    "can_manage_tags",
)


async def _can_promote_admins(bot: Bot, chat_id: int, user: User) -> bool:
    if is_root_user(user):
        return True
    try:
        m = await bot.get_chat_member(chat_id, user.id)
        return m.status == "creator" or bool(getattr(m, "can_promote_members", False))
    except Exception:
        return False


def _extract_admin_perms(member: object) -> dict[str, bool]:
    perms: dict[str, bool] = {}
    for field in _ADMIN_PERM_FIELDS:
        val = getattr(member, field, None)
        if val is not None:
            perms[field] = bool(val)
    perms["is_anonymous"] = bool(getattr(member, "is_anonymous", False))
    return perms


async def _promote_full_admin(
    bot: Bot, db: Database, chat_id: int, target_id: int, force_all: bool = False
) -> tuple[bool, str]:
    try:
        me = await bot.me()
        bot_member = await bot.get_chat_member(chat_id, me.id)
    except Exception as exc:
        return False, f"❌ Не удалось проверить права бота: {html.escape(str(exc))}"

    if bot_member.status != "administrator" or not getattr(bot_member, "can_promote_members", False):
        return False, "❌ У бота нет права «Добавление админов» (can_promote_members)."

    try:
        target_member = await bot.get_chat_member(chat_id, target_id)
    except Exception as exc:
        return False, f"❌ Не удалось найти участника в чате: {html.escape(str(exc))}"

    if target_member.status == "creator":
        return False, "👑 Владельцу чата админку настраивать не нужно."

    if target_member.status == "administrator":
        if getattr(target_member, "can_be_edited", False):
            return True, "👑 Этот админ уже настроен через бота — теги можно менять."
        perms = _extract_admin_perms(target_member)
        title = getattr(target_member, "custom_title", None) or None
        await db.save_admin_perms(chat_id, target_id, perms, title)
        cnt = sum(1 for k, v in perms.items() if k != "is_anonymous" and v)
        return (
            False,
            f"💾 Сохранил прежние права админа ({cnt} прав). Сними с него админку вручную и нажми снова — бот вернёт ровно те же права, но уже с поддержкой тегов.",
        )

    saved = await db.get_saved_admin_perms(chat_id, target_id)
    if saved is not None:
        saved_perms, saved_title = saved
        kwargs = {
            field: bool(saved_perms.get(field, False))
            for field in _ADMIN_PERM_FIELDS
            if getattr(bot_member, field, False) is True and saved_perms.get(field, False)
        }
        is_anon = bool(saved_perms.get("is_anonymous", False))
        mode_label = f"ровно прежние права ({len(kwargs)} шт.)"
    elif force_all:
        saved_title = None
        kwargs = {
            field: True
            for field in _ADMIN_PERM_FIELDS
            if getattr(bot_member, field, False) is True
        }
        is_anon = False
        mode_label = f"все права бота ({len(kwargs)} шт.)"
    else:
        return (
            False,
            "⚠️ Прежние права не найдены (бот ещё не видел этого юзера админом). Если нужно выдать все права бота — напиши <code>/выдать_админку @user фулл</code>.",
        )

    if not kwargs:
        kwargs = {"can_manage_chat": True}

    try:
        await bot.promote_chat_member(
            chat_id=chat_id,
            user_id=target_id,
            is_anonymous=is_anon,
            **kwargs,
        )
        if saved_title:
            try:
                await bot.set_chat_administrator_custom_title(
                    chat_id=chat_id,
                    user_id=target_id,
                    custom_title=saved_title[:16],
                )
            except Exception:
                pass
        return True, f"👑 Админка настроена! Выдано: {mode_label}. Теперь бот сможет менять и теги этого админа."
    except Exception as exc:
        return False, f"❌ Не удалось выдать админку: {html.escape(str(exc))}"


@router.message(Command("выдать_админку", "настроить_админа", "makeadmin", "setadmin"))
async def cmd_make_admin(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    if message.chat.type not in ("group", "supergroup"):
        await message.reply("👑 Эта команда работает только в групповых чатах.")
        return
    chat_id = message.chat.id
    if not await _can_promote_admins(bot, chat_id, message.from_user):
        await message.reply("👑 Выдавать админку может только владелец чата или админ с правом добавления админов.")
        return

    raw = (message.text or "").split(maxsplit=1)
    arg = raw[1].strip() if len(raw) > 1 else ""
    force_all = any(w in arg.lower().split() for w in ("фулл", "full", "все", "all"))

    target_id: int | None = None
    target_name = ""
    if message.reply_to_message and message.reply_to_message.from_user:
        tu = message.reply_to_message.from_user
        await db.upsert_user(chat_id, tu.id, tu.username or "", tu.full_name)
        target_id = tu.id
        target_name = _display_name(tu.username, tu.full_name)
    else:
        mentions = _extract_mentions(arg)
        if mentions:
            found = await db.get_user_by_username(chat_id, mentions[0])
            if found:
                target_id, target_name = found

    if not target_id:
        await message.reply(
            "👑 Ответь <code>/настроить_админа</code> на сообщение юзера или укажи <code>/настроить_админа @username</code>.",
            parse_mode="HTML",
        )
        return

    _, res_text = await _promote_full_admin(bot, db, chat_id, target_id, force_all=force_all)
    await message.reply(f"<b>{html.escape(target_name)}</b>: {res_text}", parse_mode="HTML")


_USER_SLOWMODE_LAST: dict[tuple[int, int], float] = {}


def _fmt_ago(ts: float | None) -> str:
    if not ts:
        return "не писал"
    diff = max(0, int(time.time() - ts))
    if diff < 60:
        return "только что"
    if diff < 3600:
        return f"{diff // 60} мин назад"
    if diff < 86400:
        return f"{diff // 3600} ч назад"
    return f"{diff // 86400} д назад"


def _parse_duration_sec(raw: str) -> int | None:
    s = raw.strip().lower()
    if s in ("0", "выкл", "off", "нет", "стоп", "снять"):
        return 0
    m = re.match(r"^(\d+)\s*(с|s|сек|м|m|мин|ч|h|час)?$", s)
    if not m:
        return None
    val = int(m.group(1))
    unit = m.group(2) or "с"
    if unit.startswith(("м", "m")):
        val *= 60
    elif unit.startswith(("ч", "h")):
        val *= 3600
    if val <= 0:
        return 0
    return max(5, min(val, 3600))


async def _build_staff_audit(bot: Bot, db: Database, chat_id: int) -> str:
    try:
        admins = await bot.get_chat_administrators(chat_id)
    except Exception as exc:
        return f"❌ Не удалось получить список админов: {html.escape(str(exc))}"

    last_times = await db.get_last_message_times(chat_id, [a.user.id for a in admins])
    perm_labels = [
        ("can_delete_messages", "удаление"),
        ("can_restrict_members", "муты"),
        ("can_pin_messages", "закрепы"),
        ("can_manage_tags", "теги"),
        ("can_promote_members", "админка"),
        ("can_invite_users", "инвайты"),
    ]
    lines = ["📋 <b>СОСТАВ АДМИНОВ ЧАТА</b>\n"]
    bots_count = 0
    for a in admins:
        u = a.user
        if u.is_bot:
            bots_count += 1
            continue
        name = _display_name(u.username, u.full_name)
        ago = _fmt_ago(last_times.get(u.id))
        if a.status == "creator":
            lines.append(f"👑 <b>{html.escape(name)}</b> — Владелец • актив: <i>{ago}</i>")
            continue
        can_edit = bool(getattr(a, "can_be_edited", False))
        tag_state = "✅ теги работают" if can_edit else "⚠️ назначен не ботом"
        title = getattr(a, "custom_title", None)
        title_str = f" [{html.escape(title)}]" if title else ""
        has_perms = [lbl for field, lbl in perm_labels if getattr(a, field, False)]
        perms_str = ", ".join(has_perms) if has_perms else "базовые"
        lines.append(
            f"🛡 <b>{html.escape(name)}</b>{title_str} — {tag_state}\n"
            f"    <i>права: {perms_str} • актив: {ago}</i>"
        )
    if bots_count:
        lines.append(f"\n🤖 Ботов-админов: <b>{bots_count}</b>")
    return "\n".join(lines)


@router.message(Command("состав", "admins", "staff"))
async def cmd_staff_audit(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    if message.chat.type not in ("group", "supergroup"):
        await message.reply("📋 Эта команда работает в групповых чатах.")
        return
    text = await _build_staff_audit(bot, db, message.chat.id)
    if message.from_user and "лс" in (message.text or "").lower().split():
        try:
            await bot.send_message(message.from_user.id, text, parse_mode="HTML")
            await message.reply("📋 Список админов отправлен тебе в ЛС!")
            return
        except Exception:
            pass
    await message.reply(text, parse_mode="HTML")


@router.message(Command("лимит", "перс_слоумод", "slowuser"))
async def cmd_user_slowmode(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.from_user or message.chat.type not in ("group", "supergroup"):
        return
    chat_id = message.chat.id
    raw = (message.text or "").split(maxsplit=1)
    rest = raw[1].strip() if len(raw) > 1 else ""

    target_id: int | None = None
    target_name = ""
    if message.reply_to_message and message.reply_to_message.from_user:
        tu = message.reply_to_message.from_user
        await db.upsert_user(chat_id, tu.id, tu.username or "", tu.full_name)
        target_id = tu.id
        target_name = _display_name(tu.username, tu.full_name)
    else:
        for tok in rest.split():
            if tok.startswith("@") and len(tok) > 1:
                found = await db.get_user_by_username(chat_id, tok[1:])
                if found:
                    target_id, target_name = found
                    rest = rest.replace(tok, "", 1).strip()
                break

    if not target_id:
        await message.reply(
            "🐢 Ответь <code>/лимит 30с</code> на сообщение юзера или напиши <code>/лимит @user 1м</code> (<code>0</code> — снять).",
            parse_mode="HTML",
        )
        return

    sec = _parse_duration_sec(rest) if rest else None
    if sec is None:
        cur = await db.get_user_slowmode(chat_id, target_id)
        sec = 0 if cur > 0 else 30

    await db.set_user_slowmode(chat_id, target_id, sec, message.from_user.id)
    _USER_SLOWMODE_LAST.pop((chat_id, target_id), None)
    if sec == 0:
        await message.reply(f"🐇 Персональный слоумод снят с <b>{html.escape(target_name)}</b>.", parse_mode="HTML")
    else:
        await message.reply(
            f"🐢 Для <b>{html.escape(target_name)}</b> включён персональный слоумод: <b>1 сообщение в {sec} сек.</b>",
            parse_mode="HTML",
        )


@router.message(Command("расшифруй", "текст", "transcribe", "voice"))
async def cmd_transcribe(message: Message, bot: Bot, brain: TribunalBrain) -> None:
    target = message.reply_to_message
    if not target:
        await message.reply(
            "🎙 Реплайни <code>/расшифруй</code> на голосовое сообщение, кружок или аудио.",
            parse_mode="HTML",
        )
        return

    file_id: Optional[str] = None
    filename = "voice.ogg"
    duration = 0
    if target.voice:
        file_id = target.voice.file_id
        filename = "voice.ogg"
        duration = target.voice.duration or 0
    elif target.video_note:
        file_id = target.video_note.file_id
        filename = "circle.mp4"
        duration = target.video_note.duration or 0
    elif target.audio:
        file_id = target.audio.file_id
        filename = target.audio.file_name or "audio.mp3"
        duration = target.audio.duration or 0

    if not file_id:
        await message.reply("🎙 В том сообщении нет голосового, кружка или аудио.")
        return
    if duration > 180:
        await message.reply("🎙 Слишком длинно (> 3 мин.) — расшифровка ограничена 3 минутами.")
        return
    if not brain.groq_api_key:
        await message.reply("🎙 Не настроен `GROQ_API_KEY` для расшифровки речи.")
        return

    wait_msg = await message.reply("🎙 Расшифровываю через Groq Whisper...")
    try:
        stream = io.BytesIO()
        await bot.download(file_id, destination=stream)
        transcript = await brain.transcribe_audio_groq(stream.getvalue(), filename=filename)
    except Exception as exc:
        await wait_msg.edit_text(f"❌ Ошибка расшифровки: <code>{html.escape(str(exc)[:180])}</code>", parse_mode="HTML")
        return

    if not transcript:
        await wait_msg.edit_text("🎙 Там одна тишина или неразборчивое мычание.")
        return

    author = target.from_user
    author_name = _display_name(author.username, author.full_name) if author else "Участник"
    if author:
        media_res = await db.upsert_media_context_to_message(
            message.chat.id,
            target.message_id,
            f"[голосовое: {transcript[:450]}]",
            user_id=author.id,
            username=author.username or "",
            full_name=author.full_name,
            reply_to_message_id=target.reply_to_message.message_id if target.reply_to_message else None,
        )
        if media_res:
            asyncio.create_task(
                _index_message_embedding_bg(db, brain, media_res[0], message.chat.id, media_res[1])
            )
    roast = await brain.roast_voice_transcript(author_name, transcript)
    shown = transcript[:2800] + ("..." if len(transcript) > 2800 else "")
    await wait_msg.edit_text(
        f"🎙 <b>РАСШИФРОВКА ({html.escape(author_name)}):</b>\n"
        f"«{html.escape(shown)}»\n\n"
        f"💬 <b>Коммент судьи:</b> {html.escape(roast)}",
        parse_mode="HTML",
    )


@router.message(Command("связи", "враги", "ties", "rivals"))
async def cmd_rivalries(message: Message, db: Database) -> None:
    data = await db.get_chat_rivalries(message.chat.id)
    rivalries: list[tuple[str, str, int]] = data["rivalries"]  # type: ignore[assignment]
    hunters: list[tuple[str, int]] = data["hunters"]  # type: ignore[assignment]
    victims: list[tuple[str, int]] = data["victims"]  # type: ignore[assignment]

    if not rivalries:
        await message.reply("⚔️ В этом чате ещё мало судов и заказов — заклятых врагов пока нет.")
        return

    lines = ["⚔️ <b>СВЯЗИ И ЗАКЛЯТЫЕ ВРАГИ ЧАТА</b>\n"]
    lines.append("🔥 <b>Главные дуэли (суды и заказы):</b>")
    for idx, (a, t, c) in enumerate(rivalries, 1):
        lines.append(f"{idx}. <b>{html.escape(a)}</b> ➡️ <b>{html.escape(t)}</b> ({c} раз)")
    if hunters:
        lines.append("\n🏹 <b>Главные охотники:</b> " + ", ".join(f"{html.escape(a)} ({c})" for a, c in hunters))
    if victims:
        lines.append("🎯 <b>Чаще всех под прицелом:</b> " + ", ".join(f"{html.escape(t)} ({c})" for t, c in victims))
    await message.reply("\n".join(lines), parse_mode="HTML")


@router.message(Command("итоги_позора", "позор", "shame", "итоги_чата"))
async def cmd_shame_summary(message: Message, bot: Bot, db: Database) -> None:
    chat_id = message.chat.id
    chat_title = message.chat.title or "Чат"
    summary = await db.get_shame_summary(chat_id)
    poster = generate_shame_poster(chat_title, summary)
    await message.reply_photo(
        photo=BufferedInputFile(poster, filename="shame_summary.png"),
        caption="🏆 <b>ИТОГИ ПОЗОРА ЧАТА</b>",
        parse_mode="HTML",
    )


@router.message(Command("админка", "admin", "пульт"))
async def cmd_admin_panel(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.from_user:
        return
    chat_id = message.chat.id
    chat_title = getattr(message.chat, "title", None) or "Личка"

    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
        name = _display_name(u.username, u.full_name)
        prof = await db.get_user_profile(chat_id, u.id)
        pts = prof.points if prof else 0
        kb = await _admin_user_kb(db, chat_id, u.id, is_root_user(message.from_user))
        text = (
            f"🎛 <b>ПУЛЬТ НА {html.escape(name)}</b>\n"
            f"💬 Чат: <b>{html.escape(chat_title)}</b> | 💰 Баланс: <b>{pts} б.</b>"
        )
    else:
        treasury = await db.get_treasury(chat_id)
        punished = await db.get_punished_users(chat_id)
        kb = await _admin_chat_kb(db, chat_id)
        text = (
            f"🎛 <b>АДМИН-ПАНЕЛЬ // {html.escape(chat_title)}</b>\n"
            f"🏦 Общак: <b>{treasury} б.</b> | ⛓ Под карами: <b>{len(punished)}</b>\n"
            f"<i>Совет: сделай реплай <code>/админка</code> на юзера в чате, чтобы открыть пульт именно на него.</i>"
        )

    if message.chat.type in ("group", "supergroup"):
        try:
            await bot.send_message(
                chat_id=message.from_user.id,
                text=text,
                parse_mode="HTML",
                reply_markup=kb,
            )
            await message.reply("🎛 Админ-панель отправил тебе в личку!")
        except Exception:
            await message.reply(
                "📩 Не могу написать в ЛС — открой диалог со мной и нажми /start, потом повтори <code>/админка</code>.",
                parse_mode="HTML",
            )
        return

    await message.reply(text, parse_mode="HTML", reply_markup=kb)


@router.message(Command("тихо", "quiet", "ночь"))
async def cmd_quiet(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    parts = (message.text or "").split()[1:]
    if not parts:
        cur = await db.get_quiet_hours(chat_id)
        if cur:
            active_now = " (сейчас активен)" if await db.is_quiet_now(chat_id) else ""
            await message.reply(
                f"🌙 <b>Тихий режим:</b> <code>{html.escape(cur)}</code>{active_now}\n"
                "<i>В это время бот не лезет с автоответами в болталке.</i>\n"
                "Изменить: <code>/тихо 23:00-09:00</code> или <code>/тихо выкл</code>",
                parse_mode="HTML",
            )
        else:
            await message.reply(
                "☀️ <b>Тихий режим выключен.</b>\n"
                "Включить по расписанию: <code>/тихо 23:00-09:00</code>",
                parse_mode="HTML",
            )
        return

    arg = parts[0].strip().lower()
    if arg in ("выкл", "off", "0", "нет", "сброс", "reset"):
        await db.set_quiet_hours(chat_id, "")
        await message.reply("☀️ Тихий режим выключен.")
        return

    import re
    m = re.fullmatch(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", arg)
    if not m:
        await message.reply(
            "❌ Формат: <code>/тихо 23:00-09:00</code> или <code>/тихо выкл</code>",
            parse_mode="HTML",
        )
        return
    sh, sm, eh, em = (int(x) for x in m.groups())
    if not (0 <= sh <= 23 and 0 <= eh <= 23 and 0 <= sm <= 59 and 0 <= em <= 59):
        await message.reply("❌ Неверное время. Часы 0–23, минуты 00–59.")
        return
    norm = f"{sh:02d}:{sm:02d}-{eh:02d}:{em:02d}"
    await db.set_quiet_hours(chat_id, norm)
    await message.reply(
        f"🌙 <b>Тихий режим включён:</b> <code>{norm}</code>\n"
        "<i>В эти часы бот не отвечает на упоминания/болталку (команды работают как обычно).</i>",
        parse_mode="HTML",
    )


@router.message(Command("стопигры", "stopgames"))
async def cmd_stop_games(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    parts = (message.text or "").split()[1:]
    if parts:
        arg = parts[0].strip().lower()
        if arg in ("вкл", "on", "1", "да", "пауза", "стоп"):
            new_st = True
        elif arg in ("выкл", "off", "0", "нет", "старт"):
            new_st = False
        else:
            await message.reply("🎮 Используй <code>/стопигры</code>, <code>/стопигры вкл</code> или <code>/стопигры выкл</code>.", parse_mode="HTML")
            return
    else:
        new_st = not await db.is_games_stopped(chat_id)
    await db.set_games_stopped(chat_id, new_st)
    if new_st:
        await message.reply("🛑 Игры и ставки в этом чате поставлены на паузу!")
    else:
        await message.reply("🎮 Игры и ставки в этом чате снова разрешены!")


@router.message(Command("all", "все", "общийсбор"))
async def cmd_all(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    me = await bot.get_me()
    members = await db.get_chat_members_known(chat_id, exclude_ids=(me.id,))
    if not members:
        await message.reply("🤷‍♂️ Я пока никого из участников этого чата не запомнил.")
        return

    parts = (message.text or "").split(maxsplit=1)
    note = parts[1].strip() if len(parts) > 1 else ""
    header = f"📢 <b>{html.escape(note)}</b>\n" if note else "📢 <b>ОБЩИЙ СБОР!</b>\n"

    mentions: list[str] = []
    for uid, uname, fname in members:
        if uname:
            mentions.append(f"@{html.escape(uname)}")
        else:
            label = html.escape(fname or f"Участник {uid}")
            mentions.append(f'<a href="tg://user?id={uid}">{label}</a>')

    chunk_size = 25
    for idx in range(0, len(mentions), chunk_size):
        chunk = " ".join(mentions[idx : idx + chunk_size])
        prefix = header if idx == 0 else ""
        await message.answer(f"{prefix}{chunk}", parse_mode="HTML")


@router.message(Command("разборка", "ктоправ", "суть", "conflict"))
async def cmd_conflict_breakdown(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    parts = (message.text or "").split()[1:]
    limit = 100
    if parts and parts[0].isdigit():
        limit = max(20, min(250, int(parts[0])))

    focus_text = ""
    if message.reply_to_message:
        focus_text = (
            message.reply_to_message.text or message.reply_to_message.caption or ""
        ).strip()

    context = await db.get_recent_context(chat_id, limit=limit)
    if len(context) < 3:
        await message.reply("🤷‍♂️ Мало сообщений в истории для разбора срача.")
        return

    wait_msg = await message.reply("⚖️ Поднимаю переписку и разбираю срач...")
    res = await brain.analyze_conflict(context, focus_text=focus_text)
    out = (
        f"⚖️ <b>РАЗБОР СРАЧА</b> (последние {len(context)} сообщ.)\n\n"
        f"🔥 <b>Кто начал:</b> {html.escape(res['instigator'])}\n"
        f"⚔️ <b>Суть претензий:</b> {html.escape(res['sides'])}\n"
        f"🤡 <b>Кто не прав:</b> {html.escape(res['wrong'])}\n"
        f"📌 <b>Вердикт админу:</b> {html.escape(res['verdict'])}"
    )
    await wait_msg.edit_text(out, parse_mode="HTML")


@router.message(Command("поиск", "search", "логи", "история"))
async def cmd_search_messages(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    raw_args = (message.text or "").split(maxsplit=1)
    arg_str = raw_args[1].strip() if len(raw_args) > 1 else ""

    target_id: Optional[int] = None
    target_label = "весь чат"
    query = arg_str

    if message.reply_to_message and message.reply_to_message.from_user:
        ru = message.reply_to_message.from_user
        target_id = ru.id
        target_label = _display_name(ru.username, ru.full_name)
    elif arg_str.startswith("@"):
        parts = arg_str.split(maxsplit=1)
        found = await db.get_user_by_username(chat_id, parts[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл в чате пользователя {html.escape(parts[0])}.")
            return
        target_id, target_label = found
        query = parts[1].strip() if len(parts) > 1 else ""

    if target_id is None and not query:
        await message.reply(
            "🔍 <b>Поиск по сохранённым сообщениям (для админов):</b>\n"
            "• <code>/поиск @ник слово</code> — найти сообщения юзера\n"
            "• <code>/поиск @ник</code> — последние 15 сообщений юзера\n"
            "• <code>/поиск слово</code> — поиск по всему чату\n"
            "• реплаем <code>/поиск [запрос]</code> — поиск по автору сообщения",
            parse_mode="HTML",
        )
        return

    import datetime

    hits = await db.search_messages(chat_id, user_id=target_id, query=query, limit=15)
    if hits:
        title = (
            f"🔍 <b>Поиск по {html.escape(target_label)}</b>"
            + (f" («{html.escape(query)}»)" if query else " (последние)")
        )
        lines = [title + ":\n"]
        for item in hits:
            ts = float(item["created_at"])  # type: ignore[arg-type]
            t_str = datetime.datetime.fromtimestamp(ts).strftime("%d.%m %H:%M") if ts else "--:--"
            uname = str(item["username"])
            txt = str(item["text"]).replace("\n", " ")
            if len(txt) > 160:
                txt = txt[:157] + "..."
            prefix = f"<code>{t_str}</code>" if target_id is not None else f"<code>{t_str}</code> <b>{html.escape(uname)}</b>"
            lines.append(f"• {prefix}: {html.escape(txt)}")
        out = "\n".join(lines)
        if len(out) > 3900:
            out = out[:3890] + "\n..."
        await message.reply(out, parse_mode="HTML")
        return

    # Fallback to smart LLM search if substring had 0 hits and query is descriptive.
    if query and (len(query.split()) >= 2 or "?" in query):
        recent = await db.search_messages(chat_id, user_id=target_id, query="", limit=120)
        if recent:
            wait_msg = await message.reply("🔍 Точных совпадений нет, ищу по смыслу через нейронку...")
            formatted = [
                {
                    "time": datetime.datetime.fromtimestamp(float(m["created_at"])).strftime("%d.%m %H:%M")
                    if m["created_at"]
                    else "--:--",
                    "username": str(m["username"]),
                    "text": str(m["text"]),
                }
                for m in reversed(recent)
            ]
            ans = await brain.search_messages_smart(target_label, query, formatted)
            await wait_msg.edit_text(
                f"🔍 <b>Умный поиск по {html.escape(target_label)}:</b>\n\n{html.escape(ans)}",
                parse_mode="HTML",
            )
            return

    await message.reply(
        f"🤷‍♂️ По запросу «{html.escape(query)}» у {html.escape(target_label)} ничего не найдено в базе."
    )


async def _refresh_user_memory_bg(
    db: Database, brain: TribunalBrain, chat_id: int, user_id: int, author_name: str
) -> str:
    try:
        if not brain.can_run_background():
            return ""
        rows = await db.get_user_context(chat_id, user_id, limit=30)
        texts = [str(r["text"]) for r in rows if str(r.get("text") or "").strip()]
        if not texts:
            return ""
        existing = await db.get_user_memory(chat_id, user_id)
        existing_rel = await db.get_user_relations(chat_id, user_id)
        updated, updated_rel = await brain.extract_user_memory_and_relations(
            author_name, existing, existing_rel, texts
        )
        if updated and updated != existing:
            await db.set_user_memory(chat_id, user_id, updated)
            for raw_line in re.split(r"[\n•]+", updated):
                fact_item = raw_line.strip().lstrip("•-* ").strip()
                if len(fact_item) >= 8:
                    fvec = await brain.embed_text(fact_item)
                    await db.save_fact_archive(chat_id, user_id, fact_item, vec=fvec)
        if updated_rel and updated_rel != existing_rel:
            await db.set_user_relations(chat_id, user_id, updated_rel)
        return updated
    except Exception:
        return ""


@router.message(Command("память", "memory", "досье"))
async def cmd_user_memory(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    user = message.from_user
    parts = (message.text or "").split()[1:]

    target_id = user.id
    target_name = _display_name(user.username, user.full_name)
    op = ""

    if message.reply_to_message and message.reply_to_message.from_user:
        ru = message.reply_to_message.from_user
        await db.upsert_user(chat_id, ru.id, ru.username or "", ru.full_name)
        target_id = ru.id
        target_name = _display_name(ru.username, ru.full_name)
        op = parts[0].strip().lower() if parts else ""
    elif parts and parts[0].startswith("@"):
        found = await db.get_user_by_username(chat_id, parts[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл в чате пользователя {html.escape(parts[0])}.")
            return
        target_id, target_name = found
        op = parts[1].strip().lower() if len(parts) > 1 else ""
    elif parts:
        op = parts[0].strip().lower()

    if op in ("обновить", "refresh", "update"):
        if not await _require_admin(message, bot):
            return
        wait_msg = await message.reply(f"🧠 Обновляю долгосрочную память о {html.escape(target_name)}...", parse_mode="HTML")
        facts = await _refresh_user_memory_bg(db, brain, chat_id, target_id, target_name)
        if facts:
            await wait_msg.edit_text(
                f"🧠 <b>Память о {html.escape(target_name)} обновлена:</b>\n\n{html.escape(facts)}",
                parse_mode="HTML",
            )
        else:
            await wait_msg.edit_text("🤷‍♂️ Пока мало сообщений для формирования досье.")
        return

    if op in ("сброс", "забыть", "reset", "clear"):
        if not await _require_admin(message, bot):
            return
        await db.set_user_memory(chat_id, target_id, "")
        await message.reply(f"🧹 Память о {html.escape(target_name)} очищена.", parse_mode="HTML")
        return

    facts = await db.get_user_memory(chat_id, target_id)
    deep_list = await db.get_fact_archive_list(chat_id, target_id, limit=15)
    if not facts and not deep_list:
        await message.reply(
            f"🧠 Про {html.escape(target_name)} пока ничего не записано в долгосрочную память "
            f"(обновляется каждые 25 сообщений или командой <code>/память @ник обновить</code>).",
            parse_mode="HTML",
        )
        return
    body = html.escape(facts) if facts else "<i>(основной профиль пуст)</i>"
    extra_arch = [f for f in deep_list if f.lower() not in (facts or "").lower()]
    if extra_arch:
        body += "\n\n🗄 <b>Глубокий архив фактов:</b>\n" + "\n".join(
            f"• {html.escape(f)}" for f in extra_arch[:8]
        )
    await message.reply(
        f"🧠 <b>Долгосрочная память про {html.escape(target_name)}:</b>\n\n{body}",
        parse_mode="HTML",
    )


@router.message(Command("неделя", "week", "итоги_недели"))
async def cmd_weekly_summary(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    chat_title = getattr(message.chat, "title", None) or "Чат"
    wait_msg = await message.reply("📊 Собираю итоги недели по базе...")
    stats = await db.get_weekly_summary(chat_id)
    digest = await brain.generate_weekly_digest(chat_title, stats)
    poster = generate_weekly_poster(chat_title, stats, digest)
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await message.reply_photo(
        photo=BufferedInputFile(poster, filename="weekly_summary.png"),
        caption=(
            f"📊 <b>ИТОГИ НЕДЕЛИ // {html.escape(chat_title)}</b>\n"
            f"💬 Сообщений: <b>{stats['msg_count']}</b> | ⚖️ Судов: <b>{stats['cases_count']}</b> | "
            f"🏦 Общак: <b>{stats['treasury']} б.</b>"
        ),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("adm:"))
async def cb_admin_panel(
    callback: CallbackQuery, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    parts = callback.data.split(":")
    u = callback.from_user

    if parts[1] == "c" and len(parts) == 4:
        chat_id = int(parts[2])
        action = parts[3]
    elif parts[1] == "u" and len(parts) == 5:
        chat_id = int(parts[2])
        action = "u"
        target_id = int(parts[3])
        op = parts[4]
    elif parts[1] == "u" and len(parts) == 4:
        chat_id = callback.message.chat.id
        action = "u"
        target_id = int(parts[2])
        op = parts[3]
    else:
        chat_id = callback.message.chat.id
        action = parts[1]

    if chat_id < 0 and not is_root_user(u):
        try:
            m = await bot.get_chat_member(chat_id, u.id)
            if m.status not in ("administrator", "creator"):
                await callback.answer("Только для админов и рута!", show_alert=True)
                return
        except Exception:
            await callback.answer("Нет доступа.", show_alert=True)
            return

    if action == "chatter":
        new_st = not await db.is_auto_reply_enabled(chat_id)
        await db.set_auto_reply(chat_id, new_st)
        try:
            await callback.message.edit_reply_markup(reply_markup=await _admin_chat_kb(db, chat_id))
        except Exception:
            pass
        await callback.answer("🗣 Болталка ВКЛ" if new_st else "🔇 Болталка ВЫКЛ")
        return

    if action == "back":
        try:
            await callback.message.edit_reply_markup(reply_markup=await _admin_chat_kb(db, chat_id))
        except Exception:
            pass
        await callback.answer()
        return

    if action == "kindness_menu":
        try:
            await callback.message.edit_reply_markup(reply_markup=_admin_chat_kindness_kb(chat_id))
        except Exception:
            pass
        await callback.answer("Выбери общий уровень доброты чата")
        return

    if action.startswith("kset_"):
        val = int(action.split("_", 1)[1])
        saved = await db.set_kindness(chat_id, val)
        try:
            await callback.message.edit_reply_markup(reply_markup=await _admin_chat_kb(db, chat_id))
        except Exception:
            pass
        await callback.answer(f"💖 Доброта чата: {saved}/100")
        return

    if action == "cd_menu":
        try:
            await callback.message.edit_reply_markup(reply_markup=_admin_chat_cd_kb(chat_id))
        except Exception:
            pass
        await callback.answer("Таймаут рулетки (остальные команды — через /таймаут)")
        return

    if action.startswith("rcd_"):
        raw = action.split("_", 1)[1]
        if raw == "reset":
            await db.delete_command_cooldown(chat_id, "рулетка")
            msg_cd = "♻️ Таймаут /рулетка сброшен (30 мин.)"
        else:
            sec = int(raw)
            await db.set_command_cooldown(chat_id, "рулетка", sec)
            msg_cd = "🔓 Таймаут /рулетка отключён" if sec == 0 else f"⏱ Таймаут /рулетка: {sec // 60} мин."
        try:
            await callback.message.edit_reply_markup(reply_markup=await _admin_chat_kb(db, chat_id))
        except Exception:
            pass
        await callback.answer(msg_cd)
        return

    if action == "quiet_toggle":
        cur_q = await db.get_quiet_hours(chat_id)
        new_q = "" if cur_q else "23:00-09:00"
        await db.set_quiet_hours(chat_id, new_q)
        try:
            await callback.message.edit_reply_markup(reply_markup=await _admin_chat_kb(db, chat_id))
        except Exception:
            pass
        await callback.answer(f"🌙 Тихий режим: {new_q}" if new_q else "☀️ Тихий режим выключен")
        return

    if action == "games_toggle":
        new_st = not await db.is_games_stopped(chat_id)
        await db.set_games_stopped(chat_id, new_st)
        try:
            await callback.message.edit_reply_markup(reply_markup=await _admin_chat_kb(db, chat_id))
        except Exception:
            pass
        await callback.answer("🛑 Игры на паузе" if new_st else "🎮 Игры включены")
        return

    if action == "stopcourt":
        from bot.handlers.court import force_stop_court
        ok, msg_text = await force_stop_court(bot, db, chat_id)
        await callback.answer(msg_text.replace("<b>", "").replace("</b>", "")[:195], show_alert=True)
        if ok and chat_id < 0:
            try:
                await bot.send_message(chat_id, msg_text, parse_mode="HTML")
            except Exception:
                pass
        return

    if action == "shame":
        await callback.answer("🏆 Рисую итоги позора...")
        chat_title = "Чат"
        if chat_id < 0:
            try:
                chat_obj = await bot.get_chat(chat_id)
                chat_title = chat_obj.title or "Чат"
            except Exception:
                pass
        else:
            chat_title = callback.message.chat.title or "Чат"
        summary = await db.get_shame_summary(chat_id)
        poster = generate_shame_poster(chat_title, summary)
        await callback.message.reply_photo(
            photo=BufferedInputFile(poster, filename="shame_summary.png"),
            caption=f"🏆 <b>ИТОГИ ПОЗОРА // {html.escape(chat_title)}</b>",
            parse_mode="HTML",
        )
        return

    if action == "staff":
        await callback.answer("📋 Собираю состав...")
        audit_text = await _build_staff_audit(bot, db, chat_id)
        await callback.message.reply(audit_text, parse_mode="HTML")
        return

    if action == "amnesty":
        cleared, to_restore = await db.amnesty_chat(chat_id)
        if chat_id < 0:
            for uid, prev_tag in to_restore:
                await restore_chat_tag(bot, chat_id, uid, prev_tag)
        await callback.answer(f"🕊 Амнистировано: {cleared} чел.", show_alert=True)
        return

    if action == "punished":
        rows = await db.get_punished_users(chat_id)
        if not rows:
            await callback.answer("🕊 В чате все чисты!", show_alert=True)
        else:
            txt = "\n".join(f"• {r['name']}" for r in rows[:12])
            await callback.answer(f"⛓ Под санкциями ({len(rows)}):\n{txt}", show_alert=True)
        return

    if action == "ignored":
        ign = await db.get_ignored_users(chat_id)
        if not ign:
            await callback.answer("🔊 Игнор-лист пуст.", show_alert=True)
        else:
            await callback.answer("🔇 В игноре:\n" + "\n".join(f"• {n}" for n in ign[:12]), show_alert=True)
        return

    if action == "treasury":
        t = await db.get_treasury(chat_id)
        await callback.answer(f"🏦 В общаке чата сейчас {t} б.", show_alert=True)
        return

    if action == "status":
        rep = brain.get_status_report()
        up = int(rep["uptime_sec"])
        await callback.answer(
            f"🟢 Бот жив | Аптайм: {up // 60} мин. | Основная: {brain.model}",
            show_alert=True,
        )
        return

    if action == "intel":
        await callback.answer("🕵️ Собираю отчёт разведки в ЛС...")
        chat_title = "Чат"
        if chat_id < 0:
            try:
                chat_title = (await bot.get_chat(chat_id)).title or "Чат"
            except Exception:
                pass
        else:
            chat_title = getattr(callback.message.chat, "title", None) or "Чат"
        ok, note = await _send_intel_to_dm(bot, db, brain, chat_id, chat_title, u.id)
        if not ok:
            await callback.message.answer(note)
        return

    if action == "u":
        if op in ("give", "take") and not is_root_user(u):
            await callback.answer("🔒 Менять баланс может только рут!", show_alert=True)
            return
        if op == "back":
            try:
                await callback.message.edit_reply_markup(
                    reply_markup=await _admin_user_kb(db, chat_id, target_id, is_root_user(u))
                )
            except Exception:
                pass
            await callback.answer()
            return
        if op == "kindness_menu":
            try:
                await callback.message.edit_reply_markup(
                    reply_markup=_admin_user_kindness_kb(chat_id, target_id)
                )
            except Exception:
                pass
            await callback.answer("Выбери доброту для участника")
            return
        if op.startswith("kset_"):
            raw_k = op.split("_", 1)[1]
            if raw_k == "reset":
                await db.set_user_kindness(chat_id, target_id, None)
                eff_k = await db.get_effective_kindness(chat_id, target_id)
                await callback.answer(f"♻️ Сброшено к чату ({eff_k}/100)")
            else:
                saved_k = await db.set_user_kindness(chat_id, target_id, int(raw_k))
                await callback.answer(f"💖 Доброта юзера: {saved_k}/100")
            try:
                await callback.message.edit_reply_markup(
                    reply_markup=await _admin_user_kb(db, chat_id, target_id, is_root_user(u))
                )
            except Exception:
                pass
            return
        if op == "wiretap":
            await db.set_curse(chat_id, target_id, "wiretap", 5)
            await callback.answer("🤡 Прослушка на 5 мин. включена!")
        elif op == "slow":
            cur_slow = await db.get_user_slowmode(chat_id, target_id)
            new_slow = 0 if cur_slow > 0 else 30
            await db.set_user_slowmode(chat_id, target_id, new_slow, u.id)
            _USER_SLOWMODE_LAST.pop((chat_id, target_id), None)
            await callback.answer(
                "🐇 Лимит снят!" if new_slow == 0 else "🐢 Персональный слоумод: 30 сек.!"
            )
        elif op == "parrot":
            await db.set_curse(chat_id, target_id, "parrot", 5)
            await callback.answer("🦜 Режим клоуна на 5 мин. включён!")
        elif op == "ignore":
            if target_id == (await bot.get_me()).id or is_root_user(type("U", (), {"id": target_id})()):
                await callback.answer("Нельзя!", show_alert=True)
                return
            new_ign = not await db.is_user_ignored(chat_id, target_id)
            await db.set_user_ignored(chat_id, target_id, new_ign)
            await callback.answer("🔇 Заигнорен!" if new_ign else "🔊 Игнор снят!")
        elif op == "pardon":
            await db.clear_curse(chat_id, target_id)
            has_t, prev_t = await db.clear_title_and_get_prev(chat_id, target_id)
            if chat_id < 0 and (has_t or prev_t is not None):
                await restore_chat_tag(bot, chat_id, target_id, prev_t)
            await callback.answer("🕊 Помилован!")
        elif op == "give":
            bal = await db.adjust_points(chat_id, target_id, 50)
            await callback.answer(f"💸 +50 б. (баланс: {bal} б.)")
        elif op == "take":
            bal = await db.adjust_points(chat_id, target_id, -50)
            await callback.answer(f"💸 -50 б. (баланс: {bal} б.)")
        elif op == "makeadmin":
            if chat_id >= 0:
                await callback.answer("Только для групповых чатов.", show_alert=True)
                return
            if not await _can_promote_admins(bot, chat_id, u):
                await callback.answer("Нужны права владельца или «Добавление админов»!", show_alert=True)
                return
            ok, msg_text = await _promote_full_admin(bot, db, chat_id, target_id)
            await callback.answer(msg_text[:195], show_alert=True)
            if ok:
                await callback.message.reply(msg_text, parse_mode="HTML")
            return
        elif op == "exec":
            await callback.answer("🎡 Кручу колесо казни!")
            prof_t = await db.get_user_profile(chat_id, target_id)
            t_name = (
                f"@{prof_t.username}"
                if prof_t and prof_t.username
                else (prof_t.full_name if prof_t else str(target_id))
            )
            exec_ctype = "supergroup" if chat_id < 0 else callback.message.chat.type
            await _run_execution_wheel(
                bot, db, chat_id, exec_ctype, target_id, t_name, callback.message
            )
            return

        try:
            await callback.message.edit_reply_markup(
                reply_markup=await _admin_user_kb(db, chat_id, target_id, is_root_user(u))
            )
        except Exception:
            pass


async def _run_execution_wheel(
    bot: Bot,
    db: Database,
    chat_id: int,
    chat_type: str,
    target_id: int,
    target_name: str,
    anchor: Message,
) -> None:
    spin_text = f"🎡 <b>КОЛЕСО КАЗНИ ДЛЯ {html.escape(target_name)}...</b>\n<i>Барабан крутится...</i>"
    msg = (
        await anchor.reply(spin_text, parse_mode="HTML")
        if anchor.chat.id == chat_id
        else await bot.send_message(chat_id, spin_text, parse_mode="HTML")
    )
    await asyncio.sleep(1.5)

    sector = random.choice(["wiretap", "parrot", "tag", "fine", "jackpot"])
    outcome = ""

    if sector == "wiretap":
        await db.set_curse(chat_id, target_id, "wiretap", 5)
        outcome = "🤡 <b>СЕКТОР ПРОСЛУШКА!</b> Перевод с пиздабольского на <b>5 минут</b>!"
    elif sector == "parrot":
        await db.set_curse(chat_id, target_id, "parrot", 5)
        outcome = "🦜 <b>СЕКТОР КЛОУН!</b> Режим попугая на <b>5 минут</b>!"
    elif sector == "tag":
        shame = random.choice(FALLBACK_TITLES)
        note = ""
        if chat_type in ("group", "supergroup"):
            note = await _apply_chat_title(bot, db, chat_id, target_id, shame, 30)
        outcome = f"🏷 <b>СЕКТОР ПОЗОРНЫЙ ТЕГ!</b> Выдано звание <b>«{html.escape(shame)}»</b> на 30 мин.!{note}"
    elif sector == "fine":
        prof = await db.get_user_profile(chat_id, target_id)
        taken = min(prof.points, 40) if prof and prof.points > 0 else 0
        if taken > 0:
            await db.adjust_points(chat_id, target_id, -taken)
            t_bal = await db.adjust_treasury(chat_id, taken)
            outcome = f"💸 <b>СЕКТОР КОНФИСКАЦИЯ!</b> Забрано <b>{taken} б.</b> в /общак (казна: {t_bal} б.)!"
        else:
            await db.set_curse(chat_id, target_id, "parrot", 3)
            outcome = "💸 <b>СЕКТОР КОНФИСКАЦИЯ!</b> На балансе 0 б. — отправлен в клоуны на 3 мин.!"
    else:
        bal = await db.adjust_points(chat_id, target_id, 50)
        outcome = f"🍀 <b>СЕКТОР ДЖЕКПОТ!</b> Колесо сжалилось и насыпало <b>+50 б.</b> (баланс: {bal} б.)!"

    try:
        await msg.edit_text(
            f"🎡 <b>КОЛЕСО КАЗНИ // {html.escape(target_name)}</b>\n\n{outcome}",
            parse_mode="HTML",
        )
    except Exception:
        await bot.send_message(
            chat_id,
            f"🎡 <b>КОЛЕСО КАЗНИ // {html.escape(target_name)}</b>\n\n{outcome}",
            parse_mode="HTML",
        )


@router.message(Command("казнь", "колесо", "execute"))
async def cmd_execute(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.from_user:
        return
    chat_id = message.chat.id
    args = (message.text or "").split()[1:]
    mentions = [a for a in args if a.startswith("@")]

    target_id: Optional[int] = None
    target_name = ""
    target_obj: object = None
    if message.reply_to_message and message.reply_to_message.from_user:
        u = message.reply_to_message.from_user
        target_id = u.id
        target_name = _display_name(u.username, u.full_name)
        target_obj = u
        await db.upsert_user(chat_id, u.id, u.username or "", u.full_name)
    elif mentions:
        found = await db.get_user_by_username(chat_id, mentions[0])
        if not found:
            await message.reply(f"🤷‍♂️ Не нашёл {html.escape(mentions[0])} в базе чата.", parse_mode="HTML")
            return
        target_id, target_name = found
        target_obj = type("U", (), {"id": target_id, "username": target_name.lstrip("@")})()

    if target_id is None:
        await message.reply(
            "🎡 Реплайни <code>/казнь</code> на сообщение кента или укажи <code>/казнь @username</code>!",
            parse_mode="HTML",
        )
        return

    me = await bot.get_me()
    if target_id == me.id:
        await message.reply("🎡 Судью казнить нельзя!")
        return
    if is_root_user(target_obj) and not is_root_user(message.from_user):
        await message.reply("👑 На рут-админа колесо казни не крутится!")
        return

    await _run_execution_wheel(
        bot, db, chat_id, message.chat.type, target_id, target_name, message
    )


_OBLAVA_SEQ = 0
_ACTIVE_OBLAVAS: dict[int, dict[str, object]] = {}


async def _finish_oblava(bot: Bot, db: Database, oid: int) -> None:
    await asyncio.sleep(25)
    ob = _ACTIVE_OBLAVAS.pop(oid, None)
    if not ob:
        return
    chat_id = int(ob["chat_id"])  # type: ignore[arg-type]
    msg_id = int(ob["message_id"])  # type: ignore[arg-type]
    targets: dict[int, str] = ob["targets"]  # type: ignore[assignment]
    safe: set[int] = ob["safe"]  # type: ignore[assignment]

    caught: list[str] = []
    total_fined = 0
    for uid, uname in targets.items():
        if uid in safe:
            continue
        prof = await db.get_user_profile(chat_id, uid)
        fine = min(prof.points, 15) if prof and prof.points > 0 else 0
        if fine > 0:
            await db.adjust_points(chat_id, uid, -fine)
            total_fined += fine
        caught.append(f"{html.escape(uname)} (-{fine} б.)")

    if total_fined > 0:
        await db.adjust_treasury(chat_id, total_fined)
    treasury = await db.get_treasury(chat_id)

    if not caught:
        text = (
            f"🚨 <b>ОБЛАВА #{oid:03d} ЗАВЕРШЕНА!</b>\n\n"
            f"👏 Все {len(targets)} участников успели отметиться — никто не оштрафован!"
        )
    else:
        caught_str = ", ".join(caught[:20])
        more = f" и ещё {len(caught) - 20}" if len(caught) > 20 else ""
        text = (
            f"🚨 <b>ОБЛАВА #{oid:03d} ЗАВЕРШЕНА!</b>\n"
            f"✅ Отметились: <b>{len(safe)}</b> | 🐀 Попались молчуны: <b>{len(caught)}</b>\n\n"
            f"💸 <b>Оштрафованы в общак (+{total_fined} б., казна {treasury} б.):</b>\n"
            f"{caught_str}{more}"
        )
    try:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=msg_id, text=text, parse_mode="HTML", reply_markup=None
        )
    except Exception:
        await bot.send_message(chat_id, text, parse_mode="HTML")


@router.message(Command("облава", "oblava", "raidcheck"))
async def cmd_oblava(message: Message, bot: Bot, db: Database) -> None:
    if not await _require_admin(message, bot):
        return
    if not message.from_user:
        return
    chat_id = message.chat.id
    me = await bot.get_me()
    users = await db.get_active_chat_users(chat_id, exclude_id=me.id)
    if len(users) < 2:
        await message.reply("🚨 В чате за сутки пока мало людей для облавы!")
        return

    global _OBLAVA_SEQ
    _OBLAVA_SEQ += 1
    oid = _OBLAVA_SEQ
    targets = {uid: uname for uid, uname in users}
    safe: set[int] = {message.from_user.id}

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"✋ Я тут! ({len(safe)})", callback_data=f"oblava:here:{oid}")]
        ]
    )
    sent = await message.reply(
        f"🚨 <b>ОБЛАВА НА МОЛЧУНОВ #{oid:03d}!</b>\n"
        f"Проверяем всех, кто писал за последние 24ч ({len(targets)} чел.).\n"
        f"⏳ <b>25 секунд</b> чтобы нажать <code>✋ Я тут!</code> — кто проморгает, платит штраф <b>15 б.</b> в /общак!",
        parse_mode="HTML",
        reply_markup=kb,
    )
    _ACTIVE_OBLAVAS[oid] = {
        "chat_id": chat_id,
        "message_id": sent.message_id,
        "targets": targets,
        "safe": safe,
    }
    asyncio.create_task(_finish_oblava(bot, db, oid))


@router.callback_query(F.data.startswith("oblava:here:"))
async def cb_oblava_here(callback: CallbackQuery) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    oid = int(callback.data.split(":", 2)[2])
    ob = _ACTIVE_OBLAVAS.get(oid)
    if not ob:
        await callback.answer("Облава уже закончилась!", show_alert=True)
        return
    safe: set[int] = ob["safe"]  # type: ignore[assignment]
    u = callback.from_user
    if u.id in safe:
        await callback.answer("Ты уже отметился, сиди спокойно!")
        return
    safe.add(u.id)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"✋ Я тут! ({len(safe)})", callback_data=f"oblava:here:{oid}")]
        ]
    )
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except Exception:
        pass
    await callback.answer("✋ Засчитано, штраф не грозит!")


async def _enforce_user_slowmode(message: Message, db: Database) -> bool:
    if not message.from_user or message.from_user.is_bot:
        return False
    if message.chat.type not in ("group", "supergroup"):
        return False
    chat_id = message.chat.id
    uid = message.from_user.id
    interval = await db.get_user_slowmode(chat_id, uid)
    if interval <= 0:
        return False
    now = time.monotonic()
    key = (chat_id, uid)
    last = _USER_SLOWMODE_LAST.get(key, 0.0)
    if last > 0.0 and (now - last) < interval:
        try:
            await message.delete()
        except Exception:
            pass
        return True
    _USER_SLOWMODE_LAST[key] = now
    return False


@dataclass
class _PingItem:
    user_id: int
    author_label: str
    user_in: str
    raw_text: str
    replied_bot_text: str
    quoted_author: str
    quoted_text: str
    other_mem_parts: list[str]
    message: Message


@dataclass
class _PendingPingBatch:
    chat_id: int
    bot: Bot
    db: Database
    brain: TribunalBrain
    me: User
    items: list[_PingItem] = field(default_factory=list)
    task: Optional[asyncio.Task[None]] = None


_PENDING_PING_BATCHES: dict[int, _PendingPingBatch] = {}
_RECENT_BOT_QA: dict[int, list[tuple[float, list[float], str, str]]] = {}


def _cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    if na <= 1e-9 or nb <= 1e-9:
        return 0.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def _detect_semantic_repeat(
    chat_id: int, q_vec: Optional[list[float]], now_ts: float, threshold: float = 0.88
) -> str:
    if not q_vec:
        return ""
    items = [it for it in _RECENT_BOT_QA.get(chat_id, []) if (now_ts - it[0]) <= 600.0]
    _RECENT_BOT_QA[chat_id] = items
    best_sim = 0.0
    best_q = ""
    best_a = ""
    for _, prev_vec, prev_q, prev_a in items:
        sim = _cosine_sim(q_vec, prev_vec)
        if sim >= threshold and sim > best_sim:
            best_sim = sim
            best_q = prev_q
            best_a = prev_a
    if best_sim >= threshold:
        return f"Похожий вопрос уже задавали недавно («{best_q[:100]}»), ты ответил: «{best_a[:140]}». Не повторяйся дословно — подколи про повтор!"
    return ""


def _combine_ping_batch(items: list[_PingItem]) -> tuple[str, str, str, str, str]:
    """Merge rapid-fire ping items into one prompt payload."""
    unique_uids = {it.user_id for it in items}
    if len(unique_uids) == 1:
        author_name = items[-1].author_label
        combined_in = "\n".join(it.user_in for it in items if it.user_in)
    else:
        seen_authors: list[str] = []
        for it in items:
            if it.author_label and it.author_label not in seen_authors:
                seen_authors.append(it.author_label)
        author_name = ", ".join(seen_authors) or items[-1].author_label
        combined_in = "\n".join(
            f"[{it.author_label}]: {it.user_in}" for it in items if it.user_in
        )

    replied_bot_text = ""
    quoted_author = ""
    quoted_text = ""
    for it in items:
        if it.replied_bot_text:
            replied_bot_text = it.replied_bot_text
        if it.quoted_text:
            quoted_author = it.quoted_author
            quoted_text = it.quoted_text

    return author_name, combined_in, replied_bot_text, quoted_author, quoted_text


_GLOBAL_MEMORY_QUERY_RE = re.compile(
    r"(?:кто\s+(?:тут|здесь|из\s+нас|в\s+чате|больше|чаще|шарит|главн|вчера|сегодня)|кого\s+(?:тут|здесь)|у\s+кого\s+(?:тут|из\s+нас))",
    flags=re.IGNORECASE,
)

_RAG_STOPWORDS = {
    "привет", "тебя", "тебе", "меня", "него", "этого", "этот", "если", "когда",
    "почему", "зачем", "какой", "какая", "какие", "просто", "вообще", "короче",
    "кстати", "давай", "может", "будет", "было", "были", "очень", "даже",
    "только", "чтобы", "потому", "через", "после", "перед", "сегодня", "вчера",
    "завтра", "сейчас", "помнишь", "скажи", "расскажи", "думаешь", "считаешь",
    "ктото", "чтото", "ничего", "ладно", "нормально", "понятно", "реально",
    "блять", "нахуй", "пиздец", "хуйня", "сука",
}


def _extract_rag_keywords(text: str, limit: int = 6) -> list[str]:
    """Extract search stems from user text for lightweight chat-archive RAG."""
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9]{4,}", text or "")
    stems: list[str] = []
    for raw in words:
        w = raw.lower()
        if w in _RAG_STOPWORDS:
            continue
        stem = w[:5] if (len(w) >= 6 and "а" <= w[0] <= "я" or w.startswith("ё")) else w
        if len(stem) >= 4 and stem not in stems:
            stems.append(stem)
        if len(stems) >= limit:
            break
    return stems


def _choose_context_budget(
    combined_text: str, batch_size: int, has_quote: bool
) -> tuple[int, int]:
    """Pick (context_limit, quotes_limit) based on ping complexity."""
    s = (combined_text or "").strip()
    if len(s) <= 45 and "?" not in s and batch_size == 1 and not has_quote:
        return 10, 3
    if len(s) <= 140 and batch_size <= 2:
        return 18, 5
    return 25, 6


@asynccontextmanager
async def _typing_loop(bot: Bot, chat_id: int, interval: float = 4.0):
    stop_evt = asyncio.Event()

    async def _pulse() -> None:
        while not stop_evt.is_set():
            try:
                await bot.send_chat_action(chat_id, "typing")
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop_evt.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue

    task = asyncio.create_task(_pulse())
    try:
        yield
    finally:
        stop_evt.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _maybe_react_bg(
    bot: Bot,
    brain: TribunalBrain,
    chat_id: int,
    message_id: int,
    author_name: str,
    text: str,
) -> None:
    try:
        emoji = await brain.pick_chat_reaction(author_name, text)
        if emoji:
            await bot.set_message_reaction(
                chat_id=chat_id,
                message_id=message_id,
                reaction=[ReactionTypeEmoji(emoji=emoji)],
            )
    except Exception:
        pass


_COREF_PRONOUN_RE = re.compile(
    r"\b(?:он|его|ему|им|нём|нем|она|её|ее|ей|ней|они|их|чел|чувак)\b",
    flags=re.I,
)


def _enrich_coreference(text: str, reply_to_author: str) -> str:
    """Attach replied author name to pronoun-heavy text before embedding for RAG."""
    t = (text or "").strip()
    a = (reply_to_author or "").strip()
    if not t or not a:
        return t
    if _COREF_PRONOUN_RE.search(t):
        return f"[про {a}] {t}"
    return t


async def _index_message_embedding_bg(
    db: Database, brain: TribunalBrain, msg_id: int, chat_id: int, text: str
) -> None:
    try:
        vec = await brain.embed_text(text)
        if vec:
            await db.save_message_embedding(msg_id, chat_id, vec)
    except Exception:
        pass


def _build_progressive_steps(text: str, steps: int = 4) -> list[str]:
    """Split reply text into smooth cumulative word-boundary prefixes."""
    s = (text or "").strip()
    if not s or len(s) <= 55:
        return [s] if s else []
    words = s.split(" ")
    if len(words) < 6:
        return [s]
    n_steps = min(steps, len(words))
    out: list[str] = []
    for i in range(1, n_steps):
        end_idx = max(1, int(len(words) * (i / n_steps)))
        part = " ".join(words[:end_idx]).strip()
        if part and (not out or part != out[-1]):
            out.append(part)
    if not out or out[-1] != s:
        out.append(s)
    return out


def _split_reply_parts(text: str, max_len: int = 1200) -> list[str]:
    """Split a long reply into clean parts on paragraph or sentence boundaries."""
    s = (text or "").strip()
    if len(s) <= max_len:
        return [s] if s else []
    parts: list[str] = []
    while len(s) > max_len:
        cut = max(
            s.rfind("\n\n", 0, max_len),
            s.rfind("\n", 0, max_len),
            s.rfind(". ", 0, max_len),
            s.rfind("! ", 0, max_len),
            s.rfind("? ", 0, max_len),
        )
        if cut < max_len // 3:
            cut = s.rfind(" ", 0, max_len)
        if cut <= 0:
            cut = max_len
        else:
            cut += 1
        parts.append(s[:cut].strip())
        s = s[cut:].strip()
    if s:
        parts.append(s)
    return parts


_CODE_BLOCK_RE = re.compile(r"```([A-Za-z0-9_+-]*)\n?(.*?)```", flags=re.S)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")


def _render_tg_html(text: str) -> str:
    """Safely convert Markdown ```code``` blocks and `inline` spans into Telegram HTML."""
    s = text or ""
    if "`" not in s:
        return html.escape(s)

    out_parts: list[str] = []
    pos = 0
    for m in _CODE_BLOCK_RE.finditer(s):
        before = s[pos : m.start()]
        if before:
            out_parts.append(
                _INLINE_CODE_RE.sub(
                    lambda im: f"<code>{im.group(1)}</code>",
                    html.escape(before),
                )
            )
        lang = (m.group(1) or "").strip()
        code_body = html.escape((m.group(2) or "").strip("\n"))
        if lang:
            out_parts.append(f'<pre><code class="language-{html.escape(lang)}">{code_body}</code></pre>')
        else:
            out_parts.append(f"<pre><code>{code_body}</code></pre>")
        pos = m.end()

    tail = s[pos:]
    if tail:
        # Note: escape first, then replace `inline` backticks (backticks are untouched by html.escape)
        escaped_tail = html.escape(tail)
        out_parts.append(
            _INLINE_CODE_RE.sub(lambda im: f"<code>{im.group(1)}</code>", escaped_tail)
        )
    return "".join(out_parts)


async def _send_smooth_reply(target_msg: Message, reply_text: str) -> Message:
    """Send reply in clean parts if long, with smooth progressive reveal per part."""
    parts = _split_reply_parts(reply_text, max_len=1200)
    if not parts:
        return await target_msg.reply(_render_tg_html(reply_text or "…"), parse_mode="HTML")
    last_sent: Optional[Message] = None
    for part_idx, part in enumerate(parts):
        anchor_msg = target_msg if part_idx == 0 else (last_sent or target_msg)
        chunks = _build_progressive_steps(part, steps=4)
        if len(chunks) <= 1:
            last_sent = await anchor_msg.reply(_render_tg_html(part), parse_mode="HTML")
            continue
        sent_msg = await anchor_msg.reply(f"{html.escape(chunks[0])} ▌", parse_mode="HTML")
        for idx in range(1, len(chunks)):
            await asyncio.sleep(0.28)
            is_last = idx == len(chunks) - 1
            rendered = _render_tg_html(chunks[idx]) if is_last else f"{html.escape(chunks[idx])} ▌"
            try:
                await sent_msg.edit_text(rendered, parse_mode="HTML")
            except Exception:
                if is_last:
                    sent_msg = await anchor_msg.reply(_render_tg_html(part), parse_mode="HTML")
                break
        last_sent = sent_msg
    assert last_sent is not None
    return last_sent


def _extract_vision_target(r_msg: Optional[Message]) -> Optional[tuple[object, str, str]]:
    """Return (telegram_file_obj, mime_type, label) for photo, animation, or sticker."""
    if r_msg is None:
        return None
    if getattr(r_msg, "photo", None):
        photos = r_msg.photo
        obj = photos[-2] if len(photos) >= 2 else photos[-1]
        return obj, "image/jpeg", "фото"
    if getattr(r_msg, "animation", None):
        thumb = getattr(r_msg.animation, "thumbnail", None)
        if thumb is not None:
            return thumb, "image/jpeg", "гифка"
        return r_msg.animation, "video/mp4", "гифка"
    if getattr(r_msg, "sticker", None):
        st = r_msg.sticker
        thumb = getattr(st, "thumbnail", None)
        lbl = f"стикер {getattr(st, 'emoji', '') or ''}".strip()
        if thumb is not None:
            return thumb, "image/jpeg", lbl
        if getattr(st, "is_video", False):
            return st, "video/webm", lbl
        if not getattr(st, "is_animated", False):
            return st, "image/webp", lbl
    return None


async def _extract_frame_via_ffmpeg(video_bytes: bytes) -> bytes:
    """Extract up to 3 frames from an MP4/WebM animation and stitch into one JPEG strip."""
    import os
    import tempfile
    from PIL import Image

    if not video_bytes:
        return b""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
        tmp.write(video_bytes)
        tmp_path = tmp.name
    frames: list[Image.Image] = []
    try:
        for ts in ("0.15", "0.9", "1.8"):
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-y",
                "-ss",
                ts,
                "-i",
                tmp_path,
                "-frames:v",
                "1",
                "-vf",
                "scale=360:-1",
                "-f",
                "image2",
                "-vcodec",
                "mjpeg",
                "pipe:1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=4.0)
            if out:
                try:
                    im = Image.open(io.BytesIO(out)).convert("RGB")
                    frames.append(im)
                except Exception:
                    pass
        if not frames:
            return b""
        if len(frames) == 1:
            buf = io.BytesIO()
            frames[0].save(buf, format="JPEG", quality=85)
            return buf.getvalue()
        h = min(im.height for im in frames)
        resized = [im.resize((max(1, int(im.width * (h / im.height))), h)) for im in frames]
        total_w = sum(im.width for im in resized)
        strip = Image.new("RGB", (total_w, h))
        x = 0
        for im in resized:
            strip.paste(im, (x, 0))
            x += im.width
        buf = io.BytesIO()
        strip.save(buf, format="JPEG", quality=85)
        return buf.getvalue()
    except Exception:
        return b""
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass


async def _flush_coalesced_ping(chat_id: int) -> None:
    try:
        await asyncio.sleep(MENTION_COALESCE_SEC)
    except asyncio.CancelledError:
        return

    batch = _PENDING_PING_BATCHES.pop(chat_id, None)
    if not batch or not batch.items:
        return

    now = time.monotonic()
    for it in batch.items:
        _MENTION_REPLY_LAST[(chat_id, it.user_id)] = now

    try:
        author_name, combined_in, replied_bot_text, quoted_author, quoted_text = (
            _combine_ping_batch(batch.items)
        )
        last_item = batch.items[-1]
        prompt_text = combined_in or last_item.raw_text
        ctx_limit, quotes_limit = _choose_context_budget(
            prompt_text, len(batch.items), bool(quoted_text or replied_bot_text)
        )
        context = await batch.db.get_recent_context(chat_id, limit=ctx_limit)
        quotes = await batch.db.get_user_message_archive(
            chat_id, last_item.user_id, exclude_text=last_item.raw_text, limit=quotes_limit
        )
        memory_facts = await batch.db.get_user_memory(chat_id, last_item.user_id)

        merged_other_mem: list[str] = []
        seen_mem_blocks: set[str] = set()
        for it in batch.items:
            if it.user_id != last_item.user_id:
                extra = await batch.db.get_user_memory(chat_id, it.user_id)
                if extra:
                    blk = f"[{it.author_label}]:\n{extra}"
                    if blk not in seen_mem_blocks:
                        seen_mem_blocks.add(blk)
                        merged_other_mem.append(blk)
            for blk in it.other_mem_parts:
                if blk not in seen_mem_blocks:
                    seen_mem_blocks.add(blk)
                    merged_other_mem.append(blk)

        recent_bot_replies = await batch.db.get_user_message_archive(
            chat_id, batch.me.id, limit=3
        )
        rag_snippets: list[dict[str, str]] = []
        q_vec: Optional[list[float]] = None
        repeat_note = ""
        if len(prompt_text) >= 12 or "?" in prompt_text:
            exclude_set = {m.get("text", "") for m in context} | {
                it.raw_text for it in batch.items
            }
            seen_rag: set[str] = set()
            q_vec = await batch.brain.embed_text(prompt_text)
            repeat_note = _detect_semantic_repeat(chat_id, q_vec, time.time())
            if q_vec:
                deep_hits = await batch.db.search_fact_archive(
                    chat_id, last_item.user_id, q_vec, limit=3
                )
                extra_deep = [
                    df for df in deep_hits if df.lower() not in (memory_facts or "").lower()
                ]
                if extra_deep:
                    deep_blk = "Архивные факты:\n" + "\n".join(f"• {df}" for df in extra_deep)
                    memory_facts = f"{memory_facts}\n\n{deep_blk}".strip() if memory_facts else deep_blk
                for hit in await batch.db.search_semantic_archive(
                    chat_id,
                    q_vec,
                    exclude_texts=exclude_set,
                    limit=4,
                    user_id=last_item.user_id,
                    query_text=prompt_text,
                    include_window=1,
                ):
                    if hit["text"] not in seen_rag:
                        seen_rag.add(hit["text"])
                        rag_snippets.append(hit)
            if len(rag_snippets) < 4:
                rag_kw = _extract_rag_keywords(prompt_text)
                if rag_kw:
                    for hit in await batch.db.search_relevant_archive(
                        chat_id, rag_kw, exclude_texts=exclude_set, limit=4, user_id=last_item.user_id
                    ):
                        if hit["text"] not in seen_rag:
                            seen_rag.add(hit["text"])
                            rag_snippets.append(hit)
                        if len(rag_snippets) >= 4:
                            break

        reply_thread: list[dict[str, str]] = []
        if last_item.message.reply_to_message:
            reply_thread = await batch.db.get_reply_thread(
                chat_id, last_item.message.reply_to_message.message_id, max_depth=8
            )

        is_global_mem_query = bool(_GLOBAL_MEMORY_QUERY_RE.search(prompt_text))
        if is_global_mem_query:
            for m_label, m_facts in await batch.db.get_all_chat_memories(
                chat_id, exclude_user_id=last_item.user_id, limit=6
            ):
                blk = f"[{m_label}]:\n{m_facts}"
                if blk not in seen_mem_blocks:
                    seen_mem_blocks.add(blk)
                    merged_other_mem.append(blk)

        async with _typing_loop(batch.bot, chat_id):
            r_msg_obj = last_item.message.reply_to_message
            # 1) Capture vision media from current message/album items AND/OR replied message
            seen_vis_ids: set[str] = set()
            own_vis_descs: list[str] = []
            for it in batch.items:
                vt = _extract_vision_target(it.message)
                if vt is None:
                    continue
                v_obj, v_mime, v_label = vt
                fid = str(getattr(v_obj, "file_unique_id", "") or getattr(v_obj, "file_id", ""))
                if fid and fid in seen_vis_ids:
                    continue
                if fid:
                    seen_vis_ids.add(fid)
                if len(own_vis_descs) >= 2:
                    continue
                try:
                    buf = io.BytesIO()
                    await batch.bot.download(v_obj, destination=buf)
                    ib = buf.getvalue()
                    if ib and v_mime.startswith("video/"):
                        ib = await _extract_frame_via_ffmpeg(ib)
                        v_mime = "image/jpeg"
                    if ib:
                        desc = await batch.brain.describe_image_brief(ib, mime_type=v_mime)
                        if desc:
                            own_vis_descs.append(f"[Прикреплённое изображение ({v_label}): {desc}]")
                            if it.message.from_user:
                                iu = it.message.from_user
                                mres = await batch.db.upsert_media_context_to_message(
                                    chat_id,
                                    it.message.message_id,
                                    f"[{v_label}: {desc[:350]}]",
                                    user_id=iu.id,
                                    username=iu.username or "",
                                    full_name=iu.full_name,
                                    reply_to_message_id=it.message.reply_to_message.message_id if it.message.reply_to_message else None,
                                )
                                if mres:
                                    asyncio.create_task(
                                        _index_message_embedding_bg(batch.db, batch.brain, mres[0], chat_id, mres[1])
                                    )
                except Exception as exc:
                    logger.debug("Own media vision skipped: %s", exc)
            if own_vis_descs:
                prompt_text = f"{prompt_text}\n" + "\n".join(own_vis_descs)

            vis_target = _extract_vision_target(r_msg_obj)
            if vis_target is not None:
                vis_obj, vis_mime, vis_label = vis_target
                try:
                    buf = io.BytesIO()
                    await batch.bot.download(vis_obj, destination=buf)
                    img_bytes = buf.getvalue()
                    if img_bytes and vis_mime.startswith("video/"):
                        img_bytes = await _extract_frame_via_ffmpeg(img_bytes)
                        vis_mime = "image/jpeg"
                    if img_bytes:
                        img_desc = await batch.brain.describe_image_brief(img_bytes, mime_type=vis_mime)
                        logger.info("Chat media vision (%s): %s", vis_label, img_desc[:80] if img_desc else "EMPTY")
                        if img_desc:
                            quoted_text = (
                                f"{quoted_text}\n[Что изображено ({vis_label}): {img_desc}]".strip()
                                if quoted_text
                                else f"[Что изображено ({vis_label}): {img_desc}]"
                            )
                            if r_msg_obj and r_msg_obj.from_user:
                                ru = r_msg_obj.from_user
                                if not quoted_author:
                                    quoted_author = _display_name(ru.username, ru.full_name)
                                mres = await batch.db.upsert_media_context_to_message(
                                    chat_id,
                                    r_msg_obj.message_id,
                                    f"[{vis_label}: {img_desc[:350]}]",
                                    user_id=ru.id,
                                    username=ru.username or "",
                                    full_name=ru.full_name,
                                    reply_to_message_id=r_msg_obj.reply_to_message.message_id if r_msg_obj.reply_to_message else None,
                                )
                                if mres:
                                    asyncio.create_task(
                                        _index_message_embedding_bg(batch.db, batch.brain, mres[0], chat_id, mres[1])
                                    )
                except Exception as exc:
                    logger.debug("Chat media vision skipped: %s", exc)

            # 2) Capture voice/video_note from own message or replied message
            voice_src = (
                last_item.message
                if (last_item.message.voice or last_item.message.video_note)
                else (r_msg_obj if r_msg_obj and (r_msg_obj.voice or r_msg_obj.video_note) else None)
            )
            if voice_src is not None:
                try:
                    media_obj = voice_src.voice or voice_src.video_note
                    dur = int(getattr(media_obj, "duration", 0) or 0)
                    fsize = int(getattr(media_obj, "file_size", 0) or 0)
                    if dur <= 180 and fsize <= 6 * 1024 * 1024:
                        vbuf = io.BytesIO()
                        await batch.bot.download(media_obj, destination=vbuf)
                        vbytes = vbuf.getvalue()
                        if vbytes:
                            fname = "voice.ogg" if voice_src.voice else "video.mp4"
                            transcript = await batch.brain.transcribe_audio_groq(vbytes, filename=fname)
                            if transcript:
                                if voice_src.from_user:
                                    vu = voice_src.from_user
                                    mres = await batch.db.upsert_media_context_to_message(
                                        chat_id,
                                        voice_src.message_id,
                                        f"[голосовое: {transcript[:450]}]",
                                        user_id=vu.id,
                                        username=vu.username or "",
                                        full_name=vu.full_name,
                                        reply_to_message_id=voice_src.reply_to_message.message_id if voice_src.reply_to_message else None,
                                    )
                                    if mres:
                                        asyncio.create_task(
                                            _index_message_embedding_bg(batch.db, batch.brain, mres[0], chat_id, mres[1])
                                        )
                                if voice_src is last_item.message:
                                    prompt_text = f"{prompt_text}\n[Расшифровка голосового: {transcript[:800]}]".strip()
                                else:
                                    quoted_text = f"[Расшифровка голосового/кружка: {transcript[:800]}]"
                                    if not quoted_author and r_msg_obj and r_msg_obj.from_user:
                                        ru = r_msg_obj.from_user
                                        quoted_author = _display_name(ru.username, ru.full_name)
                except Exception as exc:
                    logger.debug("Chat voice transcription skipped: %s", exc)

            url_context = ""
            # 3) Capture document from own message or replied message
            doc_obj = last_item.message.document or (r_msg_obj.document if r_msg_obj else None)
            if doc_obj and int(doc_obj.file_size or 0) <= 2 * 1024 * 1024:
                try:
                    dbuf = io.BytesIO()
                    await batch.bot.download(doc_obj, destination=dbuf)
                    doc_txt = await asyncio.to_thread(
                        extract_text_from_document,
                        dbuf.getvalue(),
                        doc_obj.file_name or "file.txt",
                        3500,
                    )
                    if doc_txt:
                        url_context = f"[Файл {doc_obj.file_name or 'document'}]:\n{doc_txt[:2400]}"
                except Exception as exc:
                    logger.debug("Chat document extraction skipped: %s", exc)
            web_context = ""
            url_probe = f"{prompt_text}\n{quoted_text}"
            if not url_context and ("http://" in url_probe.lower() or "https://" in url_probe.lower()):
                try:
                    url_context = await batch.brain.fetch_url_preview(url_probe)
                except Exception:
                    pass
            if not url_context and _should_use_web_search(prompt_text):
                try:
                    web_res = await batch.brain.web_search(prompt_text, max_results=5)
                    if web_res:
                        web_context = batch.brain.format_web_search_context(web_res)
                except Exception:
                    web_context = ""

            async def _react_tool(t_name: str, t_arg: str) -> str:
                if t_name == "web_search":
                    res = await batch.brain.web_search(t_arg, max_results=4)
                    return batch.brain.format_web_search_context(res) if res else "В интернете ничего не найдено."
                if t_name == "get_dossier":
                    prof = await batch.db.find_user_by_name_or_nick(chat_id, t_arg)
                    if not prof:
                        return f"Участник «{t_arg}» не найден в базе чата."
                    mem = await batch.db.get_user_memory(chat_id, prof.user_id)
                    rel = await batch.db.get_user_relations(chat_id, prof.user_id)
                    nick = await batch.db.get_user_active_nickname(chat_id, prof.user_id)
                    lbl = _display_name(prof.username, prof.full_name)
                    parts = [f"Досье {lbl} (баллы: {prof.points}, судимости: {prof.convictions}):"]
                    if nick:
                        parts.append(f"Кличка: {nick}")
                    if mem:
                        parts.append(f"Факты:\n{mem}")
                    arch_facts = await batch.db.get_fact_archive_list(chat_id, prof.user_id, limit=6)
                    extra_arch = [af for af in arch_facts if af.lower() not in (mem or "").lower()]
                    if extra_arch:
                        parts.append("Архивные факты:\n" + "\n".join(f"• {af}" for af in extra_arch[:4]))
                    if rel:
                        parts.append(f"Связи:\n{rel}")
                    return "\n".join(parts)
                if t_name == "search_user":
                    if ":" in t_arg:
                        u_part, q_part = t_arg.split(":", 1)
                    else:
                        u_part, q_part = t_arg, ""
                    prof = await batch.db.find_user_by_name_or_nick(chat_id, u_part.strip())
                    if not prof:
                        return f"Участник «{u_part.strip()}» не найден в чате."
                    hits: list[dict[str, str]] = []
                    if q_part.strip():
                        qv = await batch.brain.embed_text(q_part.strip())
                        if qv:
                            hits = await batch.db.search_semantic_archive(
                                chat_id,
                                qv,
                                limit=4,
                                min_sim=0.36,
                                user_id=prof.user_id,
                                query_text=q_part.strip(),
                                include_window=1,
                            )
                        if not hits:
                            kws = _extract_rag_keywords(q_part.strip())
                            if kws:
                                hits = await batch.db.search_relevant_archive(
                                    chat_id, kws, limit=4, user_id=prof.user_id
                                )
                    if not hits:
                        arch = await batch.db.get_user_message_archive(chat_id, prof.user_id, limit=5)
                        return "\n".join(f"- {x}" for x in arch) if arch else "Сообщений этого участника в архиве нет."
                    return "\n".join(
                        f"- {h.get('window') or h.get('text', '')}" for h in hits
                    )
                if t_name == "search_chat":
                    hits = []
                    qv = await batch.brain.embed_text(t_arg)
                    if qv:
                        hits = await batch.db.search_semantic_archive(
                            chat_id,
                            qv,
                            limit=4,
                            min_sim=0.38,
                            query_text=t_arg,
                            include_window=1,
                        )
                    if len(hits) < 3:
                        kws = _extract_rag_keywords(t_arg) or t_arg.split()[:4]
                        kw_hits = await batch.db.search_relevant_archive(chat_id, kws, limit=4)
                        seen = {h.get("text", "") for h in hits}
                        for kh in kw_hits:
                            if kh.get("text", "") not in seen:
                                hits.append(kh)
                    if not hits:
                        return "В архиве чата по этому запросу ничего не найдено."
                    return "\n".join(
                        f"- {h.get('window') or (h.get('username', '') + ': ' + h.get('text', ''))}"
                        for h in hits[:5]
                    )
                return "Неизвестный инструмент."

            reply_text = await batch.brain.reply_in_chat(
                author_name=author_name,
                user_text=prompt_text,
                context_messages=context,
                author_quotes=quotes,
                replied_bot_text=replied_bot_text,
                quoted_author=quoted_author,
                quoted_text=quoted_text,
                memory_facts=memory_facts,
                other_memories="\n\n".join(merged_other_mem[: (8 if is_global_mem_query else 3)]),
                chat_summary=await batch.db.get_chat_rolling_summary(chat_id),
                recent_bot_replies=recent_bot_replies,
                rag_snippets=rag_snippets,
                reply_thread=reply_thread,
                user_relations=await batch.db.get_user_relations(chat_id, last_item.user_id),
                repeat_note=repeat_note,
                chat_glossary=await batch.db.get_chat_glossary(chat_id),
                active_nickname=await batch.db.get_user_active_nickname(chat_id, last_item.user_id),
                followup_events=await batch.db.pop_due_user_events(chat_id, last_item.user_id),
                url_context=url_context,
                web_context=web_context,
                tool_executor=_react_tool,
            )
        if q_vec:
            hist = _RECENT_BOT_QA.setdefault(chat_id, [])
            hist.append((time.time(), q_vec, prompt_text[:150], reply_text[:180]))
            if len(hist) > 8:
                _RECENT_BOT_QA[chat_id] = hist[-8:]
        sent_msg = await _send_smooth_reply(last_item.message, reply_text)
        if CHAT_FALLBACK_REPLY not in reply_text:
            await batch.db.save_message(
                chat_id,
                batch.me.id,
                batch.me.username or "",
                batch.me.full_name,
                reply_text,
                tg_message_id=getattr(sent_msg, "message_id", None),
                reply_to_message_id=last_item.message.message_id,
            )
    except Exception:
        logger.exception("Failed to flush coalesced ping for chat %s", chat_id)


def _enqueue_coalesced_ping(
    chat_id: int,
    bot: Bot,
    db: Database,
    brain: TribunalBrain,
    me: User,
    item: _PingItem,
    now: float,
) -> bool:
    batch = _PENDING_PING_BATCHES.get(chat_id)
    if batch is not None:
        if len(batch.items) < MENTION_COALESCE_MAX_ITEMS:
            batch.items.append(item)
        else:
            batch.items[-1] = item
        return True

    if now - _MENTION_REPLY_LAST.get((chat_id, item.user_id), 0.0) < MENTION_COOLDOWN_SEC:
        return False

    new_batch = _PendingPingBatch(
        chat_id=chat_id,
        bot=bot,
        db=db,
        brain=brain,
        me=me,
        items=[item],
    )
    _PENDING_PING_BATCHES[chat_id] = new_batch
    new_batch.task = asyncio.create_task(_flush_coalesced_ping(chat_id))
    return True


@router.message(F.text & ~F.text.startswith("/"))
async def on_chat_message(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user or message.from_user.is_bot or not message.text:
        return

    if await _enforce_user_slowmode(message, db):
        return

    from bot.handlers.chaos import tick_powder_barrel
    await tick_powder_barrel(message, db)

    chat_id = message.chat.id
    user = message.from_user
    text = message.text.strip()
    if not text:
        return

    if not is_root_user(user) and await db.is_user_ignored(chat_id, user.id):
        capture_defense(chat_id, user.id, text)
        return

    saved_text = text
    reply_author_clean = ""
    if message.reply_to_message and message.reply_to_message.from_user:
        r_u = message.reply_to_message.from_user
        r_alias = db.USER_NAME_ALIASES.get(r_u.id, r_u.full_name)
        reply_author_clean = (r_alias or r_u.username or "").strip()
        r_tag = f"@{r_u.username} ({r_alias})" if r_u.username and r_alias else (f"@{r_u.username}" if r_u.username else r_alias)
        if r_tag:
            saved_text = f"[в ответ {r_tag}] {text}"
    reply_to_tg_id = (
        message.reply_to_message.message_id if message.reply_to_message else None
    )
    saved_msg_id = await db.save_message(
        chat_id,
        user.id,
        user.username or "",
        user.full_name,
        saved_text,
        tg_message_id=message.message_id,
        reply_to_message_id=reply_to_tg_id,
    )
    if len(text) >= 15 and saved_msg_id > 0:
        rag_text = _enrich_coreference(text, reply_author_clean)
        asyncio.create_task(_index_message_embedding_bg(db, brain, saved_msg_id, chat_id, rag_text))

    now = time.monotonic()
    pts_key = (chat_id, user.id)
    if now - _POINTS_LAST_EARNED.get(pts_key, 0.0) >= 25.0:
        _POINTS_LAST_EARNED[pts_key] = now
        earned = 2 if len(text) >= 15 else 1
        has_magnet = await db.get_perk_remaining(chat_id, user.id, "points_magnet") > 0
        if has_magnet:
            earned *= 2
        if await db.get_perk_remaining(chat_id, user.id, "black_mark") > 0:
            tax = max(1, earned // 2)
            earned -= tax
            await db.adjust_treasury(chat_id, tax)
        if earned > 0:
            await db.try_award_chat_points(
                chat_id, user.id, earned, daily_cap=240 if has_magnet else 120
            )

    tt_url = _extract_social_video_url(text)
    if (
        tt_url
        and (now - _TIKTOK_LAST_AT.get(chat_id, 0.0)) >= 8.0
        and not await db.is_quiet_now(chat_id)
    ):
        _TIKTOK_LAST_AT[chat_id] = now
        asyncio.create_task(_download_and_send_tiktok(message, bot, tt_url, explicit_cmd=False))

    if capture_defense(chat_id, user.id, text):
        return
    if capture_debate_arg(chat_id, user.id, text):
        return
    if capture_interrogation_answer(chat_id, user.id, text):
        return

    author_name = _display_name(user.username, user.full_name)
    mem_key = (chat_id, user.id)
    instant_fact = (
        len(text) >= 15
        and bool(_IMPORTANT_FACT_RE.search(text))
        and (now - _MEMORY_TRIGGER_LAST.get(mem_key, 0.0)) >= 120.0
    )
    ev_match = _FUTURE_EVENT_RE.search(text) if len(text) >= 10 else None
    if ev_match and (now - _EVENT_TRIGGER_LAST.get(mem_key, 0.0)) >= 120.0:
        _EVENT_TRIGGER_LAST[mem_key] = now
        when_word = ev_match.group(1).lower()
        delay_sec = 44 * 3600 if when_word == "послезавтра" else 20 * 3600
        await db.save_user_event(chat_id, user.id, text[:200], time.time() + delay_sec)

    if instant_fact:
        _MEMORY_TRIGGER_LAST[mem_key] = now
        asyncio.create_task(_refresh_user_memory_bg(db, brain, chat_id, user.id, author_name))
    elif len(text) >= 15 and await db.bump_memory_counter(chat_id, user.id, threshold=25):
        asyncio.create_task(_refresh_user_memory_bg(db, brain, chat_id, user.id, author_name))
    if len(text) >= 8 and await db.bump_chat_summary_counter(chat_id, threshold=30):
        asyncio.create_task(_refresh_chat_summary_bg(db, brain, chat_id))

    if await db.is_auto_reply_enabled(chat_id) and not await db.is_quiet_now(chat_id):
        me = await bot.get_me()
        bot_uname = (me.username or "").lower()
        is_reply_to_bot = bool(
            message.reply_to_message
            and message.reply_to_message.from_user
            and message.reply_to_message.from_user.id == me.id
        )
        is_mention = bool(bot_uname and f"@{bot_uname}" in text.lower())
        if is_reply_to_bot or is_mention:
            clean_text = text.replace(f"@{me.username}", "").strip() if me.username else text
            replied_bot_text = ""
            quoted_author = ""
            quoted_text = ""
            if message.reply_to_message:
                r_msg = message.reply_to_message
                r_txt = (r_msg.text or r_msg.caption or "").strip()
                media_kind = ""
                if not r_txt:
                    if r_msg.photo:
                        media_kind = "[фото без подписи]"
                    elif r_msg.video or r_msg.video_note:
                        media_kind = "[видео/кружок без подписи]"
                    elif r_msg.voice:
                        media_kind = "[голосовое сообщение]"
                    elif r_msg.animation:
                        media_kind = "[гифка]"
                    elif r_msg.sticker:
                        media_kind = f"[стикер {r_msg.sticker.emoji or ''}]".strip()
                    r_txt = media_kind
                elif r_msg.photo:
                    r_txt = f"[подпись к фото] {r_txt}"
                elif r_msg.video or r_msg.video_note:
                    r_txt = f"[подпись к видео] {r_txt}"

                fwd_source = ""
                fwd_origin = getattr(r_msg, "forward_origin", None)
                if fwd_origin is not None:
                    f_chat = getattr(fwd_origin, "chat", None)
                    f_user = getattr(fwd_origin, "sender_user", None)
                    f_name = getattr(fwd_origin, "sender_user_name", None)
                    if f_chat and getattr(f_chat, "title", None):
                        fwd_source = f"канал «{f_chat.title}»"
                    elif f_user:
                        fwd_source = _display_name(f_user.username, f_user.full_name)
                    elif f_name:
                        fwd_source = str(f_name)
                elif getattr(r_msg, "forward_from_chat", None):
                    fwd_source = f"канал «{r_msg.forward_from_chat.title}»"
                elif getattr(r_msg, "forward_from", None):
                    fu = r_msg.forward_from
                    fwd_source = _display_name(fu.username, fu.full_name)

                if is_reply_to_bot:
                    replied_bot_text = r_txt
                elif r_msg.from_user and r_txt:
                    ru = r_msg.from_user
                    base_author = _display_name(ru.username, ru.full_name)
                    quoted_author = (
                        f"пересланный пост ({fwd_source}) от {base_author}"
                        if fwd_source
                        else base_author
                    )
                    quoted_text = r_txt
            custom_fname = db.USER_NAME_ALIASES.get(user.id, user.full_name)
            author_label = (
                f"{author_name} ({custom_fname})"
                if user.username and custom_fname and custom_fname != user.username
                else (custom_fname or author_name)
            )
            user_in = clean_text or text
            if await db.get_perk_remaining(chat_id, user.id, "judge_roof") > 0:
                user_in = f"{user_in}\n[КРЫША СУДЬИ: этот участник сейчас под твоей защитой — поддержи его и подколи его оппонентов]"
            other_mem_parts: list[str] = []
            seen_other_ids: set[int] = {user.id, me.id}
            if message.reply_to_message and message.reply_to_message.from_user:
                ru = message.reply_to_message.from_user
                if ru.id not in seen_other_ids:
                    seen_other_ids.add(ru.id)
                    rmem = await db.get_user_memory(chat_id, ru.id)
                    if rmem:
                        r_lbl = db.USER_NAME_ALIASES.get(ru.id, ru.full_name) or f"@{ru.username}"
                        other_mem_parts.append(f"[{r_lbl}]:\n{rmem}")
            for uname in re.findall(r"@([A-Za-z0-9_]{3,})", clean_text):
                found = await db.find_user_by_username(chat_id, uname)
                if found:
                    f_uid, f_name = found
                    if f_uid not in seen_other_ids:
                        seen_other_ids.add(f_uid)
                        fmem = await db.get_user_memory(chat_id, f_uid)
                        if fmem:
                            f_lbl = db.USER_NAME_ALIASES.get(f_uid, f_name)
                            other_mem_parts.append(f"[{f_lbl}]:\n{fmem}")

            ping_item = _PingItem(
                user_id=user.id,
                author_label=author_label,
                user_in=user_in,
                raw_text=text,
                replied_bot_text=replied_bot_text,
                quoted_author=quoted_author,
                quoted_text=quoted_text,
                other_mem_parts=other_mem_parts[:2],
                message=message,
            )
            if _enqueue_coalesced_ping(chat_id, bot, db, brain, me, ping_item, now):
                return

    if (
        len(text) >= 25
        and await db.is_auto_reply_enabled(chat_id)
        and not await db.is_quiet_now(chat_id)
        and (now - _REACTION_LAST_AT.get(chat_id, 0.0)) >= REACTION_COOLDOWN_SEC
        and random.random() < REACTION_CHANCE
    ):
        _REACTION_LAST_AT[chat_id] = now
        asyncio.create_task(
            _maybe_react_bg(bot, brain, chat_id, message.message_id, author_name, text)
        )

    curse = await db.get_active_curse(chat_id, user.id)
    if not curse:
        return

    if curse == "parrot":
        await message.reply(f"🦜 {html.escape(mock_parrot_text(text))}", parse_mode="HTML")
    elif curse == "wiretap":
        context = await db.get_user_context(chat_id, user.id, limit=10)
        translation = await brain.translate_bs(author_name, text, context)
        await message.reply(
            f"🤡 <b>Прослушка ({html.escape(author_name)}):</b> <i>{html.escape(translation)}</i>",
            parse_mode="HTML",
        )


@router.message(F.chat.type.in_({"group", "supergroup"}), ~F.text)
async def on_group_media_slowmode(message: Message, db: Database) -> None:
    await _enforce_user_slowmode(message, db)
