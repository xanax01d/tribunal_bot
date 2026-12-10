"""Creative AI & community commands: /переведи, /помирить, /класс, /трейлер, /совместимость, /конституция, /доверие."""

from __future__ import annotations

import html
import io
import re
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.db import Database
from bot.handlers.court import _fetch_avatar_bytes
from bot.handlers.roast import _extract_vision_target, _extract_frame_via_ffmpeg, _require_admin
from bot.images import generate_rpg_card
from bot.llm import TribunalBrain

router = Router(name="fun")

# msg_id -> {"a_id": int, "b_id": int, "a_name": str, "b_name": str, "signed": set[int]}
_PEACE_PACTS: dict[int, dict[str, object]] = {}


def _label(username: Optional[str], full_name: Optional[str], fallback: str = "Участник") -> str:
    fn = (full_name or "").strip()
    if fn:
        return fn
    if username:
        return f"@{username}"
    return fallback


async def _resolve_target_user(
    message: Message, db: Database
) -> tuple[int, str]:
    """Resolve target (user_id, display_name) from reply, @mention, or message author."""
    chat_id = message.chat.id
    if message.reply_to_message and message.reply_to_message.from_user:
        ru = message.reply_to_message.from_user
        await db.upsert_user(chat_id, ru.id, ru.username or "", ru.full_name)
        name = db.USER_NAME_ALIASES.get(ru.id) or _label(ru.username, ru.full_name)
        return ru.id, name

    mentions = re.findall(r"@([A-Za-z0-9_]{3,})", message.text or "")
    if mentions:
        found = await db.find_user_by_username(chat_id, mentions[0])
        if found:
            uid, fname = found
            return uid, db.USER_NAME_ALIASES.get(uid) or fname or f"@{mentions[0]}"

    u = message.from_user
    assert u is not None
    return u.id, db.USER_NAME_ALIASES.get(u.id) or _label(u.username, u.full_name)


@router.message(Command("переведи", "translate", "tr"))
async def cmd_adaptive_translate(
    message: Message, bot: Bot, brain: TribunalBrain
) -> None:
    parts = (message.text or "").split(maxsplit=1)
    arg_text = parts[1].strip() if len(parts) > 1 else ""
    r_msg = message.reply_to_message

    vis_target = _extract_vision_target(r_msg)
    if vis_target is not None:
        vis_obj, vis_mime, _ = vis_target
        wait_msg = await message.reply("🌐 Перевожу мем/картинку…")
        try:
            buf = io.BytesIO()
            await bot.download(vis_obj, destination=buf)
            img_bytes = buf.getvalue()
            if img_bytes and vis_mime.startswith("video/"):
                img_bytes = await _extract_frame_via_ffmpeg(img_bytes)
                vis_mime = "image/jpeg"
            res = await brain.translate_adaptive(image_bytes=img_bytes, mime_type=vis_mime)
            await wait_msg.edit_text(f"🌐 <b>Адаптивный перевод:</b>\n{html.escape(res)}", parse_mode="HTML")
        except Exception:
            await wait_msg.edit_text("Не получилось перевести картинку.")
        return

    src_text = arg_text
    if not src_text and r_msg:
        src_text = (r_msg.text or r_msg.caption or "").strip()
    if not src_text:
        await message.reply(
            "Укажи текст или ответь реплаем на иностранный пост/картинку: <code>/переведи</code>",
            parse_mode="HTML",
        )
        return

    wait_msg = await message.reply("🌐 Адаптирую перевод…")
    res = await brain.translate_adaptive(text=src_text)
    try:
        await wait_msg.edit_text(f"🌐 <b>Перевод:</b>\n{html.escape(res)}", parse_mode="HTML")
    except Exception:
        await message.reply(f"🌐 <b>Перевод:</b>\n{html.escape(res)}", parse_mode="HTML")


