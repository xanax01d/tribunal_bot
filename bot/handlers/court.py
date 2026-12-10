"""Court (/суд) command, jury voting, and bribe roulette handlers."""

from __future__ import annotations

import asyncio
import html
import logging
import random
import time
from typing import Any, Optional

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import Settings, is_root_user
from bot.db import CourtCase, Database
from bot.images import generate_mugshot
from bot.llm import FALLBACK_TITLES, TribunalBrain, reset_chat_kindness, set_chat_kindness

logger = logging.getLogger(__name__)
router = Router(name="court")

# Keep track of active case shame titles in memory for quick verdict display.
_CASE_TITLES: dict[int, str] = {}
# Pending defense sessions keyed by (chat_id, defendant_id).
_PENDING_DEFENSE: dict[tuple[int, int], tuple[asyncio.Event, list[str]]] = {}
# Court immunity expiry (monotonic timestamp) keyed by (chat_id, user_id).
_COURT_IMMUNITY: dict[tuple[int, int], float] = {}
# Active court session token keyed by chat_id to prevent concurrent courts in one chat.
_ACTIVE_COURTS: dict[int, object] = {}
_ACTIVE_COURT_INFO: dict[int, dict[str, Any]] = {}


def grant_court_immunity(chat_id: int, user_id: int, minutes: int = 15) -> None:
    import time
    _COURT_IMMUNITY[(chat_id, user_id)] = time.monotonic() + minutes * 60


def has_court_immunity(chat_id: int, user_id: int) -> int:
    import time
    until = _COURT_IMMUNITY.get((chat_id, user_id), 0.0)
    left = until - time.monotonic()
    if left <= 0:
        _COURT_IMMUNITY.pop((chat_id, user_id), None)
        return 0
    return int(left)


_VOTE_X3: dict[tuple[int, int], int] = {}
_DOUBLE_VERDICT: dict[tuple[int, int], int] = {}
_DOUBLE_VERDICT_CASES: set[int] = set()


def grant_double_verdict(chat_id: int, user_id: int) -> int:
    key = (chat_id, user_id)
    _DOUBLE_VERDICT[key] = _DOUBLE_VERDICT.get(key, 0) + 1
    return _DOUBLE_VERDICT[key]


def has_double_verdict(chat_id: int, user_id: int) -> int:
    return _DOUBLE_VERDICT.get((chat_id, user_id), 0)


def consume_double_verdict(chat_id: int, user_id: int) -> bool:
    key = (chat_id, user_id)
    cnt = _DOUBLE_VERDICT.get(key, 0)
    if cnt <= 0:
        return False
    if cnt == 1:
        _DOUBLE_VERDICT.pop(key, None)
    else:
        _DOUBLE_VERDICT[key] = cnt - 1
    return True


def grant_vote_x3(chat_id: int, user_id: int) -> int:
    key = (chat_id, user_id)
    _VOTE_X3[key] = _VOTE_X3.get(key, 0) + 1
    return _VOTE_X3[key]


def has_vote_x3(chat_id: int, user_id: int) -> int:
    return _VOTE_X3.get((chat_id, user_id), 0)


def consume_vote_x3(chat_id: int, user_id: int) -> bool:
    key = (chat_id, user_id)
    cnt = _VOTE_X3.get(key, 0)
    if cnt <= 0:
        return False
    if cnt == 1:
        _VOTE_X3.pop(key, None)
    else:
        _VOTE_X3[key] = cnt - 1
    return True


def capture_defense(chat_id: int, user_id: int, text: str) -> bool:
    """Capture defendant's excuse if they are currently in the defense phase."""
    entry = _PENDING_DEFENSE.get((chat_id, user_id))
    if not entry:
        return False
    event, buf = entry
    if not event.is_set():
        buf.append(text.strip())
        event.set()
        return True
    return False


