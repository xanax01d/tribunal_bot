"""Closed admin council voting in DM (/совет) and non-muting user reports (/репорт)."""

from __future__ import annotations

import html
import logging
import random
import time
from datetime import datetime, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import is_root_user
from bot.db import Database
from bot.handlers.court import _apply_chat_title
from bot.llm import FALLBACK_TITLES

logger = logging.getLogger(__name__)
router = Router(name="council")

_REPORT_COOLDOWN: dict[tuple[int, int], float] = {}
_PENDING_COUNCIL_PICK: dict[str, tuple[int, int, str, str]] = {}

_ACTION_LABELS = {
    "ban": "🔨 Бан из чата",
    "kick": "👢 Кик из чата",
    "mute": "🔇 Мут на 1 час",
    "demote": "⬇️ Снять админку",
}


def _display_name(username: str | None, full_name: str | None) -> str:
    if username:
        return f"@{username.lstrip('@')}"
    return (full_name or "Участник").strip()


async def _human_admin_ids(bot: Bot, chat_id: int) -> list[int]:
    admins = await bot.get_chat_administrators(chat_id)
    return [a.user.id for a in admins if not a.user.is_bot]


def _council_dm_kb(proposal_id: int, yes_c: int, no_c: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"✅ За ({yes_c})", callback_data=f"ccl:vote:{proposal_id}:yes"),
                InlineKeyboardButton(text=f"❌ Против ({no_c})", callback_data=f"ccl:vote:{proposal_id}:no"),
            ]
        ]
    )


def _council_dm_text(prop: dict[str, object], yes_c: int, no_c: int, footer: str = "") -> str:
    action_lbl = _ACTION_LABELS.get(str(prop["action"]), str(prop["action"]))
    txt = (
        f"🗳 <b>ЗАКРЫТЫЙ СОВЕТ АДМИНОВ</b>\n"
        f"💬 Чат: <b>{html.escape(str(prop['chat_title']))}</b>\n"
        f"👤 Инициатор: {html.escape(str(prop['initiator_name']))}\n"
        f"🎯 Объект: <b>{html.escape(str(prop['target_name']))}</b>\n"
        f"⚖️ Предложение: <b>{action_lbl}</b>\n"
        f"📝 Причина: <i>{html.escape(str(prop['reason']))}</i>\n\n"
        f"📊 Голоса: За <b>{yes_c}</b> / Против <b>{no_c}</b> (кворум: {prop['quorum']} из {prop['total_admins']})"
    )
    if footer:
        txt += f"\n\n{footer}"
    return txt