@router.message(Command("помирить", "мир", "peace"))
async def cmd_peace_treaty(
    message: Message, db: Database, brain: TribunalBrain
) -> None:
    if not message.from_user:
        return
    chat_id = message.chat.id
    mentions = re.findall(r"@([A-Za-z0-9_]{3,})", message.text or "")

    a_id = message.from_user.id
    a_name = db.USER_NAME_ALIASES.get(a_id) or _label(message.from_user.username, message.from_user.full_name)
    b_id: Optional[int] = None
    b_name = ""

    if len(mentions) >= 2:
        f1 = await db.find_user_by_username(chat_id, mentions[0])
        f2 = await db.find_user_by_username(chat_id, mentions[1])
        if f1 and f2:
            a_id, a_name = f1[0], db.USER_NAME_ALIASES.get(f1[0]) or f1[1] or f"@{mentions[0]}"
            b_id, b_name = f2[0], db.USER_NAME_ALIASES.get(f2[0]) or f2[1] or f"@{mentions[1]}"
    elif message.reply_to_message and message.reply_to_message.from_user:
        ru = message.reply_to_message.from_user
        await db.upsert_user(chat_id, ru.id, ru.username or "", ru.full_name)
        b_id = ru.id
        b_name = db.USER_NAME_ALIASES.get(ru.id) or _label(ru.username, ru.full_name)
    elif len(mentions) == 1:
        f1 = await db.find_user_by_username(chat_id, mentions[0])
        if f1:
            b_id, b_name = f1[0], db.USER_NAME_ALIASES.get(f1[0]) or f1[1] or f"@{mentions[0]}"

    if b_id is None or b_id == a_id:
        await message.reply(
            "Ответь реплаем на оппонента или укажи двоих: <code>/помирить @ник1 @ник2</code>",
            parse_mode="HTML",
        )
        return

    wait_msg = await message.reply(f"🕊 Составляю мирный договор для <b>{html.escape(a_name)}</b> и <b>{html.escape(b_name)}</b>…", parse_mode="HTML")
    recent = await db.get_recent_context(chat_id, limit=30)
    treaty = await brain.generate_peace_treaty(a_name, b_name, recent)

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🤝 Подписать мир", callback_data=f"peace_sign:{a_id}:{b_id}"),
                InlineKeyboardButton(text="⚖️ Отказаться (в /суд)", callback_data=f"peace_fail:{a_id}:{b_id}"),
            ]
        ]
    )
    txt = (
        f"🕊 <b>МИРНЫЙ ДОГОВОР: {html.escape(a_name)} ↔ {html.escape(b_name)}</b>\n\n"
        f"🔥 <b>Причина спора:</b> {html.escape(treaty['reason'])}\n\n"
        f"📜 <b>Условия перемирия:</b>\n{html.escape(treaty['terms'])}\n\n"
        f"🚨 <b>Санкция за срыв:</b> {html.escape(treaty['penalty'])}"
    )
    sent = await wait_msg.edit_text(txt, reply_markup=kb, parse_mode="HTML")
    if isinstance(sent, Message):
        _PEACE_PACTS[sent.message_id] = {
            "a_id": a_id,
            "b_id": b_id,
            "a_name": a_name,
            "b_name": b_name,
            "signed": set(),
            "base_text": txt,
        }


@router.callback_query(F.data.startswith("peace_sign:") | F.data.startswith("peace_fail:"))
async def cb_peace_treaty(callback: CallbackQuery) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    parts = callback.data.split(":")
    action = parts[0]
    a_id, b_id = int(parts[1]), int(parts[2])
    uid = callback.from_user.id
    if uid not in (a_id, b_id):
        await callback.answer("Подписывать могут только стороны конфликта!", show_alert=True)
        return

    msg_id = callback.message.message_id
    pact = _PEACE_PACTS.get(msg_id)
    if action == "peace_fail":
        _PEACE_PACTS.pop(msg_id, None)
        who = callback.from_user.full_name or "Одна из сторон"
        await callback.message.edit_text(
            f"⚔️ <b>МИР СОРВАН!</b> {html.escape(who)} отказался подписывать договор — кидайте <code>/суд</code>!",
            parse_mode="HTML",
        )
        await callback.answer("Война продолжается!")
        return

    if not pact:
        await callback.answer("Договор уже закрыт.", show_alert=True)
        return
    signed: set[int] = pact["signed"]  # type: ignore[assignment]
    signed.add(uid)
    if a_id in signed and b_id in signed:
        _PEACE_PACTS.pop(msg_id, None)
        await callback.message.edit_text(
            f"{pact['base_text']}\n\n✅ <b>МИР ПОДПИСАН ОБОИМИ УЧАСТНИКАМИ!</b>",
            parse_mode="HTML",
        )
        await callback.answer("Мир заключён!")
    else:
        await callback.answer("Подпись принята! Ждём второго участника.")