async def _mute_during_vote(bot: Bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status in ("creator", "administrator"):
            return False
        await bot.restrict_chat_member(
            chat_id=chat_id,
            user_id=user_id,
            permissions=ChatPermissions(can_send_messages=False),
        )
        return True
    except Exception as exc:
        logger.debug("Could not mute %s during vote: %s", user_id, exc)
        return False


async def _unmute_after_vote(bot: Bot, chat_id: int, user_id: int) -> None:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status in ("creator", "administrator"):
            return
        chat = await bot.get_chat(chat_id)
        perms = chat.permissions or ChatPermissions(
            can_send_messages=True,
            can_send_audios=True,
            can_send_documents=True,
            can_send_photos=True,
            can_send_videos=True,
            can_send_video_notes=True,
            can_send_voice_notes=True,
            can_send_polls=True,
            can_send_other_messages=True,
            can_add_web_page_previews=True,
        )
        await bot.restrict_chat_member(
            chat_id=chat_id,
            user_id=user_id,
            permissions=perms,
        )
    except Exception as exc:
        logger.debug("Could not unmute %s after vote: %s", user_id, exc)


def _display_name(username: Optional[str], full_name: Optional[str]) -> str:
    if username:
        return f"@{username}"
    return full_name or "Безымянный"


def _build_jury_keyboard(
    case_id: int,
    counts: dict[str, int],
    bribe_cost: int,
    title_minutes: int = 30,
    wiretap_minutes: int = 3,
) -> InlineKeyboardMarkup:
    w = counts.get("wiretap", 0)
    p = counts.get("parrot", 0)
    t = counts.get("title", 0)
    a = counts.get("acquit", 0)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🤡 Прослушка {wiretap_minutes}м ({w})",
                    callback_data=f"vote:{case_id}:wiretap",
                ),
                InlineKeyboardButton(
                    text=f"🦜 Клоун 5м ({p})",
                    callback_data=f"vote:{case_id}:parrot",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"🏷 Тег {title_minutes}м ({t})",
                    callback_data=f"vote:{case_id}:title",
                ),
                InlineKeyboardButton(
                    text=f"🕊 Оправдать ({a})",
                    callback_data=f"vote:{case_id}:acquit",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔥 +2 Прослушке (15 б.)",
                    callback_data=f"boost:{case_id}:wiretap",
                ),
                InlineKeyboardButton(
                    text="🛡 +2 Оправдать (15 б.)",
                    callback_data=f"boost:{case_id}:acquit",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"💸 Дать взятку судье ({bribe_cost} б.)",
                    callback_data=f"bribe:{case_id}",
                )
            ],
        ]
    )


_AVATAR_CACHE: dict[int, tuple[float, Optional[bytes]]] = {}
_AVATAR_TTL_OK = 600.0
_AVATAR_TTL_MISS = 120.0


async def _fetch_avatar_bytes(bot: Bot, user_id: int) -> Optional[bytes]:
    now = time.monotonic()
    cached = _AVATAR_CACHE.get(user_id)
    if cached is not None:
        ts, data = cached
        ttl = _AVATAR_TTL_OK if data is not None else _AVATAR_TTL_MISS
        if now - ts < ttl:
            return data

    try:
        photos = await bot.get_user_profile_photos(user_id, limit=1)
        if not photos.photos:
            _AVATAR_CACHE[user_id] = (now, None)
            return None
        file_id = photos.photos[0][-1].file_id
        tg_file = await bot.get_file(file_id)
        if not tg_file.file_path:
            _AVATAR_CACHE[user_id] = (now, None)
            return None
        stream = await bot.download_file(tg_file.file_path)
        if stream is None:
            _AVATAR_CACHE[user_id] = (now, None)
            return None
        data = stream.read()
        if len(_AVATAR_CACHE) > 500:
            _AVATAR_CACHE.clear()
        _AVATAR_CACHE[user_id] = (now, data)
        return data
    except Exception as exc:
        logger.debug("Could not fetch avatar for %s: %s", user_id, exc)
        return None


async def restore_chat_tag(
    bot: Bot, chat_id: int, user_id: int, prev_tag: Optional[str]
) -> bool:
    """Restore a user's previous Telegram member tag or admin custom title."""
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status == "administrator":
            if getattr(member, "can_be_edited", False):
                try:
                    await bot.set_chat_administrator_custom_title(
                        chat_id=chat_id,
                        user_id=user_id,
                        custom_title=(prev_tag or "")[:16],
                    )
                    return True
                except Exception:
                    pass
            await bot.set_chat_member_tag(
                chat_id=chat_id,
                user_id=user_id,
                tag=prev_tag[:16] if prev_tag else None,
            )
            return True

        await bot.set_chat_member_tag(
            chat_id=chat_id,
            user_id=user_id,
            tag=prev_tag[:16] if prev_tag else None,
        )
        return True
    except Exception as exc:
        logger.warning("Could not restore chat tag for %s: %s", user_id, exc)
        return False