async def _launch_council_vote(
    bot: Bot,
    db: Database,
    chat_id: int,
    chat_title: str,
    initiator_id: int,
    initiator_name: str,
    target_id: int,
    target_name: str,
    action: str,
    reason: str,
) -> tuple[bool, str]:
    try:
        admin_ids = await _human_admin_ids(bot, chat_id)
    except Exception as exc:
        return False, f"❌ Не удалось получить список админов: {html.escape(str(exc))}"

    if initiator_id not in admin_ids:
        admin_ids.append(initiator_id)

    # Probe which admins can receive DMs by actually sending the card.
    # Quorum is calculated over reachable admins (minimum 1).
    prop_id = await db.create_council_proposal(
        chat_id=chat_id,
        chat_title=chat_title,
        initiator_id=initiator_id,
        initiator_name=initiator_name,
        target_id=target_id,
        target_name=target_name,
        action=action,
        reason=reason,
        quorum=max(1, (len(admin_ids) // 2) + 1),
        total_admins=len(admin_ids),
    )
    prop = await db.get_council_proposal(prop_id)
    assert prop is not None

    delivered: list[tuple[int, int]] = []
    for aid in admin_ids:
        try:
            sent = await bot.send_message(
                aid,
                _council_dm_text(prop, 0, 0),
                parse_mode="HTML",
                reply_markup=_council_dm_kb(prop_id, 0, 0),
            )
            await db.save_council_dm_message(prop_id, aid, sent.message_id)
            delivered.append((aid, sent.message_id))
        except Exception:
            continue

    if not delivered:
        await db.close_council_proposal(prop_id, "rejected")
        return (
            False,
            "❌ Ни один админ не открыл ЛС с ботом — отправьте боту /start в личку, чтобы получать голосования.",
        )

    real_quorum = 1 if len(delivered) == 1 else (len(delivered) // 2) + 1
    if real_quorum != prop["quorum"] or len(delivered) != prop["total_admins"]:
        await db.conn.execute(
            "UPDATE council_proposals SET quorum = ?, total_admins = ? WHERE proposal_id = ?",
            (real_quorum, len(delivered), prop_id),
        )
        await db.conn.commit()
        prop["quorum"] = real_quorum
        prop["total_admins"] = len(delivered)
        for aid, mid in delivered:
            try:
                await bot.edit_message_text(
                    chat_id=aid,
                    message_id=mid,
                    text=_council_dm_text(prop, 0, 0),
                    parse_mode="HTML",
                    reply_markup=_council_dm_kb(prop_id, 0, 0),
                )
            except Exception:
                pass

    return (
        True,
        f"🗳 Вопрос вынесен на закрытый совет админов (разослано в ЛС: {len(delivered)} адм., кворум: {real_quorum}).",
    )


async def _execute_council_decision(bot: Bot, chat_id: int, target_id: int, action: str) -> str:
    try:
        if action == "ban":
            await bot.ban_chat_member(chat_id=chat_id, user_id=target_id)
            return "🔨 Забанен(а) в чате."
        if action == "kick":
            await bot.ban_chat_member(chat_id=chat_id, user_id=target_id)
            await bot.unban_chat_member(chat_id=chat_id, user_id=target_id, only_if_banned=True)
            return "👢 Кикнут(а) из чата."
        if action == "mute":
            until = datetime.now(timezone.utc) + timedelta(hours=1)
            await bot.restrict_chat_member(
                chat_id=chat_id,
                user_id=target_id,
                permissions=ChatPermissions(can_send_messages=False),
                until_date=until,
            )
            return "🔇 Выдан мут на 1 час."
        if action == "demote":
            await bot.promote_chat_member(
                chat_id=chat_id,
                user_id=target_id,
                is_anonymous=False,
                can_manage_chat=False,
                can_delete_messages=False,
                can_manage_video_chats=False,
                can_restrict_members=False,
                can_promote_members=False,
                can_change_info=False,
                can_invite_users=False,
                can_post_stories=False,
                can_edit_stories=False,
                can_delete_stories=False,
                can_pin_messages=False,
                can_manage_topics=False,
                can_manage_tags=False,
            )
            return "⬇️ Админ-права сняты."
    except Exception as exc:
        return f"⚠️ Решение принято, но Telegram не дал исполнить ({html.escape(str(exc))})."
    return "✅ Исполнено."


@router.message(Command("совет", "council", "голосование_админов"))
async def cmd_council(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user or message.chat.type not in ("group", "supergroup"):
        return
    chat_id = message.chat.id
    user = message.from_user
    if not is_root_user(user):
        try:
            m = await bot.get_chat_member(chat_id, user.id)
            if m.status not in ("administrator", "creator"):
                await message.reply("🗳 Закрытый совет доступен только админам чата.")
                return
        except Exception:
            return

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
            "🗳 Ответь <code>/совет [причина]</code> на сообщение юзера или укажи <code>/совет @user [причина]</code>.",
            parse_mode="HTML",
        )
        return

    lower_tokens = rest.lower().split()
    action = ""
    kw_map = {
        "бан": "ban",
        "ban": "ban",
        "кик": "kick",
        "kick": "kick",
        "мут": "mute",
        "mute": "mute",
        "снять": "demote",
        "demote": "demote",
    }
    for kw, act in kw_map.items():
        if kw in lower_tokens:
            action = act
            rest = " ".join(t for t in rest.split() if t.lower() != kw).strip()
            break

    reason = rest or "по решению инициатора"
    initiator_name = _display_name(user.username, user.full_name)
    chat_title = message.chat.title or "Чат"

    if not action:
        token = f"{chat_id}_{user.id}_{int(time.time() * 1000) % 100000}"
        _PENDING_COUNCIL_PICK[token] = (chat_id, target_id, target_name, reason)
        if len(_PENDING_COUNCIL_PICK) > 100:
            _PENDING_COUNCIL_PICK.clear()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🔨 Бан", callback_data=f"ccl:pick:{token}:ban"),
                    InlineKeyboardButton(text="👢 Кик", callback_data=f"ccl:pick:{token}:kick"),
                ],
                [
                    InlineKeyboardButton(text="🔇 Мут 1ч", callback_data=f"ccl:pick:{token}:mute"),
                    InlineKeyboardButton(text="⬇️ Снять админку", callback_data=f"ccl:pick:{token}:demote"),
                ],
            ]
        )
        await message.reply(
            f"🗳 <b>Совет по {html.escape(target_name)}</b>\nВыбери меру (голосование уйдёт админам в ЛС):",
            parse_mode="HTML",
            reply_markup=kb,
        )
        return

    _, reply_txt = await _launch_council_vote(
        bot, db, chat_id, chat_title, user.id, initiator_name, target_id, target_name, action, reason
    )
    await message.reply(reply_txt, parse_mode="HTML")