@router.message(Command("класс", "rpg", "class"))
async def cmd_rpg_class(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    uid, name = await _resolve_target_user(message, db)
    wait_msg = await message.reply(f"⚔️ Генерирую RPG-профиль для <b>{html.escape(name)}</b>…", parse_mode="HTML")

    mem = await db.get_user_memory(chat_id, uid)
    quotes = await db.get_user_message_archive(chat_id, uid, limit=10)
    ava = await _fetch_avatar_bytes(bot, uid)
    rpg = await brain.generate_rpg_class(name, mem, quotes)

    png_bytes = generate_rpg_card(
        avatar_bytes=ava,
        display_name=name,
        rpg_class=str(rpg["rpg_class"]),
        level=int(rpg["level"]),
        perk=str(rpg["perk"]),
        stats=rpg["stats"],
    )
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await message.reply_photo(
        BufferedInputFile(png_bytes, filename=f"rpg_{uid}.png"),
        caption=f"⚔️ <b>{html.escape(name)}</b> — {html.escape(str(rpg['rpg_class']))} (LVL {rpg['level']})",
        parse_mode="HTML",
    )


@router.message(Command("трейлер", "netflix", "trailer"))
async def cmd_netflix_trailer(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    msgs = await db.get_recent_context(message.chat.id, limit=60)
    if len(msgs) < 6:
        await message.reply("Мало материала для сериала — нужно хотя бы 6 сообщений в чате.")
        return
    wait_msg = await message.reply("🎬 Монтирую трейлер дня в стиле Netflix…")
    tr = await brain.generate_netflix_trailer(message.chat.title or "Чат", msgs)
    out = (
        f"🎬 <b>NETFLIX ПРЕДСТАВЛЯЕТ: «{html.escape(tr['title'])}»</b>\n"
        f"🏷 <i>{html.escape(tr['genre'])}</i>\n\n"
        f"📢 <i>«{html.escape(tr['tagline'])}»</i>\n\n"
        f"🎭 <b>В ролях:</b> {html.escape(tr['cast'])}\n"
        f"📖 <b>Сюжет:</b> {html.escape(tr['synopsis'])}\n"
        f"⭐ <b>Критики:</b> {html.escape(tr['rating'])}"
    )
    try:
        await wait_msg.edit_text(out, parse_mode="HTML")
    except Exception:
        await message.reply(out, parse_mode="HTML")


@router.message(Command("совместимость", "compat", "броманс"))
async def cmd_compatibility(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    mentions = re.findall(r"@([A-Za-z0-9_]{3,})", message.text or "")

    a_id = message.from_user.id
    a_name = db.USER_NAME_ALIASES.get(a_id) or _label(message.from_user.username, message.from_user.full_name)
    b_id: Optional[int] = None
    b_name = ""

    if len(mentions) >= 2:
        f1 = await db.find_user_by_username(chat_id, mentions[0])
        f2 = await db.find_user_by_username(chat_id, mentions[1])
        if f1 and f2:
            a_id, a_name = f1[0], db.USER_NAME_ALIASES.get(f1[0]) or f1[1] or f"@{mentions[0]}"
            b_id, b_name = f2[0], db.USER_NAME_ALIASES.get(f2[0]) or f2[1] or f"@{mentions[1]}"
    elif message.reply_to_message and message.reply_to_message.from_user:
        ru = message.reply_to_message.from_user
        await db.upsert_user(chat_id, ru.id, ru.username or "", ru.full_name)
        b_id = ru.id
        b_name = db.USER_NAME_ALIASES.get(ru.id) or _label(ru.username, ru.full_name)
    elif len(mentions) == 1:
        f1 = await db.find_user_by_username(chat_id, mentions[0])
        if f1:
            b_id, b_name = f1[0], db.USER_NAME_ALIASES.get(f1[0]) or f1[1] or f"@{mentions[0]}"

    if b_id is None or b_id == a_id:
        await message.reply(
            "Ответь реплаем на участника или укажи двоих: <code>/совместимость @ник1 @ник2</code>",
            parse_mode="HTML",
        )
        return

    wait_msg = await message.reply("💞 Считаю совместимость по памяти и реплаям…")
    mem_a = await db.get_user_memory(chat_id, a_id)
    mem_b = await db.get_user_memory(chat_id, b_id)
    rel_a = await db.get_user_relations(chat_id, a_id)
    rel_b = await db.get_user_relations(chat_id, b_id)
    recent = await db.get_recent_context(chat_id, limit=40)

    res = await brain.analyze_compatibility(a_name, b_name, mem_a, mem_b, rel_a, rel_b, recent)
    pct = int(res["percent"])
    filled = max(0, min(10, round(pct / 10)))
    bar = "🟩" * filled + "⬜" * (10 - filled)
    out = (
        f"💞 <b>СОВМЕСТИМОСТЬ: {html.escape(a_name)} + {html.escape(b_name)}</b>\n\n"
        f"{bar} <b>{pct}%</b> — <i>{html.escape(str(res['label']))}</i>\n\n"
        f"{html.escape(str(res['verdict']))}"
    )
    try:
        await wait_msg.edit_text(out, parse_mode="HTML")
    except Exception:
        await message.reply(out, parse_mode="HTML")


@router.message(Command("конституция", "законы", "laws"))
async def cmd_constitution(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    wait_msg = await message.reply("📜 Сверяю негласную Конституцию чата…")
    glossary = await db.get_chat_glossary(chat_id)
    recent = await db.get_recent_context(chat_id, limit=50)
    laws = await brain.generate_chat_constitution(message.chat.title or "Чат", glossary, recent)
    out = f"📜 <b>КОНСТИТУЦИЯ ЧАТА «{html.escape(message.chat.title or 'Чат')}»</b>\n\n{html.escape(laws)}"
    try:
        await wait_msg.edit_text(out, parse_mode="HTML")
    except Exception:
        await message.reply(out, parse_mode="HTML")


@router.message(Command("доверие", "trust", "рейтинг_доверия"))
async def cmd_trust_index(
    message: Message, bot: Bot, db: Database, brain: TribunalBrain
) -> None:
    if not await _require_admin(message, bot):
        return
    chat_id = message.chat.id
    uid, name = await _resolve_target_user(message, db)
    wait_msg = await message.reply(f"🔎 Проверяю индекс доверия для <b>{html.escape(name)}</b>…", parse_mode="HTML")

    cur = await db.conn.execute(
        "SELECT convictions, bs_caught FROM users WHERE chat_id = ? AND user_id = ?",
        (chat_id, uid),
    )
    row = await cur.fetchone()
    convictions = int(row["convictions"]) if row else 0
    bs_caught = int(row["bs_caught"]) if row else 0
    quotes = await db.get_user_message_archive(chat_id, uid, limit=8)
    mem = await db.get_user_memory(chat_id, uid)

    res = await brain.analyze_trust_index(name, convictions, bs_caught, quotes, mem)
    score = int(res["score"])
    emoji = "🟢" if score >= 70 else ("🟡" if score >= 40 else "🔴")
    out = (
        f"🛡 <b>ИНДЕКС ДОВЕРИЯ: {html.escape(name)}</b>\n\n"
        f"{emoji} <b>Рейтинг:</b> {score}/100 (судимостей: {convictions}, пиздежа: {bs_caught})\n"
        f"📋 <b>Вердикт:</b> {html.escape(str(res['verdict']))}\n"
        f"💡 <b>Совет:</b> <i>{html.escape(str(res['advice']))}</i>"
    )
    try:
        await wait_msg.edit_text(out, parse_mode="HTML")
    except Exception:
        await message.reply(out, parse_mode="HTML")