async def _apply_chat_title(
    bot: Bot, db: Database, chat_id: int, user_id: int, title: str, minutes: int
) -> str:
    """Save current tag, apply temporary shame tag (max 16 chars) for `minutes`."""
    short_title = title.strip()[:16]
    if not short_title:
        return ""
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status == "creator":
            try:
                prev_tag = getattr(member, "tag", None) or None
                await bot.set_chat_member_tag(
                    chat_id=chat_id,
                    user_id=user_id,
                    tag=short_title,
                )
                await db.set_temp_title(chat_id, user_id, short_title, prev_tag, minutes)
                return f" (тег «{html.escape(short_title)}» поставлен в чат на {minutes} мин.!)"
            except Exception:
                await db.set_temp_title(chat_id, user_id, short_title, None, minutes)
                return " (тег в телеге не сменился — владелец чата неприкосновенен)"

        if member.status == "administrator":
            can_edit = bool(getattr(member, "can_be_edited", False))
            if can_edit:
                try:
                    prev_tag = getattr(member, "custom_title", None) or None
                    await bot.set_chat_administrator_custom_title(
                        chat_id=chat_id,
                        user_id=user_id,
                        custom_title=short_title,
                    )
                    await db.set_temp_title(chat_id, user_id, short_title, prev_tag, minutes)
                    return f" (тег «{html.escape(short_title)}» поставлен в чат на {minutes} мин.!)"
                except Exception as exc:
                    logger.warning("Admin custom_title failed for %s, trying member tag: %s", user_id, exc)

            try:
                prev_tag = getattr(member, "tag", None) or None
                await bot.set_chat_member_tag(
                    chat_id=chat_id,
                    user_id=user_id,
                    tag=short_title,
                )
                await db.set_temp_title(chat_id, user_id, short_title, prev_tag, minutes)
                return f" (тег «{html.escape(short_title)}» поставлен в чат на {minutes} мин.!)"
            except Exception as exc:
                logger.warning("Admin member tag failed for %s (can_be_edited=%s): %s", user_id, can_edit, exc)
                await db.set_temp_title(chat_id, user_id, short_title, None, minutes)
                if not can_edit or "CHAT_CREATOR_REQUIRED" in str(exc):
                    return " (тег в телеге не сменился — админ назначен не ботом, Telegram не даёт менять ему тег)"
                return " (чтобы тег менялся прямо в чате — проверь права бота на теги участников)"

        prev_tag = getattr(member, "tag", None) or None
        await bot.set_chat_member_tag(
            chat_id=chat_id,
            user_id=user_id,
            tag=short_title,
        )
        await db.set_temp_title(chat_id, user_id, short_title, prev_tag, minutes)
        return f" (тег «{html.escape(short_title)}» поставлен в чат на {minutes} мин.!)"
    except Exception as exc:
        logger.warning("Could not set chat tag for %s: %s", user_id, exc)
        await db.set_temp_title(chat_id, user_id, short_title, None, minutes)
        return " (чтобы тег менялся прямо в чате — проверь права бота на теги участников)"


async def _finalize_case_after_delay(
    bot: Bot,
    db: Database,
    settings: Settings,
    case_id: int,
    base_caption: str,
    chat_id: int,
    defendant_id: int,
    def_name: str,
    message_id: int,
    token: Optional[object] = None,
) -> None:
    try:
        await _finalize_case_inner(
            bot, db, settings, case_id, base_caption, chat_id, defendant_id, def_name, message_id
        )
    finally:
        if token is not None and _ACTIVE_COURTS.get(chat_id) is token:
            _ACTIVE_COURTS.pop(chat_id, None)
            _ACTIVE_COURT_INFO.pop(chat_id, None)