@router.callback_query(F.data.startswith("ccl:"))
async def cb_council(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    parts = callback.data.split(":")
    kind = parts[1]
    user = callback.from_user

    if kind == "pick" and len(parts) == 4:
        token, action = parts[2], parts[3]
        pending = _PENDING_COUNCIL_PICK.get(token)
        if not pending:
            await callback.answer("Выбор устарел, вызови /совет заново.", show_alert=True)
            return
        chat_id, target_id, target_name, reason = pending
        if not is_root_user(user):
            try:
                m = await bot.get_chat_member(chat_id, user.id)
                if m.status not in ("administrator", "creator"):
                    await callback.answer("Только для админов!", show_alert=True)
                    return
            except Exception:
                return
        _PENDING_COUNCIL_PICK.pop(token, None)
        initiator_name = _display_name(user.username, user.full_name)
        chat_title = callback.message.chat.title or "Чат"
        _, reply_txt = await _launch_council_vote(
            bot, db, chat_id, chat_title, user.id, initiator_name, target_id, target_name, action, reason
        )
        await callback.answer("Разослано в ЛС админам!")
        try:
            await callback.message.edit_text(reply_txt, parse_mode="HTML")
        except Exception:
            pass
        return

    if kind == "vote" and len(parts) == 4:
        prop_id = int(parts[2])
        choice = parts[3]
        prop = await db.get_council_proposal(prop_id)
        if not prop or prop["status"] != "open":
            await callback.answer("Голосование уже закрыто.", show_alert=True)
            return

        inserted, yes_c, no_c = await db.cast_council_vote(prop_id, user.id, choice)
        if not inserted:
            await callback.answer("Ты уже проголосовал(а) в этом совете!", show_alert=True)
            return

        await callback.answer("✅ Голос учтён!")
        quorum = int(prop["quorum"])
        total_admins = int(prop["total_admins"])
        footer = ""
        new_kb: InlineKeyboardMarkup | None = _council_dm_kb(prop_id, yes_c, no_c)

        if yes_c >= quorum:
            await db.close_council_proposal(prop_id, "executed")
            exec_res = await _execute_council_decision(
                bot, int(prop["chat_id"]), int(prop["target_id"]), str(prop["action"])
            )
            footer = f"⚖️ <b>РЕШЕНИЕ ПРИНЯТО:</b> {exec_res}"
            new_kb = None
            try:
                await bot.send_message(
                    int(prop["chat_id"]),
                    f"🗳 <b>Решением закрытого совета админов</b> в отношении "
                    f"<b>{html.escape(str(prop['target_name']))}</b>:\n{exec_res}\n"
                    f"<i>Причина: {html.escape(str(prop['reason']))}</i>",
                    parse_mode="HTML",
                )
            except Exception as exc:
                logger.warning("Failed to announce council decision: %s", exc)
        elif no_c > total_admins - quorum:
            await db.close_council_proposal(prop_id, "rejected")
            footer = "❌ <b>ОТКЛОНЕНО СОВЕТОМ</b> (недостаточно голосов «За»)."
            new_kb = None

        dm_msgs = await db.get_council_dm_messages(prop_id)
        new_text = _council_dm_text(prop, yes_c, no_c, footer=footer)
        for aid, mid in dm_msgs:
            try:
                await bot.edit_message_text(
                    chat_id=aid,
                    message_id=mid,
                    text=new_text,
                    parse_mode="HTML",
                    reply_markup=new_kb,
                )
            except Exception:
                pass


@router.message(Command("репорт", "report", "жалоба"))
async def cmd_report(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user or message.chat.type not in ("group", "supergroup"):
        return
    if not message.reply_to_message or not message.reply_to_message.from_user:
        await message.reply(
            "🚨 Реплайни <code>/репорт [причина]</code> на сообщение нарушителя — жалоба уйдёт админам в ЛС.",
            parse_mode="HTML",
        )
        return

    chat_id = message.chat.id
    reporter = message.from_user
    now = time.monotonic()
    key = (chat_id, reporter.id)
    if now - _REPORT_COOLDOWN.get(key, 0.0) < 60:
        left = int(60 - (now - _REPORT_COOLDOWN[key]))
        await message.reply(f"🚨 Не части! Подожди ещё {left} сек. до новой жалобы.")
        return

    target_msg = message.reply_to_message
    target_user = target_msg.from_user
    assert target_user is not None
    if target_user.id == reporter.id:
        await message.reply("🚨 Саморепорты не принимаются.")
        return

    _REPORT_COOLDOWN[key] = now
    raw = (message.text or "").split(maxsplit=1)
    reason = raw[1].strip()[:200] if len(raw) > 1 else "без указания причины"
    snippet = (target_msg.text or target_msg.caption or "[медиа/стикер]").strip()[:180]
    reporter_name = _display_name(reporter.username, reporter.full_name)
    target_name = _display_name(target_user.username, target_user.full_name)
    chat_title = message.chat.title or "Чат"

    report_id = await db.create_report(
        chat_id=chat_id,
        chat_title=chat_title,
        reporter_id=reporter.id,
        reporter_name=reporter_name,
        target_id=target_user.id,
        target_name=target_name,
        target_msg_id=target_msg.message_id,
        snippet=snippet,
        reason=reason,
    )

    rows: list[list[InlineKeyboardButton]] = []
    cid_str = str(chat_id)
    if cid_str.startswith("-100"):
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔗 Перейти к сообщению",
                    url=f"https://t.me/c/{cid_str[4:]}/{target_msg.message_id}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"rep:del:{report_id}"),
            InlineKeyboardButton(text="🏷 Тег 30м", callback_data=f"rep:tag:{report_id}"),
            InlineKeyboardButton(text="✅ Закрыть", callback_data=f"rep:close:{report_id}"),
        ]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    dm_text = (
        f"🚨 <b>ЖАЛОБА В ЧАТЕ «{html.escape(chat_title)}»</b>\n"
        f"👤 От: {html.escape(reporter_name)}\n"
        f"🎯 На: <b>{html.escape(target_name)}</b>\n"
        f"📝 Причина: <i>{html.escape(reason)}</i>\n\n"
        f"💬 «{html.escape(snippet)}»"
    )

    sent_cnt = 0
    try:
        admin_ids = await _human_admin_ids(bot, chat_id)
    except Exception:
        admin_ids = []
    for aid in admin_ids:
        try:
            await bot.send_message(aid, dm_text, parse_mode="HTML", reply_markup=kb)
            sent_cnt += 1
        except Exception:
            continue

    if sent_cnt > 0:
        await message.reply(f"🚨 Жалоба передана админам в ЛС ({sent_cnt} чел.).")
    else:
        await message.reply("🚨 Никто из админов ещё не открыл ЛС с ботом (/start в личке).")


@router.callback_query(F.data.startswith("rep:"))
async def cb_report_action(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    if not callback.data or not callback.from_user or not callback.message:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        return
    op, report_id = parts[1], int(parts[2])
    rep = await db.get_report(report_id)
    if not rep:
        await callback.answer("Жалоба не найдена.", show_alert=True)
        return
    if rep["status"] != "open":
        await callback.answer(f"Уже обработано ({rep['handled_by']}).", show_alert=True)
        return

    actor = _display_name(callback.from_user.username, callback.from_user.full_name)
    handled = await db.mark_report_handled(report_id, actor)
    if not handled:
        await callback.answer("Другой админ уже обработал эту жалобу.", show_alert=True)
        return

    chat_id = int(rep["chat_id"])
    target_id = int(rep["target_id"])
    target_msg_id = int(rep["target_msg_id"])
    outcome = ""

    if op == "del":
        try:
            await bot.delete_message(chat_id, target_msg_id)
            outcome = f"🗑 Сообщение удалено админом {actor}."
        except Exception as exc:
            outcome = f"⚠️ Не удалось удалить сообщение: {exc}"
    elif op == "tag":
        shame = random.choice(FALLBACK_TITLES)
        note = await _apply_chat_title(bot, db, chat_id, target_id, shame, 30)
        outcome = f"🏷 Выдан тег «{shame}» на 30 мин. админом {actor}.{note}"
    else:
        outcome = f"✅ Закрыто без санкций ({actor})."

    await callback.answer("Готово!")
    try:
        await callback.message.edit_text(
            f"{callback.message.text or ''}\n\n{html.escape(outcome)}",
            parse_mode="HTML",
        )
    except Exception:
        pass