async def _finalize_case_inner(
    bot: Bot,
    db: Database,
    settings: Settings,
    case_id: int,
    base_caption: str,
    chat_id: int,
    defendant_id: int,
    def_name: str,
    message_id: int,
) -> None:
    # Phase 1: Defense window.
    key = (chat_id, defendant_id)
    event = asyncio.Event()
    buf: list[str] = []
    _PENDING_DEFENSE[key] = (event, buf)
    try:
        await asyncio.wait_for(event.wait(), timeout=settings.defense_duration_sec)
    except asyncio.TimeoutError:
        pass
    finally:
        _PENDING_DEFENSE.pop(key, None)

    defense_line = (
        f"🎤 <b>Последнее слово:</b> «{html.escape(buf[0][:220])}»"
        if buf
        else "🤐 <b>Последнее слово:</b> <i>промолчал и зассал оправдываться</i>"
    )

    # Phase 2: Mute defendant during jury voting & attach voting keyboard.
    muted = await _mute_during_vote(bot, chat_id, defendant_id)
    mute_note = " (подсудимый в муте на время суда)" if muted else ""
    kb = _build_jury_keyboard(
        case_id, {}, settings.bribe_cost, settings.title_minutes, settings.wiretap_minutes
    )
    vote_caption = (
        f"{base_caption}\n\n"
        f"{defense_line}\n\n"
        f"⏳ <i>Присяжные голосуют {settings.vote_duration_sec} сек.{mute_note}</i>"
    )
    try:
        await bot.edit_message_caption(
            chat_id=chat_id,
            message_id=message_id,
            caption=vote_caption,
            parse_mode="HTML",
            reply_markup=kb,
        )
    except Exception:
        pass

    try:
        await asyncio.sleep(settings.vote_duration_sec)
    except asyncio.CancelledError:
        await _unmute_after_vote(bot, chat_id, defendant_id)
        raise
    await _unmute_after_vote(bot, chat_id, defendant_id)

    case = await db.get_case(case_id)
    if not case or case.status != "open":
        return

    counts = await db.get_vote_counts(case_id)
    await db.close_case(case_id, "closed")

    shame_title = _CASE_TITLES.pop(case_id, random.choice(FALLBACK_TITLES))
    is_double = case_id in _DOUBLE_VERDICT_CASES
    _DOUBLE_VERDICT_CASES.discard(case_id)
    total_votes = sum(counts.values())

    if total_votes == 0:
        verdict_text = "⚖️ <b>ПРИГОВОР:</b> Присяжные забили хуй и не проголосовали. Дело закрыто."
    else:
        # Pick winning option; ties favor punishment over acquittal.
        order = ["wiretap", "parrot", "title", "acquit"]
        winner = max(order, key=lambda k: counts.get(k, 0))
        mult = 2 if is_double else 1
        dbl_note = " <b>(⚖️ ДВОЙНОЙ ПРИГОВОР ×2!)</b>" if is_double else ""

        if winner == "acquit":
            await db.adjust_points(case.chat_id, case.defendant_id, 15)
            verdict_text = (
                f"🕊 <b>ОПРАВДАН!</b> Присяжные пожалели {html.escape(case.defendant_name)} "
                f"и отпустили с миром (+15 баллов компенсации)."
            )
        elif winner == "wiretap":
            mins = settings.wiretap_minutes * mult
            await db.set_curse(case.chat_id, case.defendant_id, "wiretap", mins)
            await db.add_conviction(case.chat_id, case.defendant_id, case.article)
            if is_double:
                await db.adjust_points(case.chat_id, case.defendant_id, -10)
                await db.adjust_treasury(case.chat_id, 10)
            verdict_text = (
                f"🤡 <b>ВИНОВЕН!</b> {html.escape(case.defendant_name)} отправляется "
                f"<b>на прослушку на {mins} мин.</b> — теперь бот будет "
                f"переводить каждое его сообщение с пиздабольского!{dbl_note}"
            )
        elif winner == "parrot":
            mins = settings.parrot_minutes * mult
            await db.set_curse(case.chat_id, case.defendant_id, "parrot", mins)
            await db.add_conviction(case.chat_id, case.defendant_id, case.article)
            if is_double:
                await db.adjust_points(case.chat_id, case.defendant_id, -10)
                await db.adjust_treasury(case.chat_id, 10)
            verdict_text = (
                f"🦜 <b>ВИНОВЕН!</b> {html.escape(case.defendant_name)} получает "
                f"<b>режим клоуна-попугая на {mins} мин.</b>!{dbl_note}"
            )
        else:
            mins = settings.title_minutes * mult
            await db.add_conviction(case.chat_id, case.defendant_id, case.article)
            if is_double:
                await db.adjust_points(case.chat_id, case.defendant_id, -10)
                await db.adjust_treasury(case.chat_id, 10)
            role_note = await _apply_chat_title(
                bot, db, case.chat_id, case.defendant_id, shame_title, mins
            )
            verdict_text = (
                f"🏷 <b>ВИНОВЕН!</b> {html.escape(case.defendant_name)} официально "
                f"присвоен позорный тег: <b>«{html.escape(shame_title)}»</b>!{role_note}{dbl_note}"
            )

    if case.message_id:
        try:
            await bot.edit_message_reply_markup(
                chat_id=case.chat_id,
                message_id=case.message_id,
                reply_markup=None,
            )
        except Exception:
            pass

    udo_kb: Optional[InlineKeyboardMarkup] = None
    if total_votes > 0 and winner != "acquit":
        if case.plaintiff_id != case.defendant_id:
            bounty = await db.claim_bounty(case.chat_id, case.defendant_id, case.plaintiff_id)
            if bounty:
                rew = int(bounty["reward"])
                await db.adjust_points(case.chat_id, case.plaintiff_id, rew)
                verdict_text += f"\n\n🎯 <b>ЗАКАЗ ВЫПОЛНЕН!</b> Истец забирает <b>+{rew} б.</b> за голову!"
        udo_cost = settings.bribe_cost + 20
        udo_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"💸 Выйти по УДО ({udo_cost} б.)",
                        callback_data=f"udo:{case_id}",
                    )
                ]
            ]
        )

    await bot.send_message(
        chat_id=case.chat_id,
        text=f"🔨 <b>ДЕЛО №{case_id:04d} ЗАКРЫТО</b>\n\n{verdict_text}",
        parse_mode="HTML",
        reply_to_message_id=case.message_id,
        reply_markup=udo_kb,
    )


@router.callback_query(F.data.startswith("udo:"))
async def cb_udo(
    callback: CallbackQuery, bot: Bot, db: Database, settings: Settings
) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    case_id = int(callback.data.split(":", 1)[1])
    case = await db.get_case(case_id)
    if not case:
        await callback.answer("Дело не найдено.", show_alert=True)
        return

    uid = callback.from_user.id
    if uid != case.defendant_id and not is_root_user(callback.from_user):
        is_adm = False
        try:
            m = await bot.get_chat_member(case.chat_id, uid)
            is_adm = m.status in ("creator", "administrator")
        except Exception:
            pass
        if not is_adm:
            await callback.answer("По УДО может выйти только сам осуждённый!", show_alert=True)
            return

    udo_cost = settings.bribe_cost + 20
    prof = await db.get_user_profile(case.chat_id, case.defendant_id)
    if not prof or prof.points < udo_cost:
        have = prof.points if prof else 0
        await callback.answer(
            f"Не хватает баллов на УДО! Нужно {udo_cost} б., есть {have}.",
            show_alert=True,
        )
        return

    await db.adjust_points(case.chat_id, case.defendant_id, -udo_cost)
    await db.adjust_treasury(case.chat_id, udo_cost)
    await db.clear_curse(case.chat_id, case.defendant_id)
    has_title, prev_tag = await db.clear_title_and_get_prev(case.chat_id, case.defendant_id)
    if has_title or prev_tag is not None:
        await restore_chat_tag(bot, case.chat_id, case.defendant_id, prev_tag)

    await callback.answer("🕊 Освобождён по УДО!")
    try:
        await callback.message.edit_text(
            f"{callback.message.html_text}\n\n"
            f"🕊 <b>УДО:</b> {html.escape(case.defendant_name)} откупился за {udo_cost} б. — все наказания сняты!",
            parse_mode="HTML",
            reply_markup=None,
        )
    except Exception:
        pass


@router.message(Command("суд", "sud", "court"))
async def cmd_court(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain, settings: Settings
) -> None:
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            "⚖️ Реплайни <code>/суд</code> на конкретное сообщение, чтобы завести дело на этого персонажа!",
            parse_mode="HTML",
        )
        return

    target_msg = message.reply_to_message
    defendant = target_msg.from_user
    plaintiff = message.from_user
    if not plaintiff:
        return

    me = await bot.get_me()
    if defendant.id == me.id:
        await message.reply("⚖️ Суд сам себя не судит, ты чё охуел?")
        return

    imm_left = has_court_immunity(message.chat.id, defendant.id)
    if imm_left > 0:
        def_n = _display_name(defendant.username, defendant.full_name)
        await message.reply(
            f"🛡 <b>НЕПРИКОСНОВЕННОСТЬ!</b> {html.escape(def_n)} купил иммунитет от суда "
            f"(осталось ещё {imm_left // 60 + 1} мин.) — иди суди кого попроще!",
            parse_mode="HTML",
        )
        return

    target_text = (target_msg.text or target_msg.caption or "").strip()
    if not target_text:
        target_text = "[скинул какую-то дичь без текста]"

    chat_id = message.chat.id
    if chat_id in _ACTIVE_COURTS:
        await message.reply("⚖️ В этом чате уже идёт суд! Дождись окончания текущего заседания.")
        return

    court_token = object()
    _ACTIVE_COURTS[chat_id] = court_token
    try:
        if defendant.id != plaintiff.id and await db.consume_reverse_card(chat_id, defendant.id):
            orig_def = _display_name(defendant.username, defendant.full_name)
            orig_pl = _display_name(plaintiff.username, plaintiff.full_name)
            defendant, plaintiff = plaintiff, defendant
            await message.reply(
                f"🃏 <b>UNO REVERSE!</b> {html.escape(orig_def)} разыграл Карту Реверса — "
                f"на скамью подсудимых отправляется сам истец {html.escape(orig_pl)}!",
                parse_mode="HTML",
            )

        def_name = _display_name(defendant.username, defendant.full_name)
        pl_name = _display_name(plaintiff.username, plaintiff.full_name)

        await db.upsert_user(chat_id, defendant.id, defendant.username or "", defendant.full_name)
        await db.upsert_user(chat_id, plaintiff.id, plaintiff.username or "", plaintiff.full_name)

        wait_msg = await message.reply("⚖️ Завожу дело, поднимаю архивы...")

        context = await db.get_user_context(chat_id, defendant.id, limit=15)
        old_quotes = await db.get_user_old_quotes(
            chat_id, defendant.id, exclude_text=target_text, limit=2
        )

        def_memory = await db.get_user_memory(chat_id, defendant.id)
        def_k_tok = set_chat_kindness(
            await db.get_effective_kindness(chat_id, defendant.id)
        )
        try:
            analysis = await brain.analyze_court_case(
                defendant_name=def_name,
                target_text=target_text,
                context_messages=context,
                old_quotes=old_quotes,
                memory_facts=def_memory,
            )
        finally:
            reset_chat_kindness(def_k_tok)

        case_id = await db.create_case(
            chat_id=chat_id,
            plaintiff_id=plaintiff.id,
            defendant_id=defendant.id,
            defendant_name=def_name,
            article=analysis.article,
            accusation=analysis.accusation,
        )
        _CASE_TITLES[case_id] = analysis.shame_title
        if consume_double_verdict(chat_id, plaintiff.id):
            _DOUBLE_VERDICT_CASES.add(case_id)

        avatar_bytes = await _fetch_avatar_bytes(bot, defendant.id)
        mugshot_bytes = generate_mugshot(
            avatar_bytes=avatar_bytes,
            display_name=def_name,
            case_id=case_id,
            article=analysis.article,
        )

        witness = await db.get_random_chat_witness(chat_id, (defendant.id, plaintiff.id, me.id))
        witness_line = (
            f"\n👀 <b>Свидетель по делу:</b> {html.escape(witness[1])} (зацени цирк)"
            if witness
            else ""
        )

        base_caption = (
            f"⚖️ <b>ТРИБУНАЛ ЧАТА // ДЕЛО №{case_id:04d}</b>\n"
            f"👤 <b>Подсудимый:</b> {html.escape(def_name)}\n"
            f"🫵 <b>Истец:</b> {html.escape(pl_name)}\n"
            f"📜 <b>Статья:</b> <code>{html.escape(analysis.article)}</code>\n\n"
            f"{html.escape(analysis.accusation)}"
            f"{witness_line}"
        )
        defense_caption = (
            f"{base_caption}\n\n"
            f"🎤 <b>{html.escape(def_name)}</b>, у тебя <b>{settings.defense_duration_sec} сек.</b> "
            f"чтобы оправдаться! Пиши прямо в чат, потом начнутся дебаты присяжных."
        )

        sent = await message.answer_photo(
            photo=BufferedInputFile(mugshot_bytes, filename=f"mugshot_{case_id}.png"),
            caption=defense_caption,
            parse_mode="HTML",
            reply_to_message_id=target_msg.message_id,
        )
        await db.set_case_message_id(case_id, sent.message_id)

        try:
            await wait_msg.delete()
        except Exception:
            pass

        task = asyncio.create_task(
            _finalize_case_after_delay(
                bot,
                db,
                settings,
                case_id,
                base_caption,
                chat_id,
                defendant.id,
                def_name,
                sent.message_id,
                token=court_token,
            )
        )
        _ACTIVE_COURT_INFO[chat_id] = {
            "case_id": case_id,
            "defendant_id": defendant.id,
            "def_name": def_name,
            "message_id": sent.message_id,
            "task": task,
        }
    except Exception:
        if _ACTIVE_COURTS.get(chat_id) is court_token:
            _ACTIVE_COURTS.pop(chat_id, None)
        raise


@router.callback_query(F.data.startswith("vote:"))
async def cb_jury_vote(
    callback: CallbackQuery, db: Database, settings: Settings
) -> None:
    if not callback.data or not callback.from_user:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        return
    case_id = int(parts[1])
    choice = parts[2]

    case = await db.get_case(case_id)
    if not case or case.status != "open":
        await callback.answer("Суд по этому делу уже закрыт!", show_alert=True)
        return

    if callback.from_user.id == case.defendant_id:
        await callback.answer(
            "Подсудимый не голосует! Жди приговора или пробуй дать взятку.",
            show_alert=True,
        )
        return

    is_first = await db.cast_vote(case_id, callback.from_user.id, choice)
    boosted_x3 = False
    if is_first:
        await db.upsert_user(
            case.chat_id,
            callback.from_user.id,
            callback.from_user.username or "",
            callback.from_user.full_name,
        )
        await db.adjust_points(case.chat_id, callback.from_user.id, 5)
        if consume_vote_x3(case.chat_id, callback.from_user.id):
            await db.add_vote_boost(case_id, choice, weight=2)
            boosted_x3 = True
    counts = await db.get_vote_counts(case_id)

    if callback.message:
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_build_jury_keyboard(
                    case_id,
                    counts,
                    settings.bribe_cost,
                    settings.title_minutes,
                    settings.wiretap_minutes,
                )
            )
        except Exception:
            pass

    await callback.answer(
        "⚡ Усилитель ×3 сработал! Твой голос засчитан за 3!"
        if boosted_x3
        else ("Голос присяжного учтён! (+5 б.)" if is_first else "Голос присяжного обновлён!")
    )


@router.callback_query(F.data.startswith("boost:"))
async def cb_jury_boost(
    callback: CallbackQuery, db: Database, settings: Settings
) -> None:
    if not callback.data or not callback.from_user:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        return
    case_id = int(parts[1])
    choice = parts[2]

    case = await db.get_case(case_id)
    if not case or case.status != "open":
        await callback.answer("Суд по этому делу уже закрыт!", show_alert=True)
        return

    if callback.from_user.id == case.defendant_id:
        await callback.answer(
            "Подсудимый не может подкручивать себе голоса! Для тебя есть взятка судье.",
            show_alert=True,
        )
        return

    boost_cost = 15
    await db.upsert_user(
        case.chat_id,
        callback.from_user.id,
        callback.from_user.username or "",
        callback.from_user.full_name,
    )
    profile = await db.get_user_profile(case.chat_id, callback.from_user.id)
    if not profile or profile.points < boost_cost:
        have = profile.points if profile else 0
        await callback.answer(
            f"Не хватает баллов! Нужно {boost_cost} б., у тебя {have}.",
            show_alert=True,
        )
        return

    await db.adjust_points(case.chat_id, callback.from_user.id, -boost_cost)
    await db.adjust_treasury(case.chat_id, boost_cost)
    await db.add_vote_boost(case_id, choice, weight=2)
    counts = await db.get_vote_counts(case_id)

    if callback.message:
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_build_jury_keyboard(
                    case_id,
                    counts,
                    settings.bribe_cost,
                    settings.title_minutes,
                    settings.wiretap_minutes,
                )
            )
        except Exception:
            pass

    label = "прослушке" if choice == "wiretap" else "оправданию"
    await callback.answer(f"Занесено +2 голоса {label} (-{boost_cost} б.)!")


@router.callback_query(F.data.startswith("bribe:"))
async def cb_bribe(
    callback: CallbackQuery, bot: Bot, db: Database, settings: Settings
) -> None:
    if not callback.data or not callback.from_user:
        return
    case_id = int(callback.data.split(":")[1])
    case: Optional[CourtCase] = await db.get_case(case_id)
    if not case or case.status != "open":
        await callback.answer("Поздно махать бабками, дело уже закрыто!", show_alert=True)
        return

    if callback.from_user.id != case.defendant_id:
        await callback.answer("Взятку может занести только сам подсудимый!", show_alert=True)
        return

    profile = await db.get_user_profile(case.chat_id, case.defendant_id)
    if not profile or profile.points < settings.bribe_cost:
        have = profile.points if profile else 0
        await callback.answer(
            f"Нищеброд! Нужно {settings.bribe_cost} б., а у тебя только {have}.",
            show_alert=True,
        )
        return

    await db.adjust_points(case.chat_id, case.defendant_id, -settings.bribe_cost)
    await db.adjust_treasury(case.chat_id, settings.bribe_cost)
    _CASE_TITLES.pop(case_id, None)
    _ACTIVE_COURTS.pop(case.chat_id, None)
    _ACTIVE_COURT_INFO.pop(case.chat_id, None)
    await _unmute_after_vote(bot, case.chat_id, case.defendant_id)

    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

    roll = random.random()
    if roll < 0.30:
        # 30%: Judge reverses the case onto the plaintiff!
        await db.close_case(case_id, "bribed_reversed")
        await db.set_curse(
            case.chat_id, case.plaintiff_id, "wiretap", settings.wiretap_minutes
        )
        await db.add_conviction(
            case.chat_id, case.plaintiff_id, "СТ. 306: Ложный донос на кента"
        )
        text = (
            f"💸 <b>СЕНСАЦИЯ В ЗАЛЕ СУДА!</b>\n"
            f"Судья посмотрел на конверт от {html.escape(case.defendant_name)} и внезапно переобулся:\n"
            f"<i>«В деле открылись новые обстоятельства! Подсудимый святой человек, а вот истец "
            f"пытался наебать правосудие! Истец отправляется на прослушку на {settings.wiretap_minutes} мин.!»</i>"
        )
    elif roll < 0.70:
        # 40%: Bribe backfires -> double wiretap!
        await db.close_case(case_id, "closed")
        double_min = settings.wiretap_minutes * 2
        await db.set_curse(case.chat_id, case.defendant_id, "wiretap", double_min)
        await db.add_conviction(
            case.chat_id, case.defendant_id, "СТ. 291: Попытка подкупа суда"
        )
        text = (
            f"🚨 <b>ВЗЯТКА НЕ ПРОКАТИЛА!</b>\n"
            f"Судья забрал {settings.bribe_cost} баллов в карман и заорал:\n"
            f"<i>«Ты кого купить решил, чепушила?! Получай двойную прослушку на {double_min} минут!»</i>"
        )
    else:
        # 30%: Case quietly dismissed.
        await db.close_case(case_id, "bribed_dismissed")
        text = (
            f"🤫 <b>ДЕЛО ЗАМЯЛИ!</b>\n"
            f"Судья незаметно смахнул {settings.bribe_cost} баллов со стола и произнёс:\n"
            f"<i>«Улики сгорели при загадочных обстоятельствах. {html.escape(case.defendant_name)} свободен!»</i>"
        )

    await callback.answer("Конверт передан судье...")
    await bot.send_message(
        chat_id=case.chat_id,
        text=text,
        parse_mode="HTML",
        reply_to_message_id=case.message_id,
    )


async def force_stop_court(bot: Bot, db: Database, chat_id: int) -> tuple[bool, str]:
    has_token = chat_id in _ACTIVE_COURTS
    info = _ACTIVE_COURT_INFO.pop(chat_id, None)
    _ACTIVE_COURTS.pop(chat_id, None)

    if not has_token and not info:
        return False, "⚖️ В этом чате сейчас нет активного суда."

    if not info:
        return True, "⚖️ Подготовка суда остановлена."

    task = info.get("task")
    if task and not task.done():
        task.cancel()

    case_id = int(info["case_id"])
    defendant_id = int(info["defendant_id"])
    def_name = str(info.get("def_name", "подсудимый"))
    message_id = info.get("message_id")

    _PENDING_DEFENSE.pop((chat_id, defendant_id), None)
    _CASE_TITLES.pop(case_id, None)
    _DOUBLE_VERDICT_CASES.discard(case_id)
    await _unmute_after_vote(bot, chat_id, defendant_id)
    await db.close_case(case_id, "stopped_by_admin")
    if message_id:
        try:
            await bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=int(message_id), reply_markup=None
            )
        except Exception:
            pass
    return True, (
        f"🛑 Суд по делу №{case_id:04d} остановлен админом. "
        f"{html.escape(def_name)} свободен (и размучен, если был в муте)."
    )


@router.message(Command("стопсуд", "stopcourt"))
async def cmd_stop_court(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    if not is_root_user(message.from_user) and message.chat.type in ("group", "supergroup"):
        m = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if m.status not in ("administrator", "creator"):
            await message.reply("⚖️ Останавливать суд может только админ чата!")
            return
    _ok, msg_text = await force_stop_court(bot, db, message.chat.id)
    await message.reply(msg_text, parse_mode="HTML")
